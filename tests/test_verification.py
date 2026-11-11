"""Synthetic fixtures test the checker; they are NOT kernel execution evidence."""
import copy
import importlib.util
from pathlib import Path
import tempfile
import unittest

SPEC = importlib.util.spec_from_file_location(
    "verify_demo", Path(__file__).resolve().parents[1] / "scripts" / "verify_demo.py")
verify_demo = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(verify_demo)


def fixtures(no_boost=False):
    stats = dict.fromkeys(verify_demo.COUNTERS, 0)
    stats.update(init=1, exit=1, enqueue=20, dispatch=30, running=25,
                 normal_enqueue=20 if no_boost else 18, normal_dispatch=18, wake_observed=2)
    if not no_boost:
        stats.update(boost_request_ready=1, boost_response_ready=1, boost_dispatch=2, fairness_turn=2)
    scheduler = [{"type": "attached", "name": "agent_demo", "boosts_enabled": not no_boost},
                 {"type": "stats", "stats": stats}]
    workload = [{"type": "start", "synthetic": True, "agents": 1, "workers": 1,
                 "cpu": 0, "scheduler": "agent_demo", "producer_pid": 900}]
    for phase in ("REGISTER", "LOCAL", "RETURN", "CLEAR"):
        status = "ERR unsupported event" if phase in ("LOCAL", "RETURN") else "OK"
        scheduler.append({"type": "event", "pid": 101, "owner_pid": 900, "event_id": 0,
                          "phase": phase, "result": status})
        if phase in ("LOCAL", "RETURN"):
            workload.append({"type": "rejected", "pid": 101, "phase": phase, "result": status})
    for index, phase in enumerate(verify_demo.PHASES, 1):
        base = index * 1000
        metadata = {"event_id": index, "published_ns": base + 10,
                    "committed_ns": base + 20, "deadline_ns": base + 500}
        scheduler.append({"type": "event", "pid": 101, "owner_pid": 900,
                          "phase": phase, "result": "OK", **metadata})
        workload.append({"type": "stage", "synthetic": True, "pid": 101, "round": 0,
                         "stage": "tool_results_ready" if phase == "REQUEST_READY" else "request_submitted",
                         "ts_ns": base - 10 if phase == "REQUEST_READY" else base - 20})
        workload.append({"type": "release", "synthetic": True, "pid": 101, "phase": phase,
                         "evidence_ns": base - 10, "blocked_observed_ns": base, "fd": 7,
                         "wake_before_ns": base + 30, "wake_after_ns": base + 45, **metadata})
        for kind, offset in (("enqueue", 40), ("running", 50)):
            scheduler.append({"type": "trace", "kind": kind, "pid": 101, "tid": 101,
                              "event_id": index, "phase": phase, "boosted": not no_boost,
                              "ts_ns": base + offset, "enq_flags": 1})
    for phase in ("ORDINARY", "TEARDOWN"):
        workload.append({"type": "release", "synthetic": True, "pid": 101, "phase": phase,
                         "event_id": 0, "evidence_ns": 5, "blocked_observed_ns": 10,
                         "wake_before_ns": 20, "wake_after_ns": 25, "fd": 7})
    for pid, kind in ((101, "agent"), (102, "background")):
        workload.append({"type": "worker", "synthetic": True, "kind": kind,
                         "pid": pid, "cpu": 0, "policy": 7, "completed": True,
                         "cpu_ns": 100_000_000, "rounds": 1, "controller_socket": False,
                         "events": {phase: int(kind == "agent") for phase in verify_demo.PHASES}})
    workload.append({"type": "summary", "synthetic": True, "ok": True,
                     "agents": 1, "workers": 1, "cpu": 0, "completed_workers": 2})
    scheduler.append({"type": "detached", "normal": True, "exit_code": 0})
    return scheduler, workload


def first(rows, record_type, **matches):
    return next(row for row in rows if row.get("type") == record_type and
                all(row.get(key) == value for key, value in matches.items()))


