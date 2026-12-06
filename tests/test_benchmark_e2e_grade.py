import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_e2e_grade as grade
from benchmark_grader import git


class EvaluationGradeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.work = self.root / "work"
        self.work.mkdir()
        self.state = self.root / "state"
        self.state.mkdir()
        self.workspace = self.work / "workspace"
        git("init", "-q", "--template=", "-b", "pilot", self.workspace)
        (self.workspace / "f").write_text("original\n")
        git("add", ".", cwd=self.workspace)
        git("-c", "user.name=Fixture", "-c", "user.email=test@example.test", "commit", "-qm", "seed", cwd=self.workspace)
        base = git("rev-parse", "HEAD", cwd=self.workspace).decode().strip()
        git("clone", "-q", "--bare", self.workspace, self.state / "base.git")
        (self.workspace / "f").write_text("fixed\n")
        refs = self.root / "temporary-index"
        refs.mkdir()
        self.output_patch = grade.capture_patch(self.state, self.workspace, refs, base)
        self.instance = "matplotlib__matplotlib-23987"
        self.row = {"instance_id": self.instance, "repo": "matplotlib/matplotlib", "version": "3.6",
                    "base_commit": base, "FAIL_TO_PASS": '["regression"]', "PASS_TO_PASS": ["existing"]}
        self.tests = {key: {"passed": 1, "expected": 1, "failed": 0} for key in ("FAIL_TO_PASS", "PASS_TO_PASS")}
        candidate = dict(self.row, problem_statement_sha256=grade.digest(b"public issue"))
        (self.state / "prompt.txt").write_bytes(b"public issue")
        self.write(self.state / "dataset.json", [self.row])
        for role, run in (("record", "1"), ("replay", "2")):
            folder = self.work / f"{role}-grade"
            run_id = "pilot-" + run * 32
            receipt = {"instance_id": self.instance, "status": "accepted", "base_commit": base,
                       "dataset_revision": "dataset", "grader_commit": "grader", "image_manifest": "image",
                       "patch_sha256": grade.digest(self.output_patch), "patch_bytes": len(self.output_patch),
                       "tests": self.tests, "official_run_id": run_id}
            logs = folder / "logs/run_evaluation" / run_id / grade.MODEL / self.instance
            logs.mkdir(parents=True)
            self.write(folder / "result.json", receipt)
            (folder / "model.patch").write_bytes(self.output_patch)
            (logs / "patch.diff").write_bytes(self.output_patch)
            aggregate = {key: [self.instance] for key in ("submitted_ids", "completed_ids", "resolved_ids")}
            aggregate.update(unresolved_ids=[], error_ids=[], empty_patch_ids=[])
            self.write(folder / f"{grade.MODEL}.{run_id}.json", aggregate)
            statuses = {key: {"success": values, "failure": []} for key, values in
                        (("FAIL_TO_PASS", ["regression"]), ("PASS_TO_PASS", ["existing"]))}
            self.write(logs / "report.json", {self.instance: {"resolved": True,
                       "patch_successfully_applied": True, "tests_status": statuses}})
        for item in (patch.object(grade, "frozen_reference", return_value=("e" * 64, self.tests)),
                     patch.object(grade, "candidate_row", return_value=({}, candidate)),
                     patch.object(grade, "verify_grade"),
                     patch.object(grade.os, "geteuid", return_value=1000)):
            item.start()
            self.addCleanup(item.stop)

    def write(self, path, data):
        path.write_text(json.dumps(data))

    def check(self):
        return grade.check_workspace(self.instance, "e2e-21", self.state, self.workspace, self.work)

    def test_real_git_patch_reuses_two_official_references(self):
        result = self.check()
        self.assertEqual(result["status"], "accepted")
        self.assertFalse(result["grading_tests_rerun"])
        self.assertEqual(result["patch_sha256"], grade.digest(self.output_patch))
        self.assertEqual(result["official_run_id"], result["prior_official_run_ids"]["replay"])
        self.assertNotEqual(result["official_run_id"], result["prior_official_run_ids"]["record"])
        self.assertEqual(result["tests"], self.tests)

    def test_different_final_patch_does_not_inherit_a_test_result(self):
        (self.workspace / "new").write_text("extra\n")
        res = self.check()
        self.assertEqual(res["status"], "not_verified")
        self.assertNotIn("official_run_id", res)
        self.assertNotIn("tests", res)
        self.assertNotEqual(res["patch_sha256"], res["expected_patch_sha256"])

    def test_checks_hidden_case_identity_and_original_container_patch(self):
        folder = self.work / "replay-grade"
        report = next(folder.glob("logs/run_evaluation/*/*/*/report.json"))
        detail = grade.load(report)
        detail[self.instance]["tests_status"]["FAIL_TO_PASS"]["success"] = ["different"]
        self.write(report, detail)
        with self.assertRaisesRegex(ValueError, "tests differ"):
            self.check()
        (report.parent / "patch.diff").write_bytes(b"unrelated")
        with self.assertRaisesRegex(ValueError, "grading input differs"):
            self.check()

    def test_rejects_same_official_execution_used_twice(self):
        import shutil
        target = self.work / "replay-grade"
        target.rename(self.root / "prior")
        shutil.copytree(self.work / "record-grade", target)
        with self.assertRaisesRegex(ValueError, "two distinct"):
            self.check()

    def test_real_frozen_pool_has_ten_valid_paired_receipts(self):
        # Exercise the shipped immutable report, independent of our synthetic grader fixture.
        from benchmark_concurrent_replay import selected_recordings
        data = grade.FROZEN_REPORT.read_bytes()
        self.assertEqual(grade.digest(data), grade.FROZEN_SHA256)
        report = json.loads(data)
        groups = selected_recordings(report["selection"], report["candidates"])
        self.assertEqual([len(group) for group in groups.values()], [5, 5])
