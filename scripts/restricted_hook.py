#!/usr/bin/env python3
"""Guard sequential local tools and observe genuine Codex activity phases.

This project-scoped hook is a cooperative experiment guard, not a shell security
boundary. It retains hashes and allowlisted metadata only. Model hooks cannot
veto requests; overlapping model attempts are recorded as violations.
"""
import argparse
import fcntl
import hashlib
import json
import os
import shlex
import stat
import sys
import time

import codex_hook_probe as probe

EVENTS = {"PreModelRequest", "PostModelRequest", "PreToolUse", "PostToolUse", "Stop", "SubagentStart"}
TOOL_NAMES = {"Bash": "Bash", "exec_command": "Bash", "functions.exec_command": "Bash",
              "shell": "Bash", "shell_command": "Bash", "apply_patch": "apply_patch",
              "functions.apply_patch": "apply_patch", "update_plan": "update_plan",
              "functions.update_plan": "update_plan"}
DETACHED = {"nohup", "setsid", "disown", "bg", "coproc", "systemd-run", "tmux", "screen"}


def digest(value):
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    return hashlib.sha256(data).hexdigest()


def initial_state():
    return {"version": 1, "models": [], "tool": None, "continuation": False,
            "phase": None, "window_key": None, "window_id": None, "sequence": 0,
            "model_starts": 0, "tool_starts": 0, "max_models": 0, "max_tools": 0}


def command_guard(payload, canonical):
    if canonical is None:
        return "unsupported_tool"
    if canonical != "Bash":
        return None
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str):
        return "missing_command"
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|")
        lexer.whitespace_split = True
        lexer.commenters = "#"
        tokens = list(lexer)
    except ValueError:
        return "unparseable_command"
    if any(token == "&" or token in DETACHED for token in tokens):
        return "detached_command"
    return None


def collect(raw, entry_ns):
    record = probe.collect_metadata(raw, entry_ns)
    payload = {}
    if record["valid_json"]:
        payload = json.loads(raw)
    event = payload.get("hook_event_name")
    record["event"] = event if isinstance(event, str) and event in EVENTS else "UNEXPECTED"
    if event in ("PreToolUse", "PostToolUse"):
        name = payload.get("tool_name")
        record["tool_name"] = TOOL_NAMES.get(name, probe.identifier(name)) if isinstance(name, str) else None
        tool_id = payload.get("tool_use_id")
        if isinstance(tool_id, str) and tool_id:
            record["tool_use_id"] = digest(tool_id)
            record["tool_key"] = digest([payload.get("session_id"), payload.get("turn_id"), tool_id])
        tool_input = payload.get("tool_input")
        command = tool_input.get("command") if isinstance(tool_input, dict) else None
        if isinstance(command, str):
            record["command_sha256"] = hashlib.sha256(command.encode("utf-8", "surrogatepass")).hexdigest()
        record["tool_response_present"] = "tool_response" in payload
    return record, payload


def selected_phase(state):
    if state["models"] and state["tool"]:
        return "overlap"
    if state["models"]:
        return "model"
    if state["tool"]:
        return "tool"
    return "continuation" if state["continuation"] else None


