"""Timing and competing-worker denominators for the matched policy comparison."""
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from compare_process_preference import compare, summarize_policy, transition_samples, worker_progress


def wake_pair(window, seq, candidate, decision, enqueue, running):
    shared = {"type": "runtime_trace", "seq": seq, "window_id": window,
              "pid": 100, "tid": 102, "wake_candidate": candidate,
              "waking_ns": decision - 2, "wake_stack_done_ns": decision}
    return [{**shared, "kind": "enqueue", "ts_ns": enqueue},
            {**shared, "kind": "running", "ts_ns": running}]


def window(phase, endpoint, at):
    return {"phase": phase, "pid": 100,
            "next": {"event": endpoint, "entry_ns": at} if endpoint else None}


class TransitionComparisonTests(unittest.TestCase):
    def test_repeated_flags_count_once_each_and_keep_first_and_last_landmarks(self):
        windows = {5: window("model", "PreToolUse", 240)}
        # An irrelevant early wake, two TCP verdicts and a verdict just after
        # the endpoint. Its waking timestamp falls before the hook entry.
        rows = (wake_pair(5, 1, 0, 60, 63, 72) +
                wake_pair(5, 2, 1, 100, 105, 125) +
                wake_pair(5, 3, 1, 190, 194, 205) +
                wake_pair(5, 4, 1, 241, 242, 249))
        sample, = transition_samples(windows, rows)
        self.assertEqual(sample["outcome"], "PreToolUse")
        self.assertEqual(sample["late_flags"], 1)
        self.assertEqual(sample["first_to_boundary_ns"], 140)
        self.assertEqual(sample["last_to_boundary_ns"], 50)
        self.assertEqual(sample["first_queue_ns"], 20)
        self.assertEqual(sample["queue_ns"], [20, 11])
        self.assertEqual(sample["sum_queue_ns"], 31)

    def test_terminal_and_missing_opportunities_remain_separate_windows(self):
        windows = {5: window("model", "Stop", 180),
                   6: window("continuation", "PreModelRequest", 315),
                   7: window("tool", "PreModelRequest", 430),
                   8: window("model", None, None)}
        rows = wake_pair(5, 9, 1, 125, 132, 153) + wake_pair(6, 10, 0, 250, 260, 287)
        samples = {row["window_id"]: row for row in transition_samples(windows, rows)}
        self.assertEqual(set(samples), {5, 6, 8})
        self.assertEqual(samples[5]["outcome"], "Stop")
        self.assertEqual(samples[5]["first_to_boundary_ns"], 55)
        self.assertEqual(samples[6]["outcome"], "PreModelRequest")
        self.assertIsNone(samples[6]["first_to_boundary_ns"])
        self.assertIsNone(samples[6]["first_queue_ns"])
        self.assertEqual(samples[6]["queue_ns"], [])
        self.assertEqual(samples[8]["outcome"], "unobserved")

    def test_continuation_candidate_at_boundary_has_zero_remaining_latency(self):
        rows = wake_pair(9, 12, 2, 400, 404, 410)
        sample, = transition_samples({9: window("continuation", "PreModelRequest", 400)}, rows)
        self.assertEqual(sample["outcome"], "PreModelRequest")
        self.assertEqual(sample["first_to_boundary_ns"], 0)
        self.assertEqual(sample["late_flags"], 0)
        self.assertEqual(sample["queue_ns"], [6])


