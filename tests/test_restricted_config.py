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
        if result.returncode or result.stdout.strip().removeprefix("codex-cli ") not in config.TESTED_CODEX_VERSIONS:
            raise unittest.SkipTest("compatibility checks target known Codex versions")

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

    def test_effective_restrictions_enable_hooks_and_disable_native_tools(self):
        # features list accepts -c overrides. Strict-config compatibility is
        # checked separately through the parser above.
        command = [self.codex, *config.config_arguments()[1:], "--enable", "hooks", "features", "list"]
        result = subprocess.run(command, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0)
        flags = {fields[0]: fields[-1] for line in result.stdout.splitlines() if (fields := line.split())}
        for name in ("multi_agent", "apps", "plugins", "browser_use", "computer_use", "image_generation",
                     "goals", "memories", "async_compaction", "code_mode", "shell_snapshot"):
            self.assertEqual(flags.get(name), "false", name)
        self.assertEqual(flags.get("hooks"), "true")


if __name__ == "__main__":
    unittest.main()
