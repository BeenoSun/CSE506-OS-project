#!/usr/bin/env python3
"""Record allowlisted metadata from real Codex lifecycle hook invocations.

The hook reads one JSON object on stdin but never writes its raw input, prompt,
tool data, response, error message, transcript path or environment. It neither
returns hook decisions nor deliberately sleeps. The optional controller bridge
has a one-second deadline. No API request is made by this script.

Use synchronous PreModelRequest/PostModelRequest handlers with a short timeout.
The timestamps describe this helper's execution, not network arrival or a Codex
executor thread's first wakeup. Ancestors establish process ancestry only.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import sys
import tempfile
import time

MAX_INPUT = 1 << 20
SAFE_TOKEN = re.compile(r"[A-Za-z0-9_.:/-]{1,128}\Z")
SAFE_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}\Z")
EVENTS = {"PreModelRequest", "PostModelRequest"}
WINDOW_PHASES = ("model", "tool", "continuation")
POLICY_EVENTS = {"pre_model": "PreModelRequest", "pre_tool": "PreToolUse",
                 "model_ok": "PostModelRequest", "tool_ok": "PostToolUse", "stop": "Stop"}


def identifier(value):
    """Keep ordinary opaque identifiers; hash unexpected/freeform strings."""
    if not isinstance(value, str):
        return None
    if SAFE_TOKEN.fullmatch(value):
        return value
    return "sha256:" + hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()


def request_key(payload):
    """Hash logical identifiers, never request/response contents.

    Retries within one logical turn can share this key. The controller assigns
    its own window ID to distinguish actual PreModelRequest invocations.
    """
    values = [payload.get("session_id"), payload.get("turn_id"), payload.get("agent_id")]
    if not all(isinstance(v, str) and v for v in values[:2]):
        return None
    if values[2] is not None and not isinstance(values[2], str):
        return None
    canonical = json.dumps(values, separators=(",", ":"), ensure_ascii=True).encode()
    return hashlib.sha256(canonical).hexdigest()


def process_metadata(pid):
    try:
        text = Path(f"/proc/{pid}/stat").read_text()
        fields = text.rsplit(")", 1)[1].split()
        executable = Path(os.readlink(f"/proc/{pid}/exe")).name
        return {"pid": pid, "ppid": int(fields[1]), "start_ticks": int(fields[19]),
                "exe": identifier(executable), "uid": Path(f"/proc/{pid}").stat().st_uid}
    except (OSError, ValueError, IndexError):
        return {"pid": pid, "unavailable": True}


def collect_metadata(raw, entry_ns):
    valid = False
    payload = {}
    if len(raw) <= MAX_INPUT:
        try:
            candidate = json.loads(raw)
            if isinstance(candidate, dict):
                valid, payload = True, candidate
        except (ValueError, UnicodeError):
            pass
    event = payload.get("hook_event_name")
    record = {"type": "codex_hook", "schema_version": 1,
              "synthetic": False, "entry_ns": entry_ns,
              "parsed_ns": time.monotonic_ns(), "pid": os.getpid(),
              "ppid": os.getppid(), "uid": os.getuid(), "euid": os.geteuid(),
              "event": event if isinstance(event, str) and event in EVENTS else "UNEXPECTED",
              "valid_json": valid, "input_too_large": len(raw) > MAX_INPUT,
              "input_fields": sorted(k for k in payload if SAFE_KEY.fullmatch(k))}
    record["request_key"] = request_key(payload)
    for key in ("session_id", "turn_id", "agent_id", "agent_type", "model"):
        if key in payload:
            record[key] = identifier(payload[key])
    if event == "PostModelRequest":
        value = payload.get("status")
        record["status"] = value if value in ("completed", "failed", "cancelled") else "unknown"
        record["error_present"] = payload.get("error") is not None
        # Token counts are intentionally omitted along with all raw output.
    ancestors, seen, current = [], set(), os.getpid()
    for _ in range(16):
        if current <= 0 or current in seen:
            break
        seen.add(current)
        ancestor = process_metadata(current)
        ancestors.append(ancestor)
        if ancestor.get("unavailable"):
            break
        current = ancestor["ppid"]
    record["ancestors"] = ancestors
    codex = next((p for p in ancestors[1:] if p.get("exe") == "codex"), None)
    record["nearest_codex_ancestor"] = codex
    record["write_ns"] = time.monotonic_ns()
    return record


def bridge_target(record, expected_tgid=None):
    """Select an observed Codex ancestor, not an arbitrary supplied PID.

    A Codex helper can share the executable name. A known launch PID, when
    supplied, wins over the nearest Codex ancestor but must occur in the chain.
    """
    candidates = [p for p in record.get("ancestors", [])[1:]
                  if p.get("exe") == "codex" and p.get("uid") == os.geteuid()]
    if expected_tgid is not None:
        if not isinstance(expected_tgid, str) or not re.fullmatch(r"[1-9][0-9]*", expected_tgid):
            raise ValueError("invalid expected identity")
        expected = int(expected_tgid)
        candidates = [p for p in candidates if p.get("pid") == expected]
    if not candidates:
        raise ValueError("no verified Codex ancestor")
    pid = candidates[0].get("pid")
    if type(pid) is not int or pid <= 0:
        raise ValueError("invalid ancestor identity")
    return pid


def bridge_identity(record, expected_tgid=None):
    if not record.get("valid_json") or record.get("event") not in EVENTS:
        raise ValueError("invalid event identity")
    key = record.get("request_key")
    if not isinstance(key, str) or re.fullmatch(r"[0-9a-f]{64}", key) is None:
        raise ValueError("missing logical identity")
    pid = bridge_target(record, expected_tgid)
    action = "BEGIN" if record["event"] == "PreModelRequest" else "END"
    return action, pid, key


def parse_bridge_reply(reply, ack_ns):
    try:
        text = reply.decode("ascii")
    except UnicodeError as exc:
        raise ValueError("invalid reply") from exc
    match = re.fullmatch(r"OK ([0-9]+) ([0-9]+) ([0-9]+)", text)
    if not match:
        raise ValueError("invalid reply")
    window_id, published, committed = map(int, match.groups())
    if not (0 < window_id < 1 << 64 and 0 < published <= committed <= ack_ns < 1 << 64):
        raise ValueError("invalid reply ordering")
    return {"window_id": window_id, "published_ns": published, "committed_ns": committed}


def bridge_event(record, server, expected_tgid=None):
    result = {"status": "identity_error"}
    try:
        action, pid, key = bridge_identity(record, expected_tgid)
    except ValueError:
        return result
    marker = f"{action} {pid} {key} {record['entry_ns']}"
    if "wire_phase" in record:
        phase = record["wire_phase"]
        if action != "BEGIN" or phase not in WINDOW_PHASES:
            return result
        marker += f" {phase}"
    return send_marker(server, marker, {"action": action, "target_pid": pid, "request_key": key})


def bridge_policy(record, server, boundary, key, expected_tgid=None):
    result = {"status": "identity_error"}
    if boundary != "abandon" and (boundary not in POLICY_EVENTS or
            not record.get("valid_json") or record.get("event") != POLICY_EVENTS[boundary]):
        return result
    if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{64}", key):
        return result
    try:
        pid = bridge_target(record, expected_tgid)
    except ValueError:
        return result
    entry = record.get("entry_ns")
    if type(entry) is not int or not 0 < entry < 1 << 64:
        return result
    marker = f"POLICY {pid} {key} {entry} {boundary}"
    result = send_marker(server, marker, {"action": "POLICY", "target_pid": pid,
                                          "request_key": key, "boundary": boundary})
    if result["status"] == "ok":
        result["sequence"] = result.pop("window_id")
        if not entry <= result["send_ns"] <= result["published_ns"]:
            result["status"] = "invalid_reply"
    return result


def send_marker(server, marker, result):
    deadline = time.monotonic() + 1.0
    try:
        with tempfile.TemporaryDirectory(prefix="cse506-hook-") as directory:
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as connection:
                connection.bind(str(Path(directory) / "reply.sock"))
                connection.settimeout(max(0.001, deadline - time.monotonic()))
                connection.connect(server)
                result["send_ns"] = time.monotonic_ns()
                connection.send(marker.encode("ascii"))
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                connection.settimeout(remaining)
                reply, _, flags, _ = connection.recvmsg(256)
                result["ack_ns"] = time.monotonic_ns()
                if flags & socket.MSG_TRUNC:
                    raise ValueError("truncated reply")
                result.update(parse_bridge_reply(reply, result["ack_ns"]))
                result["status"] = "ok"
    except TimeoutError:
        result["status"] = "timeout"
    except OSError:
        result["status"] = "socket_error"
    except ValueError:
        result["status"] = "invalid_reply"
    return result


def append_record(path, record):
    data = (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode()
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
            raise OSError("invalid log destination")
        if os.write(fd, data) != len(data):
            raise OSError("short metadata write")
    finally:
        os.close(fd)


def main():
    entry_ns = time.monotonic_ns()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default=os.environ.get("CSE506_PROBE_LOG"))
    parser.add_argument("--socket", help="optional authenticated local controller bridge")
    args = parser.parse_args()
    if not args.output:
        parser.error("--output or CSE506_PROBE_LOG is required")
    try:
        raw = sys.stdin.buffer.read(MAX_INPUT + 1)
        record = collect_metadata(raw, entry_ns)
        if args.socket:
            record["bridge"] = bridge_event(record, args.socket, os.environ.get("CSE506_EXPECTED_TGID"))
        record["write_ns"] = time.monotonic_ns()
        append_record(args.output, record)
        valid = record["valid_json"] and record["event"] != "UNEXPECTED"
        if args.socket:
            valid = valid and record["bridge"]["status"] == "ok"
        return 0 if valid else 1
    except Exception:
        # Never echo input, exception details, paths or authentication data.
        print("Codex hook metadata probe failed", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
