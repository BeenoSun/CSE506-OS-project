from contextlib import ExitStack
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_e2e_load_control as control


class LoadControlTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.state = {"state": "disabled", "ops": None, "enable_seq": "7", "switch_all": None}
        self.scheduler = stack.enter_context(patch.object(control, "scheduler_state", return_value=self.state))
        self.background_class = stack.enter_context(patch.object(control, "BackgroundWorkers"))
        self.workers = self.background_class.return_value
        self.workers.pids, self.workers.processes, self.workers.evidence = [], [], []
        self.observer_class = stack.enter_context(patch.object(control, "TrialObserver"))
        self.observer = self.observer_class.return_value
        self.observer.begin = {"ns": 1, "ticks": {2: (100, 20)}, "sched": {}, "schedstat_version": 17}
        self.observer.end = dict(self.observer.begin, ns=1_000_000_001, ticks={2: (200, 25)})
        self.observer.samples = [(i * 100_000_000 + 1, None) for i in range(10)]
        self.observer.interval = .1
        self.observer.report = {
            "monitor_enrollment": {"ok": True}, "observer_errors": [],
            "scheduler": {"ok": True}, "enrollment": {"groups": [], "ok": False},
            "pressure": {"busy_fraction": .9, "counters_available": True, "runnable_fallback_available": True},
        }
        self.sleep = stack.enter_context(patch.object(control.time, "sleep"))
        self.account = SimpleNamespace(pw_uid=1000, pw_gid=1000)

    def run_control(self, workers, profile=None):
        return control.load_control([2], 0, self.account, workers, profile, duration=1)

    def test_empty_uses_real_cpu_counter_deltas_and_zero_registered_tasks(self):
        result = self.run_control(0)
        self.assertTrue(result["ok"])
        self.assertEqual((result["scope"], result["agent_count"]), ("stressor_only", 0))
        self.assertEqual(result["pressure"]["busy_fraction"], .05)
        self.assertEqual(result["pressure"]["sampled_runnable_per_cpu"], 0)
        self.assertEqual(result["background"], [])
        self.assertTrue(result["cleanup"]["workers_reaped"])
        self.observer.add_worker.assert_not_called()
        self.observer_class.assert_called_once_with([2], "B1", monitor_cpu=0)
        self.sleep.assert_called_once_with(1)

    def test_busy_uses_registered_worker_evidence(self):
        self.workers.pids = [19, 21]
        self.workers.processes = [MagicMock(), MagicMock()]
        self.workers.evidence = [{"cpu_ns": 40}, {"cpu_ns": 48}]
        self.observer.report["enrollment"]["groups"] = [
            {"kind": "worker", "roles": {"worker": {"checks": 5, "invalid_checks": 0}}}
            for _ in self.workers.pids]
        profile = {"period_ms": 40, "busy_ms": 10}
        result = self.run_control(2, profile)
        self.assertTrue(result["ok"])
        self.assertEqual(result["worker_profile"], profile)
        self.assertEqual(result["background"], self.workers.evidence)
        self.assertEqual(result["pressure"]["busy_fraction"], .9)
        self.background_class.assert_called_once_with("B1", [2], 2, 1000, 1000, 21, worker_profile=profile)
        self.assertEqual([call.args for call in self.observer.add_worker.call_args_list], [(0, 19), (1, 21)])
        self.observer.report["enrollment"]["groups"][0]["roles"]["worker"]["invalid_checks"] = 1
        self.assertFalse(self.run_control(2, profile)["ok"])

    def test_changed_generation_or_incomplete_cleanup_fails(self):
        self.scheduler.side_effect = [self.state, dict(self.state, enable_seq="8")]
        process = MagicMock()
        process.poll.return_value = None
        self.workers.processes = [process]
        result = self.run_control(0)
        self.assertFalse(result["ok"])
        self.assertFalse(result["cleanup"]["workers_reaped"])
        self.assertFalse(result["cleanup"]["scheduler_unchanged"])

    def test_active_custom_scheduler_rejects_before_workers(self):
        self.scheduler.return_value = dict(self.state, state="enabled", ops="agent_demo")
        with self.assertRaises(RuntimeError):
            self.run_control(0)
        self.background_class.assert_not_called()

    def test_failure_unwinds_observer_and_workers(self):
        self.sleep.side_effect = RuntimeError("measurement interrupted")
        result = self.run_control(0)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_type"], "RuntimeError")
        self.observer.__exit__.assert_called_once()
        self.workers.__exit__.assert_called_once()


if __name__ == "__main__":
    unittest.main()
