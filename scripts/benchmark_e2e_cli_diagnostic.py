"""Retain only explicitly selected, screened native shell results from diagnostic evaluations."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import tempfile

DIGEST = re.compile(r"[0-9a-f]{64}")


def command_digests(values):
    if (not isinstance(values, tuple) or not 1 <= len(values) <= 2 or
            not all(isinstance(value, str) and DIGEST.fullmatch(value) for value in values) or
            len(set(values)) != len(values)):
        raise ValueError("expected one or two distinct SHA-256 command digests")
    return values


def parse_commands(value):
    return command_digests(tuple(value.split(",")))


def capture_shell(directory, workspace, allowed, action, item):
    """Persist the first admissible completed result for each selected command outside its worktree."""
    key = action.get("command_sha256")
    if action.get("event") != "item.completed" or action.get("kind") != "command_execution" or key not in allowed:
        return
    command_digests(allowed)
    from benchmark_native_actions import _command_digest
    from benchmark_tool_result_evidence import MAX_VALUE_BYTES, _storable
    if (item.get("type") != "command_execution" or item.get("status") not in ("completed", "failed")
            or _command_digest(item.get("command")) != key):
        return
    output = item.get("aggregated_output")
    if (not isinstance(output, str) or len(output) > MAX_VALUE_BYTES or not _storable(output) or
            type(item.get("exit_code")) is not int or item["exit_code"] != action.get("exit_code")):
        return
    data = output.encode("utf-8", "surrogatepass")
    if len(data) > MAX_VALUE_BYTES or sha256(data).hexdigest() != action.get("output_sha256"):
        return
    directory, workspace = Path(directory), Path(workspace)
    info = directory.lstat()
    if (not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700 or info.st_uid != os.geteuid()
            or directory.resolve(strict=True) != directory or workspace.resolve(strict=True) != workspace
            or workspace.is_relative_to(directory) or directory.is_relative_to(workspace)):
        raise ValueError("shell diagnostics require a private directory outside the workspace")
    payload = json.dumps({"command_sha256": key, "exit_code": item["exit_code"], "output": output,
                          "output_sha256": action["output_sha256"]}, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    if len(payload) > MAX_VALUE_BYTES:
        return
    target = directory / ("diagnostic-shell-" + key + ".json")
    with tempfile.NamedTemporaryFile(dir=directory) as scratch:
        os.fchmod(scratch.fileno(), 0o600)
        scratch.write(payload)
        scratch.flush()
        os.fsync(scratch.fileno())
        try:
            os.link(scratch.name, target, follow_symlinks=False)
        except FileExistsError:
            return
