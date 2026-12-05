import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import restricted_hook as hook


class RestrictedHookTests(unittest.TestCase):
    def record(self, event, tool_id="tool1", command="make -j8", name="Bash"):
        payload = {"hook_event_name": event, "session_id": "session", "turn_id": "turn",
                   "tool_use_id": tool_id, "tool_name": name,
                   "tool_input": {"command": command}}
        if event == "PostModelRequest":
            payload["status"] = "completed"
        if event == "PostToolUse":
            payload["tool_response"] = {"output": "PRIVATE RAW TOOL OUTPUT"}
        return hook.collect(json.dumps(payload).encode(), 1)

    def fake_bridge(self, record, server, expected):
        del server, expected
        self.window += int(record["event"] == "PreModelRequest")
        return {"status": "ok", "action": "BEGIN" if record["event"] == "PreModelRequest" else "END",
                "window_id": self.window, "request_key": record["request_key"], "target_pid": 99,
                "send_ns": 2, "published_ns": 3, "committed_ns": 4, "ack_ns": 5}

    def setUp(self):
        self.window = 0

    def step(self, state, event, **kwargs):
        record, payload = self.record(event, **kwargs)
        hook.advance(record, payload, state)
        if record["guard"]["decision"] != "deny":
            hook.change_phase(record, state, "unused", self.fake_bridge)
        return record

    def test_realistic_sequential_model_tool_model_cycle(self):
        state = hook.initial_state()
        pre = self.step(state, "PreModelRequest")
        self.assertEqual(pre["bridges"][0]["phase"], "model")
        self.step(state, "PostModelRequest")
        self.assertIsNone(state["phase"])
        pre = self.step(state, "PreToolUse")
        self.assertEqual(pre["guard"]["decision"], "allow")
        self.assertEqual(state["phase"], "tool")
        post = self.step(state, "PostToolUse")
        self.assertEqual([(b["action"], b["phase"]) for b in post["bridges"]],
                         [("END", "tool"), ("BEGIN", "continuation")])
        pre = self.step(state, "PreModelRequest")
        self.assertEqual([(b["action"], b["phase"]) for b in pre["bridges"]],
                         [("END", "continuation"), ("BEGIN", "model")])
        self.step(state, "PostModelRequest")
        stop = self.step(state, "Stop")
        self.assertEqual(stop["guard"]["violations"], [])
        self.assertEqual(hook.activity(state), {"model_active": 0, "tool_active": 0,
            "model_starts": 2, "tool_starts": 1, "max_models": 1, "max_tools": 1, "phase": None})

    def test_overlapping_tools_denied_without_changing_state(self):
        state = hook.initial_state()
        self.step(state, "PreToolUse")
        before = copy.deepcopy(state)
        denied = self.step(state, "PreToolUse", tool_id="tool2")
        self.assertEqual(denied["guard"]["reason"], "overlapping_tools")
        self.assertEqual(denied["guard"]["decision"], "deny")
        self.assertEqual(state, before)
        self.assertEqual(denied["guard"]["violations"], [])

    def test_model_tool_overlap_observed_without_false_violation(self):
        state = hook.initial_state()
        self.step(state, "PreModelRequest")
        tool = self.step(state, "PreToolUse")
        self.assertEqual(tool["guard"]["violations"], [])
        self.assertTrue(tool["guard"]["phase_overlap"])
        self.assertEqual(state["phase"], "overlap")
        self.step(state, "PostModelRequest")
        self.assertEqual(state["phase"], "tool")
        self.step(state, "PostToolUse")
        self.assertEqual(state["phase"], "continuation")
        stop = self.step(state, "Stop")
        self.assertEqual([(b["action"], b["phase"]) for b in stop["bridges"]], [("END", "continuation")])

    def test_live_opt_in_tags_only_unambiguous_begin_markers(self):
        events = ("PreModelRequest", "PreToolUse", "PostModelRequest", "PostToolUse", "Stop")
        for enabled in (False, True):
            state, markers = hook.initial_state(), []
            def observe(record, server, expected):
                markers.append(record.get("wire_phase"))
                return self.fake_bridge(record, server, expected)
            for event in events:
                record, payload = self.record(event)
                hook.advance(record, payload, state)
                hook.change_phase(record, state, "unused", observe, classify_wakes=enabled)
            expected = ["model", None, None, None, "tool", None, "continuation", None]
            self.assertEqual(markers, expected if enabled else [None] * len(expected))

    def test_policy_boundaries_precede_windows_even_on_denied_and_terminal_hooks(self):
        state, calls = hook.initial_state(), []
        args = SimpleNamespace(process_policy=True, classify_wakes=True, socket="unused")
        def send(record, server, boundary, key, expected):
            calls.append(boundary)
            self.assertEqual(key, record.get("tool_key", record["request_key"]))
            return {"status": "ok", "sequence": state.get("policy_sequence", 0) + 1}
        def window(record, server, expected):
            calls.append("BEGIN" if record["event"] == "PreModelRequest" else "END")
            return self.fake_bridge(record, server, expected)
        original = hook.change_phase
        def windows(record, state, server, **kwargs):
            return original(record, state, server, window, **kwargs)
        with patch.object(hook.probe, "bridge_policy", side_effect=send), \
             patch.object(hook, "change_phase", side_effect=windows):
            for event, name in (("PreModelRequest", "Bash"), ("PostModelRequest", "Bash"),
                                ("PreToolUse", "mcp__blocked"), ("PreToolUse", "Bash"),
                                ("PostToolUse", "Bash"), ("PreModelRequest", "Bash"),
                                ("PostModelRequest", "Bash"), ("Stop", "Bash")):
                record, payload = self.record(event, name=name)
                hook.observe(record, payload, state, args)
                self.assertIn("policy_bridge", record)
            self.assertEqual(calls, ["pre_model", "BEGIN", "model_ok", "END", "abandon",
                "pre_tool", "BEGIN", "tool_ok", "END", "BEGIN", "pre_model", "END",
                "BEGIN", "model_ok", "END", "stop"])
            self.assertEqual(state["policy_sequence"], 8)
            args.process_policy = False
            calls.clear()
            record, payload = self.record("Stop")
            hook.observe(record, payload, state, args)
            self.assertNotIn("policy_bridge", record)
            self.assertEqual(calls, [])

    def test_policy_abandons_failed_unmatched_interleaved_and_invalid_inputs(self):
        state, boundaries = hook.initial_state(), []
        def send(record, server, boundary, key, expected):
            boundaries.append(boundary)
            self.assertRegex(key, r"^[a-f0-9]{64}$")
            return {"status": "ok", "sequence": len(boundaries)}
        with patch.object(hook.probe, "bridge_policy", side_effect=send):
            for event, status in (("PostModelRequest", "completed"), ("PreModelRequest", None),
                    ("PostModelRequest", "failed"), ("PreToolUse", None), ("PreModelRequest", None),
                    ("PostModelRequest", "completed"), ("PostToolUse", None), ("PreToolUse", None),
                    ("PostToolUse", "missing output"), ("PreModelRequest", None),
                    ("PostModelRequest", "completed with error")):
                record, payload = self.record(event)
                if status == "missing output":
                    record["tool_response_present"] = False
                elif status == "completed with error":
                    record["error_present"] = True
                elif status:
                    record["status"] = status
                hook.advance(record, payload, state)
                hook.publish_policy(record, state, "unused")
            for raw in (b"invalid", b'{"hook_event_name": {}}'):
                record, payload = hook.collect(raw, 1)
                hook.advance(record, payload, state)
                hook.publish_policy(record, state, "unused")
        self.assertEqual(boundaries, ["abandon", "pre_model", "abandon", "pre_tool", "abandon",
                         "abandon", "abandon", "pre_tool", "abandon", "pre_model", "abandon",
                         "abandon", "abandon"])

    def test_policy_refuses_gapped_or_duplicate_sequence(self):
        state = hook.initial_state()
        for number, expected in ((1, "ok"), (1, "sequence_error"), (4, "sequence_error")):
            record, payload = self.record("Stop")
            hook.advance(record, payload, state)
            with patch.object(hook.probe, "bridge_policy", return_value={"status": "ok", "sequence": number}):
                hook.publish_policy(record, state, "unused")
            self.assertEqual(record["policy_bridge"]["status"], expected)
            self.assertEqual("policy_bridge_failed" in record["guard"]["violations"], expected != "ok")

    def test_model_overlap_is_detected_but_not_claimed_prevented(self):
        state = hook.initial_state()
        self.step(state, "PreModelRequest")
        overlapping = self.step(state, "PreModelRequest")
        self.assertEqual(overlapping["guard"]["decision"], "observe")
        self.assertIn("overlapping_model_requests", overlapping["guard"]["violations"])
        self.assertEqual(state["max_models"], 2)

    def test_denies_subagents_external_and_unknown_tools(self):
        for tool in ("spawn_agent", "Agent", "mcp__network__fetch", "WebSearch", "unknown"):
            with self.subTest(tool=tool):
                denied = self.step(hook.initial_state(), "PreToolUse", name=tool)
                self.assertEqual(denied["guard"]["decision"], "deny")

    def test_detects_actual_subagent_start_without_claiming_veto(self):
        record = self.step(hook.initial_state(), "SubagentStart")
        self.assertEqual(record["guard"]["decision"], "observe")
        self.assertIn("subagent_started", record["guard"]["violations"])

    def test_obvious_detaches_denied_foreground_parallel_build_allowed(self):
        for command in ("make &", "nohup make", "setsid make", "sleep 1; disown", "tmux new make"):
            with self.subTest(command=command):
                denied = self.step(hook.initial_state(), "PreToolUse", command=command)
                self.assertEqual(denied["guard"]["reason"], "detached_command")
        for command in ("make -j8", "make && make test", "python3 -m unittest", "cat a | sort"):
            with self.subTest(command=command):
                allowed = self.step(hook.initial_state(), "PreToolUse", command=command)
                self.assertEqual(allowed["guard"]["decision"], "allow")

    def test_metadata_retains_hashes_not_tool_contents(self):
        record, _ = self.record("PostToolUse", command="SECRET COMMAND", tool_id="raw-call-id")
        encoded = json.dumps(record)
        self.assertNotIn("SECRET COMMAND", encoded)
        self.assertNotIn("PRIVATE RAW TOOL OUTPUT", encoded)
        self.assertNotIn("raw-call-id", encoded)
        self.assertEqual(record["command_sha256"], hashlib.sha256(b"SECRET COMMAND").hexdigest())
        self.assertEqual(record["tool_use_id"], hook.digest("raw-call-id"))

    def test_missing_identity_and_unmatched_outcomes_rejected(self):
        state = hook.initial_state()
        for event, expected in (("PostToolUse", "unmatched_tool_outcome"),
                                ("PostModelRequest", "unmatched_model_outcome")):
            record = self.step(state, event)
            self.assertIn(expected, record["guard"]["violations"])
        record, payload = hook.collect(b'{"hook_event_name":"PreToolUse"}', 1)
        hook.advance(record, payload, state)
        self.assertEqual(record["guard"]["decision"], "deny")

    def test_bridge_failure_does_not_claim_successful_window(self):
        state = hook.initial_state()
        record, payload = self.record("PreModelRequest")
        hook.advance(record, payload, state)
        hook.change_phase(record, state, "unused", lambda *args: {"status": "timeout"})
        self.assertIsNone(state["phase"])
        self.assertIn("phase_open_failed", record["guard"]["violations"])

    def test_state_file_rejects_symlink_and_is_private(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "state.json"
            fd, state = hook.locked_state(target)
            os.close(fd)
            self.assertEqual(state, hook.initial_state())
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
            link = Path(directory) / "link"
            link.symlink_to(target)
            with self.assertRaises(OSError):
                hook.locked_state(link)


if __name__ == "__main__":
    unittest.main()
