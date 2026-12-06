import hashlib
import json
import unittest

import test_benchmark_native_fidelity as native
import test_benchmark_trial_fidelity as legacy
from benchmark_e2e_grade import METHOD
from benchmark_native_fidelity import verify_pair


class EvaluationFidelityTests(unittest.TestCase):
    def setUp(self):
        fixture = native.NativePairFidelityTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.args = fixture.args
        self.tape = fixture.tape
        self.evaluation = {"cpus": (6, 8), "policy": 7, "service_cpu": 10}
        self.configure(self.evaluation)

    def update_rows(self, key, fn):
        path = self.args[key]
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        for i, row in enumerate(rows):
            fn(i, row)
        legacy.write_rows(path, rows)

    def configure(self, ev):
        cpus = list(ev["cpus"])
        self.args["replay_client"].update(cpu=cpus[0], affinity=cpus, policy=ev["policy"])
        self.update_rows("replay_hooks", lambda i, row: row.update(affinity=cpus, policy=ev["policy"]))
        self.update_rows("replay_journal", lambda i, row: row.update(cpu_affinity=[ev["service_cpu"]]))

    def verify(self, evaluation):
        return verify_pair(legacy.INSTANCE, self.tape, **self.args, evaluation=evaluation)

    def test_b1_and_sched_ext_replays_keep_all_action_checks(self):
        for policy in (0, 7):
            ev = dict(self.evaluation, policy=policy)
            self.configure(ev)
            with self.subTest(policy=policy):
                report = self.verify(ev)
                self.assertEqual(report["evaluated_workload_cpus"], [6, 8])
                self.assertEqual(report["evaluated_service_cpu"], 10)
                self.assertEqual(report["evaluated_policy"], policy)
                self.assertEqual(report["matching_direct_patch_actions"], 1)
                self.assertEqual(report["replay_outbound_requests"], 0)
        with self.assertRaises(ValueError):
            self.verify(None)

    def test_individual_hook_class_and_full_mask_are_observed(self):
        for change in ({"policy": 0}, {"affinity": [6]}, {"affinity": [6, 10]}):
            with self.subTest(change=change):
                self.configure(self.evaluation)
                self.update_rows("replay_hooks", lambda i, row: row.update(change) if i == 1 else None)
                with self.assertRaisesRegex(ValueError, "hook identity or CPU"):
                    self.verify(self.evaluation)

    def test_recording_keeps_its_original_eevdf_constraints(self):
        self.update_rows("record_hooks", lambda i, row: row.update(policy=7) if i == 0 else None)
        with self.assertRaisesRegex(ValueError, "hook identity or CPU"):
            self.verify(self.evaluation)

    def test_disjoint_service_cpu_is_checked_for_every_exchange(self):
        self.update_rows("replay_journal", lambda i, row: row.update(cpu_affinity=[8]) if i == 1 else None)
        with self.assertRaisesRegex(ValueError, "relay CPU"):
            self.verify(self.evaluation)

    def test_rejects_malformed_context_and_mismatched_client(self):
        cases = ({"cpus": (6, 6)}, {"cpus": (8, 6)}, {"cpus": [6, 8]}, {"cpus": ()},
                 {"cpus": (False, 8)}, {"service_cpu": 6}, {"policy": True}, {"policy": 6},
                 {"extra": True}, {"policy": 0}, {"cpus": (4, 6)})
        for change in cases:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.verify(dict(self.evaluation, **change))

    def test_reused_grade_binds_two_prior_runs_and_sealed_tape(self):
        ids = {role: self.args[role + "_grade"]["official_run_id"] for role in ("record", "replay")}
        grade = self.args["replay_grade"]
        grade.update(grade_method=METHOD, grading_tests_rerun=False,
                     prior_official_run_ids=ids, recording_sha256=hashlib.sha256(self.tape.read_bytes()).hexdigest())
        verified = self.verify(self.evaluation)
        self.assertEqual(verified["prior_official_run_ids"], ids)
        self.assertFalse(verified["grading_tests_rerun"])
        for key, invalid in (("grade_method", "unchecked"), ("grading_tests_rerun", True),
                             ("prior_official_run_ids", {"record": ids["replay"], "replay": ids["replay"]}),
                             ("recording_sha256", "0" * 64), ("patch_sha256", "0" * 64)):
            before = grade[key]
            grade[key] = invalid
            with self.subTest(field=key), self.assertRaises(ValueError):
                self.verify(self.evaluation)
            grade[key] = before
