"""Verify a sealed shell result against observed GNU ls display-time differences."""
from dataclasses import dataclass
import fcntl
import hashlib
import json
import os
import re
import stat

from benchmark_practical_match import practical_request
from benchmark_listing_capture import COMMAND_SHA256, FIFTH_COMMAND_SHA256
from replay_record import _api_json_object
from replay_tape import EXEC_PREFIX
from restricted_hook import digest
from verify_api_usage import completed_response


LIMIT = 1 << 20
MINUTE = r"(?:[01][0-9]|2[0-3]):[0-5][0-9]"
LONG_DIRECTORY = re.compile(
    r"^d[rwxStTs-]{9}[.+@]? +[1-9][0-9]* +[^ \t]+ +[^ \t]+ +[0-9]+ +"
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) +(?:[1-9]|[12][0-9]|3[01]) +"
    rf"(?P<minute>{MINUTE}) (?P<name>\.|\.\.|workspace)$")
ROLES = [".", "..", "workspace", ".", ".."]
CANONICAL_HEADER = re.compile(r"\AProcess exited with code 0\n(?:Output:|Final output:)\n")
ROOT_DIRECTORY = re.compile(
    r"^d[rwxStTs-]{9}[.+@]? +(?P<links>[1-9][0-9]*) +[^ \t]+ +[^ \t]+ +[0-9]+ +"
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) +(?:[1-9]|[12][0-9]|3[01]) +"
    rf"(?P<minute>{MINUTE}) (?P<name>\.|\.\.|dev|opt|proc|var)$")
ROOT_ROLES = (".", "..", "dev", "opt", "proc", "var")


def _check(test):
    if not test:
        raise ValueError("invalid benchmark listing evidence")


