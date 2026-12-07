"""A third design level must never draw its EEVDF references from the earlier two."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import sys
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from report_benchmark_e2e_heavy import combine_measurements, diagnostic_findings, high_effect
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


class HeavyDiagnosticsReportTests(unittest.TestCase):
    def test_signed_and_native_only_evidence_and_calendar_confounding_are_distinct(self):
        row = {"session_id": "policy", "agents": [{"ok": False, "instance_id": "fixture", "relay": {"exchange_count": 4}}]}
        snapshot = {"characterization": [], "trials": [row]}
        evidence_row = {"session_id": "policy", "instance_id": "fixture", "delivered": 4,
                        "signed_last_shell_actions": [{"verified_native_reconstruction": {"changed_calendar_day": True}}]}
        empty = {"native_and_signed": {}, "native_only": {}, "unresolved": 0, "failed_agent_sessions": 0}
        measured = {**empty, "failed_agent_sessions": 1, "native_only": {"ls_directory_display_timestamp": 1}}
        data = {"snapshot_sha256": "a" * 64, "rows": [evidence_row],
                "summary": {"calibration": empty, "measured": measured}}
        with TemporaryDirectory() as folder:
            output = Path(folder) / "report.md"
            evidence = Path(folder) / "failure-diagnostics.json"
            evidence.write_text(json.dumps(data))
            self.assertEqual(diagnostic_findings(snapshot, "b" * 64, output, evidence), [])
            report = "\n".join(diagnostic_findings(snapshot, "a" * 64, output, evidence))
            self.assertIn("Directory timestamps printed by GNU ls | 0 | 0 | 0 | 1 |", report)
            self.assertIn("The heavy campaign ran after local midnight", report)
            self.assertIn("1 showed a calendar-day change", report)
            data["rows"][0]["delivered"] += 1
            evidence.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "screened agent sessions"):
                diagnostic_findings(snapshot, "a" * 64, output, evidence)

    def test_empty_high_contention_baseline_states_performance_is_unavailable(self):
        analysis = combine_measurements(load_revised(), [])
        report = "\n".join(high_effect(analysis))
        self.assertIn("No high-contention performance estimate is available", report)
