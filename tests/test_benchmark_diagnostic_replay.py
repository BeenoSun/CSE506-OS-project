"""Exercise the excluded-workload diagnostic using a real local baseline and a simulated relay."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_grader as grader
import run_benchmark_cohort as cohort
from select_benchmark_trajectories import rank_candidates


class DiagnosticReplayTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        instance = "matplotlib__matplotlib-23987"
        task = root / "tasks" / instance
        state, work = root / "reference", task / "work"
        state.mkdir()
        work.mkdir(parents=True)
        self.paths = cohort.Paths(instance, task, state, work, work / "workspace")
        seed = root / "seed"
        grader.git("init", "-q", "--template=", "-b", "pilot", seed)
        (seed / "value.txt").write_text("baseline")
        grader.git("add", ".", cwd=seed)
        grader.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "base", cwd=seed)
        self.base = grader.git("rev-parse", "HEAD", cwd=seed).decode().strip()
        grader.git("clone", "--bare", "-q", seed, state / "base.git")
        cohort.write(state / "dataset.json", [{"instance_id": instance, "base_commit": self.base}])
        (state / "prompt.txt").write_text("A public issue")
        grader.make_checkout(state, self.paths.workspace)
        (self.paths.workspace / "value.txt").write_text("screened solution")
        (self.paths.workspace / "previous-only").write_text("original round evidence")
        self.paths.tape.parent.mkdir(mode=0o700)
        self.paths.tape.write_bytes(b"opaque original screened tape")
        self.paths.tape.chmod(0o600)
        self.status = {"instance_id": instance, "stage": "done", "phase": "feasibility", "client_cpu": 2, "relay_cpu": 4,
                       "screening": "rejected", "replay": "pending", "reason": "local_tool_guard_rejected",
                       "independent_grade": "accepted"}
        cohort.write(task / "status.json", self.status)
        self.grade = {"status": "accepted", "tests": {"FAIL_TO_PASS": {"expected": 1, "passed": 1, "failed": 0}}}
        self.native = {"ok": False, "reason": "invalid_native_workflow"}
        cohort.write(task / "record-client.json", self.native)
        (work / "record-grade").mkdir()
        cohort.write(work / "record-grade/result.json", self.grade)
        self.runner = Mock(spec=cohort.PhaseRunner)
        self.runner.profile = cohort.LEGACY_PROFILE
        self.runner.prepare.return_value = self.paths
        self.runner.args = SimpleNamespace(commits={instance: self.base}, max_requests=20, timeout=30)
        self.runner.account = SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid())
        self.runner.relay = self.runner.account
        self.runner.scripts = Path(cohort.SCRIPTS)
        self.runner.ledger = root / "never-open-this-budget"
        self.runner.session.side_effect = lambda *args, **kwargs: cohort.PhaseRunner.session(self.runner, *args, **kwargs)
        self.runner.restore.side_effect = lambda paths: cohort.PhaseRunner.restore(self.runner, paths)
        self.runner.worker.side_effect = self.worker
        self.runner.grade.side_effect = self.independent_grade
        self.enterContext(patch.object(cohort.os, "chown"))
        self.enterContext(patch.object(cohort, "fair_epoch", return_value=0))
        self.relay = self.enterContext(patch.object(cohort, "running_relay", side_effect=self.offline_relay))
        self.verify = self.enterContext(patch("benchmark_rejected_fidelity.verify_rejected_pair",
                                              return_value={"ok": True}))

    def worker(self, paths, argv, **kwargs):
        if argv[0] == "restore":
            grader.make_checkout(paths.state, paths.workspace)
            return {"ok": True}
        self.assertEqual(argv[0], "measure")
        self.assertNotIn("--profile", argv)
        self.assertEqual((paths.workspace / "value.txt").read_text(), "baseline")
        self.assertFalse((paths.workspace / "previous-only").exists())
        self.assertEqual(grader.git("rev-parse", "HEAD", cwd=paths.workspace).decode().strip(), self.base)
        (paths.workspace / "value.txt").write_text("screened solution")
        return self.native

    @contextmanager
    def offline_relay(self, mode, instance, workspace, private, tape, uid, cpu, *limits, **kwargs):
        self.assertEqual((mode, instance, workspace, tape), ("replay", self.paths.instance, self.paths.workspace, self.paths.tape))
        self.assertIsNone(limits[-1], "offline sessions cannot receive a paid budget or key handoff")
        self.assertEqual(cpu, self.status["relay_cpu"])
        yield SimpleNamespace(endpoint="http://127.0.0.1:1234/diagnostic/v1", returncode=0)
        rows = [{"type": "server_start", "source": "tape", "mode": "replay"}, {"type": "exchange", "mode": "replay"},
                {"type": "summary", "mode": "replay", "ok": True, "errors": 0, "requests": 1,
                 "expected": 1, "outbound_post_attempts": 0}]
        (private / "journal.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))

    def independent_grade(self, paths, name):
        self.assertRegex(name, "^diagnostic-[0-9]+$")
        self.assertFalse((paths.workspace / "previous-only").exists())
        self.assertEqual((paths.workspace / "value.txt").read_text(), "screened solution")
        output = paths.work / (name + "-grade")
        output.mkdir()
        cohort.write(output / "result.json", self.grade)
        return self.grade

    def test_replay_of_excluded_solution_preserves_original_and_rank(self):
        original_status = (self.paths.task / "status.json").read_bytes()
        receipt = cohort.diagnostic_replay(self.runner)
        self.assertTrue(receipt["data_fidelity"])
        self.assertFalse(receipt["eligible_for_ranking"])
        self.assertEqual(receipt["replay_transport"]["outbound_post_attempts"], 0)
        self.assertEqual(receipt["independent_replay_grade"], "accepted")
        self.assertEqual((self.paths.task / "status.json").read_bytes(), original_status)
        self.assertEqual((self.paths.workspace / "previous-only").read_text(), "original round evidence")
        self.assertEqual(self.paths.tape.read_bytes(), b"opaque original screened tape")
        self.assertEqual(rank_candidates([dict(self.status, diagnostic=receipt)])["status"], "empty")
        self.verify.assert_called_once()
        self.assertEqual(cohort.diagnostic_replay(self.runner), receipt)
        self.relay.assert_called_once()
        self.runner.grade.assert_called_once()

    def test_refuses_unaccepted_grade_and_prior_qualified_recording(self):
        for delta in ({"independent_grade": "unresolved"}, {"screening": "accepted"}, {"replay": "passed"},
                      {"phase": "screening"}, {"reason": "recording_relay_failed"}):
            with self.subTest(delta=delta):
                cohort.write(self.paths.task / "status.json", dict(self.status, **delta))
                with self.assertRaisesRegex(cohort.TrialError, "no_matching_excluded_recording"):
                    cohort.diagnostic_replay(self.runner)
        self.runner.restore.assert_not_called()
        self.relay.assert_not_called()
        self.runner.grade.assert_not_called()

    def test_divergent_fidelity_still_grades_and_preserves_exclusion(self):
        self.verify.side_effect = ValueError("private divergence")
        receipt = cohort.diagnostic_replay(self.runner)
        self.assertEqual(receipt["replay_issue"], "diagnostic_fidelity_mismatch")
        self.assertFalse(receipt["data_fidelity"])
        self.assertFalse(receipt["eligible_for_ranking"])
        self.assertEqual(receipt["independent_replay_grade"], "accepted")
        self.assertEqual(cohort.read(self.paths.task / "status.json"), self.status)
        self.runner.grade.assert_called_once()

    def test_original_workspace_is_restored_when_independent_grader_fails(self):
        self.runner.grade.side_effect = cohort.TrialError("grader_unavailable")
        with self.assertRaisesRegex(cohort.TrialError, "grader_unavailable"):
            cohort.diagnostic_replay(self.runner)
        self.assertEqual((self.paths.workspace / "value.txt").read_text(), "screened solution")
        self.assertEqual((self.paths.workspace / "previous-only").read_text(), "original round evidence")
        self.assertEqual(cohort.read(self.paths.task / "status.json"), self.status)
        self.assertEqual(self.paths.tape.read_bytes(), b"opaque original screened tape")
        self.assertFalse((self.paths.task / "diagnostic-compatibility.json").exists())
        self.verify.assert_not_called()


if __name__ == "__main__":
    unittest.main()
