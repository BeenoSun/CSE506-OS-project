import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_client as client


class BenchmarkClientTest(unittest.TestCase):
    def test_settings_pin_scope_and_disable_native_login(self):
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            workspace, run_dir = directory / "workspace", directory / "run"
            for path in (workspace, run_dir):
                path.mkdir(mode=0o700)
            client.check_workspace(workspace, run_dir)
            cmd = client.command_for(Path("/opt/client"), workspace, run_dir, "http://127.0.0.1:9999/x/v1")
            self.assertIn('model_reasoning_effort="medium"', cmd)
            self.assertIn("model_providers.local_record_replay.requires_openai_auth=false", cmd)
            self.assertIn("permissions.fixture.network.enabled=false", cmd)
            self.assertIn("--ignore-user-config", cmd)
            self.assertEqual(cmd[cmd.index("--model") + 1], "gpt-6.2-sol")
            self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", cmd)
            filesystem = next(value for value in cmd if value.startswith("permissions.fixture.filesystem="))
            self.assertIn(json.dumps(str(run_dir / "tool-usage")) + '="write"', filesystem)
            self.assertNotIn(json.dumps(str(run_dir)) + "=", filesystem)
            (workspace / ".codex").mkdir()
            (workspace / ".codex/config.toml").touch()
            with self.assertRaisesRegex(ValueError, "configuration"):
                client.check_workspace(workspace, run_dir)

    def test_runtime_read_only_and_opt_in(self):
        workspace, run_dir, runtime = (Path("/tmp/control") / p for p in ("project", "run", "runtime"))
        args = (Path("/opt/codex"), workspace, run_dir, "http://127.0.0.1:9999/x/v1")
        setting = f'shell_environment_policy.set.PATH="{runtime}/commands:/usr/bin"'
        stock = client.command_for(*args)
        pinned = client.command_for(*args, runtime=runtime, runtime_overrides=[setting])
        stock_grants = next(s for s in stock if s.startswith("permissions.fixture.filesystem="))
        pinned_grants = next(s for s in pinned if s.startswith("permissions.fixture.filesystem="))
        self.assertNotIn(str(runtime), stock_grants)
        self.assertNotIn(setting, stock)
        self.assertEqual(pinned_grants, stock_grants.removesuffix(" }") + f', "{runtime}"="read" }}')
        self.assertIn(setting, pinned)
        self.assertIn("permissions.fixture.network.enabled=false", pinned)

    def test_reused_private_evidence_disallowed(self):
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            workspace, run_dir = directory / "project", directory / "run"
            for path in (workspace, run_dir):
                path.mkdir(mode=0o700)
            (run_dir / "old-journal").touch()
            with self.assertRaisesRegex(ValueError, "fresh"):
                client.check_workspace(workspace, run_dir)

    def test_foreground_profile_rejects_intercept_before_opening_meter(self):
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            (directory / "tool-usage").mkdir()
            event = {"hook_event_name": "PreToolUse", "session_id": "synthetic", "turn_id": "fixture",
                     "tool_name": "Bash", "tool_use_id": "call_1",
                     "tool_input": {"command": "cd . && apply_patch <<'PATCH'\n*** Begin Patch\n*** End Patch\nPATCH"}}
            with patch.object(sys, "stdin") as source, patch.object(sys, "stdout", new_callable=io.StringIO) as out:
                source.buffer.read.return_value = json.dumps(event).encode()
                self.assertEqual(client.guard_hook("PreToolUse", directory, client.FOREGROUND_PROFILE), 0)
                self.assertEqual(json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecision"], "deny")
            state = json.loads((directory / "guard-state.json").read_text())
            self.assertEqual(state["tool_starts"], 0)
            self.assertIsNone(state["tool"])
            self.assertEqual(list((directory / "tool-usage").iterdir()), [])
            self.assertEqual((directory / "measurement-error").read_text(), "foreground_measurement_invalid")
            self.assertIsNone(client.PATCH_COMMAND.match("python -c 'print(\"apply_patch\")'"))

    def test_only_foreground_profile_bounds_a_tool_free_prefix(self):
        for profile in ("legacy", client.FOREGROUND_PROFILE):
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as name:
                directory = Path(name)
                state = client.hooks.initial_state()
                state["model_starts"] = 5
                (directory / "guard-state.json").write_text(json.dumps(state))
                event = {"hook_event_name": "PreModelRequest", "session_id": "synthetic", "turn_id": "t"}
                with patch.object(sys, "stdin") as source:
                    source.buffer.read.return_value = json.dumps(event).encode()
                    self.assertEqual(client.guard_hook("PreModelRequest", directory, profile), 0)
                self.assertEqual((directory / "measurement-error").exists(), profile == client.FOREGROUND_PROFILE)
                if profile == client.FOREGROUND_PROFILE:
                    self.assertEqual((directory / "measurement-error").read_text(), "foreground_no_tool_progress")

    def test_native_profile_tools_use_existing_sandbox_and_omit_shell_meter(self):
        workspace, run_dir, catalog = [Path("/tmp/control") / p for p in ("project", "run", "private-catalog.json")]
        cmd = client.command_for(Path("/opt/codex"), workspace, run_dir, "http://127.0.0.1:9999/x/v1",
                                 profile=client.NATIVE_PROFILE, catalog_path=catalog)
        grants = next(c for c in cmd if c.startswith("permissions.fixture.filesystem="))
        self.assertIn('permissions.fixture.network.enabled=false', cmd)
        self.assertEqual(cmd[cmd.index("-a") + 1], "never")
        self.assertIn("-c", cmd)
        self.assertIn(f'model_catalog_json="{catalog}"', cmd)
        self.assertNotIn(str(catalog), grants)
        self.assertNotIn("tool-usage", grants)
        self.assertFalse(any("BASH_ENV" in c for c in cmd))

    def test_failed_workflow_diagnostics_expose_only_counts(self):
        rows = [{"event": "PreToolUse", "tool_name": "Bash", "guard": {"decision": "allow"}},
                {"event": "PreModelRequest", "guard": {"phase_overlap": True}},
                {"event": "PreToolUse", "tool_name": "Bash", "guard": {"decision": "deny"}},
                {"event": "Stop", "guard": {"violations": ["stop_with_active_work"]}}]
        events = [json.dumps({"type": "item.completed", "item": {"type": kind, "text": "private"}}) for
                  kind in ("file_change", "command_execution", "agent_message")]
        counts = client.workflow_counts(rows, io.StringIO("\n".join(events)))
        self.assertTrue(all(type(value) is int for value in counts.values()))
        self.assertEqual(counts["opened_shells"], 1)
        self.assertEqual(counts["completed_shell_hooks"], 0)
        self.assertEqual(counts["file_change_cli_completions"], 1)
        self.assertEqual(counts["shell_cli_completions"], 1)
        self.assertEqual(counts["unfinished_at_stop"], 1)

    def test_output_keeps_actual_exit_and_digest(self):
        row = {"type": "item.completed", "item": {"type": "command_execution", "exit_code": 1,
                                                  "aggregated_output": "sensitive-output\n"}}
        content = json.dumps(row) + '\n{"type":"turn.completed"}\n'
        self.assertEqual(client.read_outcomes(io.StringIO(content)),
                         [{"exit_code": 1, "output_sha256": hashlib.sha256(b"sensitive-output\n").hexdigest()}])
        with self.assertRaisesRegex(ValueError, "native turn"):
            client.read_outcomes(io.StringIO(json.dumps(row) + "\n"))
        with self.assertRaisesRegex(ValueError, "unexpected native tool"):
            client.read_outcomes(io.StringIO(content.replace('"command_execution"', '"file_change"')))


if __name__ == "__main__":
    unittest.main()