def _sha(text):
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def listing_spans(original, replay):
    """Find the five witnessed GNU ls columns. Every other byte must agree."""
    _check(isinstance(original, str) and isinstance(replay, str) and
           len(original) == len(replay) and 0 < len(original) <= LIMIT // 2)
    a, b = original.splitlines(keepends=True), replay.splitlines(keepends=True)
    _check(len(a) == len(b))
    spans, roles, positions = [], [], []
    offset = 0
    for i, (before, after) in enumerate(zip(a, b)):
        if before != after:
            match = LONG_DIRECTORY.fullmatch(before.removesuffix("\n"))
            current = LONG_DIRECTORY.fullmatch(after.removesuffix("\n"))
            _check(match and current and match.span("minute") == current.span("minute"))
            start, end = match.span("minute")
            _check(before[:start] == after[:start] and before[end:] == after[end:])
            spans.append((offset + start, offset + end))
            roles.append(match["name"])
            positions.append(i)
        offset += len(before)
    _check(roles == ROLES and positions[1] == positions[0] + 1 and positions[2] == positions[1] + 1
           and positions[4] == positions[3] + 1)
    return spans


def root_listing_spans(original, replay):
    """Find six witnessed directory display times and the Linux procfs link count."""
    _check(isinstance(original, str) and isinstance(replay, str) and original.isascii() and replay.isascii()
           and 0 < len(original) == len(replay) <= LIMIT // 2)
    a, b = original.splitlines(keepends=True), replay.splitlines(keepends=True)
    _check(len(a) == len(b))
    minutes, roles, positions, offset, proc = [], [], [], 0, None
    for i, (before, after) in enumerate(zip(a, b)):
        if before != after:
            old = ROOT_DIRECTORY.fullmatch(before.removesuffix("\n"))
            new = ROOT_DIRECTORY.fullmatch(after.removesuffix("\n"))
            _check(old and new and old["name"] == new["name"] and old["minute"] != new["minute"]
                   and old.span("minute") == new.span("minute"))
            stripped = after
            start, end = old.span("minute")
            minutes.append((offset + start, offset + end))
            stripped = stripped[:start] + old["minute"] + stripped[end:]
            if old["name"] == "proc":
                _check(old["links"] != new["links"] and old.span("links") == new.span("links"))
                start, end = old.span("links")
                proc = (offset + start, offset + end)
                stripped = stripped[:start] + old["links"] + stripped[end:]
            _check(stripped == before)
            roles.append(old["name"])
            positions.append(i)
        offset += len(before)
    _check(tuple(roles) == ROOT_ROLES and proc is not None and positions[0] > 0
           and re.fullmatch(r"total [0-9]+\n", a[positions[0] - 1])
           and [i - positions[0] for i in positions] == [0, 1, 3, 7, 8, 11])
    return minutes, proc


def native_body(output):
    if isinstance(output, list):
        if (len(output) != 1 or not isinstance(output[0], dict) or output[0].get("type") != "input_text"):
            return None
        text = output[0].get("text")
    else:
        text = output
    if not isinstance(text, str):
        return None
    header = EXEC_PREFIX.match(text) or CANONICAL_HEADER.match(text)
    if not header or (header.re is EXEC_PREFIX and header[1] != "Process exited with code 0\n"):
        return None
    return text[:header.end()], text[header.end():]


def _observe(output, original, spans, proc_link_span=None):
    """Verify the entire model-visible body and construct its predicted full CLI digest."""
    pieces = native_body(output)
    if pieces is None:
        return None
    header, body = pieces
    visible = original
    fields = [(a, b, "minute") for a, b in spans]
    if proc_link_span is not None:
        fields.append((*proc_link_span, "proc_links"))
    fields.sort()
    shift = 0
    if len(body) != len(original):
        # Native middle-clipping keeps the final 5,000 ASCII bytes verbatim.
        # Reject if any of the attested columns would be in the omitted region.
        if not original.isascii() or len(original) <= 10000 or any(a < len(original) - 5000 for a, _, _ in fields):
            return None
        from benchmark_listing_model import model_stdout
        visible = model_stdout(original)
        if len(body) != len(visible) or not visible.endswith(original[-5000:]):
            return None
        shift = len(visible) - len(original)
    offset = 0
    observed, raw, changed, proc_count = [], original, 0, None
    for a, b, kind in fields:
        start, end = a + shift, b + shift
        new = body[start:end]
        pattern = MINUTE if kind == "minute" else r"[1-9][0-9]{0,9}"
        if body[offset:start] != visible[offset:start] or not re.fullmatch(pattern, new):
            return None
        if kind == "minute":
            observed.append(new)
        else:
            proc_count = int(new)
        raw = raw[:a] + new + raw[b:]
        changed += new != original[a:b]
        offset = end
    if body[offset:] != visible[offset:]:
        return None
    # Native CLI receipts cover the full, untruncated output. An independent
    # verifier checks the candidate's digest even when the model saw a clipped result.
    replacement = header + visible
    value = [{**output[0], "text": replacement}] if isinstance(output, list) else replacement
    return value, _sha(raw), changed, observed, proc_count


def historical_output(output, original, spans):
    result = _observe(output, original, spans)
    return result[0] if result is not None else output


@dataclass(frozen=True)
class Witness:
    index: int
    original: str
    spans: tuple
    command: str
    proc_link_span: tuple | None = None


def load_listing_proof(fd, tape_hash, exchanges):
    info = os.fstat(fd)
    _check(fd >= 3 and stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1 and
           stat.S_IMODE(info.st_mode) in (0o400, 0o600) and 0 < info.st_size <= LIMIT and
           fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY)
    raw = os.pread(fd, LIMIT + 1, 0)
    _check(len(raw) == info.st_size)
    proof = json.loads(raw, object_pairs_hook=_api_json_object)
    _check(isinstance(proof, dict) and set(proof) == {"version", "tape_sha256", "observations"} and
           type(proof["version"]) is int and proof["version"] == 1 and proof["tape_sha256"] == tape_hash and
           isinstance(proof["observations"], list) and 1 <= len(proof["observations"]) <= 2)
    results = {}
    for i, witness in enumerate(proof["observations"], start=3):
        call_id, verified = _witness(witness, i, exchanges)
        _check(call_id not in results)
        results[call_id] = verified
    return results


def _witness(witness, expected_index, exchanges):
    _check(isinstance(witness, dict) and set(witness) == {
        "index", "command_sha256", "call_id_sha256", "record_output", "replay_output",
        "record_output_sha256", "replay_output_sha256"})
    i = witness["index"]
    _check(type(i) is int and i == expected_index and i + 1 < len(exchanges))
    call, = [item for item in completed_response(exchanges[i])["output"] if item["type"] == "function_call"
             and item.get("name") in ("exec_command", "functions.exec_command")
             and item.get("namespace") in (None, "functions") and digest(item["call_id"]) == witness["call_id_sha256"]]
    command = json.loads(call["arguments"])["cmd"]
    expected_command = COMMAND_SHA256 if i == 3 else FIFTH_COMMAND_SHA256
    _check(isinstance(command, str) and _sha(command) == witness["command_sha256"] == expected_command)
    original, replay = witness["record_output"], witness["replay_output"]
    if i == 3:
        spans, proc = listing_spans(original, replay), None
    else:
        _check(i == 4)
        spans, proc = root_listing_spans(original, replay)
    _check(_sha(original) == witness["record_output_sha256"] and _sha(replay) == witness["replay_output_sha256"])
    return call["call_id"], Witness(i, original, tuple(spans), command, proc)


def historical_request(request, workspace, witnesses, exchange_index):
    """Build a comparison projection only. The HTTP handler verifies both original sealed signatures."""
    calls, projected, changed = {}, [], []
    for input_index, item in enumerate(request["input"]):
        key = item.get("call_id")
        witness = witnesses.get(key)
        if witness and witness.index < exchange_index:
            if item.get("type") == "function_call":
                if (item.get("name") in ("exec_command", "functions.exec_command") and
                        item.get("namespace") in (None, "functions") and
                        json.loads(item["arguments"]).get("cmd") == witness.command):
                    calls[key] = True
            elif item.get("type") == "function_call_output" and key in calls:
                result = _observe(item.get("output"), witness.original, witness.spans, witness.proc_link_span)
                if result is not None and result[0] != item.get("output"):
                    output, raw_sha, field_count, minutes, proc_count = result
                    receipt = {"call_id_sha256": digest(key), "output_sha256": raw_sha, "input_index": input_index,
                               "changed_fields": field_count, "observed_minutes": minutes}
                    if proc_count is not None:
                        receipt["observed_proc_link_count"] = proc_count
                    changed.append(receipt)
                    item = {**item, "output": output}
        projected.append(item)
    if not changed:
        return None
    signature, components = practical_request({**request, "input": projected}, workspace)
    return signature, components, changed
