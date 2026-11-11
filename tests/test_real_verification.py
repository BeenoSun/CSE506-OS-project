"""Invented fixtures exercise rejection rules; they are not real-run evidence."""
import copy
import importlib.util
from pathlib import Path
import tempfile
import unittest

SPEC = importlib.util.spec_from_file_location(
    "verify_real_demo", Path(__file__).resolve().parents[1] / "scripts" / "verify_real_demo.py")
verify_real = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(verify_real)


def first(rows, record_type, **matches):
    return next(r for r in rows if r.get("type") == record_type and
                all(r.get(key) == value for key, value in matches.items()))


def fixtures():
    key = "a" * 64
    target = {"pid": 101, "ppid": 900, "start_ticks": 77, "exe": "codex", "uid": 1000}
    stats = dict.fromkeys(verify_real.COUNTERS, 0)
    stats.update(init=1, exit=1, enqueue=10, dispatch=10, running=10,
                 normal_enqueue=10, normal_dispatch=10, runtime_wake=1, runtime_running=1)
    scheduler = [{"type": "attached", "name": "agent_demo", "boosts_enabled": True},
                 {"type": "runtime_marker", "action": "WATCH", "result": "OK", "boosted": False,
                  "target_pid": 101, "sender_pid": 900, "sender_uid": 0, "start_ticks": 77}]
    hooks = []
    for action, entry, helper in (("BEGIN", 100, 201), ("END", 300, 202)):
        publication = {"published_ns": entry + 10, "committed_ns": entry + 20}
        scheduler.append({"type": "runtime_marker", "action": action, "result": "OK", "boosted": False,
                          "target_pid": 101, "sender_pid": helper, "sender_uid": 1000, "start_ticks": 77,
                          "request_key": key, "hook_entry_ns": entry, "window_id": 1, **publication})
        hooks.append({"type": "codex_hook", "schema_version": 1, "synthetic": False,
                      "entry_ns": entry, "parsed_ns": entry + 1, "write_ns": entry + 40,
                      "pid": helper, "ppid": 101, "uid": 1000, "euid": 1000,
                      "event": "PreModelRequest" if action == "BEGIN" else "PostModelRequest",
                      "valid_json": True, "input_too_large": False, "input_fields": ["session_id", "prompt"],
                      "session_id": "fixture-session", "turn_id": "fixture-turn", "request_key": key,
                      "ancestors": [{"pid": helper, "ppid": 101, "start_ticks": 80, "exe": "python3", "uid": 1000},
                                    target.copy()], "nearest_codex_ancestor": target.copy(),
                      "bridge": {"status": "ok", "action": action, "target_pid": 101,
                                 "request_key": key, "window_id": 1, "send_ns": entry + 5,
                                 "ack_ns": entry + 30, **publication}})
        if action == "END":
            hooks[-1].update(status="completed", error_present=False)
    for kind, timestamp in (("enqueue", 125), ("running", 145)):
        scheduler.append({"type": "runtime_trace", "kind": kind, "window_id": 1, "seq": 1,
                          "ts_ns": timestamp, "waking_ns": 123, "pid": 101, "tid": 102,
                          "waker_pid": 201, "waker_tid": 201, "enq_flags": 1, "boosted": False})
    scheduler.extend([{"type": "stats", "stats": stats}, {"type": "detached", "normal": True, "exit_code": 0}])
    tasks = [{"type": "run_start", "synthetic": False, "uid": 1000, "cpu": 0, "tasks_requested": 1,
              "runner_uid": 0, "runner_euid": 0, "loader_uid": 0, "loader_euid": 0, "loader_pid": 901},
             {"type": "task_start", "task_id": 1, "pid": 101, "start_ticks": 77,
              "uid": 1000, "euid": 1000, "policy": 7, "cpu": 0, "ts_ns": 70},
             {"type": "task_result", "task_id": 1, "pid": 101, "returncode": 0,
              "timed_out": False, "completed": True, "started_ns": 50, "finished_ns": 400,
              "event_counts": {"turn.completed": 1}},
             {"type": "process_snapshot", "task_id": 1, "pid": 101, "ts_ns": 200,
              "threads": [{"tid": 101, "uid": 1000, "euid": 1000, "policy": 7, "comm": "codex", "start_ticks": 77},
                          {"tid": 102, "uid": 1000, "euid": 1000, "policy": 7, "comm": "worker", "start_ticks": 78}]},
             {"type": "background", "pid": 301, "uid": 1000, "euid": 1000, "policy": 7,
              "cpu": 0, "cpu_ns": 5000, "rounds": 10, "completed": True, "returncode": 0},
             {"type": "background", "pid": 302, "uid": 1000, "euid": 1000, "policy": 7,
              "cpu": 0, "cpu_ns": 5000, "rounds": 10, "completed": True, "returncode": 0},
             {"type": "run_result", "ok": True, "task_count": 1, "background_count": 2, "state_after": "disabled"}]
    return scheduler, hooks, tasks


