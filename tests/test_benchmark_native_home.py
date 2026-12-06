import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_native_home import stable_native_home


@unittest.skipIf(os.getuid() == 0, "the native client requires an ordinary Linux user")
class StableHomeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.workspace = self.root / "source"
        self.workspace.mkdir()

    def home(self, workspace=None):
        return stable_native_home(workspace or self.workspace, tmp_root=self.root)

    def test_stable_empty_owner_only_and_exclusive(self):
        with self.home() as first:
            self.assertEqual(list(first.iterdir()), [])
            self.assertEqual(first.stat().st_mode & 0o777, 0o700)
            (first / "client-state").write_bytes(b"previous")
            with self.assertRaises(BlockingIOError), self.home():
                self.fail("a second client entered the same home")
            other = self.root / "other-source"
            other.mkdir()
            with self.home(other) as independent:
                self.assertNotEqual(first, independent)
        self.assertFalse(first.exists())
        with self.home() as second:
            self.assertEqual(first, second)
            self.assertEqual(list(second.iterdir()), [])

    def test_stale_managed_tree_can_be_reclaimed(self):
        # Child exits abruptly, bypassing context-manager cleanup.
        pid = os.fork()
        if not pid:
            try:
                with self.home() as home:
                    (home / "stale").touch()
                    os._exit(0)
            except BaseException:
                os._exit(1)
        self.assertEqual(os.waitpid(pid, 0)[1], 0)
        with self.home() as recovered:
            self.assertEqual(list(recovered.iterdir()), [])

    def test_reject_swapped_home_and_preserve_foreign_directory(self):
        with self.home() as first:
            parent = first.parent
        foreign = self.root / "owned-elsewhere"
        foreign.mkdir()
        (foreign / "keep").touch()
        (parent / "home").symlink_to(foreign, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "unexpected native home tree"), self.home():
            self.fail("accepted a symlink")
        self.assertTrue((foreign / "keep").exists())

    def test_reject_nonempty_unrecognized_parent(self):
        with self.home() as first:
            parent = first.parent
        (parent / "owner").unlink()
        (parent / "unrelated").write_text("keep")
        with self.assertRaises(OSError), self.home():
            self.fail("adopted a nonempty unrelated directory")
        self.assertEqual((parent / "unrelated").read_text(), "keep")


if __name__ == "__main__":
    unittest.main()
