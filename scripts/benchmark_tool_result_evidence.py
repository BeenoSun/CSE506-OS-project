"""Optional private native tool outputs for independent, offline comparison with a sealed tape."""
import argparse
from dataclasses import dataclass
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from benchmark_budget import encode_request
from benchmark_result_match import PATCH_NAMES, SHELL_NAMES, canonical_tool_output, tool_result_evidence
from benchmark_tape import PRACTICAL_PROFILE, read_tape_with_digest
from replay_private_controls import private_tape_location
from replay_private_screen import _sensitive
from replay_tape import _private_pairs, frame_bytes
from restricted_hook import digest


MAX_VALUE_BYTES = 32 * 1024
MAX_ENTRIES = 128
MAX_FILE_BYTES = 1024 * 1024
MAX_JOURNAL_BYTES = 64 * 1024 * 1024
FILENAME = "tool-results.json"
CALL_TYPES = {"function_call", "custom_tool_call"}
NATIVE_TOOLS = SHELL_NAMES | PATCH_NAMES
TAGS = re.compile(r"<(?:/?(?:environment_context|permissions[_ ]instructions|skills_instructions|system|developer)|\|im_start\|)", re.I)
PRIVATE_DATA = re.compile(r'(?im)^\s*(?:authorization|proxy-authorization|cookie|set-cookie|x-api-key|openai-[\w-]+|user-agent|host|content-type)\s*:|["\'](?:api[_-]?key|access[_-]?token|authorization|password|instructions|requestbody|messages)["\']\s*:')