class VerifyTests(unittest.TestCase):
    def test_accepts_enabled_and_disabled_first_wakeup_evidence(self):
        for no_boost in (False, True):
            result = verify_demo.verify(*fixtures(no_boost), no_boost)
            self.assertTrue(result["ok"])
            self.assertEqual(result["events_checked"], 2)

    def test_signal_published_after_release_is_rejected(self):
        scheduler, workload = fixtures()
        for row in (first(scheduler, "event", phase="REQUEST_READY"),
                    first(workload, "release", phase="REQUEST_READY")):
            row["published_ns"] = 1035
            row["committed_ns"] = 1036
        with self.assertRaisesRegex(verify_demo.EvidenceError, "before target release"):
            verify_demo.verify(scheduler, workload)

    def test_earlier_ack_wakeup_cannot_masquerade_as_target_wake(self):
        scheduler, workload = fixtures()
        first(scheduler, "trace", kind="enqueue")["ts_ns"] = 1025
        with self.assertRaisesRegex(verify_demo.EvidenceError, "preceded intended release"):
            verify_demo.verify(scheduler, workload)

    def test_wrong_target_or_producer_identity_is_rejected(self):
        for field, value in (("pid", 102), ("owner_pid", 101)):
            scheduler, workload = fixtures()
            first(scheduler, "event", phase="REQUEST_READY")[field] = value
            with self.subTest(field=field), self.assertRaisesRegex(
                    verify_demo.EvidenceError, "wrong target or producer"):
                verify_demo.verify(scheduler, workload)

    def test_wrong_trace_thread_or_event_is_rejected(self):
        for field, value in (("tid", 111), ("event_id", 999), ("pid", 102)):
            scheduler, workload = fixtures()
            first(scheduler, "trace", kind="running")[field] = value
            with self.subTest(field=field), self.assertRaises(verify_demo.EvidenceError):
                verify_demo.verify(scheduler, workload)

    def test_missing_first_running_is_rejected(self):
        scheduler, workload = fixtures()
        scheduler.remove(first(scheduler, "trace", kind="running"))
        with self.assertRaisesRegex(verify_demo.EvidenceError, "missing first-wake"):
            verify_demo.verify(scheduler, workload)

    def test_duplicate_first_wake_is_rejected(self):
        scheduler, workload = fixtures()
        scheduler.append(copy.deepcopy(first(scheduler, "trace", kind="enqueue")))
        with self.assertRaisesRegex(verify_demo.EvidenceError, "duplicate first-wake"):
            verify_demo.verify(scheduler, workload)

    def test_slice_requeue_cannot_count_as_response_wakeup(self):
        scheduler, workload = fixtures()
        first(scheduler, "trace", kind="enqueue")["enq_flags"] = 0
        with self.assertRaisesRegex(verify_demo.EvidenceError, "not a wakeup"):
            verify_demo.verify(scheduler, workload)

    def test_trace_loss_is_not_success(self):
        scheduler, workload = fixtures()
        scheduler[1]["stats"]["trace_dropped"] = 1
        with self.assertRaisesRegex(verify_demo.EvidenceError, "trace loss"):
            verify_demo.verify(scheduler, workload)

    def test_signal_expired_before_first_wake_is_rejected(self):
        scheduler, workload = fixtures()
        for row in (first(scheduler, "event", phase="REQUEST_READY"),
                    first(workload, "release", phase="REQUEST_READY")):
            row["deadline_ns"] = 1039
        with self.assertRaisesRegex(verify_demo.EvidenceError, "signal expiry"):
            verify_demo.verify(scheduler, workload)

    def test_coarse_local_or_return_signal_must_not_be_accepted(self):
        for phase in ("LOCAL", "RETURN"):
            scheduler, workload = fixtures()
            first(scheduler, "event", phase=phase)["result"] = "OK"
            with self.subTest(phase=phase), self.assertRaisesRegex(
                    verify_demo.EvidenceError, "not rejected"):
                verify_demo.verify(scheduler, workload)

    def test_target_must_not_use_ack_socket(self):
        scheduler, workload = fixtures()
        first(workload, "worker", kind="agent")["controller_socket"] = True
        with self.assertRaisesRegex(verify_demo.EvidenceError, "ACK path"):
            verify_demo.verify(scheduler, workload)

    def test_disabled_policy_must_choose_normal_on_first_wake(self):
        scheduler, workload = fixtures(True)
        first(scheduler, "trace", kind="enqueue")["boosted"] = True
        with self.assertRaisesRegex(verify_demo.EvidenceError, "wrong first-wake"):
            verify_demo.verify(scheduler, workload, True)

    def test_enabled_policy_must_change_first_wake_decision(self):
        scheduler, workload = fixtures()
        first(scheduler, "trace", kind="enqueue")["boosted"] = False
        with self.assertRaisesRegex(verify_demo.EvidenceError, "wrong first-wake"):
            verify_demo.verify(scheduler, workload)

    def test_background_must_make_cpu_progress(self):
        scheduler, workload = fixtures()
        first(workload, "worker", kind="background")["cpu_ns"] = 0
        with self.assertRaisesRegex(verify_demo.EvidenceError, "no measured CPU progress"):
            verify_demo.verify(scheduler, workload)

    def test_wrong_affinity_or_scheduling_class_is_rejected(self):
        for key, value in (("cpu", 1), ("policy", 0)):
            scheduler, workload = fixtures()
            first(workload, "worker", kind="background")[key] = value
            with self.subTest(key=key), self.assertRaisesRegex(
                    verify_demo.EvidenceError, "shared-CPU SCHED_EXT"):
                verify_demo.verify(scheduler, workload)

    def test_missing_and_boolean_counters_are_rejected(self):
        for value in (None, True):
            scheduler, workload = fixtures()
            scheduler[1]["stats"]["running"] = value
            with self.subTest(value=value), self.assertRaisesRegex(
                    verify_demo.EvidenceError, "counter: running"):
                verify_demo.verify(scheduler, workload)

    def test_admission_accounting_must_match_signals(self):
        scheduler, workload = fixtures()
        scheduler[1]["stats"]["normal_enqueue"] -= 1
        with self.assertRaisesRegex(verify_demo.EvidenceError, "classification accounting"):
            verify_demo.verify(scheduler, workload)

    def test_loader_must_detach_cleanly(self):
        scheduler, workload = fixtures()
        scheduler[-1]["normal"] = False
        with self.assertRaisesRegex(verify_demo.EvidenceError, "graceful detach"):
            verify_demo.verify(scheduler, workload)

    def test_malformed_json_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.jsonl"
            path.write_text('{"type": "stats"\n')
            with self.assertRaisesRegex(verify_demo.EvidenceError, "invalid JSON"):
                verify_demo.read_jsonl(path)


if __name__ == "__main__":
    unittest.main()
