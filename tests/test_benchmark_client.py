import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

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
