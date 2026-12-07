from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_e2e_admission import complement, reduced_rosters, revise_rosters, verified_decision
from benchmark_e2e_design import characterization_settings, trial_order
from run_benchmark_e2e import execute


def digest(instance):
    return sha256(instance.encode()).hexdigest()


def plan():
    pools = {}
    for prefix, group in (("T", "tool_intensive"), ("F", "transition_intensive")):
        pools[group] = [{"instance_id": f"{prefix}{i}", "recording_sha256": digest(f"{prefix}{i}")}
                        for i in range(5)]
    return {"settings": characterization_settings([2, 4]), "order": trial_order()[:2], "pool": pools,
            "compositions": {"tool_only": [f"T{i}" for i in range(5)],
                             "transition_only": [f"F{i}" for i in range(5)], "mixed": ["T0", "F1", "T2", "F3", "T4"]}}


def receive(instances, composition, *, failures=()):
    agents = []
    for i in instances:
        valid = i not in failures
        agents.append({"instance_id": i, "ok": valid, "replay_ok": valid,
                       "grade_ok": True, "grade": "accepted", "started_ns": 10, "finished_ns": 20,
                       "recording_sha256": digest(i), "relay": {"outbound_post_attempts": 0},
                       "replay_outbound_requests": 0})
    state = {"state": "disabled", "enable_seq": "23"}
    return {"policy": "B1", "setting": "natural_two", "workload_cpus": [2, 4], "workers": 0,
            "composition": composition, "ok": all(a["ok"] for a in agents),
            "policy_evidence": {"policy": "B1", "design_hooks_enabled": False, "cleanup_ok": True,
                                "before": dict(state), "active": dict(state), "after": dict(state)},
            "observer": {"policy": "B1", "ok": True, "enrollment": {"ok": True}, "scheduler": {"ok": True}},
            "cleanup": dict.fromkeys(instances, True), "agents": agents}


def later_calibration(decision, failed, attempt=1, reason="offline_relay_failed"):
    receipt = receive(decision["compositions"]["mixed"], "mixed", failures=[failed])
    receipt.update(trial_id="cal-natural_one", attempt=attempt, setting="natural_one", workload_cpus=[2])
    for agent in receipt["agents"]:
        relay = agent["relay"]
        relay.update(journal_status="complete", divergence_count=0, categories={})
        if agent["instance_id"] == failed:
            agent["reason"] = reason
            if reason == "offline_relay_failed":
                relay.update(divergence_count=1, categories={"reason": {"request_signature_mismatch": 1}})
            elif reason == "replay_patch_mismatch":
                agent.update(grade="not_verified", grade_ok=False)
    return receipt


class EvaluationAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.design = plan()
        self.mixed = receive(self.design["compositions"]["mixed"], "mixed", failures=["F1"])
        self.rest = receive(complement(self.design), "complement", failures=["F0"])

    def test_complete_ten_ranked_trajectories_select_top_balanced_prefixes(self):
        self.assertEqual(complement(self.design), ["F0", "T1", "F2", "T3", "F4"])
        result = reduced_rosters(self.design, self.mixed, self.rest)
        self.assertTrue(result["ok"])
        self.assertEqual(result["concurrency"], 3)
        self.assertEqual(result["compositions"], {"tool_only": ["T0", "T1", "T2"],
                                                 "transition_only": ["F2", "F3", "F4"], "mixed": ["T0", "F3", "T2"]})
        by_id = {r["instance_id"]: r for r in result["candidates"]}
        self.assertEqual(len(by_id), 10)
        self.assertEqual((by_id["F1"]["replay_ok"], by_id["F1"]["grade_ok"], by_id["F1"]["rank"]),
                         (False, True, 2))
        self.assertTrue(by_id["T4"]["qualified"])
        self.assertFalse(by_id["T4"]["selected"])
        self.assertEqual(by_id["T4"]["reason"], "outside_balanced_prefix")

    def test_pressure_runtime_and_receipt_order_do_not_choose_a_roster(self):
        original = reduced_rosters(self.design, self.mixed, self.rest)
        for receipt in (self.mixed, self.rest):
            receipt["agents"].reverse()
            receipt["pressure"] = {"busy_fraction": 0.999}
            for index, agent in enumerate(receipt["agents"], 1):
                agent.update(finished_ns=agent["started_ns"] + index * 1_000_000_000, tool_cpu_ns=3 * index)
        self.assertEqual(original, reduced_rosters(self.design, self.mixed, self.rest))

    def test_all_accepted_retains_five_and_the_original_mixed_roster(self):
        groups = self.design["compositions"]
        mixed = receive(groups["mixed"], "mixed")
        rest = receive(complement(self.design), "complement")
        decision = reduced_rosters(self.design, mixed, rest)
        self.assertTrue(decision["ok"])
        self.assertEqual(decision["concurrency"], 5)
        self.assertEqual(decision["compositions"], groups)
        self.assertTrue(all(row["selected"] for row in decision["candidates"]))

    def test_replay_grade_interval_and_frozen_recording_each_required(self):
        for field, value, check in (("grade", "not_verified", "grade_ok"), ("finished_ns", 10, "interval_ok"),
                                    ("recording_sha256", "f" * 64, "tape_ok"),
                                    ("replay_outbound_requests", None, "offline_ok")):
            receipt = deepcopy(self.mixed)
            receipt["agents"][0][field] = value
            result = reduced_rosters(self.design, receipt, self.rest)
            target = next(r for r in result["candidates"] if r["instance_id"] == "T0")
            with self.subTest(field=field):
                self.assertFalse(target[check])
                self.assertFalse(target["qualified"])
                self.assertFalse(target["selected"])

    def test_too_few_in_a_category_retains_every_screened_outcome(self):
        rest = receive(complement(self.design), "complement", failures=["F0", "F2", "F4"])
        result = reduced_rosters(self.design, self.mixed, rest)
        self.assertFalse(result["ok"])
        self.assertEqual(result["concurrency"], 1)
        self.assertIsNone(result["compositions"])
        self.assertEqual(len(result["candidates"]), 10)
        self.assertFalse(any(r["selected"] for r in result["candidates"]))

    def test_clean_baseline_and_exact_rosters_required(self):
        for edit in (lambda r: r.update(policy="B3"), lambda r: r.update(infrastructure_error=True),
                     lambda r: r["observer"]["enrollment"].update(ok=False),
                     lambda r: r["policy_evidence"]["active"].update(state="enabled"),
                     lambda r: r["cleanup"].update(F0=False),
                     lambda r: r["agents"][0]["relay"].update(outbound_post_attempts=1),
                     lambda r: r["agents"][0].update(instance_id="F1")):
            changed = deepcopy(self.rest)
            edit(changed)
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                reduced_rosters(self.design, self.mixed, changed)

    def test_execute_admits_once_before_freezing_and_comparing_reduced_rosters(self):
        calls = []
        snapshot = {"state": "planned", "design": self.design, "active": None, "freeze": None,
                    "characterization": [], "trials": [], "prior_attempts": []}
        def trial(descriptor, members, setting):
            label = descriptor["trial_id"]
            calls.append((label, list(members)))
            if label == "cal-natural_two" and len(members) == 5:
                return self.mixed
            if label == "admit-complement":
                return self.rest
            self.assertEqual(len(members), 3)
            self.assertTrue(snapshot["admission"]["decision"]["ok"])
            if label.startswith("cal-"):
                self.assertIsNone(snapshot["freeze"])
            else:
                self.assertEqual(snapshot["freeze"]["high"]["name"], "natural_one")
            high = setting["name"] == "natural_one"
            return {"ok": True, "agents": [], "pressure": {"busy_fraction": 0.9 if high else 0.3,
                    "mean_waiting_per_cpu": 1.5 if high else 0.1, "elapsed_ns": 1_000_000, "sample_count": 4}}
        execute(snapshot, lambda _: None, trial)
        self.assertEqual(snapshot["state"], "characterization_failed")
        execute(snapshot, lambda _: None, trial)
        self.assertEqual(snapshot["state"], "completed")
        self.assertEqual([label for label, _ in calls], ["cal-natural_two", "cal-natural_two", "admit-complement",
                         "cal-natural_two", "cal-natural_one", *[r["trial_id"] for r in self.design["order"]]])
        self.assertEqual(calls[2][1], ["F0", "T1", "F2", "T3", "F4"])
        self.assertEqual(len(snapshot["prior_attempts"]), 2)
        self.assertEqual(snapshot["design"]["compositions"], snapshot["admission"]["decision"]["compositions"])

    def test_replacement_uses_next_previously_qualified_rank_and_preserves_prior_decision(self):
        initial = reduced_rosters(self.design, self.mixed, self.rest)
        unchanged = deepcopy(initial)
        failed = later_calibration(initial, "T0")
        revised = revise_rosters(self.design, initial, failed)
        self.assertEqual(initial, unchanged)
        self.assertEqual(revised["excluded_now"], ["T0"])
        self.assertEqual(revised["compositions"], {"tool_only": ["T1", "T2", "T3"],
                                                  "transition_only": ["F2", "F3", "F4"], "mixed": ["T1", "F3", "T3"]})
        candidates = {r["instance_id"]: r for r in revised["candidates"]}
        self.assertTrue(candidates["T0"]["admission_qualified"])
        self.assertFalse(candidates["T0"]["calibration_replay_ok"])
        self.assertTrue(candidates["T0"]["calibration_grade_ok"])
        self.assertFalse(candidates["F0"]["qualified"])
        self.assertFalse(candidates["F1"]["qualified"])
        failed["pressure"] = {"busy_fraction": 0.01}
        for record in failed["agents"]:
            record["finished_ns"] += 88_000_000_000
        self.assertEqual(revised, revise_rosters(self.design, initial, failed))

    def test_grade_mismatch_reduces_concurrency_if_no_eligible_replacement(self):
        initial = reduced_rosters(self.design, self.mixed, self.rest)
        revised = revise_rosters(self.design, initial, later_calibration(initial, "F3", reason="replay_patch_mismatch"))
        self.assertEqual(revised["excluded_now"], ["F3"])
        self.assertEqual(revised["concurrency"], 2)
        self.assertEqual(revised["compositions"]["transition_only"], ["F2", "F4"])
        insufficient = revise_rosters(self.design, revised, later_calibration(revised, "F4"))
        self.assertFalse(insufficient["ok"])
        self.assertIsNone(insufficient["compositions"])
        self.assertEqual([r["instance_id"] for r in insufficient["candidates"]
                          if r["qualified"] and r["category"] == "transition_intensive"], ["F2"])

    def test_uncertain_failure_never_replaces_a_trajectory(self):
        initial = reduced_rosters(self.design, self.mixed, self.rest)
        for edit in (lambda r: r.update(infrastructure_error=True), lambda r: r.update(policy="B3"),
                     lambda r: r.update(trial_id="r1-mixed-high-B1"),
                     lambda r: r["agents"][0].update(reason="trajectory_verification_failed"),
                     lambda r: r["agents"][0].update(reason="native_client_receipt_missing"),
                     lambda r: r["agents"][0]["relay"].update(journal_status="incomplete"),
                     lambda r: r["agents"][0]["relay"].update(categories={"reason": {"stream_error": 1}}),
                     lambda r: r["policy_evidence"].update(cleanup_ok=False)):
            failed = later_calibration(initial, "T0")
            edit(failed)
            with self.subTest(failed=failed), self.assertRaises(ValueError):
                revise_rosters(self.design, initial, failed)

    def test_revision_history_is_validated_in_order_against_distinct_archived_attempts(self):
        initial = reduced_rosters(self.design, self.mixed, self.rest)
        receipt1 = later_calibration(initial, "T0", 3)
        revision1 = revise_rosters(self.design, initial, receipt1)
        receipt2 = later_calibration(revision1, "F3", 4, "replay_patch_mismatch")
        revision2 = revise_rosters(self.design, revision1, receipt2)
        snapshot = {"design": dict(self.design, original_compositions=self.design["compositions"],
                                   compositions=revision2["compositions"]),
                    "prior_attempts": [dict(self.mixed, trial_id="cal-natural_two", attempt=n) for n in [1, 2]]
                                      + [receipt1, receipt2],
                    "admission": {"complement": self.rest, "decision": initial, "revisions": [
                        {"trial_id": "cal-natural_one", "attempt": 3, "decision": revision1},
                        {"trial_id": "cal-natural_one", "attempt": 4, "decision": revision2}]}}
        self.assertEqual(verified_decision(snapshot), revision2)
        for edit in (lambda s: s["admission"]["revisions"].reverse(),
                     lambda s: s["prior_attempts"].append(receipt2),
                     lambda s: s["admission"]["revisions"][1].update(attempt=42),
                     lambda s: s["admission"]["revisions"][0]["decision"].update(concurrency=9),
                     lambda s: s["design"].update(compositions=initial["compositions"])):
            damaged = deepcopy(snapshot)
            edit(damaged)
            with self.subTest(damaged=damaged), self.assertRaises(ValueError):
                verified_decision(damaged)


if __name__ == "__main__":
    unittest.main()
