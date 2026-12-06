"""Exercise the terminal installer with generated input in disposable directories."""
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from configure_api_key import ConfigurationError, KEY_NAME, install_key


class ConfigureKeyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name) / "root-only"
        self.target = self.directory / KEY_NAME

    def install(self, value, *, replace=False):
        install_key(self.directory, lambda: value, owner=os.geteuid(), replace=replace)

    def test_provision_refuse_accidental_overwrite_then_rotate(self):
        self.install("synthetic-one")
        self.assertEqual(stat.S_IMODE(self.directory.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.target.stat().st_mode), 0o600)
        self.assertEqual(self.target.stat().st_nlink, 1)
        with self.assertRaisesRegex(ConfigurationError, "already exists"):
            install_key(self.directory, lambda: self.fail("prompted"), owner=os.geteuid())
        self.assertEqual(self.target.read_bytes(), b"synthetic-one")
        self.install("synthetic-two", replace=True)
        self.assertEqual(self.target.read_bytes(), b"synthetic-two")
        self.assertEqual(list(self.directory.iterdir()), [self.target])

    def test_reject_invalid_input_preserves_existing_file(self):
        self.install("synthetic-one")
        for invalid in ("", "a b", "a\nb", "\x00", "é", "x"*4097):
            with self.assertRaises(ConfigurationError):
                self.install(invalid, replace=True)
            self.assertEqual(self.target.read_bytes(), b"synthetic-one")
        self.assertEqual(list(self.directory.iterdir()), [self.target])

    def test_reject_unsafe_directory_or_target(self):
        self.directory.mkdir(mode=0o755)
        self.directory.chmod(0o755)
        with self.assertRaises(ConfigurationError):
            self.install("synthetic")
        self.directory.chmod(0o700)
        other = self.directory.parent / "other"
        other.write_bytes(b"unchanged")
        self.target.symlink_to(other)
        with self.assertRaises(ConfigurationError):
            self.install("synthetic", replace=True)
        self.assertEqual(other.read_bytes(), b"unchanged")

    def test_cli_argument_error_does_not_echo_a_misplaced_secret(self):
        result = subprocess.run([sys.executable, str(SCRIPTS / "configure_api_key.py"), "--replace=synthetic-value"],
                                capture_output=True)
        self.assertEqual(result.returncode, 2)
        self.assertNotIn(b"synthetic-value", result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
