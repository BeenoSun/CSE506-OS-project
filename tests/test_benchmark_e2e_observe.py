import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_e2e_observe import TrialObserver, cpu_snapshot, pressure_summary, scheduler_matches, scheduler_state


def point(ns, ticks, sched):
    return dict(ns=ns, ticks=ticks, sched=sched, schedstat_version=17)


class PressureTests(unittest.TestCase):
    def test_selected_cpu_delta_and_time_weighted_runnable(self):
        begin = point(1, {2: (10, 1), 3: (12, 3)}, {2: (10, 20, 3), 3: (20, 40, 4)})
        end = point(1_000_000_001, {2: (110, 51), 3: (112, 93)},
                    {2: (500_000_010, 500_000_020, 13), 3: (900_000_020, 1_000_000_040, 24)})
        result = pressure_summary(begin, end, [(1, 2), (500_000_001, 6)], period=.5)
        self.assertAlmostEqual(result["busy_fraction"], .70)
        self.assertEqual(result["waiting_ns"], 1_500_000_000)
        self.assertAlmostEqual(result["mean_waiting_per_cpu"], .75)
        self.assertEqual(result["mean_runqueue_delay_ns"], 50_000_000)
        self.assertEqual(result["sampled_excess_runnable_per_cpu"], 1)
        self.assertEqual(result["runnable_sample_coverage"], 1)
        self.assertEqual(result["per_cpu"]["2"]["timeslices"], 10)

    def test_missing_and_frozen_counters_have_no_reported_delay(self):
        begin = point(10, {2: (1, 0)}, {2: (10, 10, 1)})
        for sched in ({}, {2: (20, 10, 3)}, {2: (5, 12, 1)}):
            result = pressure_summary(begin, point(40, {2: (4, 1)}, sched), [(20, None)])
            self.assertFalse(result["counters_available"])
            self.assertIsNone(result["mean_runqueue_delay_ns"])
            self.assertIsNone(result["per_cpu"]["2"]["waiting_ns"])
            self.assertIsNone(result["sampled_excess_runnable_per_cpu"])
            self.assertEqual(result["runnable_sample_coverage"], 0)

    def test_real_zero_when_wait_counter_advances_on_another_cpu(self):
        begin = point(1, {0: (10, 3)}, {0: (100, 4, 7), 1: (100, 4, 7)})
        end = point(1001, {0: (12, 4)}, {0: (300, 4, 8), 1: (400, 6, 8)})
        result = pressure_summary(begin, end, [])
        self.assertTrue(result["counters_available"])
        self.assertEqual(result["mean_runqueue_delay_ns"], 0)

    def test_busy_excludes_idle_iowait_steal_and_duplicate_guest_ticks(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "stat").write_text("cpu2 10 1 2 30 7 3 6 5 8 3\n")
            (root / "schedstat").write_text("version 17\ncpu2 0 0 0 0 0 0 45 23 12\n")
            row = cpu_snapshot({2}, root)
            self.assertEqual(row["ticks"], {2: (64, 22)})
            self.assertEqual(row["sched"], {2: (45, 23, 12)})

    def test_scheduler_policy_and_lifetime(self):
        b1 = dict(state="disabled", ops=None, enable_seq="5", switch_all="0")
        b3 = dict(state="enabled", ops="agent_demo", enable_seq="6", switch_all="0")
        self.assertTrue(scheduler_matches(b1, b1, "B1"))
        self.assertTrue(scheduler_matches(b3, b3, "B3"))
        self.assertFalse(scheduler_matches(b1, b1, "B2"))
        self.assertFalse(scheduler_matches(b3, dict(b3, enable_seq="7"), "B3"))
        self.assertFalse(scheduler_matches(dict(b3, switch_all="1"), dict(b3, switch_all="1"), "B3"))


class ObserverTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "linux" and len(os.sched_getaffinity(0)) >= 2,
                         "requires two permitted Linux CPUs")
    def test_registered_native_tree_and_workers_under_fair_class(self):
        if scheduler_state()["state"] != "disabled":
            self.skipTest("control requires the default scheduler")
        selected, monitor = sorted(os.sched_getaffinity(0))[-2:]
        with tempfile.TemporaryDirectory() as directory:
            fake = Path(directory) / "codex"
            shutil.copy2("/bin/bash", fake)
            def pin(cpu):
                return lambda: os.sched_setaffinity(0, {cpu})
            with subprocess.Popen([fake, "-c", "/bin/sleep .55; exit 0"],
                                  preexec_fn=pin(selected)) as agent, \
                 subprocess.Popen(["/bin/sleep", ".65"], preexec_fn=pin(selected)) as worker, \
                 subprocess.Popen(["/bin/sleep", ".65"], preexec_fn=pin(monitor)) as service:
                with TrialObserver([selected], "B1", monitor_cpu=monitor, interval=.05) as observer:
                    observer.add_agent("A", agent.pid)
                    observer.add_worker("W", worker.pid)
                    observer.add_service("S", service.pid, cpus=[monitor])
                    observer.begin_interval()
                    agent.wait(timeout=3)
                    observer.end_interval()
                report = observer.report
                json.dumps(report)
                self.assertTrue(report["ok"], report)
                groups = {g["kind"]: g for g in report["enrollment"]["groups"]}
                for kind in groups:
                    self.assertGreater(groups[kind]["roles"][kind]["checks"], 0)
                self.assertGreater(groups["agent"]["roles"]["tool"]["checks"], 0)
                self.assertTrue(report["pressure"]["sample_count"] >= 2)
                self.assertGreater(report["pressure"]["runnable_sample_coverage"], .5)
                self.assertGreater(report["sampler_thread_cpu_ns"], 0)

    def test_explicit_ext_policy_without_actual_ext_enrollment_fails(self):
        observer = TrialObserver([1], "B3", monitor_cpu=2)
        disabled = {"policy": 7, "ext_enabled": 0, "affinity": [1], "ok": False}
        with patch("benchmark_e2e_policy.verify_task", return_value=disabled) as verify, \
             patch("benchmark_e2e_observe._stat", return_value=(b"R", 42)):
            observer._observe_thread("agent", "A", "agent", 101, 101, 42, {1}, 1)
        verify.assert_called_once_with(101, "B3", {1}, service=False)
        group = observer.observations[("agent", "A", "agent")]
        self.assertEqual(group["invalid_checks"], 1)
        self.assertEqual(group["mismatches"][0]["ext_enabled"], 0)

    def test_pid_reuse_during_class_check_does_not_count(self):
        observer = TrialObserver([1], "B1", monitor_cpu=2)
        valid = {"policy": 0, "ext_enabled": 0, "affinity": [1], "ok": True}
        with patch("benchmark_e2e_policy.verify_task", return_value=valid), \
             patch("benchmark_e2e_observe._stat", return_value=(b"R", 43)):
            observer._observe_thread("worker", "W", "worker", 101, 101, 42, {1}, 1)
        self.assertFalse(observer.observations)

    def test_invalid_allocations(self):
        with self.assertRaises(ValueError):
            TrialObserver([1, 2], "B1", monitor_cpu=2)
        with self.assertRaises(ValueError):
            TrialObserver([], "B2", monitor_cpu=0)
        with self.assertRaises(ValueError):
            TrialObserver([1], "invalid", monitor_cpu=0)


if __name__ == "__main__":
    unittest.main()
