"""Apply the production native hook guard in the userspace-only manual API control."""
import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import restricted_hook as hooks


def main(expected, state_path, log):
    fd = None
    failed = True
    try:
        record, payload = hooks.collect(sys.stdin.buffer.read(hooks.probe.MAX_INPUT + 1), time.monotonic_ns())
        fd, state = hooks.locked_state(state_path)
        guard = hooks.advance(record, payload, state)
        if expected != record["event"]:
            guard["violations"].append("hook_event_mismatch")
        failed = bool(state.get("manual_failed") or guard["violations"] or guard["decision"] == "deny")
        state["manual_failed"] = failed
        if expected == "PreToolUse" and failed:
            guard["decision"] = "deny"
        data = json.dumps(state, sort_keys=True).encode()
        os.lseek(fd, 0, os.SEEK_SET)
        if os.write(fd, data) != len(data):
            raise OSError("short guard state write")
        os.ftruncate(fd, len(data))
        hooks.probe.append_record(log, record)
    except (OSError, ValueError, KeyError, TypeError):
        failed = True
    finally:
        if fd is not None:
            os.close(fd)
    if expected == "PreToolUse" and failed:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": expected, "permissionDecision": "deny",
                         "permissionDecisionReason": "The manual fixture guard rejected this tool."}}))
        return 0
    if expected == "Stop" and not failed:
        print("{}")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
