"""Exercise the additional 27 trials without starting workers or attaching a scheduler."""
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts/heavy"))

from benchmark_e2e_heavy_calibration import candidate_settings, select_high
from benchmark_e2e_heavy_design import heavy_order, load_revised
from benchmark_e2e_observe import pressure_summary


PROTOCOL = "ef" * 32


def pressure(original, *, utilization=0.96, waiting=1.5, delay=2_000_000):
    """Generate internally consistent per-CPU deltas, preserving the measured interval."""
    start, end = original["start_ns"], original["end_ns"]
    cpus = original["workload_cpus"]
    elapsed = end - start
    ticks = round(elapsed / 10_000_000)
    wait_ns = round(elapsed * waiting)
    timeslices = max(1, round(wait_ns / delay))
    before = {"ns": start, "ticks": {cpu: (0, 0) for cpu in cpus},
              "sched": {cpu: (0, 0, 0) for cpu in cpus}, "schedstat_version": 17}
    after = {"ns": end, "ticks": {cpu: (ticks, round(ticks * utilization)) for cpu in cpus},
             "sched": {cpu: (round(elapsed * utilization), wait_ns, timeslices) for cpu in cpus},
             "schedstat_version": 17}
    samples = [(t, 5) for t in range(start, end, 100_000_000)]
    return pressure_summary(before, after, samples)


def native_calibration(source, setting, *, full=None, active=None):
    """Retain the structure of the registered mixed calibration, replacing its background and counters."""
    r = deepcopy(source["characterization"][-1])
    r.update(setting=setting["name"], worker_profile=None, workers=setting["workers"], reliability_v2=True)
    r["pressure"] = pressure(r["pressure"], **(full or {}))
    r["observer"]["pressure"] = r["pressure"]
    w = r["calibration_window"]
    w["pressure"] = pressure(w["pressure"], **(active or {}))
    workers = r["background"]
    for index in range(len(workers), setting["workers"]):
        workers.append(dict(workers[-1], worker_index=index, pid=workers[-1]["pid"] + 1))
    for worker in workers:
        worker.update(load_mode="continuous", target_duty_fraction=1.0, busy_ms=0, period_ms=0,
                      worker_count=setting["workers"])
    return r


class HeavyContentionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = load_revised()
        cls.candidates = candidate_settings(cls.source["host"]["workload_cpus"])

    def test_balanced_matrix_keeps_the_prior_higher_load_order(self):
        order = heavy_order()
        self.assertEqual([r["order"] for r in order], list(range(1, 28)))
        pairs = Counter((r["composition"], r["policy"]) for r in order)
        self.assertEqual(len(pairs), 9)
        self.assertEqual(set(pairs.values()), {3})
        for new, old in zip(order, (r for r in self.source["design"]["order"] if r["contention"] == "high"), strict=True):
            self.assertEqual(new["trial_id"], "heavy-" + old["trial_id"])
            for key in ("policy", "composition", "repetition", "contention"):
                self.assertEqual(new[key], old[key])

    def test_unprivileged_plan_binds_the_prior_replay_and_proposes_only_new_trials(self):
        result = subprocess.run([sys.executable, "-I", str(ROOT / "scripts/heavy/run.py"), "--plan"],
                                check=True, capture_output=True, text=True)
        s = json.loads(result.stdout)
        self.assertEqual(s["heavy"]["source_sha256"],
                         "13f02a52b302ba734857e9ded69467cec831062c886a1987a6f9e6d215814345")
        self.assertEqual(s["heavy"]["replay_protocol_sha256"], self.source["reliability"]["protocol_sha256"])
        measured = json.loads((ROOT / "docs/evidence/followup08-heavy/snapshot.json").read_bytes())
        self.assertEqual(s["heavy"], measured["heavy"])
        self.assertEqual(s["design"], measured["design"])
        self.assertEqual(s["design"]["order"], heavy_order())
        self.assertEqual(s["design"]["compositions"], self.source["design"]["compositions"])
        self.assertEqual(s["design"]["settings"], self.candidates)
        self.assertEqual(s["state"], "planned")
        self.assertIsNone(s["freeze"])
        self.assertEqual((s["characterization"], s["trials"]), ([], []))

    def test_native_run_refuses_changed_runtime_before_creating_state(self):
        from heavy import run

        with patch.object(run.os, "geteuid", return_value=0), patch.object(run, "directory") as directory:
            with patch.object(run.heavy, "protocol_digest", return_value=PROTOCOL):
                with self.assertRaisesRegex(ValueError, "checkout 184eb77"):
                    run.campaign(1000)
            with patch.object(run.heavy, "protocol_digest", side_effect=ValueError("changed replay")):
                with self.assertRaisesRegex(ValueError, "checkout 184eb77"):
                    run.campaign(1000)
            directory.assert_not_called()

    def test_interrupted_session_and_infrastructure_failure_resume_into_new_directories(self):
        import benchmark_e2e_heavy as campaign

        state = campaign.new_campaign(self.source, protocol_sha256=PROTOCOL)
        order = heavy_order()
        target = order[2]["trial_id"]
        interrupted = order[1]["trial_id"]
        failures = {r["trial_id"] for r in self.source["trials"] if not r["ok"]}
        old_rows = {r["trial_id"]: r for r in self.source["trials"]}
        calls = []
        interrupt_armed = True

        def save(saved):
            nonlocal interrupt_armed
            intent = saved.get("active")
            if interrupt_armed and intent and intent["trial_id"] == interrupted:
                interrupt_armed = False
                raise KeyboardInterrupt

        def run(intent, ids, setting):
            self.assertEqual(intent, state["active"])
            self.assertEqual(ids, self.source["design"]["compositions"][intent["composition"]])
            self.assertEqual(len(ids), 5)
            self.assertEqual(intent["workload_cpus"], [2, 4])
            calls.append(intent["session_id"])
            if not state.get("freeze"):
                self.assertEqual(intent["policy"], "B1")
                receipt = native_calibration(self.source, setting)
            else:
                self.assertEqual(setting, state["freeze"]["high"])
                if intent["trial_id"] == target and intent["attempt"] == 1:
                    return {"reliability_v2": True, "ok": False, "infrastructure_error": True}
                receipt = old_rows[intent["trial_id"].removeprefix("heavy-")]
            return {key: deepcopy(receipt[key]) for key in (
                "ok", "agents", "pressure", "observer", "cleanup", "background",
                "policy_evidence", "reliability_v2", "calibration_window") if key in receipt}

        with self.assertRaises(KeyboardInterrupt):
            campaign.execute_heavy(state, save, run)
        self.assertEqual(state["active"]["trial_id"], interrupted)
        campaign.validate_snapshot(state, self.source, PROTOCOL)
        campaign.execute_heavy(state, save, run)
        self.assertEqual(state["state"], "measurement_failed")
        self.assertEqual([r["trial_id"] for r in state["trials"]], [r["trial_id"] for r in order[:2]])
        campaign.validate_snapshot(state, self.source, PROTOCOL)
        campaign.execute_heavy(state, save, run)
        self.assertEqual(state["state"], "completed_with_failures")
        self.assertEqual(state["trials"][1]["attempt"], 2)
        self.assertEqual(state["trials"][2]["attempt"], 2)
        self.assertEqual(len(calls), len(set(calls)))
        self.assertEqual([r["trial_id"] for r in state["trials"]], [r["trial_id"] for r in order])
        self.assertEqual({r["trial_id"].removeprefix("heavy-") for r in state["trials"] if not r["ok"]}, failures)
        campaign.validate_snapshot(state, self.source, PROTOCOL)
        campaign.execute_heavy(state, save, lambda *args: self.fail("completed campaign reran a trial"))
        for mismatch in ("source", "protocol", "placement", "trial order", "freeze"):
            with self.subTest(mismatch=mismatch):
                altered = deepcopy(state)
                if mismatch == "source":
                    altered["heavy"]["source_sha256"] = "00" * 32
                elif mismatch == "protocol":
                    altered["heavy"]["protocol_sha256"] = "00" * 32
                elif mismatch == "placement":
                    altered["trials"][0]["workload_cpus"] = [2, 5]
                elif mismatch == "trial order":
                    altered["trials"][:2] = reversed(altered["trials"][:2])
                else:
                    altered["freeze"]["high"]["workers"] += 1
                with self.assertRaises(ValueError):
                    campaign.validate_snapshot(altered, self.source, PROTOCOL)

    def test_full_run_and_active_window_must_each_meet_all_three_targets(self):
        setting = self.candidates[0]
        good = native_calibration(self.source, setting)
        winner = select_high(self.candidates, [good])
        self.assertEqual(winner["high"], setting)
        self.assertEqual(winner["method"], "native_window")
        for scope in ("full", "active"):
            for metric, value in (("utilization", 0.88), ("waiting", 0.8), ("delay", 700_000)):
                with self.subTest(scope=scope, metric=metric):
                    receipt = native_calibration(self.source, setting, **{scope: {metric: value}})
                    self.assertIsNone(select_high(self.candidates, [receipt]))

    def test_candidate_order_is_prospective_and_stops_at_first_qualifying_load(self):
        first, second = self.candidates
        good = native_calibration(self.source, second)
        lower = native_calibration(self.source, first, full={"utilization": 0.88})
        self.assertEqual(select_high(self.candidates, [lower, good])["high"], second)
        with self.assertRaises(ValueError):
            select_high(self.candidates, [good])
        with self.assertRaises(ValueError):
            select_high(self.candidates, [native_calibration(self.source, first), good])

    def test_calibration_requires_verified_window_and_genuine_offline_run(self):
        setting = self.candidates[0]
        for defect in ("window", "outbound", "enrollment", "worker", "observer"):
            with self.subTest(defect=defect):
                row = native_calibration(self.source, setting)
                if defect == "window":
                    row["calibration_window"]["eligible"] = False
                elif defect == "outbound":
                    row["agents"][0]["relay"]["outbound_post_attempts"] = 1
                elif defect == "enrollment":
                    row["calibration_window"]["agents"][0]["native_covered_window"] = False
                elif defect == "worker":
                    row["background"][0]["finished_ns"] = row["pressure"]["start_ns"]
                else:
                    row["observer"]["ok"] = False
                if defect == "window":
                    self.assertIsNone(select_high(self.candidates, [row]))
                else:
                    with self.assertRaises(ValueError):
                        select_high(self.candidates, [row])


if __name__ == "__main__":
    unittest.main()
