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

    def run_fixture(self, *, failed_trial=None, mismatched_trial=None, changed_script_trial=None,
                    omit_queue_depths_trial=None, **batch_options):
        sources = {}
        if batch_options.get("comparison") == "refinement":
            (self.root / "scripts").mkdir()
            for name in batch.ACQUISITION_SCRIPTS:
                path = self.root / "scripts" / name
                path.write_text(f"# Acquisition fixture for {name}\n")
                sources[str(path.relative_to(self.root))] = hashlib.sha256(path.read_bytes()).hexdigest()

        def child(command, **kwargs):
            self.commands.append(command)
            dest = Path(command[command.index("--output") + 1])
            dest.mkdir()
            digest = "0" * 64 if dest.name == mismatched_trial else self.digest
            hashes = {**sources, "build/scx_agent": digest}
            if dest.name == changed_script_trial:
                hashes["scripts/run_preference_trials.py"] = "0" * 64
            (dest / "source-sha256.json").write_text(json.dumps(hashes))
            ok = dest.name != failed_trial
            run = {"loader_returncode": 0, "active": {"root/ops": "agent_demo"}}
            if "--real-policy" in command:
                run["real_policy"] = command[command.index("--real-policy") + 1]
            if "--queue-depths" in command and dest.name != omit_queue_depths_trial:
                run["queue_depths"] = True
            (dest / "run.json").write_text(json.dumps(run))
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
            self.assertNotIn("--queue-depths", cmd)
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

    def test_refinement_balances_off_process_and_refined_with_identical_instrumentation(self):
        success, report = self.run_fixture(comparison="refinement")
        self.assertTrue(success)
        modes = ["off", "process", "refined", "refined", "process", "off"]
        self.assertEqual(report["trial_order"], modes)
        self.assertEqual([c[c.index("--real-policy") + 1] for c in self.commands[:-1]], modes)
        for command in self.commands[:-1]:
            self.assertIn("--queue-depths", command)
            i = command.index("--workloads")
            self.assertEqual(command[i + 1:i + 3], ["intervals", "ledger"])
            self.assertEqual(command[command.index("--cpu") + 1], "3")
        self.assertNotIn("--queue-depths", self.commands[-1])
        self.assertEqual(report["runs"][-1]["name"], "synthetic")

    def test_one_refinement_block_retains_all_three_conditions(self):
        success, report = self.run_fixture(comparison="refinement", blocks=1)
        self.assertTrue(success)
        self.assertEqual(report["trial_order"], ["off", "process", "refined"])
        self.assertEqual(len(report["runs"]), 4)

    def test_refinement_fails_if_acquisition_script_hash_changes(self):
        success, report = self.run_fixture(comparison="refinement", changed_script_trial="trial-2-process")
        self.assertFalse(success)
        self.assertFalse(report["ok"])
        self.assertFalse(report["runs"][-1]["ok"])
        self.assertEqual(len(self.commands), 2)

    def test_refinement_fails_when_child_did_not_record_queue_instrumentation(self):
        success, report = self.run_fixture(comparison="refinement", omit_queue_depths_trial="trial-1-off")
        self.assertFalse(success)
        self.assertFalse(report["ok"])
        self.assertEqual(len(self.commands), 1)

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
