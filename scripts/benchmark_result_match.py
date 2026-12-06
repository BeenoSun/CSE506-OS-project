"""Canonicalize known timing fields in native benchmark shell results for replay signatures."""
import json
import math
from pathlib import PurePosixPath
import re
import shlex

from replay_record import _api_json_object, _invalid_json_constant
from replay_tape import EXEC_PREFIX, _normalize_output
from restricted_hook import digest


SHELL_NAMES = {"exec_command", "functions.exec_command", "bash", "Bash", "functions.bash", "functions.Bash"}
PATCH_NAMES = {"apply_patch", "functions.apply_patch"}
EXIT_HEADER = re.compile(r"\AProcess exited with code (-?[0-9]{1,10})\n(?:Final output:|Output:)\n")
GUARD_REASONS = {"unsupported_tool", "missing_command", "unparseable_command", "detached_command",
                 "invalid_hook_identity", "missing_tool_identity", "overlapping_tools", "guard_failure"}
PYTHON = re.compile(r"python(?:3(?:\.\d+)?)?")
COUNT = r"[0-9]+ (?:passed|failed|skipped|xfailed|xpassed|deselected|warnings?|errors?|reruns?)"
FOOTER = re.compile(
    rf"(?P<left>=+ )?(?P<counts>{COUNT}(?:, {COUNT})*|no tests ran) in "
    r"(?P<duration>[0-9]+(?:\.[0-9]+)?(?:s| seconds?)(?: \([0-9]+:[0-5][0-9]:[0-5][0-9]\))?)"
    r"(?P<right> =+)?"
)


def _runs_pytest(arguments):
    """Recognize a direct pytest invocation, optionally following a successful cd."""
    try:
        args = json.loads(arguments) if isinstance(arguments, str) else arguments
        command = args.get("cmd", args.get("command")) if isinstance(args, dict) else None
        if not isinstance(command, str) or len(command) > 8192:
            return False
        # Decline ambiguous shell syntax, including substitutions, pipelines, scripts
        # and later commands whose stdout could supply a footer-looking line.
        if re.search(r"[;|<>$`\\\r\n(){}!#]", command):
            return False
        segments = command.split("&&")
        if len(segments) > 2 or any("&" in segment for segment in segments):
            return False
        if len(segments) == 2:
            prefix = shlex.split(segments[0])
            if len(prefix) != 2 or prefix[0] != "cd":
                return False
        words = shlex.split(segments[-1])
    except (ValueError, RecursionError):
        return False
    while words and re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*=[A-Za-z0-9_./:-]+", words[0]):
        words.pop(0)
    if not words:
        return False
    executable = PurePosixPath(words[0])
    if "/" in words[0] and (not executable.is_absolute() or executable.parent.name != "bin"):
        return False
    if executable.name in ("pytest", "py.test"):
        return True
    return bool(PYTHON.fullmatch(executable.name) and words[1:3] == ["-m", "pytest"])


def _pytest_duration(text):
    # Process one complete final line, with bounded work even for truncated logs.
    end = len(text) - (2 if text.endswith("\r\n") else int(text.endswith("\n")))
    start = text.rfind("\n", 0, end) + 1
    if end - start > 512:
        return text
    match = FOOTER.fullmatch(text, start, end)
    if not match or bool(match["left"]) != bool(match["right"]):
        return text
    begin, finish = match.span("duration")
    return text[:begin] + "<elapsed>s" + text[finish:]


def _matched(item, call):
    if (not isinstance(item, dict) or not isinstance(call, dict)
            or call.get("type") not in ("function_call", "custom_tool_call")
            or not isinstance(call.get("call_id"), str) or not call["call_id"]
            or call["call_id"] != item.get("call_id") or "output" not in item):
        return False
    return item.get("type") == call["type"] + "_output"


def _text(output):
    if isinstance(output, str):
        return output
    if (isinstance(output, list) and len(output) == 1 and isinstance(output[0], dict)
          and output[0].get("type") == "input_text" and isinstance(output[0].get("text"), str)):
        return output[0]["text"]
    return None


