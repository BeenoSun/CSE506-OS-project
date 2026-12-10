"""FU13 scheduler lifecycle helper. Executed by the PID whose exit releases Codex."""
import json
import os
from pathlib import Path
import sys
import time

# The installed copy lives next to the frozen scheduler's existing bridge code.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import restricted_hook as hooks


def process_record(raw, expected, entry_ns=None):
    """Read native identities and outcomes independently from the guard's receipt."""
    entry = time.monotonic_ns() if entry_ns is None else entry_ns
    try:
        payload = json.loads(raw) if len(raw) <= hooks.probe.MAX_INPUT else None
    except (ValueError, UnicodeError):
        payload = None
    valid = isinstance(payload, dict)
    if not valid:
        payload = {}
    event = payload.get("hook_event_name")
    event = event if isinstance(event, str) and event in hooks.EVENTS else "UNEXPECTED"
    row = {"entry_ns": entry, "valid_json": valid, "event": event, "expected_event": expected,
           "request_key": hooks.probe.request_key(payload)}
    if event == "PostModelRequest":
        row["status"] = payload.get("status")
        row["error_present"] = payload.get("error") is not None
    if event in ("PreToolUse", "PostToolUse"):
        tool_id = payload.get("tool_use_id")
        if isinstance(tool_id, str) and tool_id:
            row["tool_key"] = hooks.digest([payload.get("session_id"), payload.get("turn_id"), tool_id])
        row["tool_response_present"] = "tool_response" in payload

    # The original bridge selects the first Codex ancestor of the correct UID
    # (or the explicitly configured ancestor). Stop once that choice is final.
    target = os.environ.get("CSE506_EXPECTED_TGID")
    pid = os.getpid()
    ancestors = []
    seen = set()
    for _ in range(16):
        if pid <= 0 or pid in seen:
            break
        seen.add(pid)
        proc = hooks.probe.process_metadata(pid)
        ancestors.append(proc)
        if proc.get("unavailable"):
            break
        if (len(ancestors) > 1 and proc["exe"] == "codex" and proc["uid"] == os.geteuid()
                and (target is None or str(pid) == target)):
            break
        pid = proc["ppid"]
    row["ancestors"] = ancestors
    return row, payload


def publish_hook(row, state_data, runtime_socket):
    """Call under the native guard lock, after its decision and before writing it."""
    import restricted_hook as hooks
    marker = state_data.setdefault("e2e_scheduler", hooks.initial_state())
    event = row["event"]
    marker["models"] = state_data["models"]
    intent = state_data.get("native_intent") or {}
    marker["tool"] = intent.get("key") if event != "Stop" else None
    if event in ("PreModelRequest", "PreToolUse", "Stop"):
        marker["continuation"] = False
    elif event == "PostToolUse" and not marker["tool"]:
        marker["continuation"] = True
    # Intercepted native edits may have no PostToolUse. Never manufacture tool_ok.
    hooks.publish_policy(row, marker, str(runtime_socket))
    guard = row["guard"]
    if guard["reason"] != "invalid_hook_identity" and guard["decision"] != "deny":
        hooks.change_phase(row, marker, str(runtime_socket), classify_wakes=True)
    else:
        row["bridges"] = []


def observe(row, payload, state, verdict):
    """Maintain functional state using the native event and the guard's decision."""
    event = row["event"]
    if event in ("PreToolUse", "PostToolUse"):
        guard = {"decision": "observe", "reason": "ok", "violations": [],
                 "phase_overlap": False, "tool_overlap": False}
        row["guard"] = guard
        key = row.get("tool_key")
        if not row["valid_json"] or not row.get("request_key") or not key:
            guard["reason"] = "invalid_hook_identity"
            guard["violations"].append("invalid_hook_identity")
        if event == "PreToolUse":
            # Intercepted native edits may lack a PostToolUse. The unmodified
            # experiment guard independently admits a replacement intent.
            allowed = verdict == "accepted" and not guard["violations"]
            guard["decision"] = "allow" if allowed else "deny"
            if allowed:
                state["native_intent"] = {"key": key, "entry_ns": row["entry_ns"]}
        elif (state.get("native_intent") or {}).get("key") == key:
            state["native_intent"] = None
    else:
        guard = hooks.advance(row, payload, state)
        if event == "PreModelRequest":
            state["native_intent"] = None
    if verdict != "accepted":
        guard["violations"].append("native_guard_rejected")
    publish_hook(row, state, state["evaluation_runtime_socket"])
    return not guard["violations"] and guard["decision"] != "deny"


def run(expected, directory, verdict):
    fd = None
    ok = False
    already_denied = verdict == "denied"
    entry = time.monotonic_ns()
    try:
        if expected not in hooks.EVENTS or verdict not in ("accepted", "denied", "failed"):
            raise ValueError("invalid gate arguments")
        row, payload = process_record(sys.stdin.buffer.read(hooks.probe.MAX_INPUT + 1), expected, entry)
        fd, state = hooks.locked_state(directory / "scheduler-state.json")
        if row["event"] != row["expected_event"] or state.get("failed"):
            verdict = "failed"
        ok = observe(row, payload, state, verdict)
        state["failed"] = not ok
        encoded = json.dumps(state, sort_keys=True).encode()
        os.lseek(fd, 0, os.SEEK_SET)
        if os.write(fd, encoded) != len(encoded):
            raise OSError("short scheduler state write")
        os.ftruncate(fd, len(encoded))
    except (KeyError, TypeError, ValueError, RuntimeError, OSError):
        ok = False
    finally:
        if fd is not None:
            os.close(fd)
    if ok:
        return 0
    # This failure-only marker makes missing identities, RPC failures and state
    # persistence errors ineligible for the campaign. Ordinary events log nothing.
    try:
        with (directory / "measurement-error").open("x", encoding="ascii") as stream:
            stream.write("isolated_hook_failed")
    except OSError:
        pass
    if expected == "PreToolUse":
        if not already_denied:  # The gate already forwarded the guard's native denial.
            print(json.dumps({"hookSpecificOutput": {"hookEventName": expected,
                             "permissionDecision": "deny",
                             "permissionDecisionReason": "The local lifecycle hook failed."}}))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(run(sys.argv[1], Path(sys.argv[2]), sys.argv[3]))
