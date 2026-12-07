from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_e2e_admission import complement
from benchmark_e2e_shared_design import select_shared, shared_decision, shared_settings, terminal_qualification_failure


def stamp(i):
    return sha256(i.encode()).hexdigest()


def design():
    pools = {}
    for prefix, category in (("T", "tool_intensive"), ("F", "transition_intensive")):
        pools[category] = [{"instance_id": instance, "recording_sha256": stamp(instance)}
                           for instance in [f"{prefix}{k}" for k in range(5)]]
    return {"pool": pools, "settings": shared_settings([2, 4]),
            "compositions": {"tool_only": [f"T{k}" for k in range(5)],
                             "transition_only": [f"F{k}" for k in range(5)], "mixed": ["T0", "F1", "T2", "F3", "T4"]}}


def session(ids, *, failed=()):
    agents = []
    for i in ids:
        ok = i not in failed
        agents.append({"instance_id": i, "policy": 0, "affinity": [2, 4], "ok": ok, "replay_ok": ok,
                       "grade_ok": True, "grade": "accepted", "started_ns": 10, "finished_ns": 20,
                       "recording_sha256": stamp(i), "relay": {"outbound_post_attempts": 0, "journal_status": "complete"},
                       "replay_outbound_requests": 0})
    state = {"state": "disabled", "enable_seq": "11"}
    return {"assigned_ids": list(ids), "policy": "B1", "setting": "shared_natural", "workers": 0,
            "workload_cpus": [2, 4], "composition": "qualification", "ok": all(a["ok"] for a in agents),
            "policy_evidence": {"policy": "B1", "design_hooks_enabled": False, "cleanup_ok": True,
                                "before": state, "active": state, "after": state},
            "observer": {"policy": "B1", "scheduler": {"ok": True}, "enrollment": {"ok": True}, "ok": True},
            "agents": agents, "cleanup": dict.fromkeys(ids, True)}


def observation(setting, *, separated=False, method="native_window", eligible=True):
    pressure = {"elapsed_ns": 12_000_000_000, "sample_count": 12, "busy_fraction": 0.9 if separated else 0.4,
                "mean_waiting_per_cpu": 0.9 if separated else 0.2}
    return {"policy": "B1", "setting": setting["name"], "workload_cpus": setting["workload_cpus"],
            "workers": setting["workers"], "worker_profile": setting.get("worker_profile"),
            "pressure": pressure if eligible else None, "eligible": eligible, "method": method,
            "assigned_ids": ["T0", "F1"] if method == "native_window" else []}


