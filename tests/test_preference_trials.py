"""Exercise the policy batch without starting a scheduler or a model turn."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_preference_trials as batch
from run_restricted_demo import command_for


class PreferenceTrialsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / "evidence"
        self.binary = self.root / "build/scx_agent"
        self.binary.parent.mkdir()
        self.binary.write_bytes(b"fixed evaluation build")
        self.digest = hashlib.sha256(self.binary.read_bytes()).hexdigest()
        self.commands = []

    def run_fixture(self, *, failed_trial=None, mismatched_trial=None, **batch_options):
        def child(command, **kwargs):
            self.commands.append(command)
            dest = Path(command[command.index("--output") + 1])
            dest.mkdir()
            digest = "0" * 64 if dest.name == mismatched_trial else self.digest
            (dest / "source-sha256.json").write_text(json.dumps({"build/scx_agent": digest}))
            ok = dest.name != failed_trial
            (dest / "run.json").write_text(json.dumps({"loader_returncode": 0,
                                                       "active": {"root/ops": "agent_demo"}}))
            (dest / "result.json").write_text(json.dumps({"ok": ok, "state_after": "disabled"}))
            return subprocess.CompletedProcess(command, 0 if ok else 1)

        with patch.object(batch, "ROOT", self.root), \
             patch.object(batch, "state", return_value={"state": "disabled"}), \
             patch.object(batch.subprocess, "run", side_effect=child):
            success = batch.run_batch(self.out, os.getuid(), self.root / "codex", 3, **batch_options)
        return success, json.loads((self.out / "batch.json").read_text())

    def test_modes_share_fixtures_and_preserve_a_failed_workload(self):
        success, report = self.run_fixture(failed_trial="trial-2-single")
        self.assertFalse(success)
        self.assertFalse(report["ok"])
        modes = ["off", "single", "process", "process", "single", "off"]
        self.assertEqual([cmd[cmd.index("--real-policy") + 1] for cmd in self.commands[:-1]], modes)
        for cmd in self.commands[:-1]:
            self.assertEqual(Path(cmd[1]), self.root / "scripts/run_restricted_demo.py")
            i = cmd.index("--workloads")
            self.assertEqual(cmd[i + 1:i + 3], ["intervals", "ledger"])
            self.assertEqual(cmd[cmd.index("--cpu") + 1], "3")
        self.assertEqual(Path(self.commands[-1][1]), self.root / "scripts/run_demo.py")
        names = [row["name"] for row in report["runs"]]
        self.assertEqual(names, [f"trial-{i}-{mode}" for i, mode in enumerate(modes, 1)] + ["synthetic"])
        self.assertFalse(report["runs"][1]["ok"])
        self.assertTrue(report["runs"][-1]["ok"])

    def test_changed_loader_cannot_count_as_a_comparable_batch(self):
        success, report = self.run_fixture(mismatched_trial="trial-1-off")
        self.assertFalse(success)
        self.assertFalse(report["ok"])
        self.assertFalse(report["runs"][0]["ok"])
        self.assertEqual(len(self.commands), 1)

    def test_completed_batch_records_all_results_from_pinned_loader(self):
        success, report = self.run_fixture()
        self.assertTrue(success)
        self.assertTrue(report["ok"])
        self.assertEqual(report["loader_sha256"], self.digest)
        self.assertEqual(len(report["runs"]), 7)
        self.assertTrue(all(row["ok"] for row in report["runs"]))

    def test_one_block_checks_each_policy_and_synthetic_fallback(self):
        success, report = self.run_fixture(blocks=1)
        self.assertTrue(success)
        self.assertEqual(report["trial_order"], ["off", "single", "process"])
        self.assertEqual([r["name"] for r in report["runs"]],
                         ["trial-1-off", "trial-2-single", "trial-3-process", "synthetic"])

    def test_explicit_policy_enables_guard_in_each_configured_hook(self):
        args = (Path("/bin/codex"), self.root, self.out, self.root / "guard", "/tmp/sock", "prompt")
        for policy in (False, True):
            with self.subTest(process_policy=policy):
                cmd = command_for(*args, classify_wakes=True, process_policy=policy)
                hooks = [value for value in cmd if value.startswith("hooks.")]
                self.assertEqual(len(hooks), 6)
                for hook in hooks:
                    self.assertIn("--classify-wakes", hook)
                    self.assertEqual("--process-policy" in hook, policy)


if __name__ == "__main__":
    unittest.main()
