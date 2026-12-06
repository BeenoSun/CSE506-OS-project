"""Only a completed, settled recording with affirmative local guard evidence may be excluded."""

import contextlib
from copy import deepcopy
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_benchmark_cohort as cohort


class LocalRejectionTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        instance = "sample__repo-1"
        task = root / "tasks" / instance
        work = task / "work"
        self.paths = cohort.Paths(instance, task, task / "state", work, work / "workspace")
        self.paths.workspace.mkdir(mode=0o700, parents=True)
        (self.paths.workspace / "solution").write_bytes(b"original final workspace")
        self.paths.tape.parent.mkdir(mode=0o700)
        self.paths.tape.write_bytes(b"validated sealed exchanges")
        self.paths.tape.chmod(0o600)
        self.hooks = work / "record-client/hooks.jsonl"
        self.hooks.parent.mkdir(mode=0o700)
        self.journal = self.paths.tape.parent / "journal.jsonl"
        self.client = task / "record-client.json"
        self.status = {"stage": "stopped", "screening": "failed", "replay": "pending",
                       "reason": "native_invalid_native_workflow", "instance_id": instance, "phase": "feasibility"}
        self.original_status = self.status.copy()
        cohort.write(task / "status.json", self.status)
        self.runner = Mock(spec=cohort.PhaseRunner)
        self.runner.root, self.runner.jobs = root, task.parent
        self.runner.prepare.return_value = self.paths
        self.runner.grade.return_value = {"status": "unresolved"}
        self.valid_tape = self.enterContext(patch("benchmark_tape.read_tape", return_value=[{}, {}]))
        self.usage = {"model": cohort.MODEL, "input_tokens": 10, "output_tokens": 2,
                      "lower_cost_nanousd": 40000, "upper_cost_nanousd": 40000}
        self.journal_rows = [
            {"type": "server_start", "mode": "record", "source": "openai_responses_api", "instance": instance,
             "model": cohort.MODEL, "effort": "medium", "reasoning_mode": "standard"},
            *[{"type": "exchange", "mode": "record", "index": i, "api_usage": self.usage} for i in range(2)],
            {"type": "summary", "mode": "record", "ok": True, "expected": 2, "requests": 2,
             "errors": 0, "outbound_post_attempts": 2},
        ]
        self.client_data = {"ok": False, "reason": "invalid_native_workflow", "model_requests": 2, "tool_calls": 0,
                            "returncode": 0, "timed_out": False, "uid": 1000, "pid": 1032, "cpu": 0, "policy": 0,
                            "started_ns": 500, "finished_ns": 1500}
        self.hook_rows = [
            {"event": "PreModelRequest", "request_key": "a" * 64},
            {"event": "PostModelRequest", "request_key": "a" * 64, "status": "completed", "error_present": False},
            {"event": "PreToolUse", "tool_key": "c" * 64, "tool_name": "Bash",
             "guard": {"decision": "deny", "reason": "background_shell", "violations": []}},
            {"event": "PreModelRequest", "request_key": "b" * 64},
            {"event": "PostModelRequest", "request_key": "b" * 64, "status": "completed", "error_present": False},
            {"event": "Stop"},
        ]
        for i, hook in enumerate(self.hook_rows):
            hook.update(uid=1000, euid=1000, nearest_codex_ancestor={"pid": 1032}, affinity=[0], policy=0,
                        entry_ns=600 + i * 100)
            hook.setdefault("guard", {"decision": "observe", "violations": []})
        self.write_artifacts()

    def write_artifacts(self):
        cohort.write(self.client, self.client_data)
        for path, rows in [(self.hooks, self.hook_rows), (self.journal, self.journal_rows)]:
            path.write_text("".join(json.dumps(row) + "\n" for row in rows))
            path.chmod(0o600)

    def classify(self):
        return cohort.classify_local_rejection(self.runner, self.paths, self.status)

    def assert_no_classification(self):
        self.status = self.original_status.copy()
        cohort.write(self.paths.task / "status.json", self.status)
        self.runner.reset_mock()
        self.assertFalse(self.classify())
        self.assertEqual(self.status, cohort.read(self.paths.task / "status.json"))
        self.assertEqual(self.status["stage"], "stopped")
        self.runner.grade.assert_not_called()
        self.runner.session.assert_not_called()
        self.runner.restore.assert_not_called()
        self.runner.publish.assert_not_called()

    def test_local_denial_grades_original_but_never_accepts_the_trajectory(self):
        artifacts = [self.paths.tape, self.journal, self.hooks, self.client, self.paths.workspace / "solution"]
        original = [path.read_bytes() for path in artifacts]
        self.runner.grade.return_value = {"status": "accepted"}
        self.assertTrue(self.classify())
        self.valid_tape.assert_called_once_with(self.paths.tape, self.paths.instance)
        self.runner.grade.assert_called_once_with(self.paths, "record")
        self.runner.session.assert_not_called()
        self.runner.restore.assert_not_called()
        self.assertEqual([path.read_bytes() for path in artifacts], original)
        self.assertEqual((self.status["stage"], self.status["screening"], self.status["replay"]),
                         ("done", "rejected", "pending"))
        self.assertEqual(self.status["reason"], "local_tool_guard_rejected")
        self.assertEqual(self.status["independent_grade"], "accepted")
        self.assertEqual(self.status["local_workflow"]["denied_tool_hooks"], 1)
        self.assertFalse(set(cohort.METRICS) & self.status.keys())

    def test_unclosed_allowed_tool_requires_guard_at_stop(self):
        self.hook_rows[2]["guard"]["decision"] = "allow"
        self.write_artifacts()
        self.assert_no_classification()
        self.hook_rows[-1]["guard"]["violations"] = ["stop_with_active_work"]
        self.write_artifacts()
        self.assertTrue(self.classify())
        self.assertEqual(self.status["independent_grade"], "unresolved")
        self.assertEqual(self.status["local_workflow"]["unclosed_allowed_tools"], 1)

    def test_remote_failure_incomplete_usage_and_extra_outbound_are_never_local(self):
        good = deepcopy(self.journal_rows)
        cases = {
            "missing summary": good[:-1],
            "unsettled exchange": [good[0], {**good[1], "api_usage": {}}, good[2], good[-1]],
            "extra outbound attempt": [*good[:-1], {**good[-1], "outbound_post_attempts": 3}],
            "provider denial": [*good[:-1], {"type": "divergence", "mode": "record", "upstream_status": 403},
                                {**good[-1], "ok": False, "errors": 1, "outbound_post_attempts": 3}],
            "unsuccessful summary": [*good[:-1], {**good[-1], "ok": False}],
            "missing expected exchange": [*good[:-1], {**good[-1], "expected": 3}],
            "no dispatch": [good[0], {**good[-1], "expected": 0, "requests": 0, "outbound_post_attempts": 0}],
        }
        for name, self.journal_rows in cases.items():
            with self.subTest(name=name):
                self.write_artifacts()
                self.assert_no_classification()

    def test_native_identity_event_order_and_terminal_stop_must_agree(self):
        good = deepcopy(self.hook_rows)
        cases = [
            good[:-1],
            [{**good[0], "uid": 1001}, *good[1:]],
            [{**good[0], "nearest_codex_ancestor": {"pid": 1033}}, *good[1:]],
            [good[0], {**good[1], "request_key": "d" * 64}, *good[2:]],
            [good[0], {**good[1], "error_present": True}, *good[2:]],
            [good[1], good[0], *good[2:]],
            [{**good[0], "request_key": None}, {**good[1], "request_key": None}, *good[2:]],
        ]
        for self.hook_rows in cases:
            with self.subTest(events=[hook["event"] for hook in self.hook_rows]):
                self.write_artifacts()
                self.assert_no_classification()

    def test_corrupt_or_wrong_length_private_tape_stops_without_grading(self):
        self.valid_tape.return_value = [{}]
        self.assert_no_classification()
        self.valid_tape.side_effect = ValueError("synthetic malformed private tape")
        self.assert_no_classification()

    def test_resume_after_verified_local_rejection_dispatches_only_next_pilot(self):
        next_row = {"instance_id": "sample__repo-2"}
        args = SimpleNamespace(retry=None, phase="feasibility", record_only=False, count=1,
                               workers=1, prepare_state=None)
        with (patch.object(cohort, "cpu_lanes", return_value=[(0, 2)]),
              patch.object(cohort, "process_candidate", return_value=True) as dispatch):
            result = cohort.phase_locked(args, [{"instance_id": self.paths.instance}, next_row], self.runner)
        self.assertEqual(result, 0)
        self.runner.grade.assert_called_once_with(self.paths, "record")
        dispatch.assert_called_once_with(self.runner, next_row, (0, 2), args)


if __name__ == "__main__":
    unittest.main()
