"""Synthetic wake-path evidence for Follow-up 01 classifier regressions."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import analyze_signal_timing as timing
from wake_roles import WakeRoleIndex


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

    @staticmethod
    def summary(tcp=0, exit_pipe=0):
        return {'type': 'wake_classifier_summary', 'tcp_stacks': 1, 'exit_pipe_stacks': 1,
                'other_stacks': 1, 'lookup_failures': 0, 'update_failures': 0,
                'tcp_candidates': tcp, 'exit_pipe_candidates': exit_pipe}

    def test_baseline_trials_allow_historical_or_zero_candidate(self):
        historical = {'enqueue': {'kind': 'enqueue'}, 'running': {'kind': 'running'}}
        self.assertIsNone(timing.verify_online_pairs([historical], None))
        self.assertIsNone(timing.verify_online_pairs([self.pair(0, 0)], None))
        with self.assertRaises(ValueError):
            timing.verify_online_pairs([self.pair(1, 1)], None)

    def test_online_counts_each_enqueue_once_and_keeps_unmarked_pairs(self):
        pairs = [self.pair(code, code) for code in (1, 2, 1, 0, 0, 0)]
        self.assertEqual(timing.verify_online_pairs(pairs, self.summary(2, 1)), {0: 3, 1: 2, 2: 1})

    def test_online_rejects_missing_or_changed_decisions_and_non_integer_codes(self):
        for enqueued, running in ((1, 0), (-1, -1), (3, 3), (True, 1), (1, True),
                                  (False, 0), (0, False), (1.0, 1), (1, 1.0), ('1', 1)):
            with self.subTest(enqueued=enqueued, running=running):
                counts = self.summary(int(enqueued == 1))
                with self.assertRaises(ValueError):
                    timing.verify_online_pairs([self.pair(enqueued, running)], counts)
        for callback in ('running', 'enqueue'):
            with self.subTest(callback=callback):
                pair = self.pair(0, 0)
                del pair[callback]['wake_candidate']
                with self.assertRaises(ValueError):
                    timing.verify_online_pairs([pair], self.summary())

    def test_online_checks_loader_totals_for_both_candidate_classes(self):
        pairs = [self.pair(1, 1), self.pair(1, 1), self.pair(2, 2)]
        for tcp, exit_pipe in ((1, 1), (2, 2), (1, 2), (2, True), (2.0, 1)):
            with self.subTest(tcp=tcp, exit_pipe=exit_pipe), self.assertRaises(ValueError):
                timing.verify_online_pairs(pairs, self.summary(tcp, exit_pipe))

    def test_report_keeps_unexpected_flags_and_cold_misses(self):
        stacks = {10: {'frames': ['ep_poll_callback', 'sock_def_readable', 'tcp_rcv_established']},
                  11: {'frames': ['ep_poll_callback', 'sk_stream_write_space', 'tcp_sendmsg']},
                  12: {'frames': ['ep_poll_callback', 'pipe_release', 'do_exit']}}
        windows = {1: {'phase': 'model', 'open': {'event': 'PreModelRequest', 'pid': 60, 'write_ns': 50},
                       'close': {'entry_ns': 350}, 'next': {'event': 'PreToolUse'}},
                   2: {'phase': 'continuation', 'open': {'event': 'PostToolUse', 'pid': 61, 'write_ns': 360},
                       'close': {'entry_ns': 600}, 'next': {'event': 'PreModelRequest'}}}
        roles = WakeRoleIndex([{'tasks': [{'type': 'task_start', 'pid': 50, 'start_ticks': 52}],
                                'hooks': [{'pid': 61, 'event': 'PostToolUse', 'ancestors': [{'start_ticks': 63}],
                                           'bridges': [{'action': 'BEGIN', 'window_id': 2}]}]}])
        pairs = []
        publications = {}
        for seq, (window, stack, flag, class_id) in enumerate(
                [(1, 10, 0, 1), (1, 11, 0, 1), (1, 11, 1, 1),
                 (2, 12, 0, 2), (2, 12, 2, 2)], start=1):
            wake = seq * 100
            # The final waker has the opening hook's numeric PID and a different lifetime.
            common = {'window_id': window, 'seq': seq, 'pid': 50, 'tid': 51,
                      'waker_pid': 61, 'waker_start_ticks': 64, 'waker_target_depth': 1,
                      'wake_stack_id': stack, 'wake_candidate': flag, 'waking_ns': wake,
                      'wake_stack_done_ns': wake + 1}
            pairs.append({'enqueue': {**common, 'kind': 'enqueue', 'ts_ns': wake + 2},
                          'running': {**common, 'kind': 'running', 'ts_ns': wake + 3}})
            publications.setdefault(stack, {'stack_id': stack, 'class_id': class_id, 'first_seq': seq,
                                             'update_begin_ns': wake + 5, 'update_end_ns': wake + 6})
        diagnostics = {**self.summary(tcp=1, exit_pipe=1), 'tcp_stacks': 2, 'other_stacks': 0}
        report = timing.online_report(pairs, stacks, windows, roles, diagnostics, {3, 5}, publications)
        self.assertEqual(report['unexpected_flags'], 2)
        mismatches = {row['seq']: row for row in report['mismatches']}
        self.assertEqual(set(mismatches), {1, 3, 5})
        self.assertEqual(mismatches[3]['path'], 'socket_writable_epoll')
        self.assertEqual(mismatches[5]['waker_role'], 'direct_descendant')
        model = report['rules']['model_tcp_readable_epoll']['between_hook_markers']
        self.assertEqual(model['unexpected_flags'], 1)
        self.assertEqual(model['miss_publication_states'], {'cold_id': 1})
        self.assertEqual(model['misses_with_prior_id'], 0)
        tool = report['rules']['post_tool_helper_pipe_exit']['between_hook_markers']
        self.assertEqual(tool['unexpected_flags'], 1)
        self.assertEqual(tool['matching_pairs'], 0)


if __name__ == "__main__":
    unittest.main()
