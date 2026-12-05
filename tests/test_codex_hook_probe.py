"""Probe privacy/protocol tests use fixtures, not real Codex/API invocations."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/codex_hook_probe.py"
spec = importlib.util.spec_from_file_location("codex_hook_probe", SCRIPT)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


def payload(event="PreModelRequest"):
    return {"hook_event_name": event, "session_id": "session-1", "turn_id": "turn-1",
            "agent_id": None, "model": "test-model"}


def fixture(event="PreModelRequest"):
    return {"valid_json": True, "event": event, "entry_ns": time.monotonic_ns(),
            "request_key": probe.request_key(payload(event)),
            "ancestors": [{"pid": 300, "uid": os.geteuid(), "exe": "python3"},
                          {"pid": 200, "uid": os.geteuid(), "exe": "codex"},
                          {"pid": 100, "uid": os.geteuid(), "exe": "codex"}]}


class ProbeTests(unittest.TestCase):
    def test_private_values_never_appear_in_metadata(self):
        data = payload("PostModelRequest")
        secret = "PRIVATE_CONTENT_72694 not an identifier"
        data.update(prompt=secret, response=secret, error=secret,
                    transcript_path=secret, tool_input={"command": secret},
                    last_assistant_message=secret, status="completed")
        row = probe.collect_metadata(json.dumps(data).encode(), time.monotonic_ns())
        self.assertNotIn(secret, json.dumps(row))
        self.assertTrue(row["error_present"])
        self.assertEqual(row["status"], "completed")
        self.assertNotIn("prompt", row)
        self.assertIn("prompt", row["input_fields"])
        self.assertLessEqual(row["entry_ns"], row["parsed_ns"])
        self.assertLessEqual(row["parsed_ns"], row["write_ns"])

    def test_invalid_and_oversized_input_are_not_echoed(self):
        for raw in (b"private malformed json", b"[]", b"x" * (probe.MAX_INPUT + 1)):
            with self.subTest(size=len(raw)):
                row = probe.collect_metadata(raw, time.monotonic_ns())
                self.assertFalse(row["valid_json"])
                self.assertEqual(row["event"], "UNEXPECTED")
                self.assertNotIn("private", json.dumps(row))

    def test_unsupported_event_cannot_publish(self):
        data = payload("UserPromptSubmit")
        row = probe.collect_metadata(json.dumps(data).encode(), time.monotonic_ns())
        self.assertEqual(row["event"], "UNEXPECTED")
        self.assertEqual(probe.bridge_event(row, "/unused"), {"status": "identity_error"})
        data["hook_event_name"] = {"unexpected": "object"}
        row = probe.collect_metadata(json.dumps(data).encode(), time.monotonic_ns())
        self.assertEqual(row["event"], "UNEXPECTED")

    def test_logical_key_excludes_request_contents(self):
        first = payload()
        second = {**first, "prompt": "not part of key", "error": "also excluded"}
        self.assertEqual(probe.request_key(first), probe.request_key(second))
        canonical = json.dumps(["session-1", "turn-1", None], separators=(",", ":")).encode()
        self.assertEqual(probe.request_key(first), hashlib.sha256(canonical).hexdigest())
        self.assertIsNone(probe.request_key({"session_id": "s"}))

    def test_expected_target_selects_verified_outer_codex(self):
        row = fixture()
        self.assertEqual(probe.bridge_identity(row)[1], 200)
        self.assertEqual(probe.bridge_identity(row, "100")[1], 100)
        for expected in ("999", "300", "0", "-1", "100 "):
            with self.subTest(expected=expected), self.assertRaises(ValueError):
                probe.bridge_identity(row, expected)
        row["ancestors"][2]["uid"] = os.geteuid() + 1
        with self.assertRaises(ValueError):
            probe.bridge_identity(row, "100")

    def test_parent_walk_preserves_lifetime_and_nearest_identity(self):
        table = {300: {"pid": 300, "ppid": 200, "uid": os.geteuid(), "exe": "python3", "start_ticks": 30},
                 200: {"pid": 200, "ppid": 100, "uid": os.geteuid(), "exe": "codex", "start_ticks": 20},
                 100: {"pid": 100, "ppid": 0, "uid": os.geteuid(), "exe": "codex", "start_ticks": 10}}
        with patch.object(probe.os, "getpid", return_value=300), \
             patch.object(probe, "process_metadata", side_effect=lambda pid: table[pid]):
            row = probe.collect_metadata(json.dumps(payload()).encode(), time.monotonic_ns())
        self.assertEqual(row["nearest_codex_ancestor"]["pid"], 200)
        self.assertEqual(row["ancestors"][-1]["start_ticks"], 10)
        self.assertEqual(probe.bridge_identity(row, "100")[1], 100)

    def test_reply_parser_requires_exact_safe_ordered_integers(self):
        self.assertEqual(probe.parse_bridge_reply(b"OK 7 100 101", 102),
                         {"window_id": 7, "published_ns": 100, "committed_ns": 101})
        for reply in (b"ERR private server error", b"OK 0 100 101", b"OK 7 101 100",
                      b"OK 7 100 103", b"OK 7 100 101 extra", b"OK -7 100 101", b"\xff"):
            with self.subTest(reply=reply), self.assertRaises(ValueError):
                probe.parse_bridge_reply(reply, 102)

    def test_bridge_sends_only_pid_key_and_timestamp(self):
        row, received = fixture(), []
        with tempfile.TemporaryDirectory(prefix="probe-test-") as directory:
            server_path = str(Path(directory) / "server.sock")
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as server:
                try:
                    server.bind(server_path)
                except PermissionError:
                    self.skipTest("sandbox prohibits AF_UNIX bind; run this integration test on the host")
                server.settimeout(2)

                def respond():
                    data, address = server.recvfrom(256)
                    received.append(data.decode())
                    stamp = time.monotonic_ns()
                    server.sendto(f"OK 7 {stamp} {stamp}".encode(), address)

                thread = threading.Thread(target=respond)
                thread.start()
                result = probe.bridge_event(row, server_path, "100")
                thread.join(2)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["target_pid"], 100)
        self.assertEqual(received, [f"BEGIN 100 {row['request_key']} {row['entry_ns']}"])
        self.assertLessEqual(result["send_ns"], result["ack_ns"])

    def test_unavailable_bridge_does_not_log_raw_failure(self):
        result = probe.bridge_event(fixture(), "/no-such-private-server-73842")
        self.assertEqual(result["status"], "socket_error")
        self.assertNotIn("private-server", json.dumps(result))

    def test_policy_wire_uses_authenticated_target_and_fixed_boundary(self):
        row = fixture("PostToolUse")
        with patch.object(probe.socket, "socket") as sock:
            peer = sock.return_value.__enter__.return_value
            def reply(_):
                stamp = time.monotonic_ns()
                return f"OK 2 {stamp} {stamp}".encode(), [], 0, None
            peer.recvmsg.side_effect = reply
            result = probe.bridge_policy(row, "/fixture", "tool_ok", row["request_key"], "100")
            wire = f"POLICY 100 {row['request_key']} {row['entry_ns']} tool_ok"
            peer.send.assert_called_once_with(wire.encode())
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["sequence"], 2)
        self.assertNotIn("window_id", result)
        for boundary, key, target in (("tool_ok data", row["request_key"], "100"),
                ("tool_ok", "sensitive data", "100"), ("model_ok", row["request_key"], "100"),
                ("abandon", row["request_key"], "999")):
            with self.subTest(boundary=boundary, target=target), patch.object(probe.socket, "socket") as sock:
                self.assertEqual(probe.bridge_policy(row, "/fixture", boundary, key, target),
                                 {"status": "identity_error"})
                sock.assert_not_called()

    def test_policy_rejects_stale_or_malformed_controller_ack(self):
        row = fixture("Stop")
        for reply in (b"OK 1 1 2", b"ERR policy conflict", b"OK 0 1 2"):
            with self.subTest(reply=reply), patch.object(probe.socket, "socket") as sock:
                peer = sock.return_value.__enter__.return_value
                peer.recvmsg.return_value = (reply, [], 0, None)
                result = probe.bridge_policy(row, "/fixture", "stop", row["request_key"], "100")
                self.assertEqual(result["status"], "invalid_reply")

    def test_typed_phase_is_a_closed_begin_only_wire_field(self):
        for event, phase in (("PreModelRequest", "model"), ("PreModelRequest", "tool"),
                             ("PreModelRequest", "continuation"), ("PreModelRequest", "overlap"),
                             ("PostModelRequest", "model"), ("PreModelRequest", "model extra")):
            row = dict(fixture(event), wire_phase=phase)
            with self.subTest(event=event, phase=phase), patch.object(probe.socket, "socket") as sock:
                connection = sock.return_value.__enter__.return_value
                connection.recvmsg.return_value = (b"OK 1 1 2", [], 0, None)
                result = probe.bridge_event(row, "/fixture", "100")
                if event == "PreModelRequest" and phase in ("model", "tool", "continuation"):
                    wire = f"BEGIN 100 {row['request_key']} {row['entry_ns']} {phase}"
                    connection.send.assert_called_once_with(wire.encode())
                    self.assertEqual(result["status"], "ok")
                else:
                    sock.assert_not_called()
                    self.assertEqual(result, {"status": "identity_error"})

    def test_append_refuses_symlink(self):
        with tempfile.TemporaryDirectory(prefix="probe-test-") as directory:
            target = Path(directory) / "target"
            target.write_text("keep")
            link = Path(directory) / "link"
            link.symlink_to(target)
            with self.assertRaises(OSError):
                probe.append_record(link, {"safe": "metadata"})
            self.assertEqual(target.read_text(), "keep")

    def test_main_rejects_malformed_input_silently_and_logs_metadata(self):
        with tempfile.TemporaryDirectory(prefix="probe-test-") as directory:
            output = Path(directory) / "log"
            run = subprocess.run([sys.executable, str(SCRIPT), "--output", str(output)],
                                 input="PRIVATE malformed", text=True, capture_output=True)
            self.assertEqual(run.returncode, 1)
            self.assertEqual(run.stdout, "")
            self.assertNotIn("PRIVATE", output.read_text() + run.stderr)
            self.assertFalse(json.loads(output.read_text())["valid_json"])


if __name__ == "__main__":
    unittest.main()
