"""Check hosted capture and replay use the same restricted native tool filesystem."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from restricted_config import config_arguments, hosted_tool_settings
from run_restricted_demo import command_for


class HostedToolScopeTests(unittest.TestCase):
    def test_named_profile_replaces_legacy_flags_in_record_and_replay(self):
        with tempfile.TemporaryDirectory() as temp:
            project = Path(temp)
            endpoint = "http://127.0.0.1:18473/v1"
            common = (sys.executable, project, project / "hook", project / "state", "/socket", "repair")
            playback = command_for(*common, endpoint=endpoint, hosted_tool_scope=True)
            capture = command_for(*common, endpoint=endpoint, record=True, hosted_tool_scope=True)
            self.assertEqual(capture, [s.replace("requires_openai_auth=false", "requires_openai_auth=true")
                                       for s in playback])
            self.assertNotIn("--sandbox", capture)
            self.assertFalse(any(s.startswith(("sandbox_mode=", "sandbox_workspace_write.")) for s in capture))
            self.assertIn('default_permissions="fixture"', capture)
            self.assertIn("--strict-config", capture)
            settings = hosted_tool_settings(Path(sys.executable).resolve(), project)
            grants = tomllib.loads("\n".join(settings))["permissions"]["fixture"]
            self.assertEqual(grants["filesystem"], {":minimal":"read", str(Path(sys.executable).resolve()):"read",
                                                    str(project):"write"})
            self.assertFalse(grants["network"]["enabled"])
            self.assertIn("--sandbox", command_for(*common, endpoint=endpoint))

    def test_validator_has_separate_scratch_and_read_only_inputs(self):
        settings = hosted_tool_settings("/bin/codex", "/example/project",
                                        validation_script="/tools/validator.py", scratch="/example/scratch")
        grants = tomllib.loads("\n".join(settings))["permissions"]["fixture"]["filesystem"]
        self.assertEqual(grants["/example/project"], "read")
        self.assertEqual(grants["/tools/validator.py"], "read")
        self.assertEqual([p for p in grants if grants[p] == "write"], ["/example/scratch"])

    @unittest.skipUnless(shutil.which("codex"), "requires the Codex CLI")
    def test_installed_strict_parser_accepts_named_profile_in_empty_home(self):
        codex = Path(shutil.which("codex")).resolve()
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp) / "home"
            (home / ".codex").mkdir(parents=True)
            project = Path(temp) / "project"
            project.mkdir()
            result = subprocess.run([str(codex), "app-server", "--print-startup-config",
                                     *config_arguments(hosted_settings=hosted_tool_settings(codex, project))],
                                    cwd=project, env={"HOME":str(home), "CODEX_HOME":str(home / ".codex"),
                                                      "PATH":os.defpath},
                                    capture_output=True, timeout=15)
            self.assertEqual(result.returncode, 0, "installed CLI rejected fixture-scoped configuration")


if __name__ == "__main__":
    unittest.main()
