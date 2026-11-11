"""Test the evidence checker with fixtures; these are NOT kernel-run evidence."""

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
    stats = {key: 0 for key in verify_demo.COUNTERS}
    stats.update(init=1, enqueue=100, dispatch=90, running=85,
                 normal_enqueue=100 if no_boost else 90, normal_dispatch=80)
    if not no_boost:
        stats.update(boost_local=5, boost_return=5, boost_dispatch=10, fairness_turn=10)
    scheduler = [{"type": "attached", "name": "agent_demo", "boosts_enabled": not no_boost},
                 {"type": "stats", "stats": stats}]
    for phase in ("LOCAL", "WAIT", "RETURN", "CLEAR"):
        scheduler.extend({"type": "event", "phase": phase, "pid": 101, "result": "OK"}
                         for _ in range(1 if phase == "CLEAR" else 5))
    scheduler.append({"type": "detached", "normal": True, "exit_code": 0})
    workload = [{"type": "start", "synthetic": True, "agents": 1, "workers": 1,
                 "cpu": 0, "scheduler": "agent_demo"}]
    for pid, kind in ((101, "agent"), (102, "background")):
        workload.append({"type": "worker", "synthetic": True, "kind": kind,
                         "pid": pid, "cpu": 0, "policy": 7, "completed": True,
                         "cpu_ns": 100_000_000, "rounds": 5, "throttled": 0,
                         "events": {phase: (1 if phase == "CLEAR" else 5) if kind == "agent" else 0
                                    for phase in ("LOCAL", "WAIT", "RETURN", "CLEAR")}})
    workload.append({"type": "summary", "synthetic": True, "ok": True,
                     "agents": 1, "workers": 1, "cpu": 0, "completed_workers": 2})
    return scheduler, workload


class VerifyTests(unittest.TestCase):
    def test_accepts_consistent_enabled_and_disabled_fixtures(self):
        for no_boost in (False, True):
            with self.subTest(no_boost=no_boost):
                self.assertTrue(verify_demo.verify(*fixtures(no_boost), no_boost)["ok"])

    def test_requires_each_custom_activity_counter(self):
        for key in ("init", "enqueue", "dispatch", "running", "normal_dispatch"):
            scheduler, workload = fixtures()
            scheduler[1]["stats"][key] = 0
            with self.subTest(key=key), self.assertRaises(verify_demo.EvidenceError):
                verify_demo.verify(scheduler, workload)

    def test_zero_progress_background_is_not_success(self):
        scheduler, workload = fixtures()
        workload[2]["cpu_ns"] = 0
        with self.assertRaisesRegex(verify_demo.EvidenceError, "no measured CPU progress"):
            verify_demo.verify(scheduler, workload)

    def test_missing_worker_is_not_success(self):
        scheduler, workload = fixtures()
        del workload[2]
        with self.assertRaisesRegex(verify_demo.EvidenceError, "not all workers"):
            verify_demo.verify(scheduler, workload)

    def test_agents_must_receive_actual_preference(self):
        scheduler, workload = fixtures()
        scheduler[1]["stats"]["boost_return"] = 0
        scheduler[1]["stats"]["boost_dispatch"] = 5
        scheduler[1]["stats"]["normal_enqueue"] = 95
        with self.assertRaisesRegex(verify_demo.EvidenceError, "observable preference"):
            verify_demo.verify(scheduler, workload)

    def test_disabled_control_must_never_boost(self):
        scheduler, workload = fixtures(True)
        scheduler[1]["stats"]["boost_local"] = 1
        scheduler[1]["stats"]["normal_enqueue"] = 99
        with self.assertRaisesRegex(verify_demo.EvidenceError, "disabled policy still boosted"):
            verify_demo.verify(scheduler, workload, True)

    def test_missing_event_is_rejected(self):
        scheduler, workload = fixtures()
        scheduler = [row for row in scheduler if row.get("phase") != "RETURN"]
        with self.assertRaisesRegex(verify_demo.EvidenceError, "RETURN event"):
            verify_demo.verify(scheduler, workload)

    def test_missing_or_abnormal_detach_is_rejected(self):
        for detached in (None, {"type": "detached", "normal": False, "exit_code": 0}):
            scheduler, workload = fixtures()
            scheduler.pop()
            if detached:
                scheduler.append(detached)
            with self.subTest(detached=detached), self.assertRaisesRegex(
                    verify_demo.EvidenceError, "graceful detach"):
                verify_demo.verify(scheduler, workload)

    def test_missing_counter_boolean_counter_and_regression_are_rejected(self):
        for variant in ("missing", "boolean", "regression"):
            scheduler, workload = fixtures()
            snapshot = copy.deepcopy(scheduler[1])
            if variant == "missing":
                del snapshot["stats"]["running"]
            elif variant == "boolean":
                snapshot["stats"]["running"] = True
            else:
                snapshot["stats"]["running"] -= 1
            scheduler.insert(2, snapshot)
            with self.subTest(variant=variant), self.assertRaisesRegex(
                    verify_demo.EvidenceError, "counter: running"):
                verify_demo.verify(scheduler, workload)

    def test_workload_must_contend_in_sched_ext(self):
        for key, value in (("cpu", 1), ("policy", 0)):
            scheduler, workload = fixtures()
            workload[2][key] = value
            with self.subTest(key=key), self.assertRaisesRegex(
                    verify_demo.EvidenceError, "shared-CPU SCHED_EXT"):
                verify_demo.verify(scheduler, workload)

    def test_malformed_json_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.jsonl"
            path.write_text('{"type": "stats"\n')
            with self.assertRaisesRegex(verify_demo.EvidenceError, "invalid JSON"):
                verify_demo.read_jsonl(path)

    def test_events_must_be_associated_with_actual_agents(self):
        scheduler, workload = fixtures()
        scheduler[2]["pid"] = 102  # A background worker must not get agent state.
        with self.assertRaisesRegex(verify_demo.EvidenceError, "sender is not an observed agent"):
            verify_demo.verify(scheduler, workload)

    def test_partial_event_loss_is_rejected(self):
        scheduler, workload = fixtures()
        del scheduler[2]
        with self.assertRaisesRegex(verify_demo.EvidenceError, "event counts do not match"):
            verify_demo.verify(scheduler, workload)

    def test_incorrect_admission_accounting_is_rejected(self):
        scheduler, workload = fixtures()
        scheduler[1]["stats"]["normal_enqueue"] -= 1
        with self.assertRaisesRegex(verify_demo.EvidenceError, "classification accounting"):
            verify_demo.verify(scheduler, workload)

    def test_one_event_cannot_admit_multiple_boosts(self):
        scheduler, workload = fixtures()
        scheduler[1]["stats"]["boost_local"] += 1
        scheduler[1]["stats"]["normal_enqueue"] -= 1
        with self.assertRaisesRegex(verify_demo.EvidenceError, "more LOCAL admissions"):
            verify_demo.verify(scheduler, workload)

    def test_fairness_turn_must_execute_under_contention(self):
        scheduler, workload = fixtures()
        scheduler[1]["stats"]["fairness_turn"] = 0
        with self.assertRaisesRegex(verify_demo.EvidenceError, "fairness_turn"):
            verify_demo.verify(scheduler, workload)


if __name__ == "__main__":
    unittest.main()