class VerifyRealTests(unittest.TestCase):
    def test_records_observation_without_response_or_speedup_claim(self):
        result = verify_real.verify(*fixtures())
        self.assertTrue(result["ok"])
        self.assertTrue(result["observation_complete"])
        self.assertFalse(result["real_response_wakeup_identified"])
        self.assertFalse(result["real_boosts_applied"])
        self.assertFalse(result["speedup_claim"])
        self.assertEqual(result["wake_running_pairs"], 1)
        self.assertEqual(result["unique_target_tids"], 1)
        self.assertEqual(result["pre_hook_pid_context_matches"], 1)
        self.assertEqual(result["enqueue_before_pre_hook_write_pairs"], 1)
        self.assertEqual(result["running_before_post_hook_pairs"], 1)

    def test_root_agent_or_hook_or_unscheduled_thread_is_rejected(self):
        for where in ("agent", "hook", "thread"):
            scheduler, hooks, tasks = fixtures()
            if where == "agent":
                first(tasks, "task_start")["euid"] = 0
            elif where == "hook":
                hooks[0]["euid"] = 0
            else:
                first(tasks, "process_snapshot")["threads"][1]["policy"] = 0
            with self.subTest(where=where), self.assertRaises(verify_real.EvidenceError):
                verify_real.verify(scheduler, hooks, tasks)

    def test_foreign_target_or_stale_identity_is_rejected(self):
        for change in ("trace", "ancestor", "start_ticks", "key"):
            scheduler, hooks, tasks = fixtures()
            if change == "trace":
                first(scheduler, "runtime_trace")["pid"] = 999
            elif change == "ancestor":
                hooks[0]["ancestors"][-1]["pid"] = 999
            elif change == "start_ticks":
                first(scheduler, "runtime_marker", action="WATCH")["start_ticks"] = 78
            else:
                hooks[0]["request_key"] = "b" * 64
            with self.subTest(change=change), self.assertRaises(verify_real.EvidenceError):
                verify_real.verify(scheduler, hooks, tasks)

    def test_raw_payload_or_invalid_hook_input_is_rejected(self):
        for field, value in (("response", "PRIVATE SENTINEL"), ("valid_json", False),
                             ("event", "Stop"), ("synthetic", True)):
            scheduler, hooks, tasks = fixtures()
            hooks[0][field] = value
            with self.subTest(field=field), self.assertRaises(verify_real.EvidenceError):
                verify_real.verify(scheduler, hooks, tasks)

    def test_missing_duplicate_or_cross_thread_pair_is_rejected(self):
        for change in ("missing", "duplicate", "thread"):
            scheduler, hooks, tasks = fixtures()
            running = first(scheduler, "runtime_trace", kind="running")
            if change == "missing":
                scheduler.remove(running)
            elif change == "duplicate":
                scheduler.append(copy.deepcopy(running))
            else:
                running["tid"] += 1
            with self.subTest(change=change), self.assertRaises(verify_real.EvidenceError):
                verify_real.verify(scheduler, hooks, tasks)

    def test_publication_after_enqueue_and_future_waking_are_rejected(self):
        for change in ("early_enqueue", "future_waking", "running_first", "before_publication", "expired"):
            scheduler, hooks, tasks = fixtures()
            enqueue = first(scheduler, "runtime_trace", kind="enqueue")
            running = first(scheduler, "runtime_trace", kind="running")
            if change == "early_enqueue":
                enqueue["ts_ns"] = 119
            elif change == "future_waking":
                enqueue["waking_ns"] = running["waking_ns"] = 126
            elif change == "running_first":
                running["ts_ns"] = 124
            elif change == "before_publication":
                enqueue["waking_ns"] = running["waking_ns"] = 109
            else:
                enqueue["waking_ns"] = running["waking_ns"] = 110 + verify_real.RUNTIME_WINDOW_NS
                enqueue["ts_ns"] = enqueue["waking_ns"] + 1
                running["ts_ns"] = enqueue["ts_ns"] + 1
            with self.subTest(change=change), self.assertRaisesRegex(verify_real.EvidenceError, "order"):
                verify_real.verify(scheduler, hooks, tasks)

    def test_inflight_map_visibility_is_reported_without_false_rejection(self):
        for waking, enqueue, running, before_begin, after_end in (
                (115, 119, 145, 1, 0), (119, 125, 350, 0, 0),
                (123, 321, 350, 0, 1), (321, 322, 350, 0, 1)):
            scheduler, hooks, tasks = fixtures()
            for row in (r for r in scheduler if r.get("type") == "runtime_trace"):
                row["waking_ns"] = waking
                row["ts_ns"] = enqueue if row["kind"] == "enqueue" else running
            with self.subTest(waking=waking, enqueue=enqueue):
                result = verify_real.verify(scheduler, hooks, tasks)
                self.assertTrue(result["ok"])
                self.assertEqual(result["enqueue_before_begin_commit_pairs"], before_begin)
                self.assertEqual(result["enqueue_after_end_commit_pairs"], after_end)
                self.assertEqual(result["waking_after_end_commit_pairs"], int(waking > 320))
                self.assertEqual(result["running_after_end_commit_pairs"], int(running > 320))

    def test_trace_loss_and_budget_exhaustion_are_separate_explicit_failures(self):
        for key in ("runtime_trace_dropped", "runtime_budget_exhausted"):
            scheduler, hooks, tasks = fixtures()
            first(scheduler, "stats")["stats"][key] = 1
            with self.subTest(key=key), self.assertRaises(verify_real.EvidenceError) as raised:
                verify_real.verify(scheduler, hooks, tasks)
            self.assertFalse(raised.exception.details["observation_complete"])
            self.assertEqual(raised.exception.details[key], 1)

    def test_no_background_progress_or_real_boost_is_rejected(self):
        for change in ("worker", "boost", "slice_enqueue"):
            scheduler, hooks, tasks = fixtures()
            if change == "worker":
                first(tasks, "background")["cpu_ns"] = 0
            elif change == "boost":
                first(scheduler, "stats")["stats"]["boost_response_ready"] = 1
            else:
                first(scheduler, "runtime_trace")["enq_flags"] = 0
            with self.subTest(change=change), self.assertRaises(verify_real.EvidenceError):
                verify_real.verify(scheduler, hooks, tasks)

    def test_same_binary_helper_does_not_replace_expected_target(self):
        scheduler, hooks, tasks = fixtures()
        helper = {"pid": 180, "ppid": 101, "start_ticks": 79, "exe": "codex", "uid": 1000}
        hooks[0]["ancestors"][0]["ppid"] = 180
        hooks[0]["ancestors"].insert(1, helper)
        hooks[0]["nearest_codex_ancestor"] = helper.copy()
        self.assertTrue(verify_real.verify(scheduler, hooks, tasks)["ok"])

    def test_malformed_json_does_not_echo_private_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "input.jsonl"
            path.write_text('{"response":"PRIVATE SENTINEL"\n')
            with self.assertRaises(verify_real.EvidenceError) as raised:
                verify_real.read_jsonl(path)
            self.assertNotIn("PRIVATE", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
