"""Read immutable shell results re-observed under the original offline matcher."""
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import stat

from benchmark_e2e_shell_capture import call_sha, string_sha
from benchmark_practical_match import practical_request
from benchmark_result_match import canonical_tool_output, tool_result_evidence
from benchmark_tool_result_evidence import SealedToolResult, _sealed_calls, _storable
from replay_tape import _private_pairs
from restricted_hook import digest
from verify_real_demo import require


INSTANCE = "matplotlib__matplotlib-23987"
PATH = Path("/var/lib/cse506-followup08/reliability-diagnostics/private/v2-diagnose-mixed-high-a1") / (
    INSTANCE + "-action-6-private.json")
ARCHIVE_SHA256 = "70eec98dd983fd01d85295ed7714aa38bf50460b24c25de7e74820a8ecc3da91"
PYTEST_INSTANCE = "pytest-dev__pytest-5692"
SOURCES = {
    INSTANCE: (PATH, ARCHIVE_SHA256, 6),
    PYTEST_INSTANCE: (PATH.with_name(PYTEST_INSTANCE + "-action-3-private.json"),
                     "54ec2bb672a54bcada7372ee4cd40e58cde3a683c3fec504c59f74e3b16f255d", 3),
}


@dataclass(frozen=True, repr=False)
class NativeShellResult(SealedToolResult):
    """Keep the signed model-visible result and the separately retained complete CLI result."""

    full_output: str


def _bytes(fd, expected_sha256=ARCHIVE_SHA256):
    info = os.fstat(fd)
    require(info.st_uid == 0 and stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600
            and info.st_nlink == 1 and 0 < info.st_size <= 256 * 1024
            and fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY,
            "invalid original shell witness ownership or format")
    raw = os.pread(fd, info.st_size + 1, 0)
    require(len(raw) == info.st_size and sha256(raw).hexdigest() == expected_sha256, "original shell witness changed")
    return raw


@contextmanager
def open_shell_witness(instance, *, enabled):
    if not enabled or instance not in SOURCES:
        yield None
        return
    path, stamp, _ = SOURCES[instance]
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        _bytes(fd, stamp)
        yield fd
    finally:
        os.close(fd)


def load_shell_witness(fd, *, instance, tape_sha256, exchanges, workspace, original=None):
    require(instance in SOURCES, "unexpected shell witness target")
    _, stamp, ordinal = SOURCES[instance]
    source = json.loads(_bytes(fd, stamp), object_pairs_hook=_private_pairs)
    data, raw, summary = (source[k] for k in ("observation", "native", "summary"))
    require(source["recording_sha256"] == tape_sha256 and summary["action"] == ordinal
            and all(summary[k] is True for k in ("wire_matches_original", "native_matches_original", "original_verified")),
            "diagnostic did not reproduce original model and CLI result")
    key = data["call_id_sha256"]
    issued, received, position = (data[k] for k in ("model_index", "exchange_index", "input_index"))
    require(0 <= issued < received < len(exchanges), "invalid historical shell result indices")
    call = _sealed_calls(exchanges[issued])[key]
    ex = exchanges[received]
    item = {"type": "function_call_output", "call_id": call["call_id"], "output": data["output"]}
    if data["has_result_id"]:
        item["id"] = "<client-result>"
    require(_storable(item["output"]) and _storable(raw["output"])
            and raw["command_sha256"] == data["command_sha256"] == call_sha(call)
            and string_sha(raw["output"]) == raw["output_sha256"], "diagnostic shell result content differs")
    signature = practical_request({"input": [call, item]}, workspace)[0]
    component = tool_result_evidence(canonical_tool_output(item, call, workspace), call)
    require(0 <= position < len(ex["request"]["input"])
            and data["observed_item_sha256"] == ex["request"]["input"][position] == signature["input"][-1]
            and [r for r in ex["request_components"]["tool_results"] if r["call_id_sha256"] == key] == [component],
            "historic diagnostic result differs from immutable wire recording")
    if original is not None:
        action, = [a for a in original if a["call_id_sha256"] == key]
        require(action["actual_kind"] == "command_execution" and action["model_index"] == issued
                and all(action[k] == raw[k] for k in ("command_sha256", "output_sha256", "exit_code")),
                "historic diagnostic output differs from original native execution")
    fields = (issued, call, received, ex["request"]["sha256"], digest(data["output"]), data["output"])
    if instance == PYTEST_INSTANCE:
        from benchmark_directory_result_fidelity import _body, render_clipped
        code, visible = _body(data["output"])
        tokens = json.loads(call["arguments"]).get("max_output_tokens")
        require(code == raw["exit_code"] and visible == render_clipped(raw["output"], tokens),
                "captured native stdout does not reproduce the signed clipped result")
        return {key: NativeShellResult(*fields, full_output=raw["output"])}
    return {key: SealedToolResult(*fields)}
