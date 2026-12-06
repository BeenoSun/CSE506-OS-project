"""Bind the two private shell results to their selected call, native stdout and signed model receipts."""
from hashlib import sha256
import json
import re

from benchmark_result_match import canonical_tool_output, tool_result_evidence
from replay_record import _api_json_object, _invalid_json_constant
from replay_tape import EXEC_PREFIX, HEX_DIGEST
from restricted_hook import digest


CANONICAL_HEADER = re.compile(r"\AProcess exited with code (?P<exit>-?[0-9]{1,10})\n(?:Final output:|Output:)\n")
CLIPPED_HEADER = re.compile(
    r"\AWarning: truncated output \(original token count: ([1-9][0-9]{0,7})\)\n"
    r"Total output lines: ([1-9][0-9]{0,7})\n\n")
CATALOG_BYTE_LIMIT = 10_000


def _check(value, reason):
    if not value:
        raise ValueError(reason)


def _sha(text):
    return sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _body(output):
    text = output
    if isinstance(output, list):
        _check(len(output) == 1 and isinstance(output[0], dict) and output[0].keys() == {"type", "text"}
               and output[0]["type"] == "input_text", "unsupported structured shell output")
        text = output[0]["text"]
    _check(isinstance(text, str), "missing directory command output")
    match = EXEC_PREFIX.match(text)
    if match is not None:
        code = int(match[1].split()[-1])
    else:
        match = CANONICAL_HEADER.match(text)
        _check(match is not None, "unsupported native shell result envelope")
        code = int(match["exit"])
    return code, text[match.end():]


def _policy(max_output_tokens):
    _check(max_output_tokens is None or type(max_output_tokens) is int and max_output_tokens >= 0,
           "invalid model-selected directory output budget")
    if max_output_tokens is not None and 4 * max_output_tokens < CATALOG_BYTE_LIMIT:
        return 4 * max_output_tokens, "tokens"
    return CATALOG_BYTE_LIMIT, "chars"


def clip_shape(text, max_output_tokens=None):
    """Parse the pinned ASCII middle-clipping shape at the signed call's effective budget."""
    budget, unit = _policy(max_output_tokens)
    header = CLIPPED_HEADER.match(text)
    _check(header is not None and budget > 0, "missing pinned directory clipping envelope")
    retained = text[header.end():]
    half = budget // 2
    head, marker, tail = retained[:half], retained[half:-half], retained[-half:]
    match = re.fullmatch(r"…([1-9][0-9]{0,7}) " + unit + r" truncated…", marker)
    _check(head.isascii() and tail.isascii() and len(head) == len(tail) == half and match is not None,
           "directory clipping does not match the signed byte or token policy")
    tokens, lines, omitted = int(header[1]), int(header[2]), int(match[1])
    removed_upper = omitted if unit == "chars" else 4 * omitted
    visible_lines = head.count("\n") + tail.count("\n") + int(not tail.endswith("\n"))
    _check(tokens == (budget + removed_upper + 3) // 4
           and visible_lines <= lines <= visible_lines + removed_upper, "invalid directory clipping counts")
    return tokens, lines, omitted, budget, unit


def render_clipped(raw, max_output_tokens=None):
    """Apply the effective pinned byte or approximate-token policy to complete ASCII stdout."""
    budget, unit = _policy(max_output_tokens)
    _check(raw.isascii() and 0 < budget < len(raw), "unsupported complete directory clipping input")
    half = budget // 2
    removed = len(raw) - budget
    size = removed if unit == "chars" else (removed + 3) // 4
    tokens = (len(raw) + 3) // 4
    lines = raw.count("\n") + int(not raw.endswith("\n"))
    return (f"Warning: truncated output (original token count: {tokens})\nTotal output lines: {lines}\n\n"
            f"{raw[:half]}…{size} {unit} truncated…{raw[-half:]}")


