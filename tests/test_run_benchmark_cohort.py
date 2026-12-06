import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_benchmark_cohort as cohort


class BenchmarkCohortTests(unittest.TestCase):
    def setUp(self):
        cleanup = self.enterContext(contextlib.ExitStack())
        self.root = Path(cleanup.enter_context(tempfile.TemporaryDirectory()))
        cleanup.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.row = {"instance_id": "sample__repo-7", "base_commit": "a" * 40,
                    "problem_statement_sha256": hashlib.sha256(b"public issue").hexdigest()}
        task = self.root / self.row["instance_id"]
        work, state = task / "work", task / "state"
        work.mkdir(parents=True)
        state.mkdir()
        (state / "prompt.txt").write_bytes(b"public issue")
        self.paths = cohort.Paths(task.name, task, state, work, work / "workspace")
        self.runner = Mock(spec=cohort.PhaseRunner)
        self.runner.root = self.runner.jobs = self.root
        self.runner.prepare.return_value = self.paths
        self.runner.session.return_value = {"ok": True}
        self.runner.grade.return_value = {"status": "accepted"}
        self.runner.verify.return_value = {"ok": True}
        self.args = SimpleNamespace(phase="feasibility", record_only=False)
        self.lane = (2, 4)

    def status(self):
        return cohort.read(self.paths.task / "status.json")

    def run_candidate(self, lane=None):
        return cohort.process_candidate(self.runner, self.row, lane or self.lane, self.args)

    def test_record_only_then_resume_native_and_grade_each_once(self):
        self.args.record_only = True
        self.assertTrue(self.run_candidate())
        self.assertEqual(self.status()["stage"], "recorded")
        self.runner.grade.assert_not_called()
        self.args.record_only = False
        self.assertTrue(self.run_candidate(lane=(6, 8)))
        self.assertTrue(self.run_candidate())
        self.assertEqual(self.status()["replay"], "passed")
        self.assertEqual([call.args[1:] for call in self.runner.session.call_args_list],
                         [("record", self.lane, "feasibility"), ("replay", self.lane, "feasibility")])
        self.assertEqual([call.args[1] for call in self.runner.grade.call_args_list], ["record", "replay"])
        self.assertEqual(self.runner.restore.call_count, 2)

    def test_unavailable_independent_grade_resumes_without_rerecording(self):
        self.runner.grade.side_effect = [cohort.TrialError("grader_unavailable"),
                                        {"status": "accepted"}, {"status": "accepted"}]
        self.assertFalse(self.run_candidate())
        old = self.status()
        self.assertEqual((old["stage"], old["reason"]), ("recorded", "grader_unavailable"))
        cohort.archive_retry(self.paths, old)
        self.assertTrue(self.run_candidate())
        self.assertEqual(self.status()["stage"], "done")
        self.assertEqual([call.args[1] for call in self.runner.session.call_args_list], ["record", "replay"])
        self.assertFalse(list(self.paths.task.glob("prior-*")))

    def test_replay_grade_can_resume_without_another_replay(self):
        self.runner.grade.side_effect = [{"status": "accepted"}, cohort.TrialError("grader_unavailable"),
                                        {"status": "accepted"}]
        self.assertFalse(self.run_candidate())
        self.assertEqual(self.status()["stage"], "replayed")
        self.assertTrue(self.run_candidate())
        self.assertEqual(self.runner.session.call_count, 2)
        self.assertEqual(self.runner.grade.call_count, 3)

    def test_official_grade_survives_crash_before_master_updates_status(self):
        folder = self.paths.work / "record-grade"
        folder.mkdir()
        receipt = {"instance_id": self.paths.instance, "status": "accepted", "official_run_id": "first"}
        cohort.write(folder / "result.json", receipt)
        self.assertEqual(cohort.PhaseRunner.grade(self.runner, self.paths, "record"), receipt)
        self.runner.worker.assert_not_called()
        self.assertEqual(cohort.read(folder / "result.json"), receipt)

    def test_interrupted_grader_output_is_archived_before_unpaid_retry(self):
        folder = self.paths.work / "record-grade"
        self.runner.args = SimpleNamespace(grader_python="/usr/bin/python3", harness_source="/synthetic/reference")
        expected = {"status": "empty_patch", "instance_id": self.paths.instance}

        def regrade(paths, argv, *, grader):
            self.assertIs(paths, self.paths)
            self.assertTrue(grader)
            self.assertEqual(argv[0], "grade")
            folder.mkdir()
            cohort.write(folder / "result.json", expected)
            return expected

        self.runner.worker.side_effect = regrade
        folder.mkdir()
        (folder / "grader.log").write_text("private interrupted grade")
        (folder / "result.json").write_text('{"incomplete":')
        self.assertEqual(cohort.PhaseRunner.grade(self.runner, self.paths, "record"), expected)
        archived, = self.paths.work.glob("record-grade-incomplete-*")
        self.assertEqual((archived / "grader.log").read_text(), "private interrupted grade")
        self.assertEqual((archived / "result.json").read_text(), '{"incomplete":')
        self.runner.worker.assert_called_once()

    def test_rejected_recording_is_terminal_without_a_replay(self):
        self.runner.grade.return_value = {"status": "unresolved"}
        self.assertTrue(self.run_candidate())
        status = self.status()
        self.assertEqual((status["stage"], status["screening"], status["reason"]), ("done", "rejected", "unresolved"))
        self.runner.verify.assert_not_called()
        with self.assertRaisesRegex(cohort.TrialError, "independently_rejected_recording"):
            cohort.archive_retry(self.paths, status)
        self.assertTrue(self.run_candidate())
        self.assertEqual(self.runner.session.call_count, 1)

    def test_failed_recording_archive_keeps_prior_tape_and_charge_receipt(self):
        status = {"instance_id": self.paths.instance, "phase": "feasibility", "client_cpu": 2,
                  "relay_cpu": 4, "stage": "stopped", "screening": "failed", "replay": "pending"}
        cohort.write(self.paths.task / "status.json", status)
        self.paths.tape.parent.mkdir()
        self.paths.tape.write_bytes(b"first private failed tape")
        journal = self.paths.tape.parent / "journal.jsonl"
        journal.write_text('{"type":"divergence","reason":"local_storage_failed"}\n')
        with patch.object(cohort.os, "chown"):
            cohort.archive_retry(self.paths, status)
        archive, = self.paths.task.glob("prior-*")
        self.assertEqual((archive / "record-relay/tape.json").read_bytes(), b"first private failed tape")
        self.assertTrue((archive / "record-relay/journal.jsonl").is_file())
        self.assertEqual(cohort.read(archive / "status.json"), status)
        self.assertEqual((self.status()["stage"], self.status()["attempt"]), ("new", 2))
        self.assertFalse(self.paths.tape.exists())

    def test_named_retry_of_verifier_failure_reuses_sealed_record(self):
        self.paths.tape.parent.mkdir()
        self.paths.tape.write_text("sealed first recording")
        cohort.write(self.paths.task / "record-client.json", {"ok": True})
        self.runner.verify.side_effect = [ValueError("private diagnosis"), {"ok": True}, {"ok": True}]
        self.assertFalse(self.run_candidate())
        self.assertEqual(self.status()["reason"], "recording_fidelity_failed")
        cohort.archive_retry(self.paths, self.status())
        self.assertTrue(self.run_candidate())
        self.assertEqual(self.paths.tape.read_text(), "sealed first recording")
        self.assertEqual([call.args[1] for call in self.runner.session.call_args_list], ["record", "replay"])
        self.assertEqual(self.status()["replay"], "passed")

    def test_named_retry_archives_failed_replay_and_keeps_accepted_recording(self):
        self.runner.session.side_effect = [{"ok": True}, {"ok": False}, {"ok": True}]
        self.paths.tape.parent.mkdir()
        self.paths.tape.write_bytes(b"private immutable first recording")
        self.assertFalse(self.run_candidate())
        old = self.status()
        self.assertEqual((old["screening"], old["replay"]), ("accepted", "failed"))
        (self.paths.task / "replay-client.json").write_text('{"ok": false}')
        (self.paths.work / "replay-client").mkdir()
        with patch.object(cohort.os, "chown"):
            cohort.archive_retry(self.paths, old)
        archive, = self.paths.task.glob("prior-*")
        self.assertEqual(cohort.read(archive / "status.json"), old)
        self.assertTrue((archive / "replay-client.json").is_file())
        self.assertTrue((self.paths.work / archive.name / "replay-client").is_dir())
        self.assertEqual(self.paths.tape.read_bytes(), b"private immutable first recording")
        self.assertEqual((self.status()["stage"], self.status()["attempt"]), ("graded", 2))
        self.assertTrue(self.run_candidate())
        self.assertEqual([call.args[1] for call in self.runner.session.call_args_list], ["record", "replay", "replay"])

    def test_retry_rejects_upstream_configuration_or_permission_failure(self):
        self.paths.tape.parent.mkdir()
        journal = self.paths.tape.parent / "journal.jsonl"
        status = {"stage": "stopped", "screening": "failed", "replay": "pending"}
        for row in ({"upstream_status": 403}, {"api_error_class": "verification_required"},
                    {"api_error_parameter": "settings_mismatch"}, {"reason": "provider_refusal"}):
            with self.subTest(row=row):
                journal.write_text(json.dumps({"type": "divergence", **row}) + "\n")
                with self.assertRaisesRegex(cohort.TrialError, "upstream_gate_requires_review"):
                    cohort.archive_retry(self.paths, status)
        self.assertFalse(list(self.paths.task.glob("prior-*")))

    def test_prompt_digest_mismatch_allows_no_dispatch(self):
        (self.paths.state / "prompt.txt").write_text("different problem")
        self.assertFalse(self.run_candidate())
        self.assertEqual(self.status()["reason"], "issue_text_digest_mismatch")
        self.runner.session.assert_not_called()

    def test_gate_requires_accepted_exact_model_effort_mode_and_tier(self):
        gate = self.root / "gate.json"
        template = {"model": cohort.MODEL, "response_model": cohort.MODEL, "reasoning": {"effort": "medium", "mode": "standard"},
                    "returned_reasoning_mode": "standard", "returned_reasoning_effort": "medium",
                    "returned_service_tier": "default", "http_status": 200, "outcome": "inference_completed"}
        cohort.write(gate, {"responses": template})
        cohort.validate_gate(gate)
        for field in template:
            with self.subTest(field=field):
                cohort.write(gate, {"responses": {**template, field: None}})
                with self.assertRaisesRegex(cohort.TrialError, "model_settings_gate_failed"):
                    cohort.validate_gate(gate)

    def test_screening_requires_completed_pilots_and_a_verified_replay(self):
        inventory = [dict(self.row, instance_id=f"repo__sample-{i}") for i in range(4)]
        cohort.write(self.root / "followup07-candidates.json", {"candidates": inventory})
        args = SimpleNamespace(phase="screening", record_only=False, count=30, workers=3, retry=None,
                               prepare_state=None, gate=self.root / "gate.json", uid=os.getuid())
        for row in inventory[:3]:
            (self.root / row["instance_id"]).mkdir()
            cohort.write(self.root / row["instance_id"] / "status.json",
                         {"instance_id": row["instance_id"], "stage": "done", "screening": "rejected", "replay": "pending"})
        with (patch.object(cohort, "validate_gate"), patch.object(cohort, "SPOOL", self.root),
              patch.object(cohort, "EVIDENCE", self.root), patch.object(cohort, "directory", return_value=self.root),
              patch.object(cohort, "cpu_lanes", return_value=[self.lane]), patch.object(cohort.os, "umask"),
              patch.object(cohort, "PhaseRunner", return_value=self.runner),
              patch.object(cohort, "process_candidate", return_value=True) as dispatch):
            with self.assertRaisesRegex(cohort.TrialError, "native_feasibility_gate_pending"):
                cohort.run(args)
            dispatch.assert_not_called()
            pilot = inventory[0]["instance_id"]
            cohort.write(self.root / pilot / "status.json",
                         {"instance_id": pilot, "stage": "replayed", "screening": "accepted", "replay": "passed"})
            with self.assertRaisesRegex(cohort.TrialError, "native_feasibility_gate_pending"):
                cohort.run(args)
            dispatch.assert_not_called()
            cohort.write(self.root / pilot / "status.json",
                         {"instance_id": pilot, "stage": "done", "screening": "accepted", "replay": "passed"})
            self.assertEqual(cohort.run(args), 0)
            self.assertEqual(dispatch.call_args.args[1]["instance_id"], inventory[-1]["instance_id"])
            self.assertEqual([call.args[-1].record_only for call in dispatch.call_args_list], [True, False])
            stopped = inventory[-1]["instance_id"]
            (self.root / stopped).mkdir()
            cohort.write(self.root / stopped / "status.json",
                         {"instance_id": stopped, "stage": "stopped", "screening": "failed", "replay": "pending"})
            dispatch.reset_mock()
            with self.assertRaisesRegex(cohort.TrialError, "previous_stopped_session_requires_inspection"):
                cohort.run(args)
            dispatch.assert_not_called()

    def test_cpu_lanes_select_distinct_physical_cores_across_sockets(self):
        def sysfs(path):
            return self.root / str(path).lstrip("/")

        sched = sysfs("/sys/kernel/sched_ext/state")
        sched.parent.mkdir(parents=True)
        sched.write_text("disabled")
        for cpu in range(12):
            topology = sysfs(f"/sys/devices/system/cpu/cpu{cpu}/topology")
            topology.mkdir(parents=True)
            (topology / "core_id").write_text(str(cpu // 2 % 3))
            (topology / "physical_package_id").write_text(str(cpu // 6))
        with (patch.object(cohort, "Path", side_effect=sysfs),
              patch.object(cohort.os, "sched_getaffinity", return_value=set(range(12))),
              patch.object(cohort.os, "getpriority", return_value=0),
              patch.object(cohort.os, "sched_getscheduler", return_value=os.SCHED_OTHER)):
            self.assertEqual(cohort.cpu_lanes(), [(0, 2), (4, 6), (8, 10)])
            sched.write_text("enabled")
            with self.assertRaisesRegex(cohort.TrialError, "host_not_running_default_fair_scheduler"):
                cohort.cpu_lanes()

    def test_round_replaces_failed_replay_then_freezes_and_runs_concurrent_check(self):
        inventory = [{"instance_id": f"sample-{i}"} for i in range(1, 13)]
        jobs = self.root / "tasks"
        for i, row in enumerate(inventory, 1):
            task = jobs / row["instance_id"]
            task.mkdir(parents=True)
            cohort.write(task / "status.json", dict(row, screening="accepted", replay="pending",
                tool_cpu_ns=i, wall_ns=100, llm_to_tool=i, tool_to_llm=i))
        phases, attempts = [], []
        args = SimpleNamespace(retry=None, prepare_state=None)

        def execute(stage, inventory, runner):
            phases.append(stage.phase)
            if stage.phase == "validate":
                selection = cohort.read(self.root / "selection.json")
                newly_validated = []
                for instance in selection["tool_intensive"] + selection["transition_intensive"]:
                    status_file = jobs / instance / "status.json"
                    candidate = cohort.read(status_file)
                    if candidate["replay"] == "pending":
                        newly_validated.append(instance)
                        candidate["replay"] = "failed" if instance == "sample-12" else "passed"
                        cohort.write(status_file, candidate)
                attempts.append(newly_validated)
            elif stage.phase == "concurrent":
                self.assertEqual(cohort.read(self.root / "selection.json")["status"], "frozen")
                cohort.write(self.root / "concurrent-verification.json", {"ok": True})
            return 0

        with patch.object(cohort, "phase_locked", side_effect=execute):
            self.assertEqual(cohort.complete_round(self.runner, inventory, args), 0)
        self.assertEqual(phases, ["feasibility", "screening", "validate", "validate", "concurrent"])
        self.assertEqual(len(attempts[0]), 10)
        self.assertEqual(attempts[1], ["sample-7"])
        final = cohort.read(self.root / "selection.json")
        self.assertNotIn("sample-12", final["tool_intensive"])
        self.assertEqual(final["tool_intensive"][-1], "sample-7")
        self.assertEqual(final["shortfall"], {"tool_intensive": 0, "transition_intensive": 0})


if __name__ == "__main__":
    unittest.main()
