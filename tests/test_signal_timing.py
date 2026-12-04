"""Synthetic wake-path evidence for Follow-up 01 classifier regressions."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import analyze_signal_timing as timing


class WakePathTests(unittest.TestCase):
    def test_network_readiness_requires_an_ordered_receive_path(self):
        # The stack dictionary orders frames from the sampled leaf toward
        # the interrupted caller. A send path can also notify epoll writers.
        poll = ["try_to_wake_up", "ep_poll_callback", "__wake_up_common"]
        receive = poll + ["sock_def_readable", "tcp_data_queue", "tcp_rcv_established"]
        self.assertEqual(timing.classify_stack(receive), "tcp_readable_epoll")
        alternatives = [
            poll + ["sk_stream_write_space", "tcp_sendmsg"],
            poll + ["unix_stream_sendmsg"],
            list(reversed(receive)),
            ["try_to_wake_up", "tcp_rcv_established"],
        ]
        for frames in alternatives:
            with self.subTest(frames=frames):
                self.assertNotEqual(timing.classify_stack(frames), "tcp_readable_epoll")

    def test_missing_receive_specificity_remains_visible(self):
        poll = ["try_to_wake_up", "ep_poll_callback", "__wake_up_sync_key"]
        self.assertEqual(timing.classify_stack(poll), "epoll_generic")
        self.assertEqual(timing.classify_stack(poll + ["sock_def_readable"]),
                         "socket_readable_epoll")
        self.assertEqual(timing.classify_stack(poll + ["tcp_rcv_established"]),
                         "tcp_receive_epoll")
        self.assertEqual(timing.classify_stack([None, None]), "unresolved")

    def test_interrupted_receive_context_does_not_identify_an_epoll_timer_wake(self):
        frames = ["try_to_wake_up", "ep_poll_callback", "timerfd_tmrproc", "hrtimer_interrupt",
                  "asm_sysvec_apic_timer_interrupt", "sock_def_readable", "tcp_rcv_established"]
        self.assertNotIn(timing.classify_stack(frames),
                         ("tcp_readable_epoll", "socket_readable_epoll", "tcp_receive_epoll"))

    def test_pipe_writes_and_releases_have_distinct_provenance(self):
        poll = ["try_to_wake_up", "ep_poll_callback", "__wake_up_common"]
        self.assertEqual(timing.classify_stack(poll + ["pipe_write", "vfs_write"]),
                         "pipe_write")
        self.assertEqual(timing.classify_stack(poll + ["pipe_release", "__fput"]),
                         "pipe_release")
        self.assertEqual(timing.classify_stack(poll + ["pipe_release", "__fput",
                                                      "exit_files", "do_exit"]),
                         "exit_fd_release")

    def test_child_notification_needs_kernel_exit_evidence(self):
        self.assertEqual(timing.classify_stack(
            ["try_to_wake_up", "do_notify_parent", "exit_notify", "do_exit"]),
            "child_exit_notify")
        self.assertNotEqual(timing.classify_stack(
            ["try_to_wake_up", "futex_wake", "do_futex"]), "child_exit_notify")


def paired_evidence():
    trace = {"type": "runtime_trace", "pid": 9000, "tid": 9001, "waker_pid": 9011,
             "waker_tid": 9011, "waker_start_ticks": 750, "waker_target_depth": 1,
             "window_id": 2, "seq": 8, "waking_ns": 100,
             "wake_stack_id": 4, "wake_stack_done_ns": 103, "enq_flags": 1, "boosted": False}
    dictionary = {"type": "wake_stack", "stack_id": 4,
                  "frames": ["try_to_wake_up", "futex_wake"],
                  "unresolved_frames": 0, "depth_limited": False, "lookup_errno": 0}
    summary = {"type": "wake_path_summary", "stack_depth": 48, "stack_capacity": 2048,
               "observed_enqueues": 1, "captured_enqueues": 1, "missing_context": 0,
               "invalid_ids": 0, "capture_errors": {}, "referenced_stacks": 1,
               "lookup_failures": 0, "unresolved_frames": 0, "depth_limited_stacks": 0,
               "symbol_status": "ok"}
    return [{"type": "attached", "wake_paths": True}, {**trace, "kind": "enqueue", "ts_ns": 110},
            {**trace, "kind": "running", "ts_ns": 150}, dictionary, summary]


class WakePathEvidenceTests(unittest.TestCase):
    def test_capture_completed_before_enqueue_on_the_same_pair(self):
        _, pairs, _ = timing.verify_paths(paired_evidence())
        self.assertEqual(len(pairs), 1)
        for change in ("late", "backwards", "changed_id", "changed_done"):
            with self.subTest(change=change):
                rows = paired_evidence()
                if change in ("late", "backwards"):
                    for row in rows[1:3]:
                        row["wake_stack_done_ns"] = 111 if change == "late" else 99
                elif change == "changed_id":
                    rows[2]["wake_stack_id"] = 3
                else:
                    rows[2]["wake_stack_done_ns"] = 102
                with self.assertRaises(ValueError):
                    timing.verify_paths(rows)

    def test_missing_dictionary_does_not_silently_classify_an_unknown_id(self):
        rows = paired_evidence()
        del rows[3]
        with self.assertRaises(ValueError):
            timing.verify_paths(rows)

    def test_capture_errno_keeps_measured_wake_pair(self):
        rows = paired_evidence()
        del rows[3]
        for row in rows[1:3]:
            row["wake_stack_id"] = -17
        rows[-1].update(captured_enqueues=0, referenced_stacks=0, capture_errors={"-17": 1})
        _, pairs, _ = timing.verify_paths(rows)
        self.assertEqual(len(pairs), 1)

    def test_failed_lookup_retains_the_id_without_pretending_to_resolve_symbols(self):
        rows = paired_evidence()
        rows[3].update(frames=[], lookup_errno=2)
        rows[-1]['lookup_failures'] = 1
        stacks, pairs, _ = timing.verify_paths(rows)
        self.assertEqual(stacks[pairs[0]['enqueue']['wake_stack_id']]['lookup_errno'], 2)
        rows[3]['frames'] = ['tcp_rcv_established']
        with self.assertRaises(ValueError):
            timing.verify_paths(rows)

    def test_dictionary_bounds_and_unresolved_summary(self):
        for mutation in ('id', 'limited', 'overlong', 'unresolved', 'lookup', 'frame', 'status'):
            with self.subTest(mutation=mutation):
                rows = paired_evidence()
                stack, summary = rows[-2:]
                if mutation == 'id':
                    summary['stack_capacity'] = stack['stack_id']
                elif mutation == 'limited':
                    summary['stack_depth'] = len(stack['frames'])
                elif mutation == 'overlong':
                    summary['stack_depth'] = len(stack['frames']) - 1
                elif mutation == 'unresolved':
                    stack['frames'][0] = None
                    stack['unresolved_frames'] = 1
                elif mutation == 'lookup':
                    summary['lookup_failures'] = 1
                elif mutation == 'frame':
                    stack['frames'][0] = '0x12345678'
                else:
                    summary['symbol_status'] = 'hidden_or_empty'
                with self.assertRaises(ValueError):
                    timing.verify_paths(rows)


class OnlineCandidateTests(unittest.TestCase):
    @staticmethod
    def pair(enqueued, running):
        return {'enqueue': {'kind': 'enqueue', 'wake_candidate': enqueued},
                'running': {'kind': 'running', 'wake_candidate': running}}

    def test_baseline_trials_allow_historical_or_zero_candidate(self):
        historical = {'enqueue': {'kind': 'enqueue'}, 'running': {'kind': 'running'}}
        self.assertIsNone(timing.verify_online_pairs([historical], None))
        self.assertIsNone(timing.verify_online_pairs([self.pair(0, 0)], None))
        with self.assertRaises(ValueError):
            timing.verify_online_pairs([self.pair(1, 1)], None)


if __name__ == "__main__":
    unittest.main()