def verify_result_pair(call, workspace, *, record_output, replay_output, record_receipt, replay_receipt,
                       record_action, replay_action, record_full=None, replay_full=None,
                       allow_model_visible_only=False):
    """Verify source integrity for a directory comparison already checked by the semantic matcher.

    A CLI hash alone cannot recover omitted text. Optional complete transcripts may be reconstructed
    from other private evidence. A deliberately qualified visible-only result preserves each original
    native receipt and never establishes equality for the bytes the client omitted.
    """
    _check(isinstance(call, dict) and call.get("type") == "function_call"
           and call.get("name") in {"exec_command", "functions.exec_command"}
           and call.get("namespace") in (None, "functions")
           and isinstance(call.get("call_id"), str) and call["call_id"]
           and isinstance(call.get("arguments"), str), "unsupported directory command identity")
    args = json.loads(call["arguments"], object_pairs_hook=_api_json_object, parse_constant=_invalid_json_constant)
    _check(isinstance(args, dict) and isinstance(args.get("cmd"), str), "missing directory command")
    command_hash, key = _sha(args["cmd"]), digest(call["call_id"])
    missing, clipped = [], []
    for output, expected, native, full in (
        (record_output, record_receipt, record_action, record_full),
        (replay_output, replay_receipt, replay_action, replay_full),
    ):
        code, visible = _body(output)
        _check(isinstance(native, dict) and native.get("actual_kind", native.get("kind")) == "command_execution"
               and native.get("call_id_sha256") == key and native.get("command_sha256") == command_hash
               and type(native.get("exit_code")) is int and native["exit_code"] == code,
               "directory result differs from native shell command or exit")
        item = {"type": "function_call_output", "call_id": call["call_id"], "output": output}
        receipt = tool_result_evidence(canonical_tool_output(item, call, workspace), call)
        _check(receipt == expected and receipt is not None
               and receipt["status"] == ("executed_success" if code == 0 else "executed_failure"),
               "directory result differs from signed model output")
        native_hash = native.get("output_sha256")
        _check(isinstance(native_hash, str) and HEX_DIGEST.fullmatch(native_hash),
               "directory stdout lacks a native digest")
        raw = visible if full is None else full
        _check(isinstance(raw, str), "invalid complete directory stdout")
        if _sha(raw) != native_hash:
            _check(full is None and allow_model_visible_only is True,
                   "complete directory stdout lacks a matching native digest")
            missing.append(native_hash)
            clipped.append(clip_shape(visible, args.get("max_output_tokens")))
        elif raw != visible:
            _check(render_clipped(raw, args.get("max_output_tokens")) == visible,
                   "complete directory stdout differs from model-visible projection")
            clipped.append(clip_shape(visible, args.get("max_output_tokens")))
    _check(record_action["exit_code"] == replay_action["exit_code"], "directory command exit changed")
    if "status" in record_action or "status" in replay_action:
        _check(record_action.get("status") in ("completed", "failed")
               and record_action["status"] == replay_action.get("status"), "directory command action status changed")
    if missing:
        _check(len(clipped) == 2 and clipped[0] == clipped[1]
               and record_action["output_sha256"] != replay_action["output_sha256"],
               "directory results have incompatible clipping or native evidence")
        return {"full_raw_verified": False, "model_visible_only": True}
    if clipped:
        half = clipped[0][3] // 2
        _check(len(clipped) == 2 and clipped[0] == clipped[1] and record_full[half:-half] == replay_full[half:-half],
               "complete native directory stdout differs in omitted bytes or clipping")
    return {"full_raw_verified": True, "model_visible_only": False}


def verify_equal_clipped_result(entry, workspace, record_receipt, replay_receipt, record_action, replay_action):
    """Verify matching signed, model-visible output when the full native streams differ."""
    from benchmark_tool_result_evidence import SealedToolResult
    _check(isinstance(entry, SealedToolResult) and type(entry.model_index) is int and type(entry.exchange_index) is int
           and 0 <= entry.model_index < entry.exchange_index and isinstance(entry.request_sha256, str)
           and HEX_DIGEST.fullmatch(entry.request_sha256) and entry.raw_sha256 == digest(entry.output),
           "missing original sealed model-visible shell result")
    _check(isinstance(record_receipt, dict) and record_receipt == replay_receipt,
           "model-visible shell result receipts differ")
    for action in (record_action, replay_action):
        _check(isinstance(action, dict) and type(action.get("model_index")) is int and
               action["model_index"] == entry.model_index and action.get("status") in ("completed", "failed"),
               "shell result lacks the original action window or status")
    # The original retained value is a preimage for both complete, matched structured
    # result receipts. No current raw output is manufactured from that value.
    proof = verify_result_pair(entry.call, workspace, record_output=entry.output, replay_output=entry.output,
                               record_receipt=record_receipt, replay_receipt=replay_receipt,
                               record_action=record_action, replay_action=replay_action,
                               allow_model_visible_only=True)
    _check(proof["model_visible_only"] and not proof["full_raw_verified"],
           "shell result lacks distinct native stdout hashes and matching native clipping")
    return True
