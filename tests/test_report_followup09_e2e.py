"""Corrected high timings require a clean trial and a matching corrected B1 reference."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from followup09.campaign import load_sources, new_campaign
from report_followup09_e2e import EVIDENCE, failed_actions, report, timing_analysis


class CorrectedHighReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.revised, cls.heavy = load_sources()

    def setUp(self):
        self.state = new_campaign(self.revised, self.heavy, "c" * 64)

    def trial(self, slot, duration, success=True):
        agents = [{"instance_id": i, "ok": True, "replay_ok": True, "grade_ok": True,
                   "started_ns": 15, "finished_ns": 15 + duration}
                  for i in self.state["design"]["compositions"][slot["composition"]]]
        if not success:
            agents[0].update(ok=False, replay_ok=False, reason="offline_relay_failed",
                             relay={"exchange_count": 9, "categories": {"reason": {"request_signature_mismatch": 1}}})
        return {**slot, "ok": success, "agents": agents, "session_id": "v2-" + slot["trial_id"]}

    def test_current_trial_names_keep_baselines_separate_and_gate_times_out(self):
        preferred, control, baseline = self.state["design"]["order"][:3]
        self.state["validation"].append(self.trial(baseline, 1))
        self.state["diagnostics"].append(self.trial(baseline, 2))
        self.state["trials"] = [self.trial(preferred, 75), self.trial(control, 90, False)]
        a = timing_analysis(self.state, self.revised)
        high = [r for r in a["individuals"] if r["contention"] == "high"]
        self.assertEqual(len(high), 5)
        self.assertTrue(all(r["trial_id"] == preferred["trial_id"] and r["normalized"] is None for r in high))
        self.assertEqual(len(a["b1_individual_references"]), 30)
        self.state["trials"].append(self.trial(baseline, 100))
        a = timing_analysis(self.state, self.revised)
        corrected = [r for r in a["makespans"] if r["contention"] == "high"]
        self.assertEqual([(r["trial_id"], r["normalized"]) for r in corrected],
                         [(preferred["trial_id"], .75), (baseline["trial_id"], 1.0)])
        failed = "\n".join(failed_actions([self.state]))
        self.assertIn("request_signature_mismatch", failed)
        self.assertIn("9 | request_signature_mismatch | Yes", failed)

    def test_blocked_gate_does_not_label_twenty_seven_trials_failed(self):
        self.state.update(gate_ok=False, state="completed_diagnostics_only")
        a = timing_analysis(self.state, self.revised)
        a["source_snapshot_sha256"] = "e" * 64
        md = report([self.state], a, EVIDENCE / "report.md", EVIDENCE / "snapshot.json", EVIDENCE / "analysis.json")
        self.assertIn("zero of the 27 planned policy comparisons", md)
        self.assertEqual({r["status"] for r in a["trials"] if r["contention"] == "high"}, {"not_run"})
        self.assertEqual(sum(r["status"] == "passed" for r in a["trials"]), 51)
        self.assertIn("Tool-intensive | high | B1 | 0 / 0 / 3", md)

    def test_refuses_duplicate_ids_and_relabelled_measured_assignments(self):
        altered = deepcopy(self.state)
        altered["design"]["order"][2]["trial_id"] = altered["design"]["order"][1]["trial_id"]
        with self.assertRaisesRegex(ValueError, "duplicate"):
            timing_analysis(altered, self.revised)
        row = self.trial(self.state["design"]["order"][0], 5)
        row["policy"] = "B1"
        self.state["trials"].append(row)
        with self.assertRaisesRegex(ValueError, "receipt"):
            timing_analysis(self.state, self.revised)