def _encode(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def _text(value):
    if isinstance(value, str):
        return value
    if (isinstance(value, list) and len(value) == 1 and isinstance(value[0], dict)
            and value[0].keys() == {"type", "text"} and value[0]["type"] == "input_text"
            and isinstance(value[0]["text"], str)):
        return value[0]["text"]
    return None


def _storable(value, key=None):
    text = _text(value)
    return (text is not None and len(text) <= MAX_VALUE_BYTES and len(_encode(value)) <= MAX_VALUE_BYTES
            and not _sensitive(text) and not PRIVATE_DATA.search(text) and not TAGS.search(text)
            and (not key or key not in text))


def _model_call(item):
    return (isinstance(item, dict) and item.get("type") in CALL_TYPES
            and item.get("name") in NATIVE_TOOLS and item.get("namespace") in (None, "functions")
            and isinstance(item.get("call_id"), str) and item["call_id"])


def _message_texts(request):
    instructions = request.get("instructions")
    if isinstance(instructions, str) and instructions.strip():
        yield instructions.strip()
    for item in request.get("input", []):
        if not isinstance(item, dict) or item.get("role") not in ("system", "developer", "user"):
            continue
        parts = item.get("content")
        if isinstance(parts, str):
            parts = [{"text": parts}]
        for part in parts if isinstance(parts, list) else ():
            if isinstance(part, dict) and isinstance(part.get("text"), str) and part["text"].strip():
                yield part["text"].strip()


def _tool_receipt(value, call, workspace):
    item = {"type": call["type"] + "_output", "call_id": call["call_id"], "output": value}
    return tool_result_evidence(canonical_tool_output(item, call, workspace), call)


def _sealed_calls(exchange):
    # Some terminal responses omit the output array; the sealed item.done frames still carry the call.
    calls = {}
    wire = b"".join(data for _, data in frame_bytes(exchange)).replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    for block in wire.split(b"\n\n"):
        payload = b"\n".join(line[5:].lstrip(b" ") for line in block.splitlines() if line.startswith(b"data:"))
        if not payload or payload == b"[DONE]":
            continue
        event = json.loads(payload)
        kind = event.get("type")
        items = [event.get("item")] if kind == "response.output_item.done" else []
        if kind == "response.completed":
            items = event["response"].get("output") or []
        for item in items:
            if _model_call(item):
                key = digest(item["call_id"])
                call = {k: item[k] for k in ("type", "name", "namespace", "call_id", "arguments", "input") if k in item}
                if key in calls and calls[key] != call:
                    raise ValueError("ambiguous sealed model call")
                calls[key] = call
    return calls


def _summary(entries, eligible, stamp):
    return {"ok": True, "retained_results": len(entries), "eligible_results": len(eligible),
            "complete": len(entries) == len(eligible), "sidecar_sha256": stamp}


@dataclass(frozen=True, repr=False)
class SealedToolResult:
    """Private model-visible value linked to the issuing model decision and receiving request."""

    model_index: int
    call: dict
    exchange_index: int
    request_sha256: str
    raw_sha256: str
    output: str | list


class ToolResultEvidence:
    """Keep bounded eligible values in memory until the recording has a completed, private tape."""

    def __init__(self):
        self.entries = {}
        self.size = 0
        self.workspace = None

    def observe(self, request, exchange, index, workspace, *, api_key=None):
        self.workspace = str(workspace)
        if len(self.entries) >= MAX_ENTRIES or not isinstance(request.get("input"), list):
            return
        expected = {r["call_id_sha256"]: r for r in exchange["request_components"]["tool_results"]}
        calls = {}
        for item in request["input"]:
            if _model_call(item):
                calls[item["call_id"]] = item
                continue
            if not isinstance(item, dict) or not isinstance(item.get("call_id"), str):
                continue
            call = calls.get(item["call_id"])
            if not call or item.get("type") != call["type"] + "_output":
                continue
            key = digest(call["call_id"])
            value = item.get("output")
            if (key in self.entries or key not in expected or len(self.entries) >= MAX_ENTRIES
                    or not _storable(value, api_key) or any(s in _text(value) for s in _message_texts(request))):
                continue
            original = _tool_receipt(value, call, self.workspace)
            if original != expected[key] or original["status"] not in {"executed_success", "executed_failure"}:
                continue
            row = {"exchange_index": index, "request_sha256": exchange["request"]["sha256"],
                   "call_id_sha256": key, "raw_sha256": digest(value), "output": value}
            size = len(_encode(row)) + 1
            if self.size + size <= MAX_FILE_BYTES - 512:
                self.entries[key] = row
                self.size += size

    def save(self, tape_path, instance, workspace=None):
        tape_path = Path(tape_path)
        exchanges, tape_hash = read_tape_with_digest(tape_path, instance, workflow_profile=PRACTICAL_PROFILE)
        entries = list(self.entries.values())
        eligible, _ = _check_entries(entries, exchanges, str(workspace or self.workspace or ""))
        raw = _encode({"schema": 1, "instance_id": instance, "recording_sha256": tape_hash, "entries": entries})
        destination = tape_path.with_name(FILENAME)
        if (tape_path == destination or not private_tape_location(destination, reading=False)
                or destination.parent.stat().st_uid != os.geteuid() or len(raw) > MAX_FILE_BYTES):
            raise ValueError("invalid tool-result evidence destination")
        with tempfile.NamedTemporaryFile(dir=destination.parent) as temp:
            temp.write(raw)
            temp.flush()
            os.fsync(temp.fileno())
            os.link(temp.name, destination, follow_symlinks=False)
            directory = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        return _summary(entries, eligible, sha256(raw).hexdigest())


def _check_entries(entries, exchanges, workspace):
    if not isinstance(entries, list) or len(entries) > MAX_ENTRIES:
        raise ValueError("invalid number of retained results")
    grouped, seen, eligible, calls, verified = {}, set(), set(), {}, {}
    for row in entries:
        if not isinstance(row, dict) or row.keys() != {"exchange_index", "request_sha256", "call_id_sha256", "raw_sha256", "output"}:
            raise ValueError("invalid tool-result evidence fields")
        index, key, value = row["exchange_index"], row["call_id_sha256"], row["output"]
        if (type(index) is not int or not 0 <= index < len(exchanges) or not isinstance(key, str)
                or key in seen or not _storable(value) or row["raw_sha256"] != digest(value)):
            raise ValueError("invalid retained result")
        seen.add(key)
        grouped.setdefault(index, []).append(row)
    for index, exchange in enumerate(exchanges):
        receipts = exchange["request_components"]["tool_results"]
        expected = {r["call_id_sha256"]: r for r in receipts}
        if len(expected) != len(receipts):
            raise ValueError("ambiguous tool result in sealed request")
        eligible.update((key, row["output_sha256"]) for key, row in expected.items())
        for row in grouped.get(index, []):
            key = row["call_id_sha256"]
            if (row["request_sha256"] != exchange["request"]["sha256"] or key not in calls or key not in expected
                    or expected[key]["status"] not in {"executed_success", "executed_failure"}):
                raise ValueError("retained result differs from sealed request")
            model_index, call = calls[key]
            if _tool_receipt(row["output"], call, workspace) != expected[key]:
                raise ValueError("retained result differs from sealed request")
            verified[key] = SealedToolResult(model_index=model_index, call=call, exchange_index=index,
                                             request_sha256=row["request_sha256"], raw_sha256=row["raw_sha256"],
                                             output=row["output"])
        for key, call in _sealed_calls(exchange).items():
            if key in calls:
                raise ValueError("reused sealed model call")
            calls[key] = index, call
    return eligible, verified


def _private_bytes(fd, limit, owner):
    info = os.fstat(fd)
    if (fd < 3 or not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
            or info.st_uid != owner or (os.geteuid() != 0 and info.st_uid != os.geteuid())
            or fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE != os.O_RDONLY or not 0 < info.st_size <= limit):
        raise ValueError("invalid private tool-result evidence file")
    raw = os.pread(fd, info.st_size + 1, 0)
    if len(raw) != info.st_size:
        raise ValueError("private tool-result evidence changed")
    return raw


def _verified_bytes(raw, stamp, exchanges, instance, workspace, expected_sha256):
    sidecar_hash = sha256(raw).hexdigest()
    if len(raw) > MAX_FILE_BYTES or expected_sha256 is not None and sidecar_hash != expected_sha256:
        raise ValueError("tool-result evidence seal mismatch")
    data = json.loads(raw, object_pairs_hook=_private_pairs)
    if (not isinstance(data, dict) or data.keys() != {"schema", "instance_id", "recording_sha256", "entries"}
            or type(data["schema"]) is not int or data["schema"] != 1 or data["instance_id"] != instance
            or data["recording_sha256"] != stamp):
        raise ValueError("tool-result evidence identity mismatch")
    eligible, verified = _check_entries(data["entries"], exchanges, str(workspace))
    return _summary(data["entries"], eligible, sidecar_hash), verified


def _private_input(path):
    if not private_tape_location(path, reading=True):
        raise ValueError("invalid private tool-result evidence location")
    return os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb")


def _verified_sidecar(tape_path, instance, workspace, expected_sha256):
    tape_path = Path(tape_path)
    path = tape_path.with_name(FILENAME)
    exchanges, stamp = read_tape_with_digest(tape_path, instance, workflow_profile=PRACTICAL_PROFILE)
    with _private_input(path) as source:
        raw = _private_bytes(source.fileno(), MAX_FILE_BYTES, path.parent.stat().st_uid)
    return _verified_bytes(raw, stamp, exchanges, instance, workspace, expected_sha256)


def _recorded_seal(journal, exchanges, instance, owner):
    rows = [json.loads(line, object_pairs_hook=_private_pairs) for line in journal.splitlines()]
    count = len(exchanges)
    if (not count or len(rows) != count + 2 or not all(isinstance(r, dict) and r.get("mode") == "record" for r in rows)
            or rows[0].get("type") != "server_start" or rows[0].get("instance") != instance
            or rows[0].get("source") != "openai_responses_api" or rows[0].get("workflow_profile") != PRACTICAL_PROFILE
            or type(rows[0].get("uid")) is not int or rows[0]["uid"] != owner):
        raise ValueError("invalid original tool-result recording journal")
    for index, (row, exchange) in enumerate(zip(rows[1:-1], exchanges, strict=True)):
        if (row.get("type") != "exchange" or type(row.get("index")) is not int or row["index"] != index
                or row.get("request_sha256") != sha256(encode_request(exchange["request"])).hexdigest()
                or row.get("request_components") != exchange["request_components"]):
            raise ValueError("original tool-result journal differs from tape")
    closing = rows[-1]
    receipt = closing.get("tool_result_evidence")
    if (closing.get("type") != "summary" or type(closing.get("uid")) is not int
            or closing["uid"] != owner or closing.get("ok") is not True
            or type(closing.get("errors")) is not int or closing["errors"] != 0
            or not all(type(closing.get(k)) is int and closing[k] == count
                       for k in ("expected", "requests", "outbound_post_attempts"))
            or not isinstance(receipt, dict) or receipt.get("ok") is not True
            or not isinstance(receipt.get("sidecar_sha256"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", receipt["sidecar_sha256"])):
        raise ValueError("missing original tool-result recording seal")
    return receipt


def load_sealed_tool_results(tape_sha256, exchanges, instance, workspace, *, results_fd, journal_fd):
    """Read original owner-only evidence through inherited read-only descriptors without consuming them."""
    owner = os.fstat(results_fd).st_uid
    journal = _private_bytes(journal_fd, MAX_JOURNAL_BYTES, owner)
    receipt = _recorded_seal(journal, exchanges, instance, owner)
    raw = _private_bytes(results_fd, MAX_FILE_BYTES, owner)
    summary, verified = _verified_bytes(raw, tape_sha256, exchanges, instance, workspace, receipt["sidecar_sha256"])
    if (summary != receipt or type(receipt.get("complete")) is not bool
            or any(type(receipt.get(k)) is not int for k in ("retained_results", "eligible_results"))):
        raise ValueError("original tool-result coverage differs")
    return verified


def recorded_tool_results(tape_path, instance, workspace):
    """Verify a completed native recording and open its original result values for local comparison."""
    tape_path = Path(tape_path)
    exchanges, stamp = read_tape_with_digest(tape_path, instance, workflow_profile=PRACTICAL_PROFILE)
    with _private_input(tape_path.with_name(FILENAME)) as results, _private_input(tape_path.with_name("journal.jsonl")) as journal:
        return load_sealed_tool_results(stamp, exchanges, instance, workspace,
                                        results_fd=results.fileno(), journal_fd=journal.fileno())


def verify_sidecar(tape_path, instance, workspace, *, expected_sha256=None):
    """Return aggregate evidence only. Supplying the journal's seal also verifies original raw bytes."""
    summary, _ = _verified_sidecar(tape_path, instance, workspace, expected_sha256)
    return summary


def read_sealed_tool_results(tape_path, instance, workspace, *, expected_sha256):
    """Return private values keyed by hashed call ID. Require the original recording journal's seal."""
    if not isinstance(expected_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
        raise ValueError("original tool-result evidence seal required")
    _, verified = _verified_sidecar(tape_path, instance, workspace, expected_sha256)
    return verified


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tape", required=True, type=Path)
    parser.add_argument("--instance", required=True)
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--sidecar-sha256", required=True, help="digest in the original private relay summary")
    args = parser.parse_args()
    try:
        print(json.dumps(verify_sidecar(args.tape, args.instance, args.workspace, expected_sha256=args.sidecar_sha256)))
    except (ValueError, OSError, KeyError, TypeError, RecursionError):
        print(json.dumps({"ok": False}))
        raise SystemExit(1)
