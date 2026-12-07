#!/usr/bin/python3
"""Read the five fixed Follow-up 08 divergences and print content-free diagnostics."""
import hashlib
import itertools
import json
import os
from collections import Counter
from pathlib import Path
import pwd
import re
import shlex
import stat
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from benchmark_e2e_grade import frozen_reference
from benchmark_result_match import EXIT_HEADER, SHELL_NAMES, canonical_tool_output, tool_result_evidence
from benchmark_tape import PRACTICAL_PROFILE, read_tape_with_digest
from benchmark_tool_result_evidence import _sealed_calls, _text, recorded_tool_results
from replay_tape import EXEC_PREFIX


TASKS = Path("/var/lib/cse506-followup07/protocols/native-tools-v3-stable-home/tasks")
# (instance, trial, completed exchanges/actions, SHA256 of the observed selected command)
CASES = (
    ("astropy__astropy-14995", "r1-tool-only-high-B2", 6, "3d089c65760a95180db5c3b0f321c420caa8778378f40a4b65a8f9c933c24b2e"),
    ("astropy__astropy-6938", "r2-tool-only-high-B1", 1, "3678c7db1f039735d584632dee96c8c4f110e4f0c8063110f74d86429dc35d75"),
    ("scikit-learn__scikit-learn-15535", "r3-transition-only-low-B3", 5, "e281200f0dde7e9ce0f3f12d8801461d0d39ff6311cc658d8080ae62d54252a0"),
    ("pytest-dev__pytest-5692", "r3-mixed-high-B1", 3, "bbdd58f8d9b6d7daff3015d8e56c909577f9a92ba284b1f49174270a879c6e8f"),
    ("scikit-learn__scikit-learn-15535", "r3-transition-only-high-B1", 1, "c7781277a9400ef98dba352912397776659195ef3ac3f7fa2ab01de50cc009fb"),
)
REVISED_CASES = (
    ("sphinx-doc__sphinx-8713", "v2-r3-transition-only-high-B1", 4,
     "e052153d462a29c287a7e053bf9e279cfe607bff681b921067440879562dd814"),
)
PROGRAMS = frozenset("rg grep egrep git head tail cat sed awk ls find stat sort cut wc printf echo pwd cd "
                     "python python3 pytest diff xargs env uname nproc which true false nl tree tr "
                     "basename dirname readlink du date time lscpu getconf tac uniq tee bash sh".split())
FLAGS = frozenset(("-n", "-l", "-la", "-al", "-a", "-i", "-R", "-r", "-q", "-v", "-s", "-c", "-m",
                  "-k", "-A", "-B", "-C", "-e", "-F", "-E", "--files", "--sort", "--no-heading", "--hidden",
                  "--line-number", "--max-count", "--include", "--version", "--color=never", "-type", "-name"))
GIT = frozenset("status diff show log grep ls-files rev-parse remote".split())
SHA = re.compile(r"[0-9a-f]{64}")
PREFIX = re.compile(r"^(?:[^:\n]+):[0-9]+[:-]")
GROUP = re.compile(r"^([^:\n]+):[0-9]+[:-]")
LS_ROW = re.compile(r"^[dl-][rwxstST-]{9}[.+@]?\s+[0-9]+\s+")
SHELL_MISSING = re.compile(r"^(?:(?:/usr)?/bin/)?(?:bash|sh|dash): (?:line )?[0-9]+: "
                          r"([A-Za-z0-9_.+-]+): (?:command )?not found$")
KNOWN_ENTRIES = (".agents", ".codex", ".git", ".git/index.lock", ".pytest_cache", "__pycache__", ".coverage",
                 ".cache", ".tox", ".venv", "build", "dist", "workspace", ".", "..", "bin", "dev", "etc",
                 "home", "lib", "lib64", "opt", "proc", "root", "run", "sbin", "sys", "tmp", "usr", "var")
SAFE_OPERANDS = {".": "current_directory", "..": "parent_directory", "/": "sandbox_root", "/tmp": "temporary",
                 "/usr": "usr", "/usr/bin": "usr_bin", "/usr/local/bin": "local_bin",
                 "/usr/local/lib": "local_lib", "/opt": "optional_software", "$PWD": "current_directory"}


def checked(condition):
    if not condition:
        raise ValueError("invalid fixed evidence")


