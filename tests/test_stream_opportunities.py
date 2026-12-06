"""Coverage and ordering of TCP-ready wakes across a streamed model response."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from stream_opportunities import stream_samples, summarize_stream_samples, unlabelled_tcp_samples


def wake(seq, at, wait_ms=1, *, window=7, candidate=1, boosted=False, tid=103):
    shared = {"type": "runtime_trace", "seq": seq, "pid": 101, "tid": tid,
              "window_id": window, "wake_candidate": candidate, "boosted": boosted,
              "waking_ns": at, "wake_stack_done_ns": at + 2, "enq_flags": 1}
    enqueued = at + 5
    return [{**shared, "kind": "enqueue", "ts_ns": enqueued},
            {**shared, "kind": "running", "ts_ns": enqueued + wait_ms * 1_000_000}]


def event(kind, at, *, window=7, activation=50, waking=0, ordinal=0, tid=103, **fields):
    return {"type": "policy_event", "kind": kind, "pid": 101, "tid": tid,
            "window_id": window, "candidate": 1, "start_ticks": 42,
            "activation_ns": activation, "ts_ns": at, "waking_ns": waking,
            "ordinal": ordinal, "enq_flags": int(kind == "admit"), **fields}


def model_window(endpoint="PreToolUse"):
    return {"phase": "model", "pid": 101, "begin_commit_ns": 1, "end_publish_ns": 80_000_000,
            "next": {"event": endpoint, "entry_ns": 90_000_000}}


class StreamOpportunityTests(unittest.TestCase):
    def test_later_half_uses_the_ordinal_and_includes_unpreferred_labels(self):
        ms = 1_000_000
        rows = [{"type": "attached", "real_policy": "process"}]
        # Verdict order is independent of the order in which records were drained.
        for seq, at, wait, preferred in [(4, 70, 10, False), (1, 10, 7, True),
                                         (3, 50, 2, False), (2, 30, 1, True)]:
            rows.extend(wake(seq, at * ms, wait, boosted=preferred))
            if preferred:
                rows.append(event("admit", at * ms + 4, activation=10 * ms + 1,
                                  ordinal=seq, waking=at * ms))
        rows.append(event("activate", 10 * ms + 1, activation=10 * ms + 1, waking=10 * ms))
        rows.extend(wake(5, 40 * ms, candidate=0))
        rows.extend(wake(6, 60 * ms, window=8, candidate=2))
        windows = {7: model_window(), 8: {"phase": "continuation", "pid": 101,
                                           "next": {"event": "PreModelRequest", "entry_ns": 90 * ms}}}
        samples = stream_samples(rows, windows, "trial-A")
        self.assertEqual(len(samples), 4)
        self.assertEqual(sorted(s["seq"] for s in samples if s["later_half"]), [3, 4])
        summary = summarize_stream_samples(samples)
        self.assertEqual(summary["all"]["n"], 4)
        self.assertEqual(summary["all"]["preferred"], 2)
        self.assertEqual(summary["all"]["queue_ms"], {"p50": 4.5, "p95": 10.0, "max": 10.0})
        self.assertEqual(summary["first_per_window"]["queue_ms"]["p50"], 7.0)
        self.assertEqual(summary["subsequent"]["n"], 3)
        self.assertEqual(summary["later_half"]["normal"], 2)
        self.assertEqual(summary["later_half"]["queue_ms"]["p50"], 6.0)

    def test_unlabelled_source_wake_can_receive_existing_preference(self):
        rows = [{"type": "wake_stack", "stack_id": 5,
                 "frames": ["ep_poll_callback", "sock_def_readable", "tcp_data_queue"]},
                {"type": "wake_stack", "stack_id": 6, "frames": ["tcp_data_queue"]},
                {"type": "wake_class_publication", "stack_id": 5, "update_begin_ns": 200}]
        for seq, window, stack, candidate, boosted in [(1, 7, 5, 0, True), (2, 7, 5, 0, False),
                (3, 7, 5, 1, True), (4, 7, 6, 0, False), (5, 8, 5, 0, False)]:
            rows.extend({**r, "wake_stack_id": stack} for r in
                        wake(seq, seq * 100, candidate=candidate, window=window, boosted=boosted))
        misses = unlabelled_tcp_samples(rows, {7: model_window(), 8: {"phase": "continuation"}}, "R")
        self.assertEqual([(m["seq"], m["preferred"], m["queue_ns"]) for m in misses],
                         [(1, True, 1_000_000), (2, False, 1_000_000)])
        self.assertEqual(misses[0]["publication_begin_ns"], 200)

    def test_previous_process_cap_must_precede_the_wake_in_its_own_window(self):
        rows = [{"type": "attached", "real_policy": "process"}]
        rows.extend(wake(1, 100, window=7, boosted=True))
        rows.extend(wake(2, 300, window=7))
        rows.extend(wake(3, 400, window=8))
        rows.append(event("activate", 101, activation=101, waking=100))
        for ordinal in range(1, 17):
            at = 104 if ordinal == 1 else 110 + ordinal * 5
            rows.append(event("admit", at, activation=101, waking=100 if ordinal == 1 else 0,
                              ordinal=ordinal))
        rows.append(event("budget", 190, window=7, activation=101, ordinal=16))
        windows = {7: model_window(), 8: model_window("Stop")}
        windows[7]["next"]["entry_ns"] = 250
        samples = {s["seq"]: s for s in stream_samples(rows, windows, "trial-A")}
        self.assertIsNone(samples[1]["previous_process_cap_ns"])
        self.assertEqual(samples[2]["previous_process_cap_ns"], 190)
        self.assertIsNone(samples[3]["previous_process_cap_ns"])
        self.assertFalse(samples[3]["later_half"])
        summary = summarize_stream_samples(samples.values())
        self.assertEqual(summary["after_process_cap"]["normal"], 1)
        self.assertEqual(summary["after_16_prior_admissions"]["n"], 1)
        self.assertEqual(summary["after_next_hook_entry"], 1)

    def test_refresh_only_recovers_exhaustion_of_its_direct_predecessor(self):
        ms = 1_000_000
        rows = [{"type": "attached", "real_policy": "refined"}]
        # The first and third grants exhaust. The second still has one credit
        # when the third TCP wake refreshes it.
        for rev, at, before, preferred in [(1, 10, 0, True), (2, 20, 0, True),
                                           (3, 30, 1, True), (4, 40, 0, False)]:
            rows.extend(wake(rev, at * ms, boosted=preferred))
            rows.append(event("activate" if rev == 1 else "refresh",
                              at * ms + 1, activation=at * ms + 1, waking=at * ms,
                              revision=rev, remaining_before=before, remaining_after=4))
            if preferred:
                rows.append(event("admit", at * ms + 4, activation=at * ms + 1,
                                  ordinal=1, waking=at * ms, revision=rev,
                                  remaining_before=4, remaining_after=3))
        for rev, at, initial in [(1, 18, 10), (3, 38, 30)]:
            rows.append(event("budget", at * ms, activation=initial * ms + 1,
                              ordinal=4, revision=rev, remaining_before=0, remaining_after=0))
        samples = {s["seq"]: s for s in stream_samples(rows, {7: model_window()}, "trial-R")}
        self.assertEqual(samples[2]["reactivated_from_budget_ns"], 18 * ms)
        self.assertIsNone(samples[3]["reactivated_from_budget_ns"])
        self.assertEqual(samples[4]["reactivated_from_budget_ns"], 38 * ms)
        restored = summarize_stream_samples(samples.values())["reactivation_after_exhaustion"]
        self.assertEqual((restored["n"], restored["preferred"], restored["normal"]), (2, 1, 1))
        self.assertEqual(restored["preferred_via_same_revision"], 1)