def _native(call, names):
    return (isinstance(call.get("name"), str) and call["name"] in names
            and call.get("namespace") in (None, "functions"))


def _patch_output(text):
    if not text.startswith("{") or len(text) > 256 * 1024:
        return None
    try:
        data = json.loads(text, object_pairs_hook=_api_json_object, parse_constant=_invalid_json_constant)
    except (ValueError, RecursionError):
        return None
    if (not isinstance(data, dict) or data.keys() != {"output", "metadata"}
            or not isinstance(data["output"], str) or not isinstance(data["metadata"], dict)):
        return None
    meta = data["metadata"]
    if (meta.keys() != {"exit_code", "duration_seconds"} or type(meta["exit_code"]) is not int
            or type(meta["duration_seconds"]) not in (int, float) or not 0 <= meta["duration_seconds"] <= 86400
            or not math.isfinite(meta["duration_seconds"])):
        return None
    return data


def canonical_tool_output(item, call, workspace):
    """Return a signature-only projection for a matching native shell or patch result."""
    if not _matched(item, call):
        return item
    output = item["output"]
    text = _text(output)
    if text is None:
        return item
    if _native(call, SHELL_NAMES) and call["type"] == "function_call":
        normalized = _normalize_output(text, call, workspace)
        if _runs_pytest(call.get("arguments")):
            normalized = _pytest_duration(normalized)
    elif _native(call, PATCH_NAMES) and (data := _patch_output(text)) is not None:
        data["metadata"]["duration_seconds"] = 0
        normalized = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    else:
        return item
    if normalized == text:
        return item
    return {**item, "output": normalized if isinstance(output, str) else [{**output[0], "text": normalized}]}


def _outcome(text, call):
    if text is None or not (_native(call, SHELL_NAMES) or _native(call, PATCH_NAMES)):
        return "unknown"
    if _native(call, PATCH_NAMES):
        patch = _patch_output(text)
        if patch is not None:
            return "executed_success" if patch["metadata"]["exit_code"] == 0 else "executed_failure"
    elif call["type"] == "function_call":
        # Before or after wrapper normalization, inspect only its leading exit status.
        match = EXEC_PREFIX.match(text)
        header = match[1] + match[2] + "\n" if match else text
        if status := EXIT_HEADER.match(header):
            return "executed_success" if int(status[1]) == 0 else "executed_failure"
    try:
        args = call.get("arguments")
        args = json.loads(args) if isinstance(args, str) else args
    except (ValueError, RecursionError):
        args = None
    command = (args.get("cmd", args.get("command")) if isinstance(args, dict) else call.get("input"))
    if isinstance(command, str) and text.startswith("Command blocked by PreToolUse hook: "):
        reasons = ["Restricted experiment: " + reason + ". Use one foreground local tool at a time."
                   for reason in GUARD_REASONS]
        reasons.append("Restricted experiment guard failed; tool execution is blocked.")
        if any(text == f"Command blocked by PreToolUse hook: {reason}. Command: {command}" for reason in reasons):
            return "pre_execution_denied"
    if not _native(call, SHELL_NAMES) or call["type"] != "function_call":
        return "unknown"
    if (isinstance(args, dict) and args.get("sandbox_permissions") == "require_escalated"
            and text == "approval policy is Never; reject command — you cannot ask for escalated permissions if the approval policy is Never"):
        return "pre_execution_denied"
    if (isinstance(args, dict) and "cmd" not in args and re.fullmatch(
            r"failed to parse function arguments: missing field `cmd`(?: at line [0-9]+ column [0-9]+)?", text)):
        return "invalid_arguments"
    if text == 'exec_command failed: CreateProcess { message: "No such file or directory (os error 2)" }':
        return "missing_executable"
    return "unknown"


def tool_result_evidence(item, call):
    """Bind the entire returned value to the selected call. Inconclusive results stay unknown."""
    if not _matched(item, call):
        return None
    return {"call_id_sha256": digest(call["call_id"]), "output_sha256": digest(item["output"]),
            "status": _outcome(_text(item["output"]), call)}
