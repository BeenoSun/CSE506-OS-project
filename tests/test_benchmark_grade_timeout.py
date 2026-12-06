"""The SWE-bench timeout classification needs matching test and harness evidence."""

import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_grader as grader


class OfficialTimeoutTests(unittest.TestCase):
    instance = "sympy__sympy-11870"
    footer = b"\n\nTimeout error: 600 seconds exceeded."
    timestamp = "2026-12-06 12:00:00,123"
    runtime = timestamp + " - INFO - Test runtime: 600.01 seconds"
    exception = "swebench.harness.utils.EvaluationError: sympy__sympy-11870: Test timed out after 600 seconds."

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.logdir = Path(tmp.name)
        self.tests = self.logdir / "test_output.txt"
        self.harness = self.logdir / "run_instance.log"
        self.summary = {
            "schema_version": 2,
            "total_instances": 1, "submitted_instances": 1, "completed_instances": 0,
            "resolved_instances": 0, "unresolved_instances": 0, "empty_patch_instances": 0,
            "error_instances": 1, "submitted_ids": [self.instance], "completed_ids": [],
            "error_ids": [self.instance], "resolved_ids": [], "unresolved_ids": [],
            "empty_patch_ids": [], "incomplete_ids": [],
        }
        self.tests.write_bytes(b"running test cases" + self.footer)
        self.log = (
            self.runtime + "\n" + self.timestamp + " - INFO - Test output for " + self.instance +
            " written to " + str(self.tests) + "\n" + self.timestamp +
            ' - INFO - Traceback (most recent call last):\n  File "run_evaluation.py", line 216, '
            'in run_instance\n    raise EvaluationError(\n' + self.exception + "\n")
        self.harness.write_text(self.log)

    def classify(self, summary=None, timeout=600):
        return grader.official_test_timeout(self.summary if summary is None else summary,
                                            self.logdir, self.instance, timeout)

    def test_official_error_bundle_confirms_the_configured_timeout(self):
        self.assertTrue(self.classify())
        self.assertFalse(self.classify(timeout=60))

    def test_long_harness_traceback_preserves_earlier_elapsed_time_evidence(self):
        frame = '  File "run_evaluation.py", line 216, in run_instance\n    raise EvaluationError(\n'
        frames = frame * 2048
        self.harness.write_text(self.log.replace(self.exception, frames + self.exception))
        # A reader limited to the last 128 KiB would miss the only host elapsed-time line.
        self.assertGreater(len(frames.encode()), 128 * 1024)
        self.assertTrue(self.classify())

    def test_output_cannot_supply_missing_host_evidence(self):
        self.tests.write_bytes(self.log.encode() + self.footer)
        for missing in (self.runtime, self.exception):
            with self.subTest(missing=missing):
                self.harness.write_text(self.log.replace(missing, ""))
                self.assertFalse(self.classify())

    def test_missing_log_files_and_conflicting_instance_report(self):
        for path in (self.harness, self.tests):
            with self.subTest(missing=path.name):
                data = path.read_bytes()
                path.unlink()
                self.assertFalse(self.classify())
                path.write_bytes(data)
        (self.logdir / "report.json").write_text("{}")
        self.assertFalse(self.classify())

    def test_other_issue_completed_or_ambiguous_aggregate_is_rejected(self):
        for field, rows in (
            ("submitted_ids", []), ("submitted_ids", ["other"]), ("submitted_ids", [self.instance, "other"]),
            ("error_ids", []), ("error_ids", ["other"]), ("error_ids", [self.instance, "other"]),
            ("completed_ids", [self.instance]), ("resolved_ids", [self.instance]),
            ("unresolved_ids", [self.instance]), ("empty_patch_ids", [self.instance]),
        ):
            with self.subTest(field=field, rows=rows):
                self.assertFalse(self.classify({**self.summary, field: rows}))

    def test_footer_must_be_complete_and_final(self):
        for suffix in (self.footer[:-1], self.footer + b"\nmore output", b"\n" + self.footer[2:],
                       self.footer.replace(b"600", b"60")):
            with self.subTest(suffix=suffix):
                self.tests.write_bytes(b"test messages" + suffix)
                self.assertFalse(self.classify())

    def test_other_exception_is_infrastructure_evidence(self):
        self.harness.write_text(self.log.replace(self.exception,
                                                 "TimeoutError: Docker engine request timed out"))
        self.assertFalse(self.classify())

    def test_exception_identifies_the_same_instance_as_the_summary(self):
        for wrong in (self.exception.replace(self.instance, "sympy__sympy-9999"),
                      self.exception.replace(self.instance + ": ", "")):
            with self.subTest(exception=wrong):
                self.harness.write_text(self.log.replace(self.exception, wrong))
                self.assertFalse(self.classify())

    def test_elapsed_time_must_reach_timeout_in_a_harness_log_entry(self):
        for line in (self.runtime.replace("600.01", "599.99"),
                     "test says - INFO - Test runtime: 600.01 seconds"):
            with self.subTest(line=line):
                self.harness.write_text(self.log.replace(self.runtime, line))
                self.assertFalse(self.classify())

    def make_archive(self):
        self.output = self.logdir / "record-grade"
        self.archive = self.logdir / "record-grade-failed-123"
        self.run_id = "pilot-" + "a" * 32
        self.patch = b"example patch bytes\n"
        self.identity = dict(instance_id=self.instance, status="grader_error", base_commit="b" * 40,
                             dataset_revision="c" * 40, grader_commit="d" * 40,
                             image_manifest="sha256:" + "e" * 64,
                             patch_sha256=grader.digest(self.patch), patch_bytes=len(self.patch))
        self.archived_logs = self.archive / "logs/run_evaluation" / self.run_id / grader.MODEL / self.instance
        self.archived_logs.mkdir(parents=True)
        (self.archive / "result.json").write_text(json.dumps(self.identity))
        (self.archive / "model.patch").write_bytes(self.patch)
        (self.archived_logs / "patch.diff").write_bytes(self.patch)
        (self.archived_logs / self.harness.name).write_text(self.log)
        (self.archived_logs / self.tests.name).write_bytes(self.tests.read_bytes())
        (self.archive / f"{grader.MODEL}.{self.run_id}.json").write_text(json.dumps(self.summary))

    def recover(self):
        return grader.archived_timeout(self.output, self.identity, self.patch, 600)

    def test_recover_timeout_from_previous_attempt_preserves_official_run_id(self):
        self.make_archive()
        self.assertEqual(self.recover(), {"status": "unresolved", "grade_reason": "official_test_timeout",
                                         "timeout_seconds": 600, "official_run_id": self.run_id})

    def test_archived_patch_or_manifest_mismatch_requires_fresh_grading(self):
        self.make_archive()
        for path in (self.archive / "model.patch", self.archived_logs / "patch.diff"):
            with self.subTest(changed_diff=path.name):
                path.write_bytes(b"different patch")
                self.assertIsNone(self.recover())
                path.write_bytes(self.patch)
        for key in ("instance_id", "base_commit", "patch_sha256", "image_manifest", "status"):
            with self.subTest(changed_field=key):
                (self.archive / "result.json").write_text(json.dumps({**self.identity, key: "different"}))
                self.assertIsNone(self.recover())

    def test_ambiguous_archived_runs_require_fresh_grading(self):
        self.make_archive()
        other = "pilot-" + "f" * 32
        (self.archive / f"{grader.MODEL}.{other}.json").write_text(json.dumps(self.summary))
        self.assertIsNone(self.recover())


if __name__ == "__main__":
    unittest.main()
