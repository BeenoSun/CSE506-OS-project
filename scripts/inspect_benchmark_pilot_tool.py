"""Report the model-tool shape associated with the first pilot's unmatched seventh tool hook."""
import json
import os
from pathlib import Path
import re
import stat
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from benchmark_tape import read_tape
from replay_tape import frame_bytes
from replay_tool_diagnostics import _arguments
from restricted_hook import digest


INSTANCE = "astropy__astropy-7746"
TASK = Path("/var/lib/cse506-followup07/tasks") / INSTANCE
TAPE = TASK / "record-relay/tape.json"
HOOKS = TASK / "work/record-client/hooks.jsonl"
WORKSPACE = TASK / "work/workspace"
TOOL_TYPES = {"function_call", "custom_tool_call"}
TOOL_FAMILIES = {"exec_command", "apply_patch", "write_stdin", "update_plan"}


def classify_tool(item, workspace):
    name = item.get("name")
    ns = item.get("namespace")
    if isinstance(name, str) and "." in name:
        prefix, name = name.rsplit(".", 1)
        ns = prefix if ns in (None, prefix) else "other"
    family = name if isinstance(name, str) and name in TOOL_FAMILIES else "other"
    result = {"family": family, "namespace": "absent" if ns is None else
              "functions" if ns == "functions" else "other"}
    if family != "exec_command":
        return result
    try:
        args = json.loads(item.get("arguments", ""))
    except (TypeError, ValueError, RecursionError):
        args = None
    if not isinstance(args, dict):
        return {**result, "arguments": "invalid"}
    shape = _arguments(args, str(workspace))
    result.update(arguments=shape["arguments"], unknown_arguments=shape["unknown_arguments"],
                  shell=shape["shell"], cwd=shape["workdir"], approval=shape["approval"])
    cmd = args.get("cmd")
    cmd_shape = "missing_command"
    if isinstance(cmd, str) and cmd.strip():
        # Inspect just command position. A quoted mention of a patch tool in a
        # shell's stdout or a Python script is not an invoked patch helper.
        invoke = r"(?:[^\s;&|'\"<>]*/)?(?:apply_patch|applypatch|apply-patch)(?=[\s<]|$)"
        line = cmd.lstrip()
        if re.match(invoke, line):
            cmd_shape = "patch_helper_at_start"
        elif re.match(r"cd[ \t]+[^\n;&|]+&&[ \t]*" + invoke, line):
            cmd_shape = "patch_helper_after_cd"
        else:
            cmd_shape = "other_shell_command"
    tty, delay = args.get("tty"), args.get("yield_time_ms")
    result.update(command_shape=cmd_shape,
                  tty="default" if "tty" not in args else "requested" if tty is True else
                  "disabled" if tty is False else "invalid",
                  yield_time="default" if "yield_time_ms" not in args else
                  "invalid" if type(delay) is not int or delay < 0 else
                  "immediate" if delay == 0 else "positive")
    return result


def model_calls(exchange):
    data = b"".join(frame for _, frame in frame_bytes(exchange)).replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    streamed, final = [], []
    for block in data.split(b"\n\n"):
        payload = b"\n".join(row[5:].removeprefix(b" ") for row in block.splitlines() if row.startswith(b"data:"))
        if not payload or payload == b"[DONE]":
            continue
        event = json.loads(payload)
        if event.get("type") == "response.output_item.done":
            item = event["item"]
            if item.get("type") in TOOL_TYPES:
                streamed.append(item)
        elif event.get("type") == "response.completed":
            final = [item for item in event["response"].get("output", []) if item.get("type") in TOOL_TYPES]
    if final and streamed:
        fields = ("type", "name", "namespace", "call_id", "arguments", "input")
        if [[item.get(k) for k in fields] for item in final] != [[item.get(k) for k in fields] for item in streamed]:
            raise ValueError("contradictory model decisions")
    return streamed or final


def correlated_tool(exchanges, hooks, workspace):
    pre = [row for row in hooks if row.get("event") == "PreToolUse"]
    if len(pre) < 7:
        return {"status": "missing_seventh_decision"}
    target = pre[6]
    key = target.get("tool_use_id")
    if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{64}", key):
        return {"status": "unmatched_hook"}
    matches = [item for exchange in exchanges for item in model_calls(exchange)
               if isinstance(item.get("call_id"), str) and digest(item["call_id"]) == key]
    if len(matches) != 1:
        return {"status": "unmatched_hook"}
    posts = [row for row in hooks if row.get("event") == "PostToolUse" and row.get("tool_use_id") == key]
    decision = target.get("guard", {}).get("decision")
    return {"status": "classified", "tool": classify_tool(matches[0], workspace),
            "pre_hook": decision if decision in ("allow", "deny") else "unknown",
            "post_hook": "absent" if not posts else "present" if len(posts) == 1 else "duplicate",
            # Native stdout was ephemeral. An absent PostToolUse alone does
            # not distinguish a client refusal, launch error or interception.
            "native_failure_detail": "unavailable"}


def pilot_hooks():
    if HOOKS.resolve(strict=True) != HOOKS:
        raise ValueError("redirected hooks")
    with os.fdopen(os.open(HOOKS, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 8 * 1024 * 1024:
            raise ValueError("invalid hooks")
        data = f.read(8 * 1024 * 1024 + 1)
    if len(data) > 8 * 1024 * 1024:
        raise ValueError("oversized hooks")
    return [json.loads(line) for line in data.splitlines()]


def inspect_pilot(tape_path):
    if Path(tape_path) != TAPE or not os.access(TAPE, os.R_OK):
        return {"status": "unavailable"}
    try:
        exchanges, hooks = read_tape(TAPE, INSTANCE), pilot_hooks()
        if (len(exchanges) != 13 or sum(row.get("event") == "PostToolUse" for row in hooks) != 6):
            return {"status": "unavailable"}
        return correlated_tool(exchanges, hooks, WORKSPACE)
    except OSError:
        return {"status": "unavailable"}
    except (ValueError, TypeError, RuntimeError, AttributeError, KeyError, RecursionError):
        return {"status": "invalid_tape"}


if __name__ == "__main__":
    if len(sys.argv) != 1:
        raise SystemExit("The first pilot diagnostic takes no arguments.")
    print(json.dumps(inspect_pilot(TAPE), sort_keys=True))
