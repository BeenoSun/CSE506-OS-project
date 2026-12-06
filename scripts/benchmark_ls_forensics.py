"""Test observed checkout clocks against sealed native results without changing replay matching."""
from collections import Counter
from hashlib import sha256
from itertools import islice, product
import json
import re
import shlex

from benchmark_result_match import EXIT_HEADER, SHELL_NAMES, canonical_tool_output
from replay_tape import EXEC_PREFIX
from restricted_hook import digest


MINUTE = r"(?:[01][0-9]|2[0-3]):[0-5][0-9]"
DIRECTORY = re.compile(
    r"^d[rwxStTs-]{9}[.+@]? +[1-9][0-9]* +[^ \t\n]+ +[^ \t\n]+ +[0-9]+ +"
    r"(?P<date>(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) +(?:[1-9]|[12][0-9]|3[01])) +"
    rf"(?P<minute>{MINUTE}) (?P<name>[^\r\n]+)$", re.MULTILINE)
MAX_CANDIDATES = 16
MAX_ROWS = 128
MAX_ATTEMPTS = 32768
HASH = re.compile(r"[0-9a-f]{64}")
ROLES = {".": "current_directory", "..": "parent_directory", "workspace": "workspace_directory"}


def _long_listing(call):
    if (not isinstance(call, dict) or call.get("type") != "function_call" or call.get("name") not in SHELL_NAMES
            or call.get("namespace") not in (None, "functions") or not isinstance(call.get("call_id"), str)
            or not call["call_id"]):
        return False
    args = call.get("arguments")
    try:
        args = json.loads(args) if isinstance(args, str) else args
        cmd = args.get("cmd", args.get("command")) if isinstance(args, dict) else None
        if not isinstance(cmd, str) or not 0 < len(cmd) <= 8192:
            return False
        lexer = shlex.shlex(cmd, posix=True, punctuation_chars=";&|()\n")
        lexer.whitespace = " \t\r"
        lexer.whitespace_split = True
        words = list(lexer)
    except (ValueError, RecursionError):
        return False
    # The sealed result digest independently authenticates the entire output.
    command_start = True
    for i, word in enumerate(words):
        if re.fullmatch(r"[;&|()\n]+", word):
            command_start = True
            continue
        if not command_start:
            continue
        if word in ("if", "then", "elif", "else", "do", "{", "!", "command", "time") or re.match(r"^[a-zA-Z_]\w*=", word):
            continue
        command_start = False
        if word in ("ls", "/bin/ls", "/usr/bin/ls"):
            for option in words[i + 1:]:
                if option in ("--format=long", "--format=verbose") or re.fullmatch(r"-[A-Za-z]*l[A-Za-z]*", option):
                    return True
                if option == "--" or re.fullmatch(r"[;&|()\n]+", option):
                    break
    return False


def _unwrap(output):
    if isinstance(output, str):
        return output, False
    if (isinstance(output, list) and len(output) == 1 and isinstance(output[0], dict)
            and output[0].keys() == {"type", "text"} and output[0]["type"] == "input_text"
            and isinstance(output[0]["text"], str)):
        return output[0]["text"], True
    return None, False


def _groups(rows, key):
    indices = {}
    for i, row in enumerate(rows):
        indices.setdefault(key(i, row), []).append(i)
    return tuple(tuple(group) for group in indices.values())


