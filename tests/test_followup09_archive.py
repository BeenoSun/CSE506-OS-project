import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/followup09"))
from archive import primitive_events
from scheduler_archive import scheduler_rows


class ArchivedSchedulingTests(unittest.TestCase):
    def test_preserve_only_public_boundary_metadata(self):
        private = "not-for-export"
        rows = primitive_events(
            [{"type": "exchange", "index": 0, "frames": [{"data": private, "actual_ns": 17}],
              "headers": private}, {"type": "divergence", "index": 1, "rejected_ns": 800}],
            [{"event": "PreToolUse", "entry_ns": 84, "command": private, "tool_use_id": private}],
            [{"event": "item.started", "kind": "file_change", "ts_ns": 90, "item_id": "item_4", "path": private}])
        self.assertNotIn(private, json.dumps(rows))
        self.assertEqual(rows["relay"][0]["frame_flush_offsets_ns"], [17])
        self.assertEqual(rows["native"][0]["item_id"], "item_4")

    def test_all_observed_candidates_queue_histograms_and_cold_class(self):
        queue = {"type": "queue_depths", "samples": 2, "both_nonempty": 1, "read_errors": 0,
                 "last_bin": 2, "all": {"normal": [0, 2, 0], "preferred": [1, 1, 0]},
                 "both": {"normal": [0, 1, 0], "preferred": [0, 1, 0]},
                 "max": {k: {"normal": 1, "preferred": 1} for k in ("all", "both")}}
        stats = dict.fromkeys(("runtime_budget_exhausted", "runtime_trace_dropped", "runtime_wake",
                               "runtime_running", "policy_dropped", "trace_dropped"), 0)
        stats.update(runtime_wake=3, runtime_running=2)
        trial = {"agents": [{"pid": 8, "instance_id": "fixture", "started_ns": 80, "finished_ns": 200}],
                 "policy_evidence": {"final_stats": stats, "queue_depths": queue, "policy_accounting": {},
                                     "wake_classifier_summary": {"tcp_candidates": 2, "exit_pipe_candidates": 0},
                                     "observations_per_window": 2048}}
        row = {"type": "runtime_trace", "kind": "enqueue", "window_id": 9, "seq": 10,
               "pid": 8, "tid": 12, "waking_ns": 111, "ts_ns": 115, "wake_candidate": 1,
               "boosted": False, "enq_flags": 1, "wake_stack_id": 5, "waker_pid": 53,
               "waker_start_ticks": 6}
        rows = [{"type": "runtime_marker", "action": "BEGIN", "result": "OK", "target_pid": 8,
                 "window_id": 9, "phase": 1, "published_ns": 90},
                dict(row, seq=8, wake_candidate=0), dict(row, seq=8, wake_candidate=0, kind="running"),
                {"type": "wake_class_publication", "stack_id": 5, "class_id": 1},
                row, dict(row, kind="running", ts_ns=130), dict(row, seq=11, boosted=True),
                queue, {"type": "stats", "stats": stats}]
        out = scheduler_rows(rows, trial)
        self.assertEqual(out["phase_counts"]["RESPONSE_READY"], {"classified": 2, "preferred": 1, "matched": 1})
        self.assertEqual(out["zero_candidate_retrospective"], {"late_RESPONSE_READY": 1})
        self.assertEqual([r["latency_ns"] for r in out["wake_events"]], [19, None])
        self.assertEqual(out["coverage"]["unmatched_running"], 1)
        with self.assertRaises(ValueError):
            scheduler_rows([*rows, row], trial)


if __name__ == "__main__":
    unittest.main()
