"""Check live-only accounting, transport, pairing and incomplete-trial denominators offline."""
from collections import Counter
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_budget import BenchmarkBudget, BudgetError
from benchmark_live_audit import compile_audit
from benchmark_live_relay import LiveHandler, LiveSession
from benchmark_live_results import trial_summary
from report_live_evaluation import paired
from replay_record import UpstreamError
from run_live_evaluation import design, pilot_passed, recover_grades
from test_benchmark_relay import REQUEST, REASONING, SNAPSHOT, post
from test_replay_api_transport import Response, frame, terminal


class LiveTests(unittest.TestCase):
    def test_assignment(self):
        spec = design()
        rows = spec["schedule"]
        self.assertEqual(len(set(r["id"] for r in rows)), 40)
        self.assertEqual(sum(r["agents"] for r in rows), 200)
        for load in ("low", "moderate"):
            orders = []
            for block in range(1, 11):
                pair = [r["policy"] for r in rows if r["block"] == block and r["load"] == load]
                self.assertCountEqual(pair, ["B1", "B3"])
                orders.append(pair[0])
            self.assertEqual(Counter(orders), {"B1": 5, "B3": 5})

    def test_live_ceiling_and_ledger_separation(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "usage.jsonl"
            live = BenchmarkBudget(path, live=True)
            self.assertEqual(live.summary()["total_provider_attempts"], 0)
            self.assertEqual(live.summary()["upper_cost_nanousd"], 0)
            self.assertEqual(live.summary()["authorized_max_nanousd"], 60_000_000_000)
            for _ in range(6):
                live.reserve(REQUEST)
            with self.assertRaisesRegex(BudgetError, "unsettled_reservations"):
                live.reserve(REQUEST)
            with self.assertRaises(BudgetError):
                live.set_round_limit(80_000_000_000)
            with self.assertRaisesRegex(BudgetError, "invalid_benchmark_ledger"):
                BenchmarkBudget(path).summary()

    def test_live_stream_uses_fixed_settings_without_retaining_content(self):
        details = {"cached_tokens": 0, "cache_write_tokens": 0}
        usage = {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15, "input_tokens_details": details}
        data = frame("response.created", response={"id": "resp_fixture", "status": "in_progress"})
        data += terminal(model=SNAPSHOT, reasoning=REASONING, service_tier="default", usage=usage)
        with tempfile.TemporaryDirectory() as folder:
            fd = os.open(Path(folder) / "ledger", os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
            self.addCleanup(os.close, fd)
            with patch("benchmark_live_relay.read_api_key", return_value="synthetic"), \
                 patch("benchmark_stream.http.client.HTTPSConnection") as provider, \
                 patch("test_benchmark_relay.BenchmarkHandler", LiveHandler):
                provider.return_value.getresponse.return_value = Response(data)
                session = LiveSession(SimpleNamespace(max_requests=1, api_key_fd=12, api_budget_ledger_fd=fd),
                                      io.StringIO())
                reserve = session.budget.reserve
                denied_once = iter([True, False])
                def reserve_after_hold(body, *, phase):
                    if next(denied_once):
                        raise BudgetError("benchmark_unsettled_reservations_limit")
                    return reserve(body, phase=phase)
                with patch.object(session.budget, "reserve", side_effect=reserve_after_hold), \
                     patch("benchmark_live_relay.time.sleep") as wait:
                    self.assertEqual(post(session, REQUEST), (200, data))
                    wait.assert_called_once_with(0.1)
                request, = [json.loads(x) for x in session.journal.getvalue().splitlines()]
                self.assertEqual(request["hold_denials"], 1)
                self.assertGreater(request["hold_wait_ns"], 0)
                self.assertLessEqual(request["hold_wait_ns"], request["start_ns"] - request["received_ns"])
                self.assertEqual(request["amounts"]["upper_cost_nanousd"], 70_000)
                self.assertGreaterEqual(request["terminal_ns"], request["start_ns"])
                self.assertEqual(request["reasoning_echo"], REASONING)
                self.assertTrue(pilot_passed({"agents": [{"requests": [request], "lifetime_verified": True}]}))
                self.assertNotIn("resp_fixture", session.journal.getvalue())
                self.assertNotIn("private instruction", session.journal.getvalue())
                self.assertEqual(post(session, REQUEST)[0], 403)
                self.assertEqual(provider.return_value.request.call_count, 1)

    def test_failed_execution_can_be_graded(self):
        item = {"id": "live-low-01-b1", "block": 1, "load": "low", "policy": "B1", "agents": 2}
        rows = [{"started_ns": 1, "finished_ns": 2_000_000_001, "grade": "accepted", "timed_out": True},
                {"grade": "unavailable"}]
        cell = trial_summary(item, {"agents": rows})
        self.assertEqual(cell["grades"], {"accepted": 1, "unavailable": 1})
        self.assertEqual((cell["completed"], cell["timeouts"], cell["measured"]), (0, 1, 1))
        self.assertIsNone(cell["makespan_s"])
        self.assertEqual(cell["timing"]["mean_s"], 2)
        self.assertEqual(cell["tool_cpu_available"], 0)

    def test_provider_denial_stops_session_and_preserves_unsettled_hold(self):
        def denied(body, headers, key, observation, **options):
            observation.update(post_attempted=True, api_error_class="access_denied")
            raise UpstreamError("upstream_http_403", 403, "json")
        with tempfile.TemporaryDirectory() as folder:
            fd = os.open(Path(folder) / "ledger", os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
            self.addCleanup(os.close, fd)
            with patch("benchmark_live_relay.read_api_key", return_value="synthetic"), \
                 patch("benchmark_live_relay.upstream_api_response", side_effect=denied) as upstream, \
                 patch("test_benchmark_relay.BenchmarkHandler", LiveHandler):
                session = LiveSession(SimpleNamespace(max_requests=48, api_key_fd=12, api_budget_ledger_fd=fd),
                                      io.StringIO())
                self.assertEqual(post(session, REQUEST)[0], 502)
                self.assertEqual(post(session, REQUEST)[0], 409)
                self.assertEqual(upstream.call_count, 1)
                self.assertEqual(session.budget.summary()["unsettled_attempts"], 1)
                self.assertEqual(session.posts, 1)

    def test_uncertainty_pairs_whole_blocks_and_exposes_missing_pairs(self):
        rows = [{"block": b, "policy": p, "elapsed": t} for b, p, t in (
            (1, "B3", 5), (1, "B1", 3), (2, "B1", 4), (2, "B3", 8), (3, "B1", 125))]
        result = paired(rows, lambda t: t["elapsed"])
        self.assertEqual(result, {"pairs": 2, "mean_difference": 3, "interval95": [2, 4]})
        self.assertIsNone(paired(rows[:2], lambda t: t["elapsed"])["interval95"])

    def test_private_clock_audit_preserves_failure_and_cost_coverage(self):
        spec = design()
        item = dict(id="live-pilot", block=0, load="low", policy="B3", agents=1)
        trial = spec["schedule"][0]
        def result(ids):
            return {"agents": [dict(instance_id=i, requests=[], started_ns=1, finished_ns=1_000_000_001,
                                    execution_completed=True, grade="unresolved", policy=0, affinity=[2, 4])
                               for i in ids]}
        pilot, raw = result(spec["roster"][:1]), result(spec["roster"])
        fixtures = {item["id"]: pilot, trial["id"]: raw}
        state = {"design": spec, "attempts": [trial_summary(item,pilot),trial_summary(trial,raw)],
                 "budget": dict(settled_attempts=0, lower_cost_nanousd=0, upper_cost_nanousd=100,
                                unsettled_attempts=1)}
        audit = compile_audit(state, fixtures.__getitem__)
        self.assertFalse(audit["all_charges_settled"])
        self.assertFalse(audit["ledger_reconciled_including_holds"])
        group = audit["groups"]["low-B1"]
        self.assertEqual(group["checks"]["native_affinity_and_class"], 5)
        self.assertEqual(group["distributions"]["individual_completion_s"]["p90"], 1)
        self.assertNotIn("pilot", audit["groups"])
        raw["agents"][0]["requests"] = [dict(reservation=1, settings={"max_output_tokens":16384},
                                             posted=True, received_ns=1, start_ns=2, end_ns=10)]
        state["budget"].update(reserved_attempts=1, upper_cost_nanousd=9_465_760_000)
        state["attempts"][1] = trial_summary(trial, raw)
        self.assertTrue(compile_audit(state, fixtures.__getitem__)["ledger_reconciled_including_holds"])
        raw["agents"][0]["finished_ns"] += 1_000_000_000
        with self.assertRaisesRegex(ValueError, "do not reproduce"):
            compile_audit(state, fixtures.__getitem__)

    def test_local_grader_recovery_uses_the_archived_patch_once(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            tag, instance, sha = "live-low-01-b1", "fixture", "a" * 64
            failed_dir = work / ("e2e-" + tag + "-grade-failed-123")
            failed_dir.mkdir()
            (failed_dir / "result.json").write_text(json.dumps(dict(
                status="grader_error", instance_id=instance, base_commit="base", patch_sha256=sha)))
            runner = SimpleNamespace(account=SimpleNamespace(pw_uid=os.getuid()),
                                     args=SimpleNamespace(commits={instance: "base"}),
                                     prepare=Mock(return_value=SimpleNamespace(work=work, instance=instance)),
                                     grade_saved=Mock(return_value={"grade":"accepted"}))
            agent = dict(instance_id=instance, grade="grader_error")
            attempts = [({"id":tag}, {"agents":[agent]})]
            for _ in range(2):
                recover_grades(runner, attempts, work, Mock())
            runner.grade_saved.assert_called_once_with((tag, agent), expected_patch=sha)
            self.assertEqual(agent["serial_grade_recovery"]["first_status"], "grader_error")


if __name__ == "__main__":
    unittest.main()