def advance(record, payload, state):
    """Update logical state; tool denial never installs an active tool."""
    event, key = record["event"], record.get("request_key")
    guard = {"decision": "observe", "reason": "ok", "model_overlap": False,
             "tool_overlap": False, "phase_overlap": False, "violations": []}
    if event == "SubagentStart":
        guard["violations"].append("subagent_started")
        record["guard"] = guard
        return guard
    if not record.get("valid_json") or event == "UNEXPECTED" or not key:
        guard["violations"].append("invalid_hook_identity")
        guard["reason"] = "invalid_hook_identity"
        if event == "PreToolUse":
            guard["decision"] = "deny"
        record["guard"] = guard
        return guard
    if event == "PreModelRequest":
        guard["model_overlap"] = bool(state["models"])
        if guard["model_overlap"]:
            guard["violations"].append("overlapping_model_requests")
        if len(state["models"]) >= 32:
            guard["violations"].append("model_state_capacity")
        else:
            state["models"].append(key)
            state["model_starts"] += 1
        state["continuation"] = False
    elif event == "PostModelRequest":
        if key in state["models"]:
            state["models"].remove(key)
        else:
            guard["violations"].append("unmatched_model_outcome")
    elif event == "PreToolUse":
        guard["tool_overlap"] = state["tool"] is not None
        name = payload.get("tool_name")
        reason = command_guard(payload, TOOL_NAMES.get(name) if isinstance(name, str) else None)
        if not record.get("tool_key"):
            reason = "missing_tool_identity"
        if guard["tool_overlap"]:
            reason = "overlapping_tools"
        guard["decision"] = "deny" if reason else "allow"
        guard["reason"] = reason or "ok"
        if not reason:
            state["tool"] = record["tool_key"]
            state["tool_starts"] += 1
            state["continuation"] = False
    elif event == "PostToolUse":
        if state["tool"] and state["tool"] == record.get("tool_key"):
            state["tool"] = None
            state["continuation"] = True
        else:
            guard["violations"].append("unmatched_tool_outcome")
    elif event == "Stop":
        if state["models"] or state["tool"]:
            guard["violations"].append("stop_with_active_work")
        state["models"], state["tool"], state["continuation"] = [], None, False
    state["max_models"] = max(state["max_models"], len(state["models"]))
    state["max_tools"] = max(state["max_tools"], int(state["tool"] is not None))
    guard["phase_overlap"] = bool(state["models"] and state["tool"])
    record["guard"] = guard
    return guard


def change_phase(record, state, server, bridge=probe.bridge_event, *, classify_wakes=False):
    desired = selected_phase(state)
    record["bridges"] = []
    if desired == state["phase"]:
        return
    if state["phase"]:
        closing = dict(record, event="PostModelRequest", request_key=state["window_key"])
        result = bridge(closing, server, os.environ.get("CSE506_EXPECTED_TGID"))
        result["phase"] = state["phase"]
        record["bridges"].append(result)
        if result.get("status") != "ok":
            record["guard"]["violations"].append("phase_close_failed")
            return
        state["phase"], state["window_key"], state["window_id"] = None, None, None
    if desired:
        state["sequence"] += 1
        window_key = digest([record["request_key"], desired, state["tool"], state["sequence"]])
        opening = dict(record, event="PreModelRequest", request_key=window_key)
        if classify_wakes and desired in probe.WINDOW_PHASES:
            opening["wire_phase"] = desired
        result = bridge(opening, server, os.environ.get("CSE506_EXPECTED_TGID"))
        result["phase"] = desired
        record["bridges"].append(result)
        if result.get("status") != "ok":
            record["guard"]["violations"].append("phase_open_failed")
            return
        state["phase"], state["window_key"], state["window_id"] = desired, window_key, result["window_id"]


def publish_policy(record, state, server):
    """Deliver every boundary once under the same per-target hook lock as the windows."""
    event, guard = record["event"], record["guard"]
    key = record.get("request_key")
    if event in ("PreToolUse", "PostToolUse"):
        key = record.get("tool_key") or key
    # A missing logical identity can still revoke preference for the authenticated target.
    key = key or digest(["abandon", record["entry_ns"]])
    pending = state.pop("policy_pending", None)
    boundary = "abandon"
    if event == "Stop" and record.get("valid_json"):
        boundary = "stop"
    elif (not guard["violations"] and guard["decision"] != "deny" and
          not guard["phase_overlap"] and not guard["tool_overlap"]):
        if event == "PreModelRequest":
            boundary = "pre_model"
        elif event == "PreToolUse":
            boundary = "pre_tool"
        elif (event == "PostModelRequest" and pending == ["pre_model", key] and
              record.get("status") == "completed" and record.get("error_present") is False):
            boundary = "model_ok"
        elif event == "PostToolUse" and pending == ["pre_tool", key] and record.get("tool_response_present"):
            boundary = "tool_ok"

    reply = probe.bridge_policy(record, server, boundary, key, os.environ.get("CSE506_EXPECTED_TGID"))
    record["policy_bridge"] = reply
    if reply.get("status") == "ok":
        previous, current = state.get("policy_sequence", 0), reply.get("sequence")
        if type(current) is int and current > previous:
            state["policy_sequence"] = current
        if type(current) is not int or current != previous + 1:
            reply["status"] = "sequence_error"
    if reply.get("status") != "ok":
        guard["violations"].append("policy_bridge_failed")
    elif boundary in ("pre_model", "pre_tool"):
        state["policy_pending"] = [boundary, key]


