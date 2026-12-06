"""Exercise read-only permission diagnostics using synthetic local artifacts."""
from copy import deepcopy
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from inspect_benchmark_permission_drift import RELATIVE_HELPERS, arg0_profile, observed_helper_names, verified_alias


def entry(kind, value, access="read"):
    return ["entry", [["access", access]], "", [[kind, [], value, []]]]


class BenchmarkPermissionDriftTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.client = self.root / "record-client"
        self.client.mkdir(mode=0o700)
        self.active = self.root / "active-client"
        self.prefix = str(self.active / "home/.codex/tmp/arg0-linux") + "/"
        self.name = "codex-arg0AbC123"

    def test_collects_distinct_native_basenames_across_regular_files(self):
        nested = self.client / "home/.codex"
        nested.mkdir(parents=True)
        (self.client / "hooks.jsonl").write_text(self.prefix + self.name + "/codex\n")
        (nested / "native.log").write_text(self.prefix + self.name + "/codex\n" +
                                           self.prefix + "codex-arg0zZ9999/codex\n")
        names, report = observed_helper_names(self.client, os.getuid())
        self.assertEqual(names, {self.name, "codex-arg0zZ9999"})
        self.assertIs(report["complete"], True)
        self.assertEqual(report["regular_files"], 2)

    def test_symlinked_file_and_directory_never_supply_a_candidate(self):
        outside = self.root / "outside"
        outside.mkdir()
        target = outside / "text.log"
        target.write_text(self.prefix + self.name + "/codex")
        (self.client / "file").symlink_to(target)
        (self.client / "directory").symlink_to(outside, target_is_directory=True)
        names, report = observed_helper_names(self.client, os.getuid())
        self.assertEqual(names, set())
        self.assertEqual(report["regular_files"], 0)
        redirect = self.root / "redirect"
        redirect.symlink_to(self.client, target_is_directory=True)
        names, report = observed_helper_names(redirect, os.getuid())
        self.assertEqual(names, set())
        self.assertIs(report["complete"], False)

    def test_oversized_native_file_makes_the_search_incomplete(self):
        with (self.client / "large.log").open("wb") as stream:
            stream.truncate((8 << 20) + 1)
        _, report = observed_helper_names(self.client, os.getuid())
        self.assertIs(report["complete"], False)

    def test_only_expected_read_grant_added_to_an_independent_copy(self):
        original = [["permission_profile", [["type", "managed"]], "", [["file_system", [["type", "restricted"]], "",
                     [entry("path", "/opt/cse506-offline/bin/codex"), entry("path", ["workspace", ""], "write"),
                      entry("special", ":minimal")]]]]]
        untouched = deepcopy(original)
        candidate, = arg0_profile(original, self.name, self.active)
        self.assertEqual(original, untouched)
        self.assertEqual(candidate[:3], original[0][:3])
        filesystem, = candidate[3]
        self.assertEqual(filesystem[:3], original[0][3][0][:3])
        self.assertEqual(filesystem[3], original[0][3][0][3] + [entry("path", self.prefix + self.name)])
        for unsafe in ("", "codex-arg0-ABC12", "codex-arg0abcde", "codex-arg0abcdefG",
                       "codex-arg0ab.cde", "codex-arg0ébcdef", "../" + self.name, self.name + "/codex"):
            with self.subTest(unsafe=unsafe), self.assertRaises(ValueError):
                arg0_profile(original, unsafe, self.active)

    def test_native_alias_requires_private_directories_and_expected_symlink_targets(self):
        helper = self.client / RELATIVE_HELPERS / self.name
        helper.mkdir(mode=0o700, parents=True)
        helper.parent.chmod(0o700)
        lock = helper / ".lock"
        lock.touch(mode=0o600)
        binary = self.root / "pinned-binary"
        binary.touch(mode=0o700)
        aliases = [helper / name for name in ("apply_patch", "applypatch", "codex-linux-sandbox")]
        for alias in aliases:
            alias.symlink_to(binary)
        with patch("inspect_benchmark_permission_drift.CODEX", binary):
            self.assertTrue(verified_alias(self.client, self.name, os.getuid()))
            self.assertFalse(verified_alias(self.client, self.name, os.getuid() + 1))
            extra = helper / "unexpected"
            extra.touch()
            self.assertFalse(verified_alias(self.client, self.name, os.getuid()))
            extra.unlink()
            lock.chmod(0o644)
            self.assertFalse(verified_alias(self.client, self.name, os.getuid()))
            lock.chmod(0o600)
            redirect = self.root / "linked-client"
            redirect.symlink_to(self.client, target_is_directory=True)
            self.assertFalse(verified_alias(redirect, self.name, os.getuid()))
            alternate = self.root / "unrelated-binary"
            alternate.touch()
            aliases[0].unlink()
            aliases[0].symlink_to(alternate)
            self.assertFalse(verified_alias(self.client, self.name, os.getuid()))


if __name__ == "__main__":
    unittest.main()
