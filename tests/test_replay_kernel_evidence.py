import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from replay_kernel_evidence import audit_replay_kernel


def evidence():
    pid, helper = 100, 301
    endpoints = {pid: (500, 81)}
    def hook(event, wid, action, phase, opener):
        return {"pid": opener, "event": event, "entry_ns": 1, "ancestors": [{"pid": opener, "start_ticks": 71}],
                "bridges": [{"action": action, "window_id": wid, "phase": phase, "target_pid": pid,
                             "committed_ns": 1, "published_ns": 2}]}
    agents = [{"tasks": [{"type": "task_start", "task_id": 1, "pid": pid, "start_ticks": 24}],
               "hooks": [hook("PreModelRequest", 1, "BEGIN", "model", 201),
                         hook("PostModelRequest", 1, "END", "model", 202),
                         hook("PostToolUse", 2, "BEGIN", "continuation", helper),
                         hook("PreModelRequest", 2, "END", "continuation", 302)]}]
    paths = {1: ["ep_poll_callback", "sock_def_readable", "tcp_data_ready", "net_rx_action", "handle_softirqs"],
             2: ["ep_poll_callback", "pipe_release", "do_exit"]}
    rows = [{"type": "attached", "partial": True, "wake_paths": True, "classify_wakes": True,
             "boosts_enabled": False}]
    for sid, frames in paths.items():
        rows.append({"type": "wake_stack", "stack_id": sid, "frames": frames, "depth_limited": False,
                     "lookup_errno": 0, "unresolved_frames": 0})
        for revision in (1, 2):
            seq = 2 * (sid - 1) + revision
            stamp = seq * 100
            enq = {"type": "runtime_trace", "kind": "enqueue", "window_id": sid, "seq": seq, "ts_ns": stamp + 10,
                   "waking_ns": stamp, "wake_stack_done_ns": stamp + 5, "wake_stack_id": sid, "pid": pid,
                   "tid": 101, "waker_pid": 500 if sid == 1 else helper, "waker_tid": 502 if sid == 1 else helper,
                   "waker_start_ticks": 81 if sid == 1 else 71, "waker_target_depth": -1 if sid == 1 else 1,
                   "wake_candidate": 0 if revision == 1 else sid}
            rows.extend((enq, {**enq, "kind": "running", "ts_ns": stamp + 20}))
            if revision == 1:
                rows.append({"type": "wake_class_publication", "stack_id": sid, "class_id": sid,
                             "first_seq": seq, "update_begin_ns": stamp + 21, "update_end_ns": stamp + 22})
    rows.extend([{"type": "wake_path_summary", "stack_depth": 64, "stack_capacity": 128,
                  "symbol_status": "ok", "observed_enqueues": 4, "referenced_stacks": 2,
                  "captured_enqueues": 4, "missing_context": 0, "invalid_ids": 0, "lookup_failures": 0,
                  "unresolved_frames": 0, "depth_limited_stacks": 0, "capture_errors": {}},
                 {"type": "wake_classifier_summary", "tcp_candidates": 1, "exit_pipe_candidates": 1,
                  "tcp_stacks": 1, "exit_pipe_stacks": 1, "other_stacks": 0, "lookup_failures": 0,
                  "update_failures": 0}])
    return rows, agents, endpoints


class ReplayKernelEvidenceTests(unittest.TestCase):
    def test_matches_both_paths_and_reports_unlabelled_packets(self):
        rows, agents, endpoints = evidence()
        verified = audit_replay_kernel(rows, agents, endpoints)
        self.assertTrue(verified["both_signals_for_every_agent"])
        agent, = verified["agents"]
        self.assertEqual(agent["response_ready"]["matching_unlabelled_wakes"], 1)
        self.assertEqual(agent["request_ready"]["matching_unlabelled_wakes"], 1)
        self.assertEqual(agent["tcp_waker_context"], {"endpoint_lifetime": 1})
        self.assertEqual(agent["tcp_receive_softirq_wakes"], 1)
        self.assertEqual(agent["request_ready"]["example"]["opener_pid"], 301)

    def test_unrelated_softirq_waker_is_observed_without_endpoint_attribution(self):
        rows, agents, _ = evidence()
        result = audit_replay_kernel(rows, agents, {100: (500, 910)})
        self.assertTrue(result["both_signals_for_every_agent"])
        self.assertEqual(result["agents"][0]["tcp_waker_context"], {"other_context": 1})

    def test_authenticated_helper_lifetime_required(self):
        rows, agents, endpoints = evidence()
        for row in rows:
            if row.get("seq") == 4:
                row["waker_start_ticks"] = 90
        with self.assertRaisesRegex(ValueError, "hook lifetime"):
            audit_replay_kernel(rows, agents, endpoints)
