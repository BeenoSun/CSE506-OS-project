from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_e2e_design as design
import run_benchmark_e2e as coordinator


def pressure(setting):
    high = setting["name"] != "natural_two"
    return {"busy_fraction": 0.95 if high else 0.45, "sample_count": 10, "elapsed_ns": 1_000_000,
            "mean_waiting_per_cpu": 1.2 if high else 0.1, "mean_runqueue_delay_ns": 150_000}


def passed(descriptor, instances, setting):
    return {"ok": True, "agents": [{"instance_id": i, "ok": True, "started_ns": 100, "finished_ns": 200}
                                   for i in instances], "pressure": pressure(setting)}


class EvaluationCoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.order = design.trial_order()
        self.groups = design.compositions()
        self.settings = design.characterization_settings([2, 4])
        self.snapshot = {"design": {"compositions": self.groups, "settings": self.settings, "order": self.order},
                         "state": "planned", "characterization": [], "freeze": None, "trials": [], "active": None,
                         "prior_attempts": []}
        self.saved = []
        self.calls = []

    def save(self, snapshot):
        self.saved.append(deepcopy(snapshot))

    def trial(self, descriptor, instances, setting):
        self.calls.append((deepcopy(descriptor), list(instances), deepcopy(setting)))
        return passed(descriptor, instances, setting)

    def test_comparison_uses_durable_eevdf_freeze_and_fixed_design(self):
        def dispatch(descriptor, instances, setting):
            self.assertTrue(self.saved)
            self.assertIsNotNone(self.saved[-1]["active"])
            if self.saved[-1]["freeze"] is None:
                self.assertEqual((descriptor["policy"], descriptor["composition"]), ("B1", "mixed"))
            else:
                self.assertEqual(setting, self.saved[-1]["freeze"][descriptor["contention"]])
            self.assertEqual(instances, self.groups[descriptor["composition"]])
            return self.trial(descriptor, instances, setting)

        coordinator.execute(self.snapshot, self.save, dispatch)
        self.assertEqual([r["setting"] for r in self.snapshot["characterization"]],
                         ["natural_two", "natural_one"])
        self.assertEqual([r["trial_id"] for r in self.snapshot["trials"]], [r["trial_id"] for r in self.order])
        self.assertEqual(len(self.calls), len(self.snapshot["characterization"]) + 54)
        self.assertIsNone(self.snapshot["active"])
        self.assertEqual(self.snapshot["state"], "completed")

    def test_freeze_recovered_after_persisting_the_decisive_characterization(self):
        self.snapshot["design"]["order"] = self.order[:1]
        def save_before_freeze(snapshot):
            self.save(snapshot)
            if len(snapshot["characterization"]) == 2 and snapshot["freeze"] is None:
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            coordinator.execute(self.snapshot, save_before_freeze, self.trial)
        restored = self.saved[-1]
        self.assertIsNone(restored["active"])
        self.assertEqual(len(self.calls), 2)
        coordinator.execute(restored, self.save, self.trial)
        self.assertEqual(restored["freeze"]["high"]["name"], "natural_one")
        self.assertEqual([c[0]["trial_id"] for c in self.calls],
                         ["cal-natural_two", "cal-natural_one", self.order[0]["trial_id"]])

    def test_failed_calibration_retains_diagnostics_before_an_explicit_resume(self):
        def fail_calibration(descriptor, instances, setting):
            self.assertEqual(descriptor["trial_id"], "cal-natural_two")
            return {"ok": False, "reason": "client_failed", "agents": [{"instance_id": instances[0], "ok": False}]}
        self.snapshot["design"]["order"] = self.order[:1]
        coordinator.execute(self.snapshot, self.save, fail_calibration)
        stopped = self.saved[-1]
        self.assertEqual(stopped["state"], "characterization_failed")
        self.assertIsNone(stopped["active"])
        self.assertIsNone(stopped["freeze"])
        self.assertEqual(stopped["characterization"], [])
        self.assertEqual(stopped["trials"], [])
        attempt, = stopped["prior_attempts"]
        self.assertEqual((attempt["attempt"], attempt["reason"], attempt["agents"][0]["ok"]),
                         (1, "client_failed", False))
        coordinator.execute(stopped, self.save, self.trial)
        self.assertEqual((self.calls[0][0]["trial_id"], self.calls[0][0]["attempt"]), ("cal-natural_two", 2))

    def test_interrupted_trial_gets_a_new_attempt_and_completed_trials_stay_done(self):
        self.snapshot["design"]["order"] = self.order[:2]
        interrupted_id = self.order[1]["trial_id"]
        def interrupt(descriptor, instances, setting):
            if descriptor["trial_id"] == interrupted_id:
                raise KeyboardInterrupt
            return self.trial(descriptor, instances, setting)
        with self.assertRaises(KeyboardInterrupt):
            coordinator.execute(self.snapshot, self.save, interrupt)
        restored = self.saved[-1]
        self.assertEqual(restored["active"]["trial_id"], interrupted_id)
        self.assertEqual([r["trial_id"] for r in restored["trials"]], [self.order[0]["trial_id"]])
        self.calls.clear()
        coordinator.execute(restored, self.save, self.trial)
        self.assertEqual([(d["trial_id"], d["attempt"]) for d, _, _ in self.calls], [(interrupted_id, 2)])
        previous, = restored["prior_attempts"]
        self.assertEqual((previous["trial_id"], previous["attempt"], previous["reason"]),
                         (interrupted_id, 1, "interrupted"))
        self.assertEqual(len(restored["trials"]), 2)

    def test_comparison_failure_preserves_per_agent_status_and_remaining_cells_run(self):
        self.snapshot["design"]["order"] = self.order[:2]
        def dispatch(descriptor, instances, setting):
            if descriptor["trial_id"] == self.order[0]["trial_id"]:
                return {"ok": False, "reason": "replay_diverged",
                        "agents": [{"instance_id": instances[0], "ok": False, "reason": "relay_mismatch"}]}
            return self.trial(descriptor, instances, setting)
        coordinator.execute(self.snapshot, self.save, dispatch)
        failed, passed_trial = self.saved[-1]["trials"]
        self.assertEqual((failed["ok"], failed["reason"], failed["agents"][0]["reason"]),
                         (False, "replay_diverged", "relay_mismatch"))
        self.assertTrue(passed_trial["ok"])
        self.assertEqual(self.saved[-1]["state"], "completed_with_failures")

    def test_scheduler_or_service_infrastructure_failure_stops_future_dispatch(self):
        self.snapshot["design"]["order"] = self.order[:2]
        def dispatch(descriptor, instances, setting):
            if descriptor["trial_id"] == self.order[0]["trial_id"]:
                return {"ok": False, "reason": "detach_failed", "infrastructure_error": True, "agents": []}
            return self.trial(descriptor, instances, setting)
        coordinator.execute(self.snapshot, self.save, dispatch)
        self.assertEqual(self.saved[-1]["state"], "measurement_failed")
        self.assertEqual([r["trial_id"] for r in self.snapshot["trials"]], [self.order[0]["trial_id"]])
        self.assertEqual([d["policy"] for d, _, _ in self.calls], ["B1", "B1"])

    def test_resume_archives_infrastructure_receipt_and_retries_only_that_cell(self):
        self.snapshot["design"]["order"] = self.order[:3]
        failed_id = self.order[1]["trial_id"]
        def first_run(descriptor, instances, setting):
            if descriptor["trial_id"] == failed_id:
                return {"ok": False, "infrastructure_error": True, "reason": "scheduler_attach_failed",
                        "agents": [{"instance_id": instances[0], "ok": False}]}
            return self.trial(descriptor, instances, setting)
        coordinator.execute(self.snapshot, self.save, first_run)
        durable = deepcopy(self.saved[-1])
        original_receipt = deepcopy(durable["trials"][-1])
        self.assertEqual(durable["state"], "measurement_failed")
        self.calls.clear()
        coordinator.execute(durable, self.save, self.trial)
        self.assertEqual([(d["trial_id"], d["attempt"]) for d, _, _ in self.calls],
                         [(failed_id, 2), (self.order[2]["trial_id"], 1)])
        self.assertEqual(durable["prior_attempts"], [original_receipt])
        self.assertEqual([r["trial_id"] for r in durable["trials"]], [r["trial_id"] for r in self.order[:3]])
        self.assertEqual(durable["state"], "completed")

    def test_no_policy_comparison_when_none_of_the_candidate_settings_separates(self):
        def constant(descriptor, instances, setting):
            receipt = self.trial(descriptor, instances, setting)
            receipt["pressure"] = pressure(self.settings[0])
            return receipt
        with self.assertRaisesRegex(ValueError, "separation thresholds"):
            coordinator.execute(self.snapshot, self.save, constant)
        self.assertEqual(len(self.snapshot["characterization"]), 4)
        self.assertIsNone(self.snapshot["freeze"])
        self.assertEqual(self.snapshot["trials"], [])
        self.assertEqual({(d["policy"], d["composition"]) for d, _, _ in self.calls}, {("B1", "mixed")})

    def test_mismatched_policy_or_cpu_receipt_cannot_replace_scheduled_intent(self):
        for changed in ({"ok": "success"}, {"ok": True, "workload_cpus": [99]}, {"ok": True, "policy": "B3"}):
            state = deepcopy(self.snapshot)
            self.saved.clear()
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                coordinator.execute(state, self.save, lambda *_: changed)
            self.assertEqual(self.saved[-1]["characterization"], [])
            self.assertEqual((self.saved[-1]["active"]["workload_cpus"], self.saved[-1]["active"]["policy"]),
                             ([2, 4], "B1"))

    def test_topology_uses_disjoint_physical_cores_and_respects_allowed_cpus(self):
        with tempfile.TemporaryDirectory() as folder:
            sysfs = Path(folder)
            for cpu, package, core in [(1, 0, 0), (2, 0, 1), (5, 0, 2), (7, 1, 0), (8, 0, 0), (9, 0, 1)]:
                topo = sysfs / f"cpu{cpu}/topology"
                topo.mkdir(parents=True)
                (topo / "physical_package_id").write_text(str(package))
                (topo / "core_id").write_text(str(core))
            host = coordinator.topology([9, 8, 7, 5, 2, 1], sysfs)
            self.assertEqual(host["physical_core_representatives"], [1, 2, 5, 7])
            self.assertEqual(host["workload_cpus"], [2, 5])
            self.assertEqual(host["service_cpus"], [1, 7])
            with self.assertRaisesRegex(ValueError, "separate"):
                coordinator.topology([1, 8, 2, 9, 5], sysfs)


if __name__ == "__main__":
    unittest.main()