class SharedDesignTests(unittest.TestCase):
    def setUp(self):
        self.design = design()
        self.settings = self.design["settings"]
        self.mixed = session(self.design["compositions"]["mixed"], failed=["F1"])
        self.rest = session(complement(self.design), failed=["F0"])

    def test_exact_two_core_load_profiles(self):
        self.assertEqual([s["name"] for s in self.settings], ["shared_natural", "shared_10", "shared_15", "shared_20"])
        self.assertEqual([s["workers"] for s in self.settings], [0, 4, 4, 4])
        self.assertTrue(all(s["workload_cpus"] == [2, 4] for s in self.settings))
        self.assertEqual([s["worker_profile"] for s in self.settings[1:]],
                         [{"period_ms": 40, "busy_ms": k} for k in [10, 15, 20]])
        for bad in ([2], [2, 2], [2, 4, 6], [False, 4]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                shared_settings(bad)

    def test_attempts_all_originals_and_one_second_chance_only_for_missing_ids(self):
        first = shared_decision(self.design, [self.mixed, self.rest])
        self.assertEqual(first["concurrency"], 3)
        self.assertEqual(first["retry_ids"], ["F0", "F1"])
        self.assertEqual(len(first["candidates"]), 10)
        extra = [session(["F0"]), session(["F1"], failed=["F1"])]
        final = shared_decision(self.design, [self.mixed, self.rest, *extra])
        self.assertEqual(final["concurrency"], 4)
        self.assertEqual(final["compositions"]["tool_only"], ["T0", "T1", "T2", "T3"])
        self.assertEqual(final["compositions"]["mixed"], ["T0", "F2", "T2", "F4"])
        self.assertEqual(final["retry_ids"], [])
        self.assertEqual(final["missing_ids"], ["F1"])
        candidate = next(r for r in final["candidates"] if r["instance_id"] == "F0")
        self.assertEqual([r["qualified"] for r in candidate["attempts"]], [False, True])
        self.assertEqual(candidate["source"], "single")
        for posts in ([self.mixed], [self.rest, self.mixed], [self.mixed, self.rest, session(["T0"])],
                      [self.mixed, self.rest, *extra, session(["F1"])],
                      [self.mixed, self.rest, session(["F0", "F1"])]):
            with self.subTest(n=len(posts)), self.assertRaises(ValueError):
                shared_decision(self.design, posts)

    def test_individual_method_consistency_and_offline_fidelity(self):
        for key, value in (("policy", 7), ("affinity", [4]), ("replay_ok", False), ("grade", "different"),
                           ("finished_ns", 10), ("recording_sha256", "a" * 64), ("replay_outbound_requests", 1)):
            mixed = deepcopy(self.mixed)
            mixed["agents"][0][key] = value
            outcome = shared_decision(self.design, [mixed, self.rest])
            with self.subTest(field=key):
                self.assertIn("T0", outcome["missing_ids"])
        for edit in (lambda r: r.update(policy="B3"), lambda r: r.update(infrastructure_error=True),
                     lambda r: r["observer"]["enrollment"].update(ok=False), lambda r: r.update(setting="natural_two"),
                     lambda r: r.update(worker_profile={"period_ms": 40, "busy_ms": 10}),
                     lambda r: r["agents"][0]["relay"].update(outbound_post_attempts=1)):
            changed = deepcopy(self.rest)
            edit(changed)
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                shared_decision(self.design, [self.mixed, changed])

    def test_qualification_never_ranks_on_throughput_or_time(self):
        previous = shared_decision(self.design, [self.mixed, self.rest])
        for receipt in (self.mixed, self.rest):
            receipt["pressure"] = {"busy_fraction": 1}
            receipt["agents"].reverse()
            for rank, agent in enumerate(receipt["agents"], 1):
                agent.update(finished_ns=agent["started_ns"] + rank, tool_cpu_ns=rank ** 3)
        self.assertEqual(previous, shared_decision(self.design, [self.mixed, self.rest]))

    def test_singleton_that_diverges_before_any_tool_counts_as_an_unsuccessful_attempt(self):
        single = session(["F0"], failed=["F0"])
        single.update(infrastructure_error=True, reason="enrollment_or_pressure_unverified")
        single["observer"].update(ok=False, observer_errors=[], monitor_enrollment={"ok": True})
        single["observer"]["enrollment"].update(ok=False, external_tool_observed=False,
            groups=[{"kind": "agent", "roles": {"agent": {"invalid_checks": 0}}}])
        agent = single["agents"][0]
        agent.update(reason="offline_relay_failed", returncode=1)
        agent["relay"].update(divergence_count=1, categories={"reason": {"request_signature_mismatch": 1}})
        self.assertTrue(terminal_qualification_failure(single))
        result = shared_decision(self.design, [self.mixed, self.rest, single, session(["F1"])])
        self.assertEqual(result["missing_ids"], ["F0"])
        self.assertEqual(result["retry_ids"], [])
        row = next(r for r in result["candidates"] if r["instance_id"] == "F0")
        self.assertEqual((row["qualified"], row["enrollment_ok"], row["reason"]),
                         (False, False, "terminal_failure_before_tool"))
        native = deepcopy(single)
        native["agents"][0].update(reason="native_workflow_failed", native_reason="native_model_request_failed")
        self.assertTrue(terminal_qualification_failure(native))
        for edit in (lambda r: r.update(reason="scheduler_cleanup_failed"),
                     lambda r: r["observer"].update(observer_errors=["PermissionError"]),
                     lambda r: r["agents"][0].update(ok=True), lambda r: r["cleanup"].update(F0=False),
                     lambda r: r["observer"]["enrollment"].update(external_tool_observed=True),
                     lambda r: r["observer"]["enrollment"]["groups"][0]["roles"]["agent"].update(invalid_checks=1),
                     lambda r: r["agents"][0]["relay"].update(journal_status="incomplete"),
                     lambda r: r["agents"][0]["relay"].update(outbound_post_attempts=1),
                     lambda r: r["agents"][0]["relay"].update(categories={"reason": {"stream_error": 1}})):
            changed = deepcopy(single)
            edit(changed)
            with self.subTest(changed=changed):
                self.assertFalse(terminal_qualification_failure(changed))
                with self.assertRaises(ValueError):
                    shared_decision(self.design, [self.mixed, self.rest, changed])

    def test_earliest_distinguishable_native_window_precedes_any_load_control(self):
        natural, duty10, duty15, duty20 = self.settings
        rows = [observation(s, separated=n > 0, method="load_control") for n, s in enumerate(self.settings)]
        rows += [observation(natural), observation(duty10), observation(duty15, separated=True),
                 observation(duty20, separated=True)]
        # Verification can fail after the already validated native calibration window.
        rows[-2]["ok"] = False
        chosen = select_shared(self.settings, rows[::-1])
        self.assertEqual((chosen["method"], chosen["low"], chosen["high"]), ("native_window", natural, duty15))
        self.assertTrue(chosen["comparison"]["distinguishable"])

    def test_controls_remain_separate_and_cannot_rescue_another_methods_baseline(self):
        natural, duty10, duty15, _ = self.settings
        rows = [observation(natural), observation(duty10, eligible=False),
                observation(duty15, separated=True, method="load_control")]
        self.assertIsNone(select_shared(self.settings, rows))
        rows.append(observation(natural, method="load_control"))
        chosen = select_shared(self.settings, rows)
        self.assertEqual((chosen["method"], chosen["high"]), ("load_control", duty15))
        self.assertIsNone(select_shared(self.settings, [observation(s) for s in self.settings]))

    def test_settings_and_assigned_rosters_must_match(self):
        base = observation(self.settings[0])
        high = observation(self.settings[1], separated=True)
        self.assertIsNone(select_shared(self.settings, [base, dict(high, assigned_ids=["F1", "T0"])]))
        for bad in (dict(high, workers=3), dict(high, worker_profile={"period_ms": 50, "busy_ms": 10}),
                    dict(high, workload_cpus=[2]), dict(high, policy="B2"), dict(high, eligible=1)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                select_shared(self.settings, [base, bad])


if __name__ == "__main__":
    unittest.main()
