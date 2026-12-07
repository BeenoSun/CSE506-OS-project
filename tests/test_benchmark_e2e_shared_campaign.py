"""Drive the shared-core state machine with deterministic native and worker-only receipts."""
from collections import Counter
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_e2e_admission import complement
from benchmark_e2e_design import analyze, compositions, trial_order
from benchmark_e2e_shared import execute_shared, open_protocol
from test_benchmark_e2e_shared_design import observation, session, stamp


class Campaign:
    def __init__(self):
        groups = compositions()
        pool = {category: [{"instance_id": i, "recording_sha256": stamp(i)} for i in ids]
                for category, ids in (("tool_intensive", groups["tool_only"]),
                                      ("transition_intensive", groups["transition_only"]))}
        fresh = {"state": "planned", "active": None, "freeze": None, "characterization": [], "trials": [],
                 "prior_attempts": [], "host": {"workload_cpus": [2, 4]},
                 "design": {"compositions": groups, "pool": pool, "order": trial_order()}}
        self.state = open_protocol({"freeze": None, "trials": [], "state": "old_protocol"}, fresh)
        self.saved = {}
        self.native = []
        self.controls = []
        self.freezes = []
        self.fail_qualification = set()
        self.fail_singles = set()
        self.outcomes = {}
        self.native_pressure = True
        self.interrupt = lambda s: False

    def save(self, state):
        self.saved = deepcopy(state)
        if self.interrupt(state):
            raise KeyboardInterrupt

    def run(self, desc, ids, setting):
        name, attempt = desc["trial_id"], desc["attempt"]
        assert self.saved["active"] == desc
        self.native.append((name, attempt, list(ids)))
        if self.outcomes.get((name, attempt)) == "infrastructure":
            return {"ok": False, "infrastructure_error": True, "reason": "scheduler_attach_failed"}
        if name.startswith("qualify-"):
            failed = self.fail_singles if len(ids) == 1 else self.fail_qualification
            result = session(ids, failed=failed)
            result["composition"] = desc["composition"]
            return result
        if name.startswith("cal-shared-"):
            # A later unverified replay leaves a separately attested pressure window.
            metric = observation(setting, separated=setting["workers"] != 0, eligible=self.native_pressure)
            return {"ok": False, "reason": "replay_unverified", "calibration_window": {
                "eligible": metric["eligible"], "pressure": metric["pressure"]}}
        assert self.saved["freeze"][desc["contention"]] == setting
        agents = session(ids)["agents"]
        failed = self.outcomes.get((name, attempt)) == "workload"
        if failed:
            agents[-1].update(ok=False, replay_ok=False)
        return {"ok": not failed, "agents": agents}

    def freeze(self, qualification):
        self.freezes.append([r["trial_id"] for r in qualification])
        return {"archived": len(qualification)}

    def control(self, setting):
        assert self.saved["active"]["assigned_ids"] == []
        self.controls.append(setting["name"])
        metric = observation(setting, method="load_control", separated=setting["workers"] != 0)
        return {"scope": "stressor_only", "agent_count": 0, "ok": True, "pressure": metric["pressure"]}

    def drive(self):
        execute_shared(self.state, self.save, self.run, self.freeze, self.control)

    def resume(self):
        self.state = deepcopy(self.saved)
        self.interrupt = lambda s: False
        self.drive()