class WorkerComparisonTests(unittest.TestCase):
    def test_cpu_fraction_and_work_rate_share_the_trial_wall_denominator(self):
        second = 1_000_000_000
        rows = [{"type": "run_start", "ts_ns": 20 * second},
                {"type": "background", "pid": 123, "ts_ns": 24 * second,
                 "cpu_ns": 2 * second, "rounds": 200},
                {"type": "background", "pid": 124, "ts_ns": 25 * second,
                 "cpu_ns": second, "rounds": 100}]
        progress = worker_progress(rows)
        self.assertEqual(progress["observation_ns"], 5 * second)
        self.assertEqual(progress["combined_cpu_ns"], 3 * second)
        self.assertAlmostEqual(progress["combined_cpu_fraction"], 0.6)
        self.assertAlmostEqual(progress["combined_rounds_per_second"], 60.0)
        self.assertEqual(len(progress["workers"]), 2)

    def test_measured_loop_envelope_excludes_launch_and_reporting_delays(self):
        second = 1_000_000_000
        rows = [{"type": "run_start", "ts_ns": 20 * second},
                {"type": "background", "pid": 123, "ts_ns": 29 * second,
                 "measured_loop_start_ns": 22 * second, "measured_loop_end_ns": 25 * second,
                 "cpu_ns": second, "rounds": 100},
                {"type": "background", "pid": 124, "ts_ns": 30 * second,
                 "measured_loop_start_ns": 23 * second, "measured_loop_end_ns": 27 * second,
                 "cpu_ns": 2 * second, "rounds": 200}]
        progress = worker_progress(rows)
        self.assertEqual(progress["observation_ns"], 10 * second)
        self.assertEqual(progress["loop_envelope_ns"], 5 * second)
        self.assertAlmostEqual(progress["loop_cpu_fraction"], 0.6)
        self.assertAlmostEqual(progress["loop_rounds_per_second"], 60.0)
        self.assertAlmostEqual(progress["combined_rounds_per_second"], 30.0)
        workers = {worker["pid"]: worker for worker in progress["workers"]}
        self.assertEqual(workers[123]["loop_wall_ns"], 3 * second)
        self.assertAlmostEqual(workers[123]["loop_cpu_fraction"], 1 / 3, places=6)
        self.assertEqual(workers[124]["loop_wall_ns"], 4 * second)
        self.assertAlmostEqual(workers[124]["loop_cpu_fraction"], 0.5)


class AdmissionPressureTests(unittest.TestCase):
    def test_repeated_admissions_group_by_process_and_activation(self):
        # The two processes activate at the same timestamp. In the model
        # process, a later distinct TID uses the same activation.
        windows = {1: {"phase": "model"}, 2: {"phase": "continuation"},
                   3: {"phase": "model"}, 4: {"phase": "model"}}
        admissions = [
            {"pid": 101, "activation_ns": 80, "window_id": 1, "tid": 105, "enq_flags": 9},
            {"pid": 101, "activation_ns": 80, "window_id": 1, "tid": 105, "enq_flags": 0},
            {"pid": 101, "activation_ns": 80, "window_id": 1, "tid": 107, "enq_flags": 1},
            {"pid": 201, "activation_ns": 80, "window_id": 2, "tid": 205, "enq_flags": 1},
            {"pid": 201, "activation_ns": 80, "window_id": 2, "tid": 205, "enq_flags": 8}]
        report = summarize_policy({"admissions": admissions,
                                   "activations": [{"candidate": 1}, {"candidate": 2}]}, windows)
        self.assertEqual(report["admissions"], 5)
        self.assertEqual(report["readmissions_within_activation"], 3)
        self.assertEqual(report["nonwake_admissions"], 2)
        self.assertEqual(report["distinct_admitted_tids"], 3)
        self.assertEqual(report["activations_admitting_multiple_tids"], 1)
        model = report["admissions_by_source_phase"]["model"]
        self.assertEqual(model["windows"], 3)
        self.assertEqual(model["windows_with_admissions"], 1)
        self.assertEqual(model["per_window_max"], 3)
        self.assertEqual(model["per_window_mean"], 1.0)


class MatchedBuildTests(unittest.TestCase):
    def test_incomplete_declared_batch_fails_before_measurement(self):
        with tempfile.TemporaryDirectory() as name:
            batch = Path(name)
            modes = ["off", "single", "process"]
            for index, mode in enumerate(modes, 1):
                (batch / f"trial-{index}-{mode}").mkdir()
            (batch / "batch.json").write_text(json.dumps({"trial_order": modes + list(reversed(modes))}))
            with patch("compare_process_preference.read_trial") as reader:
                with self.assertRaisesRegex(ValueError, "incomplete batch"):
                    compare(batch)
                reader.assert_not_called()

    def test_distinct_runtime_inputs_cannot_be_pooled(self):
        with tempfile.TemporaryDirectory() as name:
            batch = Path(name)
            for index, mode in enumerate(("off", "single", "process"), 1):
                (batch / f"trial-{index}-{mode}").mkdir()
            (batch / "batch.json").write_text(json.dumps({"trial_order": ["off", "single", "process"]}))
            with patch("compare_process_preference.read_trial", side_effect=[
                    ({"mode": "off"}, [], {"binary_sha256": "first"}, {}),
                    ({"mode": "single"}, [], {"binary_sha256": "changed"}, {})]):
                with self.assertRaisesRegex(ValueError, "trials differ"):
                    compare(batch)


if __name__ == "__main__":
    unittest.main()
