import io
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_client import EvaluationPlacement
import benchmark_native_session as native
import benchmark_trial as trial
import restricted_hook


class EvaluationClientTests(unittest.TestCase):
    def test_placement_requires_connected_packet_channel_canonical_mask_and_matching_hook_socket(self):
        channel, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        with channel, peer:
            fd = channel.fileno()
            for mode, cpus, sock in (("B1", (4, 2), None), ("B1", (2, 2), None),
                                     ("B1", (2,), "/runtime.sock"), ("B3", (2,), None)):
                with self.subTest(mode=mode, cpus=cpus, socket=sock), self.assertRaises(ValueError):
                    EvaluationPlacement(fd, mode, cpus, sock)

    def test_actual_connected_socket_kind_and_runtime_path(self):
        with tempfile.TemporaryDirectory() as root:
            runtime = Path(root) / "runtime.sock"
            runtime.touch()
            channel, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            with channel, peer:
                fd = channel.fileno()
                try:
                    channel.getsockopt(socket.SOL_SOCKET, socket.SO_DOMAIN)
                except PermissionError:
                    self.skipTest("host socket inspection restricted by test runner")
                self.assertEqual(EvaluationPlacement(fd, "B1", (2, 4)).scheduling_class, 0)
                with self.assertRaises(ValueError):
                    EvaluationPlacement(fd, "B2", (2,), str(runtime))
                with patch.object(Path, "is_socket", return_value=True):
                    for mode in ("B2", "B3"):
                        placement = EvaluationPlacement(fd, mode, (2, 4), str(runtime))
                        self.assertEqual(placement.scheduling_class, 7)
            stream, remote = socket.socketpair()
            with stream, remote, self.assertRaises(ValueError):
                EvaluationPlacement(stream.fileno(), "B1", (2,))

    def test_native_cli_uses_root_child_lifetime_and_preserves_actual_hook_enrollment(self):
        actual_start = time.monotonic_ns() - 9_000_000_000
        actual_finish = actual_start + 2_000_000_000
        with tempfile.TemporaryDirectory() as tmp:
            for mask, policy, expected in (([2, 4], 7, True), ([2], 7, False), ([2, 4], 0, False)):
                with self.subTest(mask=mask, policy=policy):
                    run = Path(tmp)
                    (run / "hooks.jsonl").write_text(json.dumps({
                        "event": "Stop", "nearest_codex_ancestor": {"pid": 8123}, "uid": os.getuid(),
                        "euid": os.getuid(), "affinity": mask, "policy": policy}) + "\n")
                    process = SimpleNamespace(pid=8123, stdout=io.BytesIO(b'{"type":"turn.completed"}\n'),
                                              poll=lambda: 0, returncode=0,
                                              started_ns=actual_start, finished_ns=actual_finish)
                    def launch(fd, command, env, prompt):
                        self.assertEqual((fd, command, env, prompt.read()), (77, ["codex"], {}, b"fixed prompt"))
                        return process
                    remote = SimpleNamespace(remote_launch=launch)
                    with patch.dict(sys.modules, benchmark_e2e_launch=remote), patch.object(native, "stop_group"), \
                            patch("benchmark_native_actions.validate_actions", return_value=[]), \
                            patch.object(native, "summarize_native", return_value={}), \
                            patch.object(native.subprocess, "Popen", side_effect=AssertionError("local launch")):
                        receipt = native.execute(command=["codex"], workspace=run, prompt="fixed prompt",
                                                 run_dir=run, env={}, restrict=None, timeout=30,
                                                 environment={"cpu": 2, "affinity": [2, 4], "policy": 7},
                                                 evaluation_fd=77)
                    self.assertEqual((receipt["started_ns"], receipt["finished_ns"]), (actual_start, actual_finish))
                    self.assertEqual(receipt["ok"], expected)

    def test_scheduler_boundaries_run_under_existing_guard_and_failures_fail_the_original_hook(self):
        for custom in (False, True):
            with self.subTest(custom=custom), tempfile.TemporaryDirectory() as tmp:
                run = Path(tmp)
                state = restricted_hook.initial_state()
                if custom:
                    state["evaluation_runtime_socket"] = "/trusted/runtime.sock"
                (run / "guard-state.json").write_text(json.dumps(state))
                row = {"event": "PreModelRequest", "valid_json": True, "request_key": "a" * 64,
                       "nearest_codex_ancestor": {"pid": 123}}
                def reject_marker(record, current, socket_path):
                    self.assertEqual(socket_path, "/trusted/runtime.sock")
                    self.assertEqual(current["model_starts"], 1)
                    record["guard"]["violations"].append("policy_bridge_failed")
                with patch.object(native.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(b"{}"))), \
                        patch.object(native.hooks, "collect", return_value=(row, {})), \
                        patch.object(native, "sample_tree", return_value={}), \
                        patch("benchmark_e2e_policy.publish_hook", side_effect=reject_marker) as bridge:
                    code = native.native_hook("PreModelRequest", run)
                self.assertEqual(bridge.called, custom)
                self.assertEqual(code, int(custom))
                self.assertEqual((run / "measurement-error").exists(), custom)
                self.assertEqual(json.loads((run / "guard-state.json").read_text())["failed"], custom)

    def test_measure_cli_rejects_custom_gate_on_a_nonfrozen_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = trial.parser().parse_args(["measure", "--workspace", tmp, "--prompt-file", tmp, "--codex",
                sys.executable, "--run-dir", tmp, "--cpu", "2", "--endpoint", "http://127.0.0.1:1000",
                "--evaluation-fd", "10", "--evaluation-policy", "B1", "--evaluation-cpus", "2,4"])
            with patch("benchmark_client.run_client", new=Mock()) as launch, self.assertRaises(ValueError):
                trial.measure(args)
            launch.assert_not_called()

    def test_error_events_remain_native_failures_and_do_not_disclose_provider_text(self):
        for event, cause in (("error", "error_event"), ("turn.failed", "turn_failed")):
            with self.subTest(event=event), tempfile.TemporaryDirectory() as tmp:
                run = Path(tmp)
                private = {"type": event, "message": "private provider message"}
                totals = {"turn.completed": 0, "turn.failed": 0}
                native.observe_output(io.BytesIO(json.dumps(private).encode() + b"\n"), run, run, 123, totals)
                self.assertEqual((run / "measurement-error").read_text(), "native_cli_failed")
                detail = json.loads((run / "native-observation.json").read_text())
                self.assertEqual(detail, {"site": "cli_event", "cause": cause})
                self.assertFalse((run / "native-tools.jsonl").exists())

    def test_observer_decode_and_cpu_failures_keep_distinct_screened_diagnostics(self):
        start = b'{"type":"item.started","item":{"type":"file_change","id":"item_1","status":"in_progress"}}\n'
        for packet, site, cause in ((b'invalid JSON\n', "cli_decode", "invalid_json"),
                                    (start, "cli_sample", "process_gone")):
            with self.subTest(site=site), tempfile.TemporaryDirectory() as tmp:
                run = Path(tmp)
                with patch.object(native, "sample_tree", side_effect=ProcessLookupError("private process details")):
                    native.observe_output(io.BytesIO(packet), run, run, 123, {})
                self.assertEqual((run / "measurement-error").read_text(), "native_observation_failed")
                detail = json.loads((run / "native-observation.json").read_text())
                self.assertEqual(detail, {"site": site, "cause": cause})
                summary = trial.client_summary({"ok": False, "error": "native_observation_failed",
                                                "observation_diagnostic": detail})
                self.assertEqual(summary["observation_diagnostic"], detail)

    def test_only_evaluation_preserves_cli_action_on_unstable_subtree(self):
        packet = b'{"type":"item.started","item":{"type":"file_change","id":"item_1","status":"in_progress"}}\n'
        for evaluation in (True, False):
            with self.subTest(evaluation=evaluation), tempfile.TemporaryDirectory() as tmp:
                run = Path(tmp)
                with patch.object(native, "sample_tree", side_effect=native.UnstableNativeTree()):
                    native.observe_output(io.BytesIO(packet), run, run, os.getpid(), {}, evaluation=evaluation)
                if evaluation:
                    row = json.loads((run / "native-tools.jsonl").read_text())
                    self.assertEqual((row["event"], row["item_id"]), ("item.started", "item_1"))
                    self.assertEqual(row["native_cpu"]["root_pid"], os.getpid())
                    self.assertEqual(row["native_cpu"]["unavailable"], "unstable_tree")
                    self.assertNotIn("cpu_ns", row["native_cpu"])
                    self.assertFalse((run / "measurement-error").exists())
                else:
                    self.assertEqual((run / "measurement-error").read_text(), "native_observation_failed")

    def test_failed_model_hook_and_terminal_event_remain_a_failed_trial(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            (run / "hooks.jsonl").write_text('{"event":"PostModelRequest","status":"failed"}\n')
            stamp = time.monotonic_ns() - 10_000
            proc = SimpleNamespace(pid=8123, stdout=io.BytesIO(b'{"type":"turn.failed","error":{}}\n'),
                                   poll=lambda: 0, returncode=1, started_ns=stamp, finished_ns=stamp + 1)
            remote = SimpleNamespace(remote_launch=lambda *_: proc)
            with patch.dict(sys.modules, benchmark_e2e_launch=remote), patch.object(native, "stop_group"):
                result = native.execute(command=["codex"], workspace=run, prompt="fixed", run_dir=run,
                                        env={}, restrict=None, timeout=30, environment={"cpu": 2, "policy": 0},
                                        evaluation_fd=77)
            self.assertIs(result["ok"], False)
            self.assertEqual(result["error"], "native_model_request_failed")
            summary = trial.client_summary(result)
            self.assertIs(summary["ok"], False)
            self.assertEqual(summary["reason"], "native_model_request_failed")
            self.assertEqual(summary["observation_diagnostic"], {"site": "cli_event", "cause": "turn_failed"})


if __name__ == "__main__":
    unittest.main()
