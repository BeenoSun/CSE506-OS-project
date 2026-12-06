"""Real-agent launch profiles and fresh, independently verifiable workspaces."""
import io
import json
import os
from pathlib import Path
import pwd
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import codex_exec_child
from run_restricted_demo import (LOCAL_MODEL_INSTRUCTIONS, command_for, endpoint_model, launch_agent, model_endpoint, provider_arguments,
                                 replay_project_path, replay_workspace, trial_durations, workspace_source_hashes)


class ReplayWorkloadTests(unittest.TestCase):
    def test_local_only_endpoints(self):
        self.assertEqual(model_endpoint("http://127.0.0.1:2345/session_01/v1/"),
                         "http://127.0.0.1:2345/session_01/v1")
        for bad in ("https://127.0.0.1:443/v1", "http://example.org:443/v1",
                    "http://me@127.0.0.1:2345/v1", "http://127.0.0.1:80/v1?token=a",
                    "http://127.0.0.1:80/../v1", "http://127.0.0.1/v1",
                    "http://127.0.0.1:80//v1", "http://127.0.0.1:65000/v1#secret"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                model_endpoint(bad)

    def test_same_cli_profile_with_separate_explicit_capture_auth(self):
        args = ("codex", "/project", "/output/hook", "/private", "/socket", "repair")
        live = command_for(*args, classify_wakes=True, process_policy=True)
        self.assertFalse(any("model_provider" in x for x in live))
        endpoint = "http://127.0.0.1:12345/v1"
        playback = command_for(*args, classify_wakes=True, process_policy=True, endpoint=endpoint)
        record = command_for(*args, classify_wakes=True, process_policy=True, endpoint=endpoint, record=True)
        self.assertEqual(record, [s.replace("requires_openai_auth=false", "requires_openai_auth=true")
                                  for s in playback])
        self.assertIn("features.enable_request_compression=false", playback)
        self.assertIn("model_providers.local_record_replay.supports_websockets=false", playback)
        self.assertIn("gpt-6.2-sol", playback)
        self.assertEqual(playback[-1], "repair")
        for e in ("PreToolUse", "PostToolUse", "PreModelRequest", "PostModelRequest"):
            self.assertTrue(any(f"hooks.{e}=" in a and "--process-policy" in a for a in playback))

    def test_explicit_anonymous_local_model_identity(self):
        for model in ("qwen3-4b-local", "qwen3.5-4b-local", "Qwen/Qwen3-4B"):
            result = provider_arguments("http://127.0.0.1:23456/v1", False, model)
            self.assertEqual(result[:2], ["--model", model])
            self.assertIn("model_providers.local_record_replay.requires_openai_auth=false", result)
        for invalid in ("", "bad model", "--flag", "provider/../../bad", "m" * 97):
            with self.assertRaises(ValueError):
                endpoint_model(invalid)

    def test_compact_instructions_only_for_anonymous_qwen(self):
        endpoint = "http://127.0.0.1:4567/v1"
        instruction = "model_instructions_file=" + json.dumps(str(LOCAL_MODEL_INSTRUCTIONS))
        self.assertTrue(LOCAL_MODEL_INSTRUCTIONS.is_file())
        for model in ("qwen3-4b-local", "qwen3.5-4b-local"):
            self.assertIn(instruction, provider_arguments(endpoint, False, model))
            self.assertNotIn(instruction, provider_arguments(endpoint, True, model))
        self.assertNotIn(instruction, provider_arguments(endpoint, False))

    def test_only_local_qwen_user_prompt_progresses_to_a_real_workspace_write(self):
        account = pwd.getpwuid(os.getuid())
        with tempfile.TemporaryDirectory() as root:
            for i, (model, record, expected) in enumerate((
                    ("qwen3-4b-local", False, True), ("qwen3-4b-local", True, False),
                    ("qwen3.5-4b-local", False, True), ("qwen3.5-4b-local", True, False),
                    ("gpt-6.2-sol", False, False))):
                base = Path(root) / str(i)
                base.mkdir()
                args = SimpleNamespace(output=base / "evidence", cpu=0, task_timeout=180, max_requests=16,
                                       codex="codex", classify_wakes=True, real_policy="refined", wake_paths=True,
                                       endpoint_model=model, model_endpoints=["http://127.0.0.1:23456/v1"],
                                       record_model=record)
                with patch("run_restricted_demo.run_task", return_value={"completed": True}) as task, \
                     patch("run_restricted_demo.run_acceptance", return_value={"ok": True}), \
                     patch("run_restricted_demo.own_tree"), patch("run_restricted_demo.os.chown"):
                    launch_agent(0, "intervals", args, account, {}, base, "/socket", 1234)
                command = task.call_args.kwargs["command_override"]
                self.assertEqual(command[command.index("--model") + 1], model)
                self.assertEqual("supply exactly one argument called `cmd`" in command[-1], expected)
                self.assertEqual("Make the next command write" in command[-1], expected)
                self.assertEqual("cat README.md intervals.py test_intervals.py test_replay_contract.py && python3 -m unittest -v" in command[-1],
                                 expected)
                self.assertIn("do not create subagents", command[-1])

    def test_bounded_local_trial_includes_acceptance_and_cleanup(self):
        for local in (True, False):
            for seconds in (30, 90, 180):
                self.assertEqual(trial_durations(seconds, local), (220, 240))
        self.assertEqual(trial_durations(480, True), (540, 560))
        self.assertEqual(trial_durations(200.1, True), (261, 281))
        for seconds, local in ((480, False), (481, True), (29, True), (float("nan"), True)):
            with self.assertRaises(ValueError):
                trial_durations(seconds, local)

    def test_extended_worker_cli_accepts_full_local_duration_only_on_request(self):
        workers, _ = trial_durations(480, True)
        base = ["child", "--cpu", "0", "--seconds", str(workers), "--background"]
        with patch.object(codex_exec_child.os, "getuid", return_value=1000), \
             patch.object(codex_exec_child.os, "geteuid", return_value=1000), \
             patch.object(codex_exec_child.os, "sched_setaffinity"), \
             patch.object(codex_exec_child.os, "sched_setscheduler"), \
             patch.object(codex_exec_child.time, "monotonic", side_effect=[0, 0, 1000]), \
             patch.object(codex_exec_child, "identity", return_value={}), \
             patch.object(codex_exec_child.signal, "signal"), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            with patch.object(sys, "argv", base), self.assertRaises(SystemExit):
                codex_exec_child.main()
            with patch.object(sys, "argv", [*base, "--local-replay-worker"]):
                self.assertEqual(codex_exec_child.main(), 0)
            with patch.object(sys, "argv", [*base, "--local-replay-worker", "--seconds", "541"]), self.assertRaises(SystemExit):
                codex_exec_child.main()

    @unittest.skipUnless(shutil.which("codex"), "local Codex binary required")
    def test_installed_cli_parses_local_provider(self):
        for record in (False, True):
            cmd = [shutil.which("codex"), "app-server", "--print-startup-config", "--strict-config"]
            profile = provider_arguments("http://127.0.0.1:12345/v1", record)
            # app-server does not accept exec's --model flag.
            cmd.extend(["-c", "model=" + json.dumps(profile[1]), *profile[2:]])
            parsed = subprocess.run(cmd, capture_output=True, timeout=15)
            self.assertEqual(parsed.returncode, 0)

    def test_paths_are_per_workload_and_not_per_trial_position(self):
        self.assertEqual(replay_project_path(1000, "intervals"),
                         Path("/tmp/cse506-model-workload-1000-intervals/project"))
        self.assertNotEqual(replay_project_path(1000, "ledger"),
                            replay_project_path(1000, "ledger", 2))
        for name in ("../bad", "unknown"):
            with self.assertRaises(ValueError):
                replay_project_path(1000, name)

    def test_workspace_restore_cleanup_and_authentication(self):
        with tempfile.TemporaryDirectory() as root:
            account = SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid(),
                                      pw_dir=str(Path(root) / "account"))
            login = Path(account.pw_dir) / ".codex/auth.json"
            login.parent.mkdir(parents=True)
            login.write_text("test login marker")
            project = Path(root) / "stable/project"
            for record in (True, False):
                with patch("run_restricted_demo.os.chown"), replay_workspace(project, account, {}, record) as env:
                    auth = Path(env["CODEX_HOME"]) / "auth.json"
                    self.assertEqual(auth.is_symlink(), record)
                    self.assertEqual(Path(env["HOME"]), project.parent / "home")
                    self.assertFalse(project.exists())
                    project.mkdir()
                    (project / "before.py").write_text("value = 1")
                self.assertFalse(project.parent.exists())
            self.assertTrue(login.exists())

    def test_refuses_existing_parent_even_when_symlink(self):
        with tempfile.TemporaryDirectory() as root:
            existing = Path(root) / "occupied"
            existing.symlink_to(Path(root) / "other")
            with self.assertRaises(FileExistsError), replay_workspace(
                    existing / "project", pwd.getpwuid(os.getuid()), {}, False):
                self.fail("occupied workspace accepted")
            self.assertTrue(existing.is_symlink())

    def test_source_manifest_covers_added_tests_and_ignores_artifacts(self):
        with tempfile.TemporaryDirectory() as root:
            project = Path(root)
            (project / "main.py").write_text("print(1)")
            (project / "test_main.py").write_text("assert True")
            (project / "ring.o").write_bytes(b"object")
            first = workspace_source_hashes(project)
            self.assertEqual(set(first), {"main.py", "test_main.py"})
            (project / "test_main.py").write_text("assert False")
            self.assertNotEqual(first, workspace_source_hashes(project))
            (project / "link.py").symlink_to("main.py")
            with self.assertRaises(OSError):
                workspace_source_hashes(project)


if __name__ == "__main__":
    unittest.main()