def _patterns(rows, clocks):
    original = tuple(row["minute"] for row in rows)
    schemes = dict.fromkeys(_groups(rows, key) for key in (
        lambda i, r: r["date"] + " " + r["minute"],
        lambda i, r: ROLES.get(r["name"], "other_directory"),
        lambda i, r: (r["date"], r["minute"], ROLES.get(r["name"], "other_directory")),
        lambda i, r: r["name"], lambda i, r: i,
    ))
    for clock in clocks:
        yield (clock,) * len(rows)
    # Prioritize a single changed group, and the complement of that group.
    for groups in schemes:
        for group in groups:
            for clock in clocks:
                changed, kept = list(original), [clock] * len(rows)
                for i in group:
                    changed[i], kept[i] = clock, original[i]
                yield tuple(changed)
                yield tuple(kept)
    # Compact checkouts often have one timestamp per checkout operation, but
    # adjacent operations can cross a minute. None means retain original bytes.
    for groups in schemes:
        choices = (None, *clocks)
        for assignment in islice(product(choices, repeat=len(groups)), MAX_ATTEMPTS // len(schemes)):
            values = list(original)
            for group, value in zip(groups, assignment):
                if value is not None:
                    for i in group:
                        values[i] = value
            yield tuple(values)


def _pieces(text, rows):
    parts, offset = [], 0
    for row in rows:
        a, b = row.span("minute")
        parts.append(text[offset:a])
        offset = b
    parts.append(text[offset:])
    return parts


def _replace(parts, minutes):
    return "".join(part + minute for part, minute in zip(parts, minutes)) + parts[-1]


def recover_minutes(original, expected_replay_result_hash, call, workspace, candidate_minutes,
                    native_record_sha=None, native_replay_sha=None):
    """Return only counts and fixed categories. Inputs contain private native evidence.

    candidate_minutes must come from the observed replay or checkout clocks.
    A match establishes a nonempty set of changed clock cells. A negative
    search only describes the bounded combinations tested by this helper.
    Native digests, when supplied, cover exact unwrapped CLI stdout bytes.
    A model digest match alone cannot verify bytes omitted by Codex truncation.
    """
    report = dict(status="invalid_input", directory_rows=0, candidate_minutes=0, attempts=0, changed_cells=0,
                  roles={}, model_digest_verified=False, native_record_verified=None if native_record_sha is None else False,
                  native_replay_verified=None if native_replay_sha is None else False)
    if any(not isinstance(value, str) or not HASH.fullmatch(value) for value in
           [expected_replay_result_hash, *(v for v in (native_record_sha, native_replay_sha) if v is not None)]):
        return report
    try:
        candidates = tuple(islice(candidate_minutes, MAX_CANDIDATES + 1))
    except TypeError:
        return report
    if (not 0 < len(candidates) <= MAX_CANDIDATES or
            any(not isinstance(v, str) or not re.fullmatch(MINUTE, v) for v in candidates)):
        return report
    clocks = tuple(dict.fromkeys(candidates))
    report["candidate_minutes"] = len(clocks)
    text, wrapped = _unwrap(original)
    if not _long_listing(call) or text is None or len(text) > 32768:
        return report
    header = EXEC_PREFIX.match(text) or EXIT_HEADER.match(text)
    if not header:
        return report
    raw = text[header.end():]
    clipped = raw.startswith("Warning: truncated output") or bool(re.search(r"…[0-9]+ chars truncated…", raw))
    raw_rows = list(DIRECTORY.finditer(raw))
    report["directory_rows"] = len(raw_rows)
    if native_record_sha is not None and not clipped:
        report["native_record_verified"] = sha256(raw.encode("utf-8", "surrogatepass")).hexdigest() == native_record_sha
    if not raw_rows or len(raw_rows) > MAX_ROWS:
        report["status"] = "no_directory_rows" if not raw_rows else "search_limit"
        return report
    item = {"type": "function_call_output", "call_id": call["call_id"], "output": original}
    canonical = canonical_tool_output(item, call, workspace)["output"]
    canon_text, _ = _unwrap(canonical)
    rows = list(DIRECTORY.finditer(canon_text))
    # Workspace paths can change length during canonicalization. Verify that
    # each unknown cell survives in order before substituting at projected offsets.
    if [[r["date"], r["minute"]] for r in rows] != [[r["date"], r["minute"]] for r in raw_rows]:
        return report
    if digest(canonical) == expected_replay_result_hash:
        report["status"] = "unchanged"
        return report
    baseline = tuple(row["minute"] for row in raw_rows)
    seen = {baseline}
    parts = _pieces(canon_text, rows)
    for values in _patterns(raw_rows, clocks):
        if values in seen:
            continue
        if report["attempts"] >= MAX_ATTEMPTS:
            report["status"] = "search_limit"
            return report
        seen.add(values)
        report["attempts"] += 1
        result = _replace(parts, values)
        if digest([{"type": "input_text", "text": result}] if wrapped else result) != expected_replay_result_hash:
            continue
        # Repeat native canonicalization from the original envelope before
        # reporting a proof. Thus every unchanged source byte participates.
        candidate = _replace(_pieces(raw, raw_rows), values)
        restored = text[:header.end()] + candidate
        source = {**item, "output": [{"type": "input_text", "text": restored}] if wrapped else restored}
        if digest(canonical_tool_output(source, call, workspace)["output"]) != expected_replay_result_hash:
            continue
        changed = [i for i, (old, new) in enumerate(zip(baseline, values)) if old != new]
        report.update(status="matched", model_digest_verified=True, changed_cells=len(changed),
                      roles=dict(Counter(ROLES.get(raw_rows[i]["name"], "other_directory") for i in changed)))
        if native_replay_sha is not None and not clipped:
            report["native_replay_verified"] = sha256(candidate.encode("utf-8", "surrogatepass")).hexdigest() == native_replay_sha
        return report
    report["status"] = "no_match"
    return report
