"""A third design level must never draw its EEVDF references from the earlier two."""
from pathlib import Path
import sys
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from report_benchmark_e2e_heavy import combine_measurements
from benchmark_e2e_heavy_design import heavy_order, load_revised


class HeavyAnalysisTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.prior = load_revised()
        cls.assignments = heavy_order()[:3]

    def trial(self, slot, duration):
        return {**slot, "ok": True, "agents": [
            {"instance_id": instance, "ok": True, "replay_ok": True, "grade_ok": True,
             "started_ns": 10, "finished_ns": 10 + duration}
            for instance in self.prior["design"]["compositions"][slot["composition"]]]}

    def test_partial_heavy_campaign_cannot_borrow_earlier_b1_reference(self):
        result = combine_measurements(self.prior, [self.trial(self.assignments[0], 75)])
        self.assertEqual(result["contention_levels"], ["low", "moderate", "high"])
        self.assertEqual(len(result["trials"]), 81)
        self.assertEqual(len(result["b1_individual_references"]), 30)
        new = [r for r in result["individuals"] if r["contention"] == "high"]
        self.assertEqual(len(new), 5)
        self.assertTrue(all(r["normalized"] is None and r["b1_reference_ns"] is None for r in new))
        self.assertTrue(all(r["trial_id"] == self.assignments[0]["trial_id"] and r["order"] == 1 for r in new))
        self.assertTrue(all(r["contention"] == "moderate" for r in result["trials"]
                            if "-high-" in r["trial_id"] and not r["trial_id"].startswith("heavy-")))

    def test_within_high_reference_applies_only_to_successful_new_trials(self):
        preferred, control, baseline = [self.trial(slot, ns) for slot, ns in zip(self.assignments, [75, 90, 100])]
        control["ok"] = control["agents"][0]["replay_ok"] = control["agents"][0]["ok"] = False
        result = combine_measurements(self.prior, [preferred, control, baseline])
        new = [r for r in result["individuals"] if r["contention"] == "high"]
        self.assertEqual({(r["policy"], r["normalized"], r["b1_reference_ns"]) for r in new},
                         {("B3", .75, 100), ("B1", 1.0, 100)})
        self.assertEqual(len(new), 10)
        self.assertEqual([r["normalized"] for r in result["makespans"] if r["contention"] == "high"], [.75, 1.0])
        self.assertEqual(sum(r["status"] == "failed" for r in result["trials"]), 4)
        self.assertEqual(sorted(r["order"] for r in result["trials"] if r["contention"] == "high"), list(range(1, 28)))
