"""Reconstruct two pinned native shell results from in-memory replay evidence."""
from hashlib import sha256
import json
import re

from benchmark_directory_result_fidelity import CLIPPED_HEADER, _body
from benchmark_e2e_shell_witness import NativeShellResult
from benchmark_f09_fields import _runs_pytest
from benchmark_gnu_stream_order import reconstruct_gnu_order
from benchmark_practical_match import practical_request
from benchmark_shell_missing_order import DENIAL
from benchmark_tool_result_evidence import _sealed_calls, _storable, _text, _tool_receipt
from restricted_hook import digest


# Zero-based issuing exchanges, frozen command hashes, original native output hashes.
TARGETS = {
    "pytest-dev__pytest-5692": (7, "18b70c21f25537d42ec42c6e0328c42d422bd18e9f42ba18e3b7c8e8f83e2890",
                                "1cc7a924901ab8cc6ee834030972442d85c4377c3686ff4b128e05262302fdde"),
    "pytest-dev__pytest-5495": (0, "ab11179f1530521057aadb2bd738d2c45dd0096990f72d689150ab8e88918210",
                                "5234dc1098e77aa11dc2d1ff5314cbc1000b1f540065da3114ac56720d65d450"),
}
RECORDINGS = {
    "pytest-dev__pytest-5692": "3e2afcff33de7c86e1ea4aa0cd16e3417e4c7b83a2bba4f014f712ecbd9bcd6c",
    "pytest-dev__pytest-5495": "5cf380d6261e34106a5997d530d46bcf54062183d250dc82a1aab7a2b057542f",
}
PYTEST_SECONDS = re.compile(r"(?m)^(?:=+ )?(?:[0-9]+ (?:passed|skipped|deselected|xfailed|xpassed)(?:, | ))+"
                            r"in ([0-9]{1,2}\.[0-9]{2})s(?: =+)?$")


def _sha(text):
    return sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _recover_body(command, live, expected_hash):
    """Search only command-bound error interleaving and the printed duration in a pytest footer."""
    if (not isinstance(live, str) or not 0 < len(live) <= 32768 or "\x00" in live or "\r" in live
            or CLIPPED_HEADER.match(live) or DENIAL.search(live)):
        return None
    if _sha(live) == expected_hash:
        return live
    restored = reconstruct_gnu_order(command, live, expected_hash)
    if restored is not None:
        return restored
    summaries = list(PYTEST_SECONDS.finditer(live))
    if len(summaries) == 1 and _runs_pytest(command):
        left, right = summaries[0].span(1)
        prefix, suffix = live[:left], live[right:]
        # Bound this rare search to ten seconds at hundredth-second display precision.
        for n in range(1000):
            candidate = prefix + f"{n // 100}.{n % 100:02d}" + suffix
            if _sha(candidate) == expected_hash:
                return candidate
    return None


def recover(instance, tape_hash, issued, call, observed_body):
    """Reconstruct a concrete, unabridged native source only for the pinned tool action."""
    if (instance not in TARGETS or tape_hash != RECORDINGS[instance] or type(issued) is not int
            or issued != TARGETS[instance][0] or not isinstance(call, dict)
            or call.get("type") != "function_call" or call.get("name") not in ("exec_command", "functions.exec_command")
            or call.get("namespace") not in (None, "functions")):
        return None
    command = json.loads(call["arguments"])["cmd"]
    _, command_hash, native_hash = TARGETS[instance]
    if _sha(command) != command_hash:
        return None
    return _recover_body(command, observed_body, native_hash)


def recovered_entry(instance, tape_hash, issued, call, observed, exchanges, workspace, *, shape=None):
    """A recoverable private value must reproduce the signed item and its independent tool component."""
    if not _storable(observed):
        return None
    exit_code, live = _body(observed)
    if exit_code != 0 or not live:
        return None
    body = recover(instance, tape_hash, issued, call, live)
    if body is None:
        return None
    key = digest(call["call_id"])
    if _sealed_calls(exchanges[issued]).get(key) != call:
        return None
    received = issued + 1
    ex = exchanges[received]
    signed = [r for r in ex["request_components"]["tool_results"] if r["call_id_sha256"] == key]
    item = {"type": "function_call_output", "call_id": call["call_id"]}
    if shape is not None:
        if (not isinstance(shape, dict) or set(shape) not in (set(item), set(item) | {"id"})
                or any(shape.get(k) != v for k, v in item.items())):
            return None
        item = shape
    head = _text(observed)[:-len(live)]
    value = head + body if isinstance(observed, str) else [{"type": "input_text", "text": head + body}]
    if not _storable(value) or [_tool_receipt(value, call, workspace)] != signed:
        return None
    signature = practical_request({"input": [call, dict(item, output=value)]}, workspace)[0]["input"][-1]
    if ex["request"]["input"].count(signature) != 1:
        return None
    return NativeShellResult(issued, call, received, ex["request"]["sha256"], digest(value), value, body)
