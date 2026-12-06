"""Check the actual public API client's isolation without loading credentials or calling a model."""
import io
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from types import SimpleNamespace
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from replay_api_budget import DEFAULT_MODEL
from restricted_config import public_client_environment, restrict_client_tcp_port
from run_real_demo import checked_task_start
from run_restricted_demo import command_for, main, replay_workspace


class PublicWorkloadTests(unittest.TestCase):
    def test_task_collector_binds_observed_relay_port_to_launch(self):
        identity = dict(pid=42, uid=1000, cpu=1, task_id=1)
        row = dict(identity, type="task_start", policy=7, start_ticks=123, ts_ns=456, euid=1000)
        port = 23456
        correct = dict(row, api_client_tcp_port=port)
        self.assertEqual(checked_task_start(correct, **identity, api_client_tcp_port=port), correct)
        self.assertEqual(checked_task_start(correct, **identity, api_client_tcp_port=None), row)
        for invalid in (row, dict(row, api_client_tcp_port=port + 1), dict(row, api_client_tcp_port=str(port))):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(RuntimeError, "launch_identity"):
                checked_task_start(invalid, **identity, api_client_tcp_port=port)

    def test_client_home_and_environment_exclude_host_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            account_home = root / "account"
            (account_home / ".codex").mkdir(parents=True)
            (account_home / ".codex" / "auth.json").write_text("synthetic credential fixture")
            account = SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid(), pw_dir=str(account_home),
                                      pw_name="fixture")
            project = root / "run/project"
            with patch.dict(os.environ, {"OPENAI_API_KEY": "synthetic", "OPENAI_BASE_URL": "outside",
                                        "DBUS_SESSION_BUS_ADDRESS": "fake", "CODEX_HOME": str(account_home),
                                        "HTTPS_PROXY": "outside", "PATH": str(account_home)}, clear=True):
                base = public_client_environment(account)
                for _ in range(2):
                    with patch("run_restricted_demo.os.chown"), replay_workspace(project, account, base, False) as env:
                        self.assertEqual(set(env), {"PATH", "LANG", "HOME", "CODEX_HOME", "USER", "LOGNAME"})
                        self.assertEqual(list(Path(env["CODEX_HOME"]).iterdir()), [])
                        self.assertNotIn(str(account_home), env.values())
                        (Path(env["CODEX_HOME"]) / "prior-stage.txt").touch()

    def test_public_pilot_rejects_native_login_and_changed_endpoint_model_or_profile(self):
        args = ["runner", "--public-api", "--uid", "1000", "--codex", sys.executable, "--output", "/unused",
                "--workloads", "intervals", "--hosted-tool-scope", "--private-controls",
                "--model-endpoints", "http://127.0.0.1:23456/session/v1", "--endpoint-model", DEFAULT_MODEL]
        for changed in [args + ["--record-model"], args[:-1] + ["some-other-model"],
                        [arg for arg in args if arg != "--private-controls"],
                        [arg for arg in args if arg != "--hosted-tool-scope"],
                        ["http://127.0.0.1:443/v1" if arg.endswith("/session/v1") else arg for arg in args]]:
            with self.subTest(changed=changed), patch.object(sys, "argv", changed), redirect_stderr(io.StringIO()) as err:
                with self.assertRaises(SystemExit):
                    main()
                self.assertIn("public API requires", err.getvalue())

    def test_pinned_model_keeps_native_prompt_and_tools_without_client_auth(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            args = command_for(sys.executable, project, project/"hook", project/"state", "/socket",
                               "public intervals task", endpoint="http://127.0.0.1:23456/public/v1",
                               model=DEFAULT_MODEL, record=False, hosted_tool_scope=True)
            self.assertEqual(args[args.index("--model") + 1], DEFAULT_MODEL)
            self.assertEqual(args[-1], "public intervals task")
            self.assertIn('default_permissions="fixture"', args)
            self.assertIn('permissions.fixture.network.enabled=false', args)
            self.assertIn('model_providers.local_record_replay.requires_openai_auth=false', args)
            self.assertIn('model_provider="local_record_replay"', args)
            self.assertIn('model_providers.local_record_replay.base_url="http://127.0.0.1:23456/public/v1"', args)
            self.assertFalse(any("model_instructions_file" in arg or "env_key=" in arg for arg in args))

    def test_landlock_refuses_privileged_ports_including_provider_https(self):
        for port in (0, 80, 443, 1023, 65536, "23456", True):
            with self.subTest(port=port), self.assertRaises(ValueError):
                restrict_client_tcp_port(port)

    def test_native_child_and_its_descendant_can_connect_only_to_relay_port(self):
        # Only the ordinary test subprocess is restricted. Listeners bind loopback
        # on ephemeral ports and emit no model requests or credential data.
        try:
            allowed = socket.create_server(("127.0.0.1", 0))
            self.addCleanup(allowed.close)
            denied = socket.create_server(("127.0.0.1", 0))
            self.addCleanup(denied.close)
        except PermissionError:
            self.skipTest("loopback socket unavailable in this sandbox")
        probe = """import errno, socket, sys
with socket.create_connection(('127.0.0.1', int(sys.argv[1])), timeout=2): pass
with socket.socket() as s:
    s.settimeout(2)
    result=s.connect_ex(('127.0.0.1', int(sys.argv[2])))
    assert result == errno.EACCES, result
"""
        child = """import subprocess, sys
sys.path.insert(0, sys.argv[1])
from restricted_config import restrict_client_tcp_port
restrict_client_tcp_port(int(sys.argv[2]))
subprocess.run([sys.executable,'-c',sys.argv[4],*sys.argv[2:4]],check=True)
"""
        subprocess.run([sys.executable, "-c", child, str(SCRIPTS), str(allowed.getsockname()[1]),
                        str(denied.getsockname()[1]), probe], check=True, timeout=8)


if __name__ == "__main__":
    unittest.main()
