"""Replay the two transition-specific policies against independently constructed traces."""
from collections import Counter
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from verify_refined_events import verify_refined_events


PID = 400
TICKS = 25
WINDOW = 7
TCP = 1
HELPER = 2
K = 4
TTL = 1_000_000_000
UNLIMITED = 0xffffffff


class Evidence:
    def __init__(self, candidate):
        self.rows = []
        self.epoch = {"pid": PID, "start_ticks": TICKS, "candidate": candidate, "begin_ns": 40,
                      "begin_commit_ns": 45, "end_begin_ns": TTL * 3, "end_ns": TTL * 3 + 10}
        self.seq = 0
        self.stamp = 0
        self.revision = 0
        self.balance = 0

    def event(self, kind, ts, ordinal=0, tid=PID + 1, waking=0, flags=0):
        before = self.balance
        after = before
        if kind in {"activate", "refresh"}:
            self.revision += 1
            after = K if self.epoch["candidate"] == TCP else UNLIMITED
        elif kind == "admit" and self.epoch["candidate"] == TCP:
            after = before - 1
        elif kind == "budget":
            before, after = 1, 0
        elif kind == "expire":
            after = 0
        self.balance = after
        row = dict(type="policy_event", kind=kind, pid=PID, tid=tid, start_ticks=TICKS,
                   window_id=WINDOW, activation_ns=self.stamp, ts_ns=ts, waking_ns=waking,
                   enq_flags=flags, ordinal=ordinal, candidate=self.epoch["candidate"],
                   revision=self.revision, remaining_before=before, remaining_after=after,
                   signal_ns=waking+10 if kind in {"activate", "refresh"} else 0)
        self.rows.append(row)
        return row

    def wake(self, ts, candidate, boosted, tid=PID + 1):
        self.seq += 1
        enqueue = dict(type="runtime_trace", kind="enqueue", pid=PID, tid=tid, window_id=WINDOW,
                       waking_ns=ts, ts_ns=ts + 20, wake_stack_done_ns=ts + 12, seq=self.seq,
                       wake_candidate=candidate, boosted=boosted, enq_flags=1)
        self.rows.extend([enqueue, dict(enqueue, kind="running", ts_ns=ts + 24)])

    def signal(self, ts, kind="activate"):
        self.stamp = max(self.stamp, ts + 10)
        self.wake(ts, self.epoch["candidate"], True)
        return self.event(kind, ts + 11, waking=ts)

    def serve_signal(self, ts, kind="activate"):
        self.signal(ts, kind)
        return self.event("admit", ts + 15, ordinal=1, waking=ts, flags=1)

    def check(self):
        keys = {"activate": "policy_activations", "refresh": "policy_refreshes", "admit": "policy_admissions",
                "budget": "policy_budget", "expire": "policy_expired", "exit": "policy_exit"}
        stats = dict.fromkeys((*keys.values(), "policy_dropped", "policy_conflicts"), 0)
        for kind, count in Counter(r["kind"] for r in self.rows if r["type"] == "policy_event").items():
            stats[keys[kind]] = count
        return verify_refined_events(self.rows, {PID: TICKS}, {WINDOW: self.epoch}, stats, K, TTL)


