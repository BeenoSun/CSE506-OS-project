from copy import deepcopy
from pathlib import Path
import sys
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from benchmark_e2e_admission import complement, reduced_rosters
from benchmark_e2e_design import analyze, characterization_settings, compositions, freeze_contention, trial_order
from report_benchmark_e2e import build_analysis, render


class ResultsReportTests(unittest.TestCase):
    def setUp(self):
        self.settings = characterization_settings([2, 4])
        self.snapshot = {"design": {"settings": self.settings, "order": trial_order(),
                                    "compositions": compositions()}, "host": {}, "state": "planned",
                         "characterization": [], "trials": [], "freeze": None, "prior_attempts": []}
        self.doc = Path("/public/docs/END_TO_END_RESULTS.md")
        self.data = self.doc.parent / "evidence"

    def markdown(self):
        return render(self.snapshot, build_analysis(self.snapshot), self.doc,
                      self.data / "snapshot.json", self.data / "analysis.json")

    def freeze(self):
        for i, setting in enumerate(self.settings[:2]):
            self.snapshot["characterization"].append({
                **setting, "setting": setting["name"], "policy": "B1", "composition": "mixed", "ok": True,
                "pressure": {"mean_waiting_per_cpu": i, "busy_fraction": 0.4 + 0.2*i,
                             "sample_count": 7, "elapsed_ns": 1000, "mean_runqueue_delay_ns": 1000}
            })
        self.snapshot["freeze"] = freeze_contention(self.settings, self.snapshot["characterization"])

    def trial(self, descriptor):
        setting = self.snapshot["freeze"][descriptor["contention"]]
        return {**descriptor, **setting, "setting": setting["name"], "ok": True,
                "agents": [{"instance_id": item, "started_ns": 100, "finished_ns": 1_000_000_100,
                            "ok": True, "replay_ok": True, "grade_ok": True}
                           for item in self.snapshot["design"]["compositions"][descriptor["composition"]]],
                "observer": {"scheduler": {"ok": True}, "enrollment": {"ok": True, "external_tool_observed": True}},
                "policy_evidence": {"cleanup_ok": True}}

    def test_failed_characterization_with_receipt_and_pending_attempt_remain_visible(self):
        self.snapshot.update(state="characterization_failed",
                             prior_attempts=[{"trial_id": "cal-natural_two", "setting": "natural_two",
                                              "ok": False, "reason": "client_failed", "attempt": 1}],
                             active={"trial_id": "cal-natural_two", "attempt": 2})
        text = self.markdown()
        self.assertIn("All 54 planned trials remain unmeasured", text)
        self.assertIn("natural_two (attempt 1)", text)
        self.assertIn("client_failed", text)
        self.assertIn("opened attempt 2", text)
        self.assertNotIn("![", text)

    def test_valid_trial_without_reference_still_reports_raw_time(self):
        self.freeze()
        descriptor = trial_order()[1]
        self.assertEqual(descriptor["policy"], "B2")
        self.snapshot["trials"] = [self.trial(descriptor)]
        text = self.markdown()
        self.assertIn("1 passed, 0 failed and 53 have no receipt", text)
        self.assertIn("1 / 0 / 2 | 0 | 1.000 | — | 1.000 | — |", text)
        self.assertIn("| B2 | 1 | 5 / 5 | 5 / 5 | 1 / 1 | 1 / 1 | 1 / 1 | 1 / 1 |", text)
        self.assertNotIn("![", text)
        self.assertNotIn("Effect of refined preference", text)

    def test_policy_contrasts_require_all_three_policies_and_repetitions(self):
        self.freeze()
        for descriptor in trial_order():
            if descriptor["composition"] == "tool_only" and descriptor["contention"] == "low":
                self.snapshot["trials"].append(self.trial(descriptor))
        row = self.snapshot["trials"][-1]["agents"][0]
        row["finished_ns"] += 1_000_000_000
        text = self.markdown()
        self.assertIn("Across the 1 fully measured setting", text)
        self.assertIn("| Tool-intensive | low | B2 |", text)
        self.assertNotIn("| Mixed | low | B2 | +", text)

    def test_altered_calibration_or_trial_configuration_rejected(self):
        self.freeze()
        trial = self.trial(trial_order()[0])
        self.snapshot["trials"] = [deepcopy(trial)]
        self.snapshot["trials"][0]["workers"] += 1
        with self.assertRaisesRegex(ValueError, "trial configuration"):
            self.markdown()
        self.snapshot["trials"] = [trial]
        self.snapshot["freeze"]["high"]["workers"] += 1
        with self.assertRaisesRegex(ValueError, "frozen contention"):
            self.markdown()

    def test_reduced_rosters_validate_categories_membership_uniqueness_and_equal_concurrency(self):
        frozen = compositions()
        small = {k: v[:2] for k, v in frozen.items()}
        small["mixed"] = [small["tool_only"][0], small["transition_only"][1]]
        self.assertEqual(len(analyze([], groups=small)["trials"]), 54)
        for changed in ({"mixed": small["mixed"][:1]}, {"mixed": small["tool_only"]},
                        {"mixed": [small["mixed"][0], frozen["transition_only"][4]]},
                        {"tool_only": small["transition_only"]}, {"tool_only": ["x", "y"]},
                        {"mixed": [small["mixed"][0]] * 2}):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                analyze([], groups={**small, **changed})

    def test_admission_table_reduced_denominators_and_binding_to_original_baselines(self):
        design = self.snapshot["design"]
        original = design["compositions"]
        design["pool"] = {category: [{"instance_id": i, "recording_sha256": str(rank) * 64}
                                     for rank, i in enumerate(original[group], 1)]
                          for group, category in (("tool_only", "tool_intensive"),
                                                  ("transition_only", "transition_intensive"))}
        hashes = {a["instance_id"]: a["recording_sha256"] for group in design["pool"].values() for a in group}
        def baseline(group, ids):
            rows = []
            for i in ids:
                ok = i not in original["transition_only"][2:]
                rows.append({"instance_id": i, "started_ns": 100, "finished_ns": 200, "ok": ok, "replay_ok": ok,
                             "grade_ok": ok, "grade": "accepted" if ok else "not_verified",
                             "recording_sha256": hashes[i], "replay_outbound_requests": 0,
                             "relay": {"outbound_post_attempts": 0}})
            return {"trial_id": "cal-natural_two" if group == "mixed" else "admit-complement", "attempt": 1,
                    "policy": "B1", "composition": group, "setting": "natural_two", "workload_cpus": [2, 4],
                    "workers": 0, "agents": rows, "ok": all(r["ok"] for r in rows),
                    "cleanup": dict.fromkeys(ids, True),
                    "policy_evidence": {"policy": "B1", "design_hooks_enabled": False, "cleanup_ok": True,
                                        **dict.fromkeys(("before", "active", "after"),
                                                        {"state": "disabled", "enable_seq": "5"})},
                    "observer": {"ok": True, "policy": "B1", "enrollment": {"ok": True}, "scheduler": {"ok": True}}}
        primary = baseline("mixed", original["mixed"])
        rest = baseline("complement", complement(design))
        decision = reduced_rosters(design, primary, rest)
        self.snapshot["prior_attempts"] = [primary, dict(primary, attempt=2)]
        self.snapshot["admission"] = {"complement": rest, "decision": decision}
        design.update(original_compositions=original, compositions=decision["compositions"])
        self.freeze()
        self.snapshot["trials"] = [self.trial(d) for d in trial_order()]
        analysis = build_analysis(self.snapshot)
        text = self.markdown()
        self.assertEqual([c["normalized_individual_n"] for c in analysis["summary"]], [6] * 18)
        self.assertEqual(len(analysis["individuals"]), 108)
        self.assertIn("2 concurrent agents", text)
        self.assertIn("outside_balanced_prefix", text)
        self.assertIn("replay_unverified", text)
        self.assertIn("Across the 6 fully measured settings", text)
        self.assertEqual({row["instance_id"] for row in decision["candidates"]}, set(hashes))
        decision["candidates"][0]["reason"] = "unsubstantiated"
        with self.assertRaisesRegex(ValueError, "baseline qualification"):
            self.markdown()