def digest(text):
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def rows(path, uid):
    checked(path.resolve(strict=True) == path)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        checked(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == uid and
                info.st_size <= 64 * 1024 * 1024)
        return [json.loads(line) for line in stream]


def command_shape(cmd):
    """Show only reviewed command names and exact option tokens. Never return command arguments."""
    lexer = shlex.shlex(cmd, posix=True, punctuation_chars=";&|\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    segments, current = [], []
    for word in lexer:
        if re.fullmatch(r"[;&|\n]+", word):
            if current:
                segments.append(current)
            current = []
        else:
            current.append(word)
    if current:
        segments.append(current)
    result = []
    for words in segments[:32]:
        while words and re.fullmatch(r"[A-Za-z_]\w*=.*", words[0]):
            words = words[1:]
        if not words:
            continue
        name = Path(words[0]).name
        name = name if name in PROGRAMS else "other"
        entry = {"program": name}
        if name == "git" and len(words) > 1 and words[1] in GIT:
            entry["subcommand"] = words[1]
        if name == "ls":
            # These are literal operand tokens, never shell-evaluated paths.
            operands = [w for w in words[1:] if not w.startswith("-") and w not in ("1", "2")]
            entry["operand_classes"] = [SAFE_OPERANDS.get(w.rstrip("/") if w != "/" else w, "other")
                                        for w in operands[:8]] or ["current_directory"]
        # A Python -c argument or shell payload is opaque, including option-like tokens inside it.
        entry["recognized_option_tokens"] = sorted({w for w in words[1:] if w in FLAGS})
        result.append(entry)
    return result


def candidates(body):
    """Bounded offline test of ordering only. Nothing is executed or accepted for replay."""
    lines = body.splitlines(keepends=True)
    if not 2 <= len(lines) <= 4096:
        return
    groups = [("line", lines)]
    if all(GROUP.match(line) for line in lines):
        chunks = ["".join(block) for _, block in itertools.groupby(lines, lambda line: GROUP.match(line)[1])]
        if 1 < len(chunks) < len(lines):
            groups.insert(0, ("file_block", chunks))
    for role, blocks in groups:
        yield role + "_reverse", "".join(reversed(blocks))
        yield role + "_sorted", "".join(sorted(blocks))
        for i in range(min(len(blocks) - 1, 256)):
            yield role + "_adjacent_swap", "".join([*blocks[:i], blocks[i + 1], blocks[i], *blocks[i + 2:]])
        if len(blocks) <= 7:
            for order in itertools.permutations(blocks):
                yield role + "_permutation", "".join(order)


def line_witness(body, new_raw):
    """Find an exact one-line deletion/insertion. Public output uses only fixed basename classes."""
    lines = body.splitlines(keepends=True)
    if not lines or len(lines) > 4096 or not body.endswith("\n"):
        return None, "unsupported_line_boundaries"
    raw = [x.encode("utf-8", "surrogatepass") for x in lines]
    full = b"".join(raw)
    offsets, prefixes = [0], [hashlib.sha256()]
    for row in raw:
        offsets.append(offsets[-1] + len(row))
        h = prefixes[-1].copy()
        h.update(row)
        prefixes.append(h)
    target = bytes.fromhex(new_raw)

    def tag(line):
        value = line.strip().removeprefix("?? ").removeprefix("!! ").removeprefix("./").removesuffix("/")
        return value if value in KNOWN_ENTRIES else "other_original_line"

    for i in range(len(raw)):
        h = prefixes[i].copy()
        h.update(memoryview(full)[offsets[i + 1]:])
        if h.digest() == target:
            return ("single_line_removal", tag(lines[i]), i + 1, "".join(lines[:i] + lines[i + 1:])), "verified"
    possible = dict.fromkeys(KNOWN_ENTRIES)
    # Include the original benign-looking path/name vocabulary internally, never in output.
    for line in lines:
        name = line.rstrip("\n")
        if re.fullmatch(r"[./A-Za-z0-9_-]{1,160}", name):
            possible.setdefault(name)
    choices = []
    for name in possible:
        choices.append(name + "\n")
        if name in KNOWN_ENTRIES:
            choices.extend((name + "/\n", "./" + name + "\n", "?? " + name + "/\n", "?? " + name + "\n",
                            "!! " + name + "/\n", "!! " + name + "\n"))
    budget = 160 * 1024 * 1024
    for row in dict.fromkeys(choices):
        line_bytes = row.encode("utf-8", "surrogatepass")
        for i, prefix in enumerate(prefixes):
            suffix = memoryview(full)[offsets[i]:]
            budget -= len(suffix) + len(line_bytes)
            if budget < 0:
                return None, "bounded_search_exhausted"
            h = prefix.copy()
            h.update(line_bytes)
            h.update(suffix)
            if h.digest() == target:
                return ("single_line_insertion", tag(row), i + 1,
                        "".join(lines[:i] + [row] + lines[i:])), "verified"
    return None, "no_candidate_matched"


def ordinal_witness(body, cmd, new_raw):
    """Check a signed change to rg's input-stream ordinal, only for a literal file-enumeration pipeline."""
    lexer = shlex.shlex(cmd, posix=True, punctuation_chars=";&|\n")
    lexer.whitespace, lexer.whitespace_split = " \t\r", True
    words = list(lexer)
    segments, ops, part = [], [], []
    for word in words:
        if re.fullmatch(r"[;&|\n]+", word):
            segments.append(part)
            ops.append(word)
            part = []
        else:
            part.append(word)
    segments.append(part)
    if not any(op == "|" and a and b and Path(a[0]).name == Path(b[0]).name == "rg" and
               "--files" in a and ("-n" in b or "--line-number" in b)
               for op, a, b in zip(ops, segments, segments[1:])):
        return None, "no_literal_rg_files_number_pipeline"
    source = body.encode("utf-8", "surrogatepass")
    matches = list(re.finditer(rb"(?m)^([0-9]{1,7}):[^\n\r:]{1,512}$", source))
    if not matches or len(matches) > 24:
        return None, "no_bounded_numbered_file_rows"
    target = bytes.fromhex(new_raw)
    for m in matches:
        left = hashlib.sha256(source[:m.start(1)])
        right = source[m.end(1):]
        max_number = min(65_535, 24 * 1024 * 1024 // max(1, len(right)))
        for n in range(1, max_number + 1):
            numerical = str(n).encode()
            h = left.copy()
            h.update(numerical)
            h.update(right)
            if h.digest() == target:
                value = source[:m.start(1)] + numerical + right
                return value.decode("utf-8", "surrogatepass"), "one_file_ordinal"
    if len(matches) > 1:
        for shift in range(-128, 129):
            if not shift or any(int(m[1]) + shift < 1 for m in matches):
                continue
            value = source
            for m in reversed(matches):
                value = value[:m.start(1)] + str(int(m[1]) + shift).encode() + value[m.end(1):]
            if hashlib.sha256(value).digest() == target:
                return value.decode("utf-8", "surrogatepass"), "common_file_ordinal_shift"
    return None, "no_ordinal_candidate_matched"


def small_inventory_orders(body, cmd):
    """Diagnostic hypotheses for complete, small register/list/search outputs."""
    lines = body.splitlines(keepends=True)
    if not 2 <= len(lines) <= 80:
        return
    labels = {part["program"] for part in command_shape(cmd)}
    ordinary, missing, offsets = [], [], []
    for index, row in enumerate(lines):
        diagnostic = SHELL_MISSING.fullmatch(row.rstrip("\n"))
        if diagnostic and diagnostic[1] in labels and diagnostic[1] != "other":
            offsets.append(index)
            missing.append(row)
        else:
            ordinary.append(row)
    if 1 <= len(missing) <= 3:
        for positions in itertools.islice(itertools.combinations(range(len(lines)), len(missing)), 12000):
            if list(positions) != offsets:
                stderr, stdout = iter(missing), iter(ordinary)
                yield "shell_missing_program_interleaving", "".join(next(stderr) if n in positions else next(stdout)
                                                                 for n in range(len(lines)))
    if "ls" not in labels or "rg" not in labels:
        return
    anchors = [i for i in range(len(lines) - 1) if lines[i:i + 2] == [".\n", "..\n"]]
    if len(anchors) == 1 and 2 <= anchors[0] <= 7:
        n = anchors[0]
        for prefix in itertools.permutations(lines[:n]):
            yield "reordered_original_prefix_before_dot_entries", "".join(prefix) + "".join(lines[n:])
    for i in range(len(lines) - 1):
        for j in range(i + 2, len(lines)):
            shuffled = list(lines)
            shuffled[i], shuffled[j] = shuffled[j], shuffled[i]
            yield "nonadjacent_line_swap", "".join(shuffled)
    for i, j, k in itertools.combinations(range(len(lines) + 1), 3):
        yield "adjacent_block_swap", "".join([*lines[:i], *lines[j:k], *lines[i:j], *lines[k:]])


def analyze(original_value, call, workspace, old_raw, new_raw, signed):
    text = _text(original_value)
    if text is None:
        return {"original_container": "unknown"}
    header = EXEC_PREFIX.match(text) or EXIT_HEADER.match(text)
    if not header:
        return {"original_container": "unrecognized_native_result", "visible_bytes": len(text.encode())}
    body = text[header.end():]
    lines = body.splitlines()
    diagnostics, missing = Counter(), Counter()
    for line in lines:
        match = re.match(r"^(ls|cat|grep|rg|find|sed|head|tail|git|bash|sh|python3?):\s", line)
        if match:
            diagnostics[match[1]] += 1
            if line.endswith(": No such file or directory"):
                missing[match[1]] += 1
    report = {"original_container": "native_shell", "model_visible_body_bytes": len(body.encode()),
              "model_visible_body_lines": len(lines), "body_matches_recorded_native_hash": digest(body) == old_raw,
              "numbered_search_lines": sum(bool(PREFIX.match(x)) for x in lines),
              "utility_diagnostic_prefix_counts": dict(diagnostics),
              "utility_missing_path_suffix_counts": dict(missing),
              "shell_missing_program_lines": sum(bool(SHELL_MISSING.fullmatch(x)) for x in lines),
              "long_listing_rows": sum(bool(LS_ROW.match(x)) for x in lines),
              "path_only_lines": sum(bool(re.fullmatch(r"[./\w-]+\.[A-Za-z0-9]{1,12}", x)) for x in lines),
              "python_traceback_present": any(x.startswith("Traceback (most recent call last)") for x in lines),
              "missing_module_present": any(re.search(r"\b(?:ModuleNotFoundError|ImportError):", x) for x in lines),
              "collection_error_present": any("ERROR collecting " in x for x in lines),
              "pytest_summary_present": any(re.search(r"\b(?:passed|failed|error[s]?)\b.* in \d+\.\d+s", x)
                                            for x in lines),
              "truncation_header_present": body.startswith("Warning: truncated output"),
              "verified_reordering": None, "candidates_hashed": 0}
    if not report["body_matches_recorded_native_hash"] or old_raw == new_raw:
        return report
    action = {"type": call["type"] + "_output", "call_id": call["call_id"]}

    def matches_signed(candidate):
        revised = text[:header.end()] + candidate
        value = revised if isinstance(original_value, str) else [{**original_value[0], "text": revised}]
        projected = canonical_tool_output({**action, "output": value}, call, workspace)
        return tool_result_evidence(projected, call) == signed

    from benchmark_gnu_stream_order import reconstruct_gnu_order
    args = json.loads(call["arguments"]) if isinstance(call["arguments"], str) else call["arguments"]
    candidate = reconstruct_gnu_order(args["cmd"], body, new_raw)
    report["verified_gnu_diagnostic_interleaving"] = candidate is not None
    if candidate is not None:
        checked(digest(candidate) == new_raw)
        report["gnu_diagnostic_matches_failed_signed_model_result"] = matches_signed(candidate)
        return report

    witness, status = line_witness(body, new_raw)
    report["single_line_search"] = status
    if witness is not None:
        kind, role, position, candidate = witness
        report["single_line_witness"] = {"kind": kind, "line_role": role, "line_number": position,
                                         "matches_failed_signed_model_result": matches_signed(candidate)}
        return report
    candidate, status = ordinal_witness(body, args["cmd"], new_raw)
    report["file_ordinal_search"] = status
    if candidate is not None:
        report["file_ordinal_matches_failed_signed_model_result"] = matches_signed(candidate)
        return report
    for label, candidate in small_inventory_orders(body, args["cmd"]):
        if digest(candidate) == new_raw:
            report.update(verified_reordering=label, matches_failed_signed_model_result=matches_signed(candidate))
            return report
    size = max(1, len(body.encode()))
    limit = min(8192, 32 * 1024 * 1024 // size)
    for label, candidate in itertools.islice(candidates(body), limit):
        report["candidates_hashed"] += 1
        if digest(candidate) != new_raw:
            continue
        report.update(verified_reordering=label,
                      matches_failed_signed_model_result=matches_signed(candidate))
        break
    return report


def inspect(instance, trial, count, command_digest, *, revised=False):
    task = TASKS / instance
    work = task / "work"
    name = "e2e-" + trial + "-a1"
    tape = task / "record-relay/tape.json"
    exchanges, stamp = read_tape_with_digest(tape, instance, workflow_profile=PRACTICAL_PROFILE)
    checked(stamp == frozen_reference(instance)[0])
    selected = []
    for key, call in _sealed_calls(exchanges[count - 1]).items():
        if call["type"] != "function_call" or call["name"] not in SHELL_NAMES:
            continue
        args = call["arguments"]
        args = json.loads(args) if isinstance(args, str) else args
        if digest(args["cmd"]) == command_digest:
            selected.append((key, call, args["cmd"]))
    (key, call, cmd), = selected
    uid, relay_uid = pwd.getpwnam("sun").pw_uid, pwd.getpwnam("nobody").pw_uid
    journal = rows(task / (name + "-relay/journal.jsonl"), relay_uid)
    diffs = [r for r in journal if r.get("type") == "divergence"]
    checked(len(diffs) == 1 and diffs[0]["reason"] == "request_signature_mismatch" and
            diffs[0]["index"] == count and journal[-1]["outbound_post_attempts"] == 0)
    signed, = [r for r in diffs[0]["request_components"]["tool_results"] if r["call_id_sha256"] == key]
    raw = []
    for directory in (work / "record-client", work / (name + "-client")):
        actions = [a for a in rows(directory / "native-tools.jsonl", uid) if a.get("event") == "item.completed"]
        a = actions[count - 1]
        checked(a["kind"] == "command_execution" and a["command_sha256"] == command_digest and
                SHA.fullmatch(a["output_sha256"]))
        raw.append((a["output_sha256"], a["exit_code"], a["status"]))
    checked(raw[0][1:] == raw[1][1:] and raw[0][0] != raw[1][0])
    report = {"instance_id": instance, "trial": trial, "action": count, "command_shape": command_shape(cmd),
              "exit_code": raw[0][1], "same_exit_status": True, "native_stdout_changed": True}
    if revised:
        expected = exchanges[count]["request_components"]["tool_results"]
        observed = diffs[0]["request_components"]["tool_results"]
        original, = [r for r in expected if r["call_id_sha256"] == key]
        changed_keys = [a["call_id_sha256"] for a, b in zip(expected, observed) if a != b]
        checked(len(expected) == len(observed) and
                [r["call_id_sha256"] for r in expected] == [r["call_id_sha256"] for r in observed] and
                changed_keys == [key] and original["status"] == signed["status"] and
                original["output_sha256"] != signed["output_sha256"])
        report.update(only_selected_signed_result_changed=True, outbound_post_attempts=0,
                      command_sha256=command_digest, recorded_native_sha256=raw[0][0],
                      observed_native_sha256=raw[1][0], recorded_model_sha256=original["output_sha256"],
                      observed_model_sha256=signed["output_sha256"])
    if not tape.with_name("tool-results.json").is_file():
        return dict(report, sealed_original="unavailable")
    try:
        retained = recorded_tool_results(tape, instance, work / "workspace")
    except (ValueError, OSError, TypeError, KeyError, IndexError, RuntimeError):
        return dict(report, sealed_original="could_not_authenticate")
    if key not in retained:
        return dict(report, sealed_original="not_retained_for_this_call")
    entry = retained[key]
    checked(entry.model_index == count - 1 and entry.call == call)
    return dict(report, sealed_original="verified", **analyze(entry.output, call, work / "workspace",
                                                             raw[0][0], raw[1][0], signed))


def main():
    if os.geteuid() != 0 or sys.argv[1:] not in ([], ["--revised"]):
        return 2
    revised = sys.argv[1:] == ["--revised"]
    reports = []
    for case in REVISED_CASES if revised else CASES:
        try:
            reports.append(inspect(*case, revised=revised))
        except (ValueError, OSError, KeyError, TypeError, IndexError, RuntimeError):
            reports.append({"instance_id": case[0], "trial": case[1], "status": "evidence_unavailable"})
    print(json.dumps({"cases": reports}, sort_keys=True))
    return 0 if all("command_shape" in r for r in reports) else 1


if __name__ == "__main__":
    sys.exit(main())