class RefinedReplayTests(unittest.TestCase):
    def test_continuation_retains_service_beyond_legacy_cap(self):
        evidence = Evidence(HELPER)
        evidence.signal(100)
        evidence.event("admit", 115, ordinal=1, waking=100, flags=1)
        for ordinal in range(2, 22):
            evidence.event("admit", 125 + ordinal, ordinal, tid=PID + 1 + ordinal % 2)
        self.assertEqual(len(evidence.check()["admissions"]), 21)

    def test_continuation_does_not_accept_admissions_after_expiry_or_phase_end(self):
        for ts in (110 + TTL, 200):
            evidence = Evidence(HELPER)
            evidence.signal(100)
            evidence.event("admit", 115, ordinal=1, waking=100, flags=1)
            if ts == 200:
                evidence.epoch.update(end_begin_ns=175, end_ns=185)
            evidence.event("admit", ts, ordinal=2)
            with self.subTest(ts=ts), self.assertRaises(ValueError):
                evidence.check()

    def test_tcp_refresh_replaces_unspent_budget_and_resets_ordinal(self):
        evidence = Evidence(TCP)
        evidence.serve_signal(100)
        evidence.event("admit", 160, ordinal=2, tid=PID + 2)
        refreshed = evidence.signal(200, "refresh")
        evidence.event("admit", 215, ordinal=1, waking=200, flags=1)
        evidence.check()
        for field, invalid in (("remaining_before", 0), ("remaining_after", K + 2), ("revision", 1)):
            old = refreshed[field]
            refreshed[field] = invalid
            with self.subTest(field=field), self.assertRaises(ValueError):
                evidence.check()
            refreshed[field] = old

    def test_tcp_suspends_at_last_debit_then_reactivates_on_next_signal(self):
        evidence = Evidence(TCP)
        evidence.serve_signal(100)
        for ordinal in range(2, K + 1):
            evidence.event("admit", 150 + ordinal, ordinal=ordinal, tid=PID + 2)
        evidence.event("budget", 150 + K, ordinal=K, tid=PID + 2)
        evidence.wake(200, 0, False, tid=PID + 2)
        evidence.serve_signal(300, "refresh")
        evidence.rows.reverse()
        evidence.check()
        marker = next(row for row in evidence.rows if row["kind"] == "budget")
        evidence.rows.remove(marker)
        with self.assertRaises(ValueError):
            evidence.check()

    def test_extra_admission_while_suspended_is_rejected(self):
        evidence = Evidence(TCP)
        evidence.serve_signal(100)
        for ordinal in range(2, K + 1):
            evidence.event("admit", 150 + ordinal, ordinal=ordinal)
        evidence.event("budget", 150 + K, ordinal=K)
        extra = evidence.event("admit", 200, ordinal=K + 1)
        extra.update(remaining_before=1, remaining_after=0)
        with self.assertRaises(ValueError):
            evidence.check()

    def test_nonwake_sibling_consumes_exactly_one_credit(self):
        evidence = Evidence(TCP)
        evidence.serve_signal(100)
        debit = evidence.event("admit", 155, ordinal=2, tid=PID + 2)
        evidence.check()
        for changes in ({"remaining_after": 3}, {"remaining_before": 2}, {"ordinal": 1},
                        {"pid": PID + 2}, {"start_ticks": TICKS + 1}):
            original = debit.copy()
            debit.update(changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                evidence.check()
            debit.update(original)

    def test_tcp_deadline_is_relative_to_latest_signal(self):
        evidence = Evidence(TCP)
        evidence.serve_signal(100)
        evidence.serve_signal(TTL - 100, "refresh")
        evidence.event("admit", TTL + 200, ordinal=2, tid=PID + 2)
        evidence.check()

    def test_delayed_sibling_signal_cannot_move_shared_deadline_backwards(self):
        evidence = Evidence(TCP)
        evidence.serve_signal(200)
        # The other CPU sampled its wake earlier. Its update commits after the
        # first admission, so it supplies revision 2 with the same deadline.
        evidence.serve_signal(195, "refresh")
        times = {"refresh": 225, "enqueue": 230, "running": 234, "admit": 229}
        for row in evidence.rows:
            if row["waking_ns"] == 195:
                row.update(tid=PID + 2, ts_ns=times[row["kind"]])
                if row["type"] == "runtime_trace":
                    row["wake_stack_done_ns"] = 226
        evidence.check()
        for row in evidence.rows:
            if row.get("revision") == 2:
                row["activation_ns"] = 205
        with self.assertRaises(ValueError):
            evidence.check()

    def test_tcp_can_reactivate_after_expiry(self):
        evidence = Evidence(TCP)
        evidence.serve_signal(100)
        deadline = 110 + TTL
        expired = evidence.event("expire", deadline, ordinal=1)
        evidence.serve_signal(deadline + 99, "refresh")
        evidence.check()
        expired["ts_ns"] -= 1
        with self.assertRaises(ValueError):
            evidence.check()

    def test_refresh_after_idle_gap_does_not_require_an_expiry_observation(self):
        evidence = Evidence(TCP)
        evidence.serve_signal(100)
        evidence.serve_signal(110 + TTL + 90, "refresh")
        evidence.check()

    def test_sibling_can_spend_last_credit_before_triggering_thread_enqueues(self):
        evidence = Evidence(TCP)
        evidence.signal(100)
        for row in evidence.rows:
            if row["type"] == "runtime_trace":
                row["boosted"] = False
        for ordinal in range(1, K + 1):
            evidence.event("admit", 112 + ordinal, ordinal, tid=PID + 2)
        evidence.event("budget", 112 + K, K, tid=PID + 2)
        evidence.check()

    def test_repeated_continuation_signal_never_issues_an_extra_refill(self):
        evidence = Evidence(HELPER)
        evidence.serve_signal(100)
        evidence.wake(200, HELPER, True)
        evidence.event("admit", 215, ordinal=2, waking=200, flags=1)
        evidence.check()
        evidence.signal(300, "refresh")
        with self.assertRaises(ValueError):
            evidence.check()

    def test_unserved_sibling_wake_inside_eligible_burst_is_detected(self):
        evidence = Evidence(TCP)
        evidence.serve_signal(100)
        evidence.wake(200, 0, False, tid=PID + 2)
        with self.assertRaises(ValueError):
            evidence.check()

    def test_active_exit_snapshots_remaining_credits_and_ends_eligibility(self):
        for candidate in (TCP, HELPER):
            evidence = Evidence(candidate)
            evidence.serve_signal(100)
            exited = evidence.event("exit", 180, tid=PID + 2)
            with self.subTest(candidate=candidate):
                evidence.check()
                exited["ordinal"] = 1
                with self.assertRaises(ValueError):
                    evidence.check()
                exited["ordinal"] = 0
                evidence.event("admit", 195, ordinal=2)
                with self.assertRaises(ValueError):
                    evidence.check()


if __name__ == "__main__":
    unittest.main()
