"""Check our settings against the installed CLI without starting a model turn."""
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("restricted_config", ROOT / "scripts/restricted_config.py")
config = importlib.util.module_from_spec(spec)
spec.loader.exec_module(config)


@unittest.skipUnless(shutil.which("codex"), "installed Codex CLI is required for parser compatibility checks")
class InstalledConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.codex = shutil.which("codex")
        result = subprocess.run([cls.codex, "--version"], capture_output=True, text=True, timeout=10)
        if result.returncode or config.TESTED_CODEX_VERSION not in result.stdout:
            raise unittest.SkipTest("compatibility checks target Codex 0.167.1")

    def parse(self, arguments):
        # This documented subcommand only validates/prints startup config. It
        # does not start an app server or submit a user/model turn. Do not print
        # its requirements payload: only the success status is relevant here.
        return subprocess.run([self.codex, "app-server", "--print-startup-config", *arguments],
                              capture_output=True, text=True, timeout=15)

    def test_restriction_overrides_are_accepted_by_installed_parser(self):
        result = self.parse(config.config_arguments())
        self.assertEqual(result.returncode, 0, "installed CLI rejected the restriction configuration")
        self.assertIn("configRequirements", json.loads(result.stdout))

    def test_unsupported_parallel_settings_are_not_silently_trusted(self):
        for name in ("parallel_tool_calls", "model_supports_parallel_tool_calls"):
            with self.subTest(name=name):
                result = self.parse(["--strict-config", "-c", f"{name}=false"])
                self.assertNotEqual(result.returncode, 0)

    def test_user_unified_exec_opt_out_is_ignored(self):
        result = subprocess.run([self.codex, "--disable", "unified_exec", "features", "list"],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0)
        fields = next(line.split() for line in result.stdout.splitlines()
                      if line.startswith("unified_exec "))
        self.assertEqual(fields[-1], "true")


if __name__ == "__main__":
    unittest.main()