class SharedCampaignTests(unittest.TestCase):
    def test_qualification_failed_native_windows_and_54_measured_attempts(self):
        c = Campaign()
        groups, order = compositions(), trial_order()
        retry = groups["mixed"][0]
        c.fail_qualification = {retry}
        failed = order[5]["trial_id"]
        c.outcomes[failed, 1] = "workload"
        c.drive()
        state, shared = c.state, c.state["shared_core"]
        self.assertEqual(shared["previous"]["state"], "old_protocol")
        self.assertEqual([r["assigned_ids"] for r in shared["qualification"]],
                         [groups["mixed"], complement({"compositions": groups}), [retry]])
        self.assertEqual([r["policy"] for r in shared["qualification"]], ["B1"] * 3)
        self.assertEqual([r["ok"] for r in shared["qualification"]], [False, True, True])
        candidate = next(r for r in shared["decision"]["candidates"] if r["instance_id"] == retry)
        self.assertEqual([a["qualified"] for a in candidate["attempts"]], [False, True])
        self.assertEqual(shared["decision"]["compositions"], groups)
        self.assertEqual(c.freezes, [[r["trial_id"] for r in shared["qualification"]]])
        self.assertEqual(c.controls, [])
        self.assertEqual(state["freeze"]["method"], "native_window")
        self.assertEqual([r["setting"] for r in state["characterization"]], ["shared_natural", "shared_10"])
        self.assertTrue(all(r["ok"] is False and r["calibration_window"]["eligible"] for r in state["characterization"]))
        self.assertEqual(state["state"], "completed_with_failures")
        self.assertEqual([r["trial_id"] for r in state["trials"]], [r["trial_id"] for r in order])
        self.assertEqual(Counter((r["policy"], r["composition"], r["contention"]) for r in state["trials"]),
                         {(policy, composition, level): 3 for policy in ("B1", "B2", "B3")
                          for composition in groups for level in ("low", "high")})
        self.assertTrue(all(r["attempt"] == 1 and r["assigned_ids"] == groups[r["composition"]]
                            and r["workload_cpus"] == [2, 4] for r in state["trials"]))
        report = analyze(state["trials"], groups=groups)
        attempts = {r["trial_id"]: r for r in report["trials"]}
        self.assertEqual(attempts[failed]["status"], "failed")
        self.assertEqual(len(attempts[failed]["agents"]), 5)
        self.assertEqual((len(report["makespans"]), len(report["individuals"])), (53, 53 * 5))
        self.assertNotIn(failed, {r["trial_id"] for r in report["individuals"] + report["makespans"]})
        calls = list(c.native)
        c.resume()
        self.assertEqual(c.native, calls)

    def test_stressor_only_fallback_is_separate_from_native_windows_and_measured_trials(self):
        c = Campaign()
        c.native_pressure = False
        c.drive()
        state, shared = c.state, c.state["shared_core"]
        self.assertEqual([r["setting"] for r in state["characterization"]],
                         ["shared_natural", "shared_10", "shared_15", "shared_20"])
        self.assertTrue(all(r["ok"] is False and r["assigned_ids"] == compositions()["mixed"] and
                            not r["calibration_window"]["eligible"] for r in state["characterization"]))
        self.assertEqual(c.controls, ["shared_natural", "shared_10"])
        self.assertTrue(all(r["agent_count"] == 0 and r["assigned_ids"] == [] and r["scope"] == "stressor_only"
                            and r["policy"] == "B1" for r in shared["controls"]))
        self.assertEqual(shared["pressure_method"], "load_control")
        self.assertEqual(state["freeze"]["method"], "load_control")
        self.assertEqual(len(state["trials"]), 54)
        self.assertTrue(all(r["assigned_ids"] and r["composition"] != "workers_only" for r in state["trials"]))

    def test_underqualified_rosters_do_not_measure_or_freeze(self):
        c = Campaign()
        c.fail_qualification = set(compositions()["tool_only"])
        c.fail_singles = c.fail_qualification.copy()
        c.drive()
        self.assertEqual(c.state["state"], "insufficient_validated_workloads")
        self.assertEqual(len(c.state["shared_core"]["qualification"]), 7)
        self.assertEqual((c.state["characterization"], c.state["trials"], c.freezes, c.controls), ([], [], [], []))

    def test_active_calibration_crash_retries_only_that_intent(self):
        c = Campaign()
        target = "cal-shared-shared_10"
        c.interrupt = lambda s: (s["active"] or {}).get("trial_id") == target
        with self.assertRaises(KeyboardInterrupt):
            c.drive()
        self.assertIsNone(c.saved["freeze"])
        self.assertEqual(len(c.saved["characterization"]), 1)
        c.resume()
        self.assertEqual([(r["trial_id"], r["attempt"]) for r in c.state["characterization"]],
                         [("cal-shared-shared_natural", 1), (target, 2)])
        self.assertEqual([(r["trial_id"], r["reason"]) for r in c.state["prior_attempts"]],
                         [(target, "interrupted")])
        self.assertEqual(len(c.freezes), 1)

    def test_infrastructure_qualification_resume_preserves_other_sessions(self):
        c = Campaign()
        target = "qualify-patches-complement"
        c.outcomes[target, 1] = "infrastructure"
        c.drive()
        self.assertEqual(c.saved["state"], "qualification_failed")
        self.assertEqual(c.freezes, [])
        c.resume()
        qualification = c.state["shared_core"]["qualification"]
        self.assertEqual([(r["trial_id"], r["attempt"]) for r in qualification],
                         [("qualify-patches-mixed", 1), (target, 2)])
        self.assertEqual([r["trial_id"] for r in c.state["prior_attempts"]], [target])
        self.assertEqual(c.state["state"], "completed")

    def test_infrastructure_receipt_recovered_across_each_checkpoint_boundary(self):
        for checkpoint in ("before_failure_state", "after_archival"):
            with self.subTest(checkpoint=checkpoint):
                c = Campaign()
                target = trial_order()[0]["trial_id"]
                c.outcomes[target, 1] = "infrastructure"
                c.drive()
                self.assertEqual(c.saved["state"], "measurement_failed")
                failure, = c.saved["trials"]
                if checkpoint == "before_failure_state":
                    # Older durable snapshots can contain the receipt before the failure-state save.
                    c.saved["state"] = "measuring"
                else:
                    c.state = deepcopy(c.saved)
                    c.interrupt = lambda s: bool(s["prior_attempts"]) and not s["trials"]
                    with self.assertRaises(KeyboardInterrupt):
                        c.drive()
                c.resume()
                self.assertEqual(c.state["prior_attempts"], [failure])
                self.assertEqual(c.state["trials"][0]["attempt"], 2)
                self.assertEqual(c.state["state"], "completed")
                self.assertEqual(len(c.state["trials"]), 54)
                self.assertEqual([(name, attempt) for name, attempt, _ in c.native if name == target],
                                 [(target, 1), (target, 2)])
