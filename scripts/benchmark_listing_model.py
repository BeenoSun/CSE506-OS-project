"""Reconstruct the model-facing shell result for the stable-home listing witness."""
from hashlib import sha256
import json

from benchmark_listing_capture import COMMAND_SHA256, FIFTH_COMMAND_SHA256, LIMIT, WORKSPACE
from benchmark_result_match import canonical_tool_output, tool_result_evidence


BYTE_BUDGET = 10_000


def model_stdout(raw: str) -> str:
    """Apply the pinned Codex byte policy to an ASCII native listing."""
    if not isinstance(raw, str) or not raw.isascii() or len(raw) >= LIMIT:
        raise ValueError("unsupported native listing")
    if len(raw) <= BYTE_BUDGET:
        return raw
    tokens = (len(raw) + 3) // 4
    lines = raw.count("\n") + int(not raw.endswith("\n"))
    half = BYTE_BUDGET // 2
    removed = len(raw) - BYTE_BUDGET
    return (f"Warning: truncated output (original token count: {tokens})\n"
            f"Total output lines: {lines}\n\n"
            f"{raw[:half]}…{removed} chars truncated…{raw[-half:]}")


def verify_structured_pair(command, call_id, original, replay, expected_record, expected_replay):
    """Bind each historical stdout to its independently observed scalar result digest."""
    if (not isinstance(command, str) or sha256(command.encode()).hexdigest() not in (COMMAND_SHA256, FIFTH_COMMAND_SHA256)
            or not isinstance(call_id, str) or not call_id or expected_record == expected_replay):
        raise ValueError("unrecognized historical listing pair")
    call = {"type": "function_call", "name": "exec_command", "call_id": call_id,
            "arguments": json.dumps({"cmd": command})}
    for raw, expected in ((original, expected_record), (replay, expected_replay)):
        # The signature normalizes the native wall-time and token-count headers;
        # the leading status and the entire byte-budgeted body remain significant.
        text = "Process exited with code 0\nOutput:\n" + model_stdout(raw)
        item = {"type": "function_call_output", "call_id": call_id, "output": text}
        canonical = canonical_tool_output(item, call, str(WORKSPACE))
        evidence = tool_result_evidence(canonical, call)
        if evidence["status"] != "executed_success" or evidence["output_sha256"] != expected:
            raise ValueError("model-facing listing digest mismatch")
    return True