def observe(record, payload, state, args):
    record["phase_before"] = state["phase"]
    guard = advance(record, payload, state)
    if args.process_policy:
        publish_policy(record, state, args.socket)
    if guard["reason"] != "invalid_hook_identity" and guard["decision"] != "deny":
        change_phase(record, state, args.socket, classify_wakes=args.classify_wakes)
    else:
        record["bridges"] = []
    return guard


def activity(state):
    return {"model_active": len(state["models"]), "tool_active": int(state["tool"] is not None),
            "model_starts": state["model_starts"], "tool_starts": state["tool_starts"],
            "max_models": state["max_models"], "max_tools": state["max_tools"],
            "phase": state["phase"]}


def locked_state(path):
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
            raise ValueError("invalid state destination")
        fcntl.flock(fd, fcntl.LOCK_EX)
        data = os.read(fd, 65537)
        if len(data) > 65536:
            raise ValueError("state too large")
        state = json.loads(data) if data else initial_state()
        if not isinstance(state, dict) or state.get("version") != 1:
            raise ValueError("invalid state format")
        return fd, state
    except Exception:
        os.close(fd)
        raise


def main():
    entry_ns = time.monotonic_ns()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    parser.add_argument("--state", required=True)
    parser.add_argument("--socket", required=True)
    parser.add_argument("--classify-wakes", action="store_true")
    parser.add_argument("--process-policy", action="store_true")
    args = parser.parse_args()
    record, payload = collect(sys.stdin.buffer.read(probe.MAX_INPUT + 1), entry_ns)
    fd = None
    try:
        fd, state = locked_state(args.state)
        guard = observe(record, payload, state, args)
        record["activity"] = activity(state)
        if record["event"] == "PreToolUse" and guard["violations"]:
            guard["decision"], guard["reason"] = "deny", "guard_failure"
        encoded = json.dumps(state, sort_keys=True).encode()
        os.lseek(fd, 0, os.SEEK_SET)
        if os.write(fd, encoded) != len(encoded):
            raise OSError("short state write")
        os.ftruncate(fd, len(encoded))
        record["write_ns"] = time.monotonic_ns()
        probe.append_record(args.output, record)
        if guard["decision"] == "deny":
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                "permissionDecision": "deny", "permissionDecisionReason":
                "Restricted experiment: " + guard["reason"] + ". Use one foreground local tool at a time."}}))
            return 0
        if record["event"] == "Stop" and not guard["violations"]:
            # Stop's supported output contract expects a JSON object.
            print("{}")
        return 1 if guard["violations"] else 0
    except Exception:
        # Pre-tool guard failures must fail closed using the supported denial
        # response. Model/other hooks are diagnostic and cannot veto requests.
        if record["event"] == "PreToolUse":
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                "permissionDecision": "deny", "permissionDecisionReason":
                "Restricted experiment guard failed; tool execution is blocked."}}))
            return 0
        print("Restricted experiment hook failed", file=sys.stderr)
        return 1
    finally:
        if fd is not None:
            os.close(fd)


if __name__ == "__main__":
    sys.exit(main())
