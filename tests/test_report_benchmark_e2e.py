from copy import deepcopy
from pathlib import Path
import sys
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from benchmark_e2e_admission import complement, reduced_rosters, revise_rosters
from benchmark_e2e_shared import pressure_observations
from benchmark_e2e_shared_design import select_shared, shared_decision, shared_settings
from benchmark_e2e_design import analyze, characterization_settings, compositions, freeze_contention, trial_order
from report_benchmark_e2e import build_analysis, policy_comparisons, render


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
        self.assertNotIn("### Observed policy modes", text)

    def test_valid_trial_without_reference_still_reports_raw_time(self):
        self.freeze()
        descriptor = trial_order()[1]
        self.assertEqual(descriptor["policy"], "B2")
        self.snapshot["trials"] = [self.trial(descriptor)]
        text = self.markdown()
        self.assertIn("1 passed, 0 failed and 53 have no receipt", text)
        self.assertIn("1 / 0 / 2 | 0 | 1.000 | — | 1.000 | — |", text)
        self.assertIn("| B2 | 1 | 5 / 5 | 5 / 5 | 1 / 1 | 1 / 1 | 1 / 1 | 1 / 1 |", text)
        self.assertIn("| B2 | unrecorded (1) | 1 | 0 | 0 / 1 | — | — |", text)
        self.assertNotIn("![", text)
        self.assertNotIn("Effect of refined preference", text)

    def test_policy_modes_and_admissions_include_failed_comparison_trials(self):
        self.freeze()
        receipts = {
            "B1": [(True, {"design_hooks_enabled": False, "active": {"state": "disabled"}})],
            "B2": [(False, {"attached": {"real_policy": "off"},
                            "policy_accounting": {"complete": True, "policy_admissions": 0}})],
            "B3": [(True, {"attached": {"real_policy": "refined"},
                           "policy_accounting": {"complete": True, "policy_admissions": 1000}}),
                   (False, {"attached": {"real_policy": "refined"},
                            "policy_accounting": {"complete": True, "policy_admissions": 37}}),
                   (False, {"policy_accounting": {"complete": False, "policy_admissions": 501}})],
        }
        for policy, outcomes in receipts.items():
            slots = (r for r in self.snapshot["design"]["order"] if r["policy"] == policy)
            for slot, (ok, arm) in zip(slots, outcomes):
                trial = self.trial(slot)
                trial.update(ok=ok, policy_evidence=arm)
                if not ok:
                    trial["reason"] = "replay_failed"
                self.snapshot["trials"].append(trial)
        text = self.markdown()
        self.assertIn("| B1 | EEVDF without hooks (1) | 1 | 0 | — | — | — |", text)
        self.assertIn("| B2 | off (1) | 0 | 1 | 1 / 1 | 0 | 0 |", text)
        self.assertIn("| B3 | refined (2), unrecorded (1) | 1 | 2 | 2 / 3 | 1,037 | 37 |", text)

    def test_complete_accounting_requires_a_nonnegative_admission_count(self):
        self.freeze()
        trial = self.trial(next(r for r in trial_order() if r["policy"] == "B2"))
        self.snapshot["trials"] = [trial]
        for count in (None, -1, True):
            trial["policy_evidence"]["policy_accounting"] = {"complete": True, "policy_admissions": count}
            with self.subTest(count=count), self.assertRaisesRegex(ValueError, "preferred admission count"):
                self.markdown()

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
        self.assertIn("If replay failure rates differ by policy", text)

    def test_normalized_results_with_no_complete_comparison_explain_selection(self):
        self.freeze()
        self.snapshot["trials"] = [self.trial(r) for r in trial_order()
                                   if r["composition"] == "tool_only" and r["contention"] == "low"]
        failed = next(r for r in self.snapshot["trials"] if r["policy"] == "B3")
        failed.update(ok=False, reason="replay_failed")
        failed["agents"][0].update(ok=False, replay_ok=False, reason="replay_failed")
        section = self.markdown().split("### Effect of refined preference\n", 1)[1].split("\n## ", 1)[0]
        self.assertIn("No setting has three verified repetitions for every policy.", section)
        self.assertIn("The available timing estimates describe successful trials only.", section)
        self.assertIn("If replay failure rates differ by policy", section)
        self.assertNotIn("Individual geometric mean change", section)

    def test_partial_b3_relative_to_b2_ranges_require_both_normalized_endpoints(self):
        groups = self.snapshot["design"]["compositions"]
        result = analyze([], groups=groups)
        values = {("tool_only", "low"): {"B2": (1.2, 0.8), "B3": (1.08, 0.96)},
                  ("mixed", "high"): {"B2": (0.8, 1.25), "B3": (1.0, 1.0)},
                  ("transition_only", "low"): {"B2": (0.1, None), "B3": (9.0, 9.0)}}
        for cell in result["summary"]:
            pair = values.get((cell["composition"], cell["contention"]), {}).get(cell["policy"])
            if pair:
                cell.update(trials_passed=1, normalized_individual_n=len(groups[cell["composition"]]),
                            normalized_makespan_n=int(pair[1] is not None), normalized_individual_geomean=pair[0],
                            normalized_median_makespan=pair[1])
        text = "\n".join(policy_comparisons(result, groups))
        self.assertIn("Across 2 of 6 planned settings, successful-trial B3 versus B2 differences ranged "
                      "from -10.00% to +25.00% for individual geometric means and from -20.00% to +20.00% "
                      "for median makespans.", text)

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

    def admit(self):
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
                             "relay": {"outbound_post_attempts": 0, "journal_status": "complete"}})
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
        return baseline

    def test_admission_table_reduced_denominators_and_binding_to_original_baselines(self):
        self.admit()
        decision = self.snapshot["admission"]["decision"]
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
        self.assertNotIn("If replay failure rates differ by policy", text)
        self.assertEqual({row["instance_id"] for row in decision["candidates"]},
                         set(self.snapshot["design"]["original_compositions"]["tool_only"] +
                             self.snapshot["design"]["original_compositions"]["transition_only"]))
        decision["candidates"][0]["reason"] = "unsubstantiated"
        with self.assertRaisesRegex(ValueError, "baseline qualification"):
            self.markdown()

    def test_revisions_show_actual_trigger_replacements_and_later_shortage(self):
        baseline = self.admit()
        design, admission = self.snapshot["design"], self.snapshot["admission"]
        decision = admission["decision"]
        changes = admission["revisions"] = []
        for attempt, failed_index in [(1, 0), (2, 1)]:
            ids = decision["compositions"]["mixed"]
            failed = baseline("mixed", ids)
            failed.update(trial_id="cal-natural_one", attempt=attempt, ok=False,
                          setting="natural_one", workload_cpus=[2])
            failed["agents"][failed_index].update(ok=False, replay_ok=False, grade_ok=False,
                                                  grade="not_verified", reason="replay_patch_mismatch")
            self.snapshot["prior_attempts"].append(failed)
            revised = revise_rosters(design, decision, failed)
            changes.append({"trial_id": failed["trial_id"], "attempt": attempt, "decision": revised})
            if revised["ok"]:
                design["compositions"] = revised["compositions"]
                expected = revised["compositions"]["tool_only"][-1]
                text = self.markdown()
                self.assertIn("Roster revision after `cal-natural_one`, attempt 1", text)
                self.assertIn(f"`{ids[0]}` (`calibration_patch_mismatch`)", text)
                self.assertIn(f"| Tool-intensive | `{ids[0]}` | `{expected}` |", text)
            decision = revised
        self.assertFalse(decision["ok"])
        text = self.markdown()
        self.assertIn("Roster revision after `cal-natural_one`, attempt 2", text)
        self.assertIn("No roster advanced to policy comparison", text)
        self.assertNotIn("Concurrent instances in each repetition", text)
        changes[0]["attempt"] = 4
        with self.assertRaisesRegex(ValueError, "revision reference"):
            self.markdown()

    def shared_protocol(self, qualify=True):
        baseline = self.admit()
        old = deepcopy(self.snapshot)
        design = self.snapshot["design"]
        design["compositions"] = design.pop("original_compositions")
        self.snapshot.pop("admission")
        self.snapshot.update(host={"workload_cpus": [2, 4]}, prior_attempts=[])
        design["settings"] = shared_settings([2, 4])
        shared = self.snapshot["shared_core"] = {"previous": old, "qualification": [], "controls": []}
        if qualify:
            for kind, ids in (("mixed", design["compositions"]["mixed"]), ("complement", complement(design))):
                row = baseline(kind, ids)
                row.update(assigned_ids=ids.copy(), setting="shared_natural", trial_id="qualify-" + kind)
                for a in row["agents"]:
                    a.update(policy=0, affinity=[2, 4])
                shared["qualification"].append(row)
            decision = shared["decision"] = shared_decision(design, shared["qualification"])
            design["compositions"] = decision["compositions"]
        return design, shared

    def add_pressures(self, method):
        snap, shared = self.snapshot, self.snapshot["shared_core"]
        saved = snap["characterization"] if method == "native_window" else shared["controls"]
        ids = snap["design"]["compositions"]["mixed"] if method == "native_window" else []
        for index, setting in enumerate(snap["design"]["settings"][:2]):
            pressure = {"elapsed_ns": 12_000_000_000, "sample_count": 24, "busy_fraction": 0.2 + 0.3 * index,
                        "mean_waiting_per_cpu": 0.1 + index, "mean_runqueue_delay_ns": 100_000}
            r = {**setting, "trial_id": method + setting["name"], "setting": setting["name"], "assigned_ids": ids,
                 "policy": "B1", "ok": method == "load_control"}
            if method == "native_window":
                r.update(agents=[{"instance_id": i, "replay_ok": False, "grade_ok": True} for i in ids],
                         calibration_window={"eligible": True, "reason": "verified_calibration_window", "pressure": pressure,
                                             "start_ns": 100, "end_ns": 12_000_000_100, "duration_ns": 12_000_000_000,
                                             "elapsed_ns": 12_000_000_000, "agents": [
                                                 {"instance_id": i, "verified_initial_exchange": True, "zero_outbound": True,
                                                  "native_covered_window": True} for i in ids]})
            else:
                r.update(pressure=pressure, scope="stressor_only", agent_count=0, requested_duration_seconds=12,
                         worker_enrollment={"ok": True}, monitor_enrollment={"ok": True}, scheduler={"ok": True},
                         cleanup={"workers_reaped": True, "scheduler_unchanged": True})
            saved.append(r)
        shared["pressure_method"] = method
        snap["freeze"] = select_shared(snap["design"]["settings"], pressure_observations(snap, method))

    def test_shared_pending_qualification_does_not_claim_a_roster_or_result(self):
        self.shared_protocol(qualify=False)
        text = self.markdown()
        self.assertIn("has not committed a two-core workload roster", text)
        self.assertIn("shared_core.previous", text)
        self.assertIn("--shared-cores --run", text)
        self.assertNotIn("Concurrent instances in each repetition", text)
        self.assertNotIn("![", text)

    def test_native_pressure_window_can_validate_even_when_full_workflow_fails(self):
        self.shared_protocol()
        self.add_pressures("native_window")
        text = self.markdown()
        self.assertIn("from the concurrent native replay measurements", text)
        self.assertIn("0 / 2 | 2 / 2", text)
        self.assertIn("All 54 planned trials remain unmeasured", text)
        self.snapshot["characterization"][0]["calibration_window"]["agents"][0]["zero_outbound"] = False
        with self.assertRaisesRegex(ValueError, "offline evidence"):
            self.markdown()

    def test_worker_only_pressure_requires_full_worker_verification(self):
        self.shared_protocol()
        self.add_pressures("load_control")
        text = self.markdown()
        self.assertIn("from the stressor-only control measurements", text)
        self.assertIn("without native agents", text)
        self.snapshot["shared_core"]["controls"][0]["cleanup"]["workers_reaped"] = False
        with self.assertRaisesRegex(ValueError, "cleanup evidence"):
            self.markdown()
