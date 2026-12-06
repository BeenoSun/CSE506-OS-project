"""Drive native feasibility, recovery, and screening with local synthetic task receipts."""
import argparse
import contextlib
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_benchmark_cohort as cohort
from benchmark_protocol import NATIVE_PROFILE, PILOTS


class NativeRoundTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(patch.object(cohort, "cpu_lanes", return_value=[(0, 2)]))
        mpl, astro, pytest = PILOTS
        self.extra = "sample__ordinary-42"
        prompt = b"Public issue"
        self.inventory = [{"instance_id": instance, "problem_statement_sha256": hashlib.sha256(prompt).hexdigest()}
                          for instance in (astro, mpl, pytest, self.extra)]
        self.runner = Mock(spec=cohort.PhaseRunner)
        self.runner.root, self.runner.jobs = self.root, self.root / "tasks"
        self.runner.profile = NATIVE_PROFILE
        self.runner.prepare.side_effect = self.paths
        self.runner.grade.side_effect = self.grade
        self.runner.session.side_effect = self.session
        self.runner.verify.return_value = {"ok": True}
        self.args = argparse.Namespace(phase="native-round", profile=NATIVE_PROFILE, retry=None,
                                       prepare_state=None, record_only=False, count=1, workers=1)
        self.paths_by_id = {}
        for row in self.inventory:
            task = self.runner.jobs / row["instance_id"]
            state, work = task / "state", task / "work"
            work.mkdir(parents=True)
            state.mkdir()
            (state / "prompt.txt").write_bytes(prompt)
            self.paths_by_id[row["instance_id"]] = cohort.Paths(row["instance_id"], task, state, work, work / "workspace")
        self.events = []
        self.failures = {}
        self.local_failure = None
        self.relay_failure = None
        self.complete_journal = True
        self.failed_replay = None
        self.accepted = {astro}

    def paths(self, instance):
        return self.paths_by_id[instance]

    def grade(self, paths, mode):
        self.events.append(("grade-" + mode, paths.instance))
        failure = self.failures.get(("grade-" + mode, paths.instance))
        if failure:
            raise cohort.TrialError(failure)
        return {"instance_id": paths.instance, "status": "accepted" if paths.instance in self.accepted else "unresolved"}

    def session(self, paths, mode, lane, phase):
        self.events.append((mode, paths.instance))
        failure = self.failures.get((mode, paths.instance))
        if failure:
            raise cohort.TrialError(failure)
        result = {"ok": True, "workflow_profile": NATIVE_PROFILE, "pid": 709, "uid": 1000, "cpu": lane[0],
                  "policy": 0, "started_ns": 100, "finished_ns": 200, "tool_cpu_ns": 10, "wall_ns": 100,
                  "llm_to_tool": 1, "tool_to_llm": 1, "model_requests": 1, "tool_calls": 1}
        if mode == "replay" and paths.instance == self.failed_replay:
            result["ok"] = False
        if mode == "record":
            paths.tape.parent.mkdir(mode=0o700, exist_ok=True)
            self.assertFalse(paths.tape.exists(), "a fresh paid recording attempted to overwrite its retained tape")
            if self.relay_failure:
                begin = {"type": "server_start", "mode": "record", "source": "openai_responses_api"}
                divergence = {"type": "divergence", "mode": "record", "index": 0,
                              "reason": "stream_error", **self.relay_failure}
                end = {"type": "summary", "mode": "record", "ok": False, "requests": 0, "expected": 0,
                       "errors": 1, "outbound_post_attempts": 1}
                paths.tape.with_name("journal.jsonl").write_text("".join(json.dumps(r) + "\n" for r in (begin, divergence, end)))
                raise cohort.TrialError("recording_relay_failed")
            paths.tape.write_bytes(b"synthetic-sealed-tape")
            paths.tape.chmod(0o600)
            journal = [{"type": "server_start", "mode": "record", "source": "openai_responses_api",
                        "instance": paths.instance, "model": cohort.MODEL, "effort": "medium", "reasoning_mode": "standard"},
                       {"type": "exchange", "mode": "record", "index": 0, "api_usage": {"model": cohort.MODEL,
                        "input_tokens": 10, "output_tokens": 2, "lower_cost_nanousd": 40000, "upper_cost_nanousd": 40000}},
                       {"type": "summary", "mode": "record", "ok": True, "expected": 1, "requests": 1,
                        "errors": 0, "outbound_post_attempts": 1}]
            if not self.complete_journal:
                journal.pop()
            paths.tape.with_name("journal.jsonl").write_text("".join(json.dumps(r) + "\n" for r in journal))
            if self.local_failure:
                result = {"ok": False, "workflow_profile": NATIVE_PROFILE, "reason": self.local_failure,
                          "model_requests": 1, "tool_calls": 0}
        cohort.write(paths.task / (mode + "-client.json"), result)
        return result

    def run_round(self):
        return cohort.native_round(self.runner, self.inventory, self.args)

    def status(self, instance):
        return cohort.read(self.paths(instance).task / "status.json")

    def test_tool_result_retention_reaches_only_opted_in_native_recording_relays(self):
        self.runner.account = self.runner.relay = argparse.Namespace(pw_uid=1000, pw_gid=1000)
        self.runner.scripts, self.runner.ledger = self.root, self.root / "ledger"
        self.runner.args = argparse.Namespace(max_requests=8)
        with patch.object(cohort, "directory"), patch.object(cohort, "fair_epoch"), \
                patch.object(cohort, "running_relay", side_effect=cohort.TrialError("test_launch")) as launch:
            for profile, mode, retain, expected in (
                    (NATIVE_PROFILE, "record", True, True), (NATIVE_PROFILE, "record", False, False),
                    (NATIVE_PROFILE, "replay", True, False), (cohort.LEGACY_PROFILE, "record", True, False)):
                self.runner.profile = profile
                self.runner.args.retain_tool_results = retain
                with self.subTest(profile=profile, mode=mode, enabled=retain):
                    with self.assertRaisesRegex(cohort.TrialError, "test_launch"):
                        cohort.PhaseRunner.session(self.runner, self.paths(PILOTS[0]), mode, (0, 2), "feasibility")
                    self.assertEqual(launch.call_args.kwargs.get("retain_tool_results", False), expected)

    def test_record_only_runs_exactly_one_matplotlib_recording(self):
        self.args.record_only = True
        self.assertEqual(self.run_round(), 0)
        self.assertEqual(self.events, [("record", PILOTS[0])])
        self.assertEqual(self.status(PILOTS[0])["stage"], "recorded")

    def test_second_pilot_can_qualify_and_all_three_finish_before_main_pool(self):
        self.assertEqual(self.run_round(), 0)
        self.assertEqual([i for event, i in self.events if event == "record"], [*PILOTS, self.extra])
        self.assertEqual(self.status(PILOTS[0])["screening"], "rejected")
        self.assertEqual(self.status(PILOTS[1])["replay"], "passed")
        for event in (("grade-replay", PILOTS[1]), ("grade-record", PILOTS[2])):
            self.assertLess(self.events.index(event), self.events.index(("record", self.extra)))

    def test_all_rejected_pilots_block_main_pool(self):
        self.accepted.clear()
        with self.assertRaisesRegex(cohort.TrialError, "native_feasibility_gate_pending"):
            self.run_round()
        self.assertEqual([i for event, i in self.events if event == "record"], list(PILOTS))
        self.assertFalse((self.paths(self.extra).task / "status.json").exists())

    def test_grade_failure_resumes_existing_tape_before_any_further_paid_request(self):
        mpl = PILOTS[0]
        self.accepted = {mpl}
        self.failures[("grade-record", mpl)] = "grader_unavailable"
        self.assertEqual(self.run_round(), 1)
        self.assertEqual(self.status(mpl)["stage"], "recorded")
        before = self.paths(mpl).tape.read_bytes()
        del self.failures[("grade-record", mpl)]
        self.args.retry = mpl
        self.assertEqual(self.run_round(), 0)
        self.assertEqual(self.paths(mpl).tape.read_bytes(), before)
        self.assertEqual(self.events.count(("record", mpl)), 1)
        self.assertEqual(self.events.count(("replay", mpl)), 1)
        self.assertLess(self.events.index(("grade-replay", mpl)), self.events.index(("record", PILOTS[1])))

    def test_official_suite_timeout_excludes_one_row_and_preserves_measurement(self):
        original_grade = self.runner.grade.side_effect
        def grade(paths, mode):
            if paths.instance == self.extra:
                return {"instance_id": self.extra, "status": "unresolved",
                        "grade_reason": "official_test_timeout", "timeout_seconds": 600}
            return original_grade(paths, mode)
        self.runner.grade.side_effect = grade
        self.assertEqual(self.run_round(), 0)
        row = self.status(self.extra)
        self.assertEqual((row["screening"], row["independent_grade"], row["reason"]),
                         ("rejected", "unresolved", "official_test_timeout"))
        self.assertEqual((row["grade_timeout_seconds"], row["grade_reason"]), (600, "official_test_timeout"))
        self.assertIn("tool_cpu_ns", row)
        self.assertNotIn("independent_tests", row)

    def test_named_retry_after_replay_grade_crash_neither_records_nor_replays_again(self):
        mpl = PILOTS[0]
        self.accepted = {mpl}
        self.failures[("grade-replay", mpl)] = "grader_unavailable"
        self.assertEqual(self.run_round(), 1)
        self.assertEqual(self.status(mpl)["stage"], "replayed")
        self.failures.clear()
        self.args.retry = mpl
        self.assertEqual(self.run_round(), 0)
        self.assertEqual(self.events.count(("record", mpl)), 1)
        self.assertEqual(self.events.count(("replay", mpl)), 1)
        self.assertEqual(self.events.count(("grade-replay", mpl)), 2)

    def test_named_retry_without_retained_tape_never_dispatches_another_request(self):
        mpl = PILOTS[0]
        self.failures[("record", mpl)] = "recording_relay_failed"
        self.assertEqual(self.run_round(), 1)
        self.events.clear()
        self.failures.clear()
        self.args.retry = mpl
        with self.assertRaises(cohort.TrialError):
            self.run_round()
        self.assertEqual(self.events, [])

    def test_recorded_listing_proof_is_checked_before_archiving_the_failed_replay(self):
        import benchmark_listing_proof
        instance = PILOTS[0]
        self.runner.protocol = cohort.STABLE_HOME_PROFILE
        self.args.retry = instance
        paths = self.paths(instance)
        paths.tape.parent.mkdir()
        paths.tape.write_text("{}")
        for delivered, extra_fields in ((4, {}), (5, {"input[14]": 1})):
            with self.subTest(delivered=delivered):
                status = {"phase": "feasibility", "stage": "done", "screening": "accepted",
                          "replay_reason": "replay_relay_failed", "relay_diagnostics": {"exchange_count": delivered,
                          "categories": {"signature_mismatch_fields": {"input[12]": 1, "tool_results": 1, **extra_fields}}}}
                cohort.write(paths.task / "status.json", status)
                events = []
                def proof(target, *, count):
                    self.assertEqual(target, paths)
                    self.assertEqual(count, delivered - 3)
                    events.append("proof")
                with patch.object(benchmark_listing_proof, "ensure_listing_proof", side_effect=proof), \
                        patch.object(cohort, "phase_locked", side_effect=lambda *args: events.append("retry") or 0), \
                        patch.object(cohort, "complete_round", return_value=0):
                    self.assertEqual(self.run_round(), 0)
                self.assertEqual(events, ["proof", "retry"])

    def test_complete_local_failure_gets_an_independent_grade_but_no_replay(self):
        self.args.record_only = True
        self.local_failure = "invalid_native_workflow"
        self.assertEqual(self.run_round(), 0)
        self.assertEqual(self.status(PILOTS[0])["stage"], "unmeasured")
        self.local_failure = None
        self.args.record_only = False
        self.assertEqual(self.run_round(), 0)
        original = self.status(PILOTS[0])
        self.assertEqual((original["screening"], original["reason"], original["independent_grade"]),
                         ("rejected", "invalid_native_workflow", "unresolved"))
        self.assertEqual(self.events.count(("record", PILOTS[0])), 1)
        self.assertNotIn(("replay", PILOTS[0]), self.events)
        self.assertIn(("record", self.extra), self.events)

    def test_incomplete_receipt_prevents_grading_a_failed_native_session(self):
        self.complete_journal = False
        self.local_failure = "invalid_tool_cpu_accounting"
        self.assertEqual(self.run_round(), 1)
        self.assertEqual(self.status(PILOTS[0])["stage"], "stopped")
        self.assertEqual(self.events, [("record", PILOTS[0])])

    def test_complete_screening_sibling_is_graded_when_a_stopped_job_blocks_dispatch(self):
        stopped = {"instance_id": PILOTS[0], "screening": "failed", "replay": "pending", "stage": "stopped",
                   "phase": "feasibility", "reason": "recording_relay_failed"}
        recorded = {"instance_id": self.extra, "screening": "pending", "replay": "pending", "stage": "recorded",
                    "phase": "screening", "client_cpu": 0, "relay_cpu": 2}
        cohort.write(self.paths(PILOTS[0]).task / "status.json", stopped)
        cohort.write(self.paths(self.extra).task / "status.json", recorded)
        for _ in range(2):
            with self.assertRaisesRegex(cohort.TrialError, "previous_stopped_session_requires_inspection"):
                self.run_round()
        self.assertEqual(self.events, [("grade-record", self.extra)])
        self.assertEqual(self.status(self.extra)["stage"], "done")
        self.assertEqual(self.status(PILOTS[0]), stopped)

    def test_offline_validation_finishes_both_native_replays_before_grading_on_disjoint_lanes(self):
        lanes = [(0, 2), (4, 6)]
        jobs = self.inventory[:2]
        for row, lane in zip(jobs, lanes):
            cohort.write(self.paths(row["instance_id"]).task / "status.json",
                         dict(screening="accepted", stage="graded", client_cpu=lane[0], relay_cpu=lane[1]))
        self.args.workers = 2
        barrier = threading.Barrier(2)
        events = []
        def run(runner, row, lane, args):
            self.assertTrue(args.offline_retry)
            path = self.paths(row["instance_id"]).task / "status.json"
            state = cohort.read(path)
            self.assertEqual(lane, (state["client_cpu"], state["relay_cpu"]))
            if getattr(args, "defer_replay_grade", False):
                barrier.wait(timeout=2)
                events.append("native")
                state["stage"] = "replayed"
            else:
                self.assertEqual(state["stage"], "replayed")
                events.append("grade")
                state["stage"] = "done"
            cohort.write(path, state)
            return True
        with patch.object(cohort, "cpu_lanes", return_value=lanes), patch.object(cohort, "process_candidate", side_effect=run):
            self.assertTrue(cohort.validate_batch(self.runner, jobs, self.args))
        self.assertEqual(events, ["native", "native", "grade", "grade"])

    def test_offline_listing_switch_prevents_record_even_before_workspace_preparation(self):
        self.runner.args = argparse.Namespace(revalidate_listings=True)
        with self.assertRaisesRegex(cohort.TrialError, "offline_validation_may_not_record"):
            cohort.PhaseRunner.session(self.runner, self.paths(PILOTS[0]), "record", (0, 2), "screening")

    def test_one_failed_native_replay_allows_a_different_pilot_to_qualify(self):
        self.accepted = {PILOTS[0], PILOTS[1]}
        self.failed_replay = PILOTS[0]
        self.assertEqual(self.run_round(), 0)
        self.assertEqual(self.status(PILOTS[0])["replay"], "failed")
        self.assertEqual(self.status(PILOTS[1])["replay"], "passed")
        self.assertLess(self.events.index(("grade-replay", PILOTS[1])), self.events.index(("record", self.extra)))

    def test_small_frozen_pool_resumes_only_with_current_pair_and_recordings(self):
        inventory = self.inventory[:3]
        ids = [row["instance_id"] for row in inventory]
        digests = {name: hashlib.sha256(name.encode()).hexdigest() for name in ids}
        for case in ("matching", "former_pair", "old_proof_digest", "missing_proof_digest",
                     "changed_recording_receipt", "changed_replay_receipt", "replaced_non_pair_member"):
            with self.subTest(case=case):
                rows = []
                for rank, name in enumerate(ids, 1):
                    receipt = {"ok": True, "instance_id": name, "recording_sha256": digests[name]}
                    rows.append({"instance_id": name, "screening": "accepted", "replay": "passed",
                                 "tool_cpu_ns": rank, "wall_ns": 100, "llm_to_tool": 1, "tool_to_llm": 1,
                                 "record_verification": dict(receipt), "replay_verification": dict(receipt)})
                # With three winners all belong to the tool group. Reverse the two leaders in the receipt.
                pair = [ids[0] if case == "former_pair" else ids[1], ids[2]]
                agents = [{"instance_id": name, "recording_sha256": digests[name],
                           "tcp_readable_wakes": 2, "post_tool_wakes": 1,
                           "tcp_readable_wakes_during_overlap": 1, "post_tool_wakes_during_overlap": 1}
                          for name in pair]
                if case == "old_proof_digest":
                    agents[0]["recording_sha256"] = "0" * 64
                elif case == "missing_proof_digest":
                    del agents[0]["recording_sha256"]
                elif case == "changed_recording_receipt":
                    rows[1]["record_verification"]["recording_sha256"] = "a" * 64
                elif case == "changed_replay_receipt":
                    rows[1]["replay_verification"]["recording_sha256"] = "b" * 64
                elif case == "replaced_non_pair_member":
                    for key in ("record_verification", "replay_verification"):
                        rows[0][key]["recording_sha256"] = "c" * 64
                selected = [{"instance_id": name, "recording_sha256": digests[name]} for name in reversed(ids)]
                cohort.write(self.root / "concurrent-verification.json",
                             {"ok": True, "agents": agents, "lost_events": 0, "concurrent_task_overlap_ns": 100,
                              "selected_recordings": {"tool_intensive": selected, "transition_intensive": []},
                              "concurrent_stream_span_overlap_ns": 60})
                with patch.object(cohort, "status_report", return_value={"candidates": rows}), \
                        patch.object(cohort, "phase_locked", return_value=0) as dispatch:
                    self.assertEqual(cohort.complete_round(self.runner, inventory, self.args), 0)
                selection = cohort.read(self.root / "selection.json")
                self.assertEqual((selection["status"], selection["tool_intensive"], selection["transition_intensive"]),
                                 ("frozen", ids[::-1], []))
                expected = ["feasibility", "screening"] + ([] if case == "matching" else ["concurrent"])
                self.assertEqual([call.args[0].phase for call in dispatch.call_args_list], expected)

    def test_publication_withholds_previous_concurrent_proof_through_retry(self):
        rows, agents = [], []
        for index, name in enumerate(PILOTS, 1):
            digest = str(index) * 64
            verified = {"instance_id": name, "recording_sha256": digest, "ok": True}
            rows.append({"instance_id": name, "tool_cpu_ns": index, "wall_ns": 100,
                         "llm_to_tool": 1, "tool_to_llm": 1, "screening": "accepted", "replay": "passed",
                         "record_verification": dict(verified), "replay_verification": dict(verified)})
            agents.append({"instance_id": name, "recording_sha256": digest, "tcp_readable_wakes": 2,
                           "tcp_readable_wakes_during_overlap": 1, "post_tool_wakes": 1,
                           "post_tool_wakes_during_overlap": 0, "post_tool_opportunities": 2,
                           "post_tool_helper_windows": 1, "native_patch_actions": 1})
        selected = [{key: row[key] for key in ("instance_id", "recording_sha256")} for row in reversed(agents)]
        proof = {"ok": True, "agents": agents[1:], "lost_events": 0, "concurrent_task_overlap_ns": 100,
                 "selected_recordings": {"tool_intensive": selected, "transition_intensive": []},
                 "concurrent_stream_span_overlap_ns": 20}
        path = self.root / "concurrent-verification.json"
        cohort.write(path, proof)
        cohort.write(self.root / "selection.json", {"status": "frozen"})
        self.runner.spool = self.root
        self.runner.args = argparse.Namespace(inventory=self.inventory)
        self.runner.publish_lock = contextlib.nullcontext()
        self.runner.account = argparse.Namespace(pw_uid=1000, pw_gid=1000)
        self.runner.reports = self.root / "reports"
        self.runner.reports.mkdir()

        def snapshot():
            cohort.PhaseRunner.publish(self.runner)
            return cohort.read(self.runner.reports / "status.json")

        with patch.object(cohort, "protocol_report", side_effect=lambda *args: {"candidates": rows}), \
                patch.object(cohort.os, "chown"):
            self.assertEqual(snapshot()["concurrent"], proof)
            rows[0]["replay"] = "pending"
            retrying = snapshot()
            self.assertEqual(retrying["selection"]["status"], "provisional")
            self.assertNotIn("concurrent", retrying)
            rows[0]["replay"] = "passed"
            for key in ("record_verification", "replay_verification"):
                rows[0][key]["recording_sha256"] = "a" * 64
            self.assertNotIn("concurrent", snapshot())
            proof.update(ok=False, reason="missing_readiness_signal")
            selected[-1]["recording_sha256"] = "a" * 64
            agents[1]["post_tool_wakes"] = 0
            cohort.write(path, proof)
            self.assertEqual(snapshot()["concurrent"], proof)

    def test_local_timeout_requires_only_socket_interruption_and_settled_traffic(self):
        paths = self.paths(PILOTS[0])
        cohort.write(paths.task / "record-client.json", {"ok": False, "workflow_profile": NATIVE_PROFILE,
                     "reason": "timeout"})
        categories = {"reason": {"stream_error": 1}, "error_type": {"BrokenPipeError": 1}}
        status = {"recorded_usage": {"settled_receipts": 2},
                  "relay_diagnostics": {"journal_status": "complete", "categories": categories}}
        self.assertTrue(cohort.local_client_interrupted(paths, status))
        for extra in ({"upstream_status": {"403": 1}}, {"budget_reason": {"benchmark_phase_budget_exhausted": 1}},
                      {"api_error_class": {"verification_required": 1}}, {"error_type": {"ValueError": 1}}):
            with self.subTest(extra=extra):
                status["relay_diagnostics"]["categories"] = {**categories, **extra}
                self.assertFalse(cohort.local_client_interrupted(paths, status))
        status["relay_diagnostics"]["categories"] = categories
        status["recorded_usage"]["settled_receipts"] = 0
        self.assertFalse(cohort.local_client_interrupted(paths, status))

    def check_provider_failure(self, detail):
        self.relay_failure = detail
        self.assertEqual(self.run_round(), 1)
        row = self.status(PILOTS[0])
        self.assertEqual((row["stage"], row["screening"], row["reason"]), ("stopped", "failed", "recording_relay_failed"))
        self.assertEqual(self.events, [("record", PILOTS[0])])

    def test_provider_model_error_stops_further_pilots(self):
        self.check_provider_failure({"upstream_status": 400, "api_error_parameter": "reasoning.mode"})

    def test_provider_control_denial_stops_further_pilots(self):
        self.check_provider_failure({"upstream_status": 403, "api_error_class": "permission_denied"})

    def test_budget_exhaustion_stops_further_pilots(self):
        self.check_provider_failure({"budget_reason": "benchmark_phase_budget_exhausted"})
