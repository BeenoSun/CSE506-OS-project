import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_grader as grader


class GraderTests(unittest.TestCase):
    def test_diff_uses_private_base_even_when_agent_commits_or_removes_git(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            state, seed, work = root / "state", root / "seed", root / "work"
            state.mkdir()
            grader.git("init", "-q", "--template=", "-b", "pilot", seed)
            (seed / "target.py").write_text("before\n")
            grader.git("add", ".", cwd=seed)
            identity = ("-c", "user.name=Grade Test", "-c", "user.email=test@example.invalid")
            grader.git(*identity, "commit", "-qm", "base", cwd=seed)
            base = grader.git("rev-parse", "HEAD", cwd=seed).decode().strip()
            grader.git("clone", "--bare", "-q", seed, state / "base.git")
            grader.write(state / "dataset.json", [{"base_commit": base, "test_patch": "private"}])
            grader.make_checkout(state, work)
            self.assertFalse((work / "dataset.json").exists())
            self.assertEqual(grader.git("rev-parse", "HEAD", cwd=work).decode().strip(), base)
            (work / "added.py").write_text("added\n")
            (work / "target.py").write_text("after\n")
            changed_blob = grader.git("hash-object", "target.py", cwd=work).decode().strip()
            grader.git("add", ".", cwd=work)
            grader.git(*identity, "commit", "-qm", "agent change", cwd=work)
            (work / ".git").rename(root / "agent-git")
            out = root / "output"
            out.mkdir()
            delta = grader.capture_patch(state, work, out, base)
            self.assertIn(b"+after\n", delta)
            self.assertIn(b"+added\n", delta)
            self.assertNotIn(b"private", delta)
            replay = root / "replay"
            grader.make_checkout(state, replay)
            self.assertEqual((replay / "target.py").read_text(), "before\n")
            self.assertFalse((replay / "added.py").exists())
            for repository in (state / "base.git", replay / ".git"):
                contains_blob = grader.git("--git-dir", repository, "cat-file", "--batch-all-objects",
                                           "--batch-check=%(objectname)").decode().splitlines()
                self.assertNotIn(changed_blob, contains_blob)
            self.assertEqual(grader.git("remote", cwd=replay), b"")

    def test_truncated_or_wrong_revision_official_row_fails_closed(self):
        inventory, candidate = grader.candidate_row("astropy__astropy-7746")
        for revision, truncated, expected in (
            ("untrusted", [], "revision"),
            (inventory["revision"], ["test_patch"], "truncated"),
        ):
            with self.subTest(expected=expected):
                response = MagicMock()
                response.headers = {"x-revision": revision}
                response.read.return_value = json.dumps({"rows": [{
                    "row_idx": candidate["dataset_row_index"],
                    "truncated_cells": truncated, "row": {},
                }]})
                with patch.object(grader, "urlopen") as request:
                    request.return_value.__enter__.return_value = response
                    with self.assertRaisesRegex(ValueError, expected):
                        grader.fetch_row(inventory, candidate)

    def test_private_paths_excluded_and_pins_match(self):
        inventory, candidate = grader.candidate_row("astropy__astropy-7746")
        image, harness = grader.grading_pins(inventory, candidate)
        self.assertRegex(image["platform_manifest_digest"], r"^sha256:[0-9a-f]{64}$")
        self.assertEqual(harness["commit"], "726c5461e2ef52d83cf1ea2107870a8bb3328d57")
        with self.assertRaises(ValueError):
            grader.separate(Path("/tmp/grade-test"), Path("/tmp/grade-test/native"))
