"""Regression tests for replay of bounded real-agent preference decisions."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from verify_process_preference import expected_boundary, verify_lifecycle, verify_policy_events


PID = 400
START_TICKS = 50
WINDOW = 3
ACTIVATION = 110
EXPIRY = 500
LIMIT = 16


def policy(kind, timestamp, **fields):
    row = dict(type="policy_event", kind=kind, pid=PID, tid=PID + 1, start_ticks=START_TICKS,
               window_id=WINDOW, activation_ns=ACTIVATION, ts_ns=timestamp, waking_ns=100,
               candidate=1, enq_flags=0, ordinal=0)
    row.update(fields)
    return row


def wake_pair(when=100, seq=1, **fields):
    enqueued = dict(type="runtime_trace", kind="enqueue", window_id=WINDOW, pid=PID,
                    tid=PID + 1, seq=seq, ts_ns=when + 15, waking_ns=when,
                    wake_candidate=1, wake_stack_done_ns=when + 12, enq_flags=1, boosted=True)
    enqueued.update(fields)
    return [enqueued, dict(enqueued, kind="running", ts_ns=enqueued["ts_ns"] + 5)]


def first_admission():
    return [policy("activate", ACTIVATION), policy("admit", 114, ordinal=1, enq_flags=1),
            *wake_pair()]


def counters(rows):
    kinds = {"activate": "policy_activations", "admit": "policy_admissions",
             "budget": "policy_budget", "expire": "policy_expired", "exit": "policy_exit"}
    stats = dict.fromkeys(kinds.values(), 0)
    stats["policy_dropped"] = 0
    for row in rows:
        if row["type"] == "policy_event":
            stats[kinds[row["kind"]]] += 1
    return stats


class PolicyReplayTests(unittest.TestCase):
    def check_rows(self, rows, mode="process", stats=None, end=1000, limit=LIMIT):
        epochs = {WINDOW: {"pid": PID, "start_ticks": START_TICKS, "candidate": 1,
                           "begin_ns": 50, "end_ns": end}}
        return verify_policy_events(rows, mode, {PID: START_TICKS}, epochs,
                                    counters(rows) if stats is None else stats, limit, EXPIRY)

    def test_process_includes_sibling_and_reenqueued_threads(self):
        rows = first_admission()
        rows += [policy("admit", 200, tid=PID + 2, ordinal=2, waking_ns=0),
                 policy("admit", 300, tid=PID + 1, ordinal=3, waking_ns=0)]
        self.check_rows(rows)

    def test_sibling_wakeup_must_be_admitted_while_process_budget_remains(self):
        rows = first_admission() + wake_pair(200, 2, tid=PID + 2, wake_candidate=0, boosted=False)
        with self.assertRaises(ValueError):
            self.check_rows(rows)

    def test_single_mode_must_admit_the_activated_wakeup(self):
        rows = [policy("activate", ACTIVATION), *wake_pair(boosted=False)]
        with self.assertRaises(ValueError):
            self.check_rows(rows, mode="single", limit=1)

    def test_exhausted_process_budget_allows_ordinary_sibling_wakeup(self):
        rows = first_admission()
        rows.extend([policy("admit", 160, ordinal=2, waking_ns=0),
                     policy("budget", 160, ordinal=2, waking_ns=0)])
        rows += wake_pair(200, 2, tid=PID + 2, wake_candidate=0, boosted=False)
        self.check_rows(rows, limit=2)

    def test_further_signal_can_use_existing_process_budget(self):
        rows = first_admission()
        rows += [*wake_pair(200, 2), policy("admit", 214, ordinal=2, waking_ns=200, enq_flags=1)]
        self.check_rows(rows)

    def test_repeated_classified_wake_cannot_rearm_process(self):
        rows = first_admission() + wake_pair(200, 2, boosted=True)
        rows += [policy("activate", 210, activation_ns=210, waking_ns=200),
                 policy("admit", 214, activation_ns=210, waking_ns=200, ordinal=1, enq_flags=1)]
        with self.assertRaises(ValueError):
            self.check_rows(rows)

    def test_single_credit_requires_exact_waking_thread_and_signal(self):
        self.check_rows(first_admission(), mode="single", limit=1)
        for changes in ({"tid": PID + 2}, {"waking_ns": 99}, {"enq_flags": 0}):
            rows = first_admission()
            rows[1].update(changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.check_rows(rows, mode="single", limit=1)

    def test_single_credit_cannot_pay_for_another_enqueue(self):
        rows = first_admission()
        rows.append(policy("admit", 180, waking_ns=0, ordinal=2))
        with self.assertRaises(ValueError):
            self.check_rows(rows, mode="single", limit=1)

    def test_new_single_credit_must_come_from_a_new_signal(self):
        rows = first_admission()
        rows += [policy("activate", 210, activation_ns=210, waking_ns=200),
                 policy("admit", 214, activation_ns=210, waking_ns=200, ordinal=1, enq_flags=1),
                 *wake_pair(200, 2)]
        self.check_rows(rows, mode="single", limit=1)

    def test_epoch_budget_and_contiguous_ordinals(self):
        for bad_ordinal in (1, 3):
            rows = first_admission() + [policy("admit", 180, ordinal=bad_ordinal, waking_ns=0)]
            with self.subTest(ordinal=bad_ordinal), self.assertRaises(ValueError):
                self.check_rows(rows)
        rows = first_admission()
        rows += [policy("admit", 200 + n, tid=PID + 2, ordinal=n, waking_ns=0)
                 for n in range(2, LIMIT + 2)]
        with self.assertRaises(ValueError):
            self.check_rows(rows)

    def test_full_budget_requires_matching_terminal_even_with_unordered_delivery(self):
        rows = first_admission()
        rows += [policy("admit", 200 + n, tid=PID + 2, ordinal=n, waking_ns=0)
                 for n in range(2, LIMIT + 1)]
        with self.assertRaises(ValueError):
            self.check_rows(rows)
        rows.append(policy("budget", 200 + LIMIT, tid=PID + 2, ordinal=LIMIT, waking_ns=0))
        self.check_rows(list(reversed(rows)))

    def test_expiry_marker_explains_number_previously_admitted(self):
        timestamp = ACTIVATION + EXPIRY
        rows = first_admission()
        rows.append(policy("expire", timestamp, tid=PID + 2, ordinal=1, waking_ns=0))
        self.check_rows(rows)
        for changes in ({"ts_ns": timestamp - 1}, {"ordinal": 0}):
            mutated = [*rows[:-1], dict(rows[-1], **changes)]
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.check_rows(mutated)

    def test_exit_stops_subsequent_enqueues(self):
        rows = first_admission()
        rows.append(policy("exit", 170, ordinal=1, tid=PID + 2, waking_ns=0))
        self.check_rows(rows)
        rows.append(policy("admit", 180, ordinal=2, waking_ns=0))
        with self.assertRaises(ValueError):
            self.check_rows(rows)

    def test_kernel_cleanup_before_first_candidate_and_after_single_credit(self):
        cleanup = policy("exit", 170, activation_ns=0, ordinal=0, waking_ns=0)
        self.check_rows([cleanup])
        self.check_rows([*first_admission(), cleanup], mode="single", limit=1)
        for rows in ([dict(cleanup, ordinal=1)], [*first_admission(), cleanup],
                     [*first_admission(), policy("exit", 170, ordinal=0, waking_ns=0)]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                self.check_rows(rows)

    def test_future_admissions_stop_at_expiry_and_epoch_end(self):
        for end, when in ((1000, ACTIVATION + EXPIRY), (200, 201)):
            rows = first_admission() + [policy("admit", when, ordinal=2, waking_ns=0)]
            with self.subTest(end=end, when=when), self.assertRaises(ValueError):
                self.check_rows(rows, end=end)

    def test_activation_requires_verified_candidate_before_enqueue(self):
        for changes in ({"candidate": 2}, {"waking_ns": 103}, {"tid": PID + 2},
                        {"ts_ns": 113, "activation_ns": 113}, {"ts_ns": 116, "activation_ns": 116}):
            rows = first_admission()
            rows[0].update(changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.check_rows(rows)

    def test_admission_requires_registered_process_lifetime(self):
        for changes in ({"pid": PID + 100}, {"start_ticks": START_TICKS + 1}, {"window_id": WINDOW + 1}):
            rows = first_admission()
            rows[1].update(changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.check_rows(rows)

    def test_off_mode_accepts_positive_classifier_only(self):
        self.check_rows(wake_pair(boosted=False), mode="off")
        with self.assertRaises(ValueError):
            self.check_rows(first_admission(), mode="off")

    def test_counter_mismatch_or_loss_is_not_valid_evidence(self):
        rows = first_admission()
        for field in ("policy_activations", "policy_admissions", "policy_dropped"):
            stats = counters(rows)
            stats[field] += 1
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.check_rows(rows, stats=stats)


def hook_transaction(seq, event, boundary, key, prior, current, opening=None, **fields):
    ts = 100 * seq
    helper = {"pid": PID + 10 + seq, "start_ticks": START_TICKS + seq}
    bridge = dict(action="POLICY", sequence=seq, target_pid=PID, boundary=boundary, request_key=key,
                  status="ok", send_ns=ts + 1, published_ns=ts + 2, committed_ns=ts + 3, ack_ns=ts + 4)
    hook = dict(event=event, entry_ns=ts, request_key=key, valid_json=True, uid=1000, pid=helper["pid"],
                guard={"violations": [], "decision": "allow", "phase_overlap": False, "tool_overlap": False},
                ancestors=[helper], bridges=[], policy_bridge=bridge, **fields)
    marker = dict(type="policy_marker", action="POLICY", result="OK", target_pid=PID, start_ticks=START_TICKS,
                  sequence=seq, boundary=boundary, request_key=key, hook_entry_ns=ts, sender_pid=helper["pid"],
                  sender_start_ticks=helper["start_ticks"], sender_uid=1000, published_ns=ts + 2,
                  committed_ns=ts + 3, prior_generation=prior, generation=current)
    rows = [marker]
    if opening:
        wid, phase, eligible = opening
        hook["bridges"].append(dict(action="BEGIN", window_id=wid, phase=phase))
        rows.append(dict(type="runtime_marker", action="BEGIN", window_id=wid, target_pid=PID,
                         start_ticks=START_TICKS, published_ns=ts + 7, committed_ns=ts + 8,
                         phase={"model": 1, "tool": 2, "continuation": 3}[phase],
                         opener_pid=helper["pid"], opener_start_ticks=helper["start_ticks"],
                         preference_epoch=wid if eligible else 0))
    return hook, rows


class PolicyLifecycleTests(unittest.TestCase):
    def workflow(self):
        steps = [
            hook_transaction(1, "PreModelRequest", "pre_model", "model", 0, 0, (3, "model", True)),
            hook_transaction(2, "PostModelRequest", "model_ok", "model", 3, 3,
                             status="completed", error_present=False),
            hook_transaction(3, "PreToolUse", "pre_tool", "tool", 3, 0, (4, "tool", False)),
            hook_transaction(4, "PostToolUse", "tool_ok", "tool", 0, 0, (5, "continuation", True),
                             tool_response_present=True),
            hook_transaction(5, "Stop", "stop", "stop", 5, 0),
        ]
        return self.inputs(steps)

    def inputs(self, steps):
        agent = {"tasks": [dict(type="task_start", pid=PID, start_ticks=START_TICKS)],
                 "hooks": [hook for hook, _ in steps]}
        return [row for _, rows in steps for row in rows], [agent], {PID: START_TICKS}

    def test_response_epoch_survives_success_until_pre_tool_and_stop_revokes_continuation(self):
        epochs = verify_lifecycle(*self.workflow())
        self.assertEqual(set(epochs), {3, 5})
        self.assertEqual((epochs[3]["candidate"], epochs[3]["end_ns"], epochs[3]["termination"]),
                         (1, 303, "pre_tool"))
        self.assertEqual((epochs[5]["candidate"], epochs[5]["end_ns"], epochs[5]["termination"]),
                         (2, 503, "stop"))

    def test_revoke_if_model_failed_or_completion_did_not_match(self):
        for status, error, key in (("failed", True, "model"), ("completed", False, "another_model")):
            steps = [hook_transaction(1, "PreModelRequest", "pre_model", "model", 0, 0, (3, "model", True)),
                     hook_transaction(2, "PostModelRequest", "abandon", key, 3, 0,
                                      status=status, error_present=error)]
            epochs = verify_lifecycle(*self.inputs(steps))
            with self.subTest(status=status, key=key):
                self.assertEqual(epochs[3]["termination"], "abandon")

    def test_pre_model_starts_new_epoch_after_abandoned_prior_response(self):
        steps = [hook_transaction(1, "PreModelRequest", "pre_model", "first", 0, 0, (3, "model", True)),
                 hook_transaction(2, "PreModelRequest", "pre_model", "next", 3, 0, (4, "model", True)),
                 hook_transaction(3, "Stop", "stop", "stop", 4, 0)]
        epochs = verify_lifecycle(*self.inputs(steps))
        self.assertEqual((epochs[3]["termination"], epochs[4]["termination"]), ("pre_model", "stop"))

    def test_guard_violations_cannot_publish_eligible_tool_completion(self):
        hook, _ = hook_transaction(2, "PostToolUse", "abandon", "tool", 3, 0, tool_response_present=True)
        for guard in ({"violations": ["unexpected"]}, {"decision": "deny"}, {"phase_overlap": True},
                      {"tool_overlap": True}):
            updated = dict(hook, guard={**hook["guard"], **guard})
            with self.subTest(guard=guard):
                self.assertEqual(expected_boundary(updated, ("pre_tool", "tool")), ("abandon", "tool"))

    def test_pidfd_cleanup_closes_outstanding_generation_without_stop(self):
        step = hook_transaction(1, "PreModelRequest", "pre_model", "first", 0, 0, (3, "model", True))
        rows, agents, targets = self.inputs([step])
        with self.assertRaises(ValueError):
            verify_lifecycle(rows, agents, targets)
        cleanup = dict(type="policy_exit", target_pid=PID, start_ticks=START_TICKS,
                       prior_generation=3, published_ns=600, committed_ns=601)
        epochs = verify_lifecycle([*rows, cleanup], agents, targets)
        self.assertEqual((epochs[3]["termination"], epochs[3]["end_ns"]), ("process_exit", 601))
        for changes in ({"start_ticks": START_TICKS + 1}, {"prior_generation": 4}, {"published_ns": 602}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                verify_lifecycle([*rows, dict(cleanup, **changes)], agents, targets)

    def test_reject_forged_lifetime_sequence_time_and_generation(self):
        for changes in ({"sender_start_ticks": 1}, {"sequence": 10}, {"published_ns": 999},
                        {"prior_generation": 9}, {"generation": 0}, {"sender_uid": 0}):
            rows, agents, targets = self.workflow()
            # Completed PostModelRequest is an authenticated hold on generation 3.
            rows[2].update(changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                verify_lifecycle(rows, agents, targets)


if __name__ == "__main__":
    unittest.main()
