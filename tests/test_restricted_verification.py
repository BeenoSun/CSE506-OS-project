"""Adversarial checks for the restricted coding-agent evidence validator."""
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import verify_restricted_demo as verifier


def evidence():
    workers = [{"type": "run_start", "synthetic": False, "observer_only": True,
                "uid": 1000, "cpu": 0, "tasks_requested": 2, "runner_uid": 0, "runner_euid": 0,
                "loader_uid": 0, "loader_euid": 0, "loader_pid": 100},
               {"type": "run_result", "ok": True, "state_after": "disabled",
                "task_count": 2, "background_count": 2}]
    for pid in (9000, 9001):
        workers.append({"type": "background", "pid": pid, "uid": 1000, "euid": 1000,
                        "policy": 7, "cpu": 0, "completed": True, "rounds": 10,
                        "cpu_ns": 1000, "returncode": 0})
    scheduler = [{"type": "attached", "name": "agent_demo", "boosts_enabled": False}]
    agents, window_id, pair_seq = [], 0, 0
    for task_id, pid in enumerate((5000, 6000), 1):
        target = {"type": "task_start", "pid": pid, "task_id": task_id, "uid": 1000,
                  "euid": 1000, "policy": 7, "cpu": 0, "ts_ns": 100, "start_ticks": 555}
        tasks = [target, {"type": "process_snapshot", "pid": pid, "task_id": task_id,
                 "threads": [{"tid": pid, "uid": 1000, "euid": 1000, "policy": 7, "start_ticks": 555}]},
                 {"type": "codex_event", "event_type": "thread.started", "pid": pid},
                 {"type": "task_result", "pid": pid, "task_id": task_id, "returncode": 0,
                  "timed_out": False, "completed": True, "started_ns": 10, "finished_ns": 100000,
                  "event_counts": {"turn.completed": 1}}]
        scheduler.append({"type": "runtime_marker", "action": "WATCH", "result": "OK", "boosted": False,
                          "target_pid": pid, "start_ticks": 555, "sender_uid": 0, "sender_pid": 200})
        # Two model attempts and two local tools; the first tool begins during
        # the first model attempt, so overlap is observed without violating the
        # one-model/one-tool restrictions.
        events = [("PreModelRequest", "model", 1, 0, 1, 0),
                  ("PreToolUse", "overlap", 1, 1, 1, 1),
                  ("PostModelRequest", "tool", 0, 1, 1, 1),
                  ("PostToolUse", "continuation", 0, 0, 1, 1),
                  ("PreToolUse", "tool", 0, 1, 1, 2),
                  ("PostToolUse", "continuation", 0, 0, 1, 2),
                  ("PreModelRequest", "model", 1, 0, 2, 2),
                  ("PostModelRequest", None, 0, 0, 2, 2),
                  ("Stop", None, 0, 0, 2, 2)]
        phase, current_window, current_key, phase_seq = None, None, None, 0
        hooks, model_key, tool_key = [], str(task_id) * 64, None
        for index, (event, new_phase, models, tools, model_starts, tool_starts) in enumerate(events, 1):
            ts, helper = index * 1000 + task_id * 100, pid + index * 10
            ancestor = {"pid": pid, "ppid": 200, "uid": 1000, "exe": "codex", "start_ticks": 555}
            row = {"type": "codex_hook", "schema_version": 1, "synthetic": False,
                   "event": event, "valid_json": True, "input_too_large": False,
                   "uid": 1000, "euid": 1000, "pid": helper, "ppid": pid,
                   "entry_ns": ts, "parsed_ns": ts + 1, "write_ns": ts + 30,
                   "request_key": model_key, "phase_before": phase,
                   "ancestors": [{"pid": helper, "ppid": pid, "uid": 1000,
                                  "exe": "python3", "start_ticks": 777}, ancestor],
                   "nearest_codex_ancestor": ancestor, "bridges": [],
                   "guard": {"decision": "allow" if event == "PreToolUse" else "observe", "reason": "ok",
                             "model_overlap": False, "tool_overlap": False,
                             "phase_overlap": bool(models and tools), "violations": []},
                   "activity": {"model_active": models, "tool_active": tools,
                                "model_starts": model_starts, "tool_starts": tool_starts,
                                "max_models": 1, "max_tools": int(tool_starts > 0), "phase": new_phase}}
            if event == "PostModelRequest":
                row["status"] = "completed"
            if event in ("PreToolUse", "PostToolUse"):
                tool_key = ("a" if tool_starts == 1 else "b") * 64
                row.update(tool_key=tool_key, tool_use_id=tool_key,
                           tool_name="Bash" if tool_starts == 1 else "apply_patch",
                           tool_response_present=event == "PostToolUse")
            if not tools:
                tool_key = None
            operations = []
            if new_phase != phase:
                if phase:
                    operations.append(("END", phase, current_window, current_key))
                if new_phase:
                    window_id += 1
                    phase_seq += 1
                    current_window = window_id
                    current_key = verifier.hash_json([model_key, new_phase, tool_key, phase_seq])
                    operations.append(("BEGIN", new_phase, current_window, current_key))
            for offset, (action, tag, wid, key) in enumerate(operations):
                start = ts + 2 + offset * 10
                bridge = {"status": "ok", "action": action, "phase": tag, "target_pid": pid,
                          "request_key": key, "window_id": wid, "send_ns": start,
                          "published_ns": start + 1, "committed_ns": start + 2, "ack_ns": start + 3}
                row["bridges"].append(bridge)
                marker = {"type": "runtime_marker", "action": action, "target_pid": pid,
                          "request_key": key, "window_id": wid, "published_ns": start + 1,
                          "committed_ns": start + 2, "hook_entry_ns": ts, "sender_pid": helper,
                          "sender_uid": 1000, "start_ticks": 555, "result": "OK", "boosted": False}
                scheduler.append(marker)
                # Empty continuation windows are valid observations too.
                if action == "BEGIN" and tag != "continuation":
                    pair_seq += 1
                    for kind, delay in (("enqueue", 50), ("running", 80)):
                        scheduler.append({"type": "runtime_trace", "kind": kind, "window_id": wid,
                            "seq": pair_seq, "pid": pid, "tid": pid + 1, "waking_ns": start + 40,
                            "waker_pid": helper, "waker_tid": helper, "ts_ns": start + delay,
                            "enq_flags": 1, "boosted": False})
            phase = new_phase
            hooks.append(row)
        name = "intervals" if task_id == 1 else "ledger"
        implementation = name + ".py"
        fixture = {"name": name, "implementation_files": [implementation],
                   "source_sha256": {implementation: "a" * 64}}
        acceptance = {"name": name, "ok": True, "uid": 1000, "euid": 1000,
                      "implementation_sha256": {implementation: "b" * 64},
                      "changed_implementation": [implementation],
                      "checks": [{"kind": "acceptance", "ok": True, "returncode": 0, "timed_out": False}]}
        agents.append({"tasks": tasks, "hooks": hooks, "fixture": fixture, "acceptance": acceptance})
    stats = dict.fromkeys(verifier.COUNTERS, 0)
    stats.update(init=1, exit=1, enqueue=200, normal_enqueue=200, normal_dispatch=200,
                 dispatch=300, running=210, runtime_wake=pair_seq, runtime_running=pair_seq)
    scheduler += [{"type": "stats", "stats": stats}, {"type": "detached", "normal": True, "exit_code": 0}]
    run, result = {"config_arguments": verifier.config_arguments()}, {"ok": True, "state_after": "disabled"}
    return scheduler, workers, agents, run, result


class RestrictedVerificationTests(unittest.TestCase):
    def setUp(self):
        self.data = evidence()

    def verify(self):
        return verifier.verify_records(*self.data)

    def test_concurrent_multiround_tool_use_and_empty_windows(self):
        result = self.verify()
        self.assertTrue(result["ok"])
        self.assertFalse(result["real_boosts_applied"])
        self.assertFalse(result["real_response_wakeup_identified"])
        self.assertEqual(result["phases"]["overlap"]["windows"], 2)
        self.assertEqual(result["phases"]["continuation"]["windows_without_wakes"], 4)
        self.assertEqual(result["continuations_followed_by_model_fraction"], 0.5)

    def test_model_observation_excludes_previous_continuation_tail(self):
        hooks = self.data[2][0]["hooks"]
        continuation = hooks[5]["bridges"][-1]
        pre_model = hooks[6]
        ts = pre_model["entry_ns"] + 1
        scheduler = self.data[0]
        seq = max(row.get("seq", 0) for row in scheduler) + 1
        for kind, timestamp in (("enqueue", ts + 1), ("running", ts + 2)):
            scheduler.append({"type": "runtime_trace", "kind": kind,
                "window_id": continuation["window_id"], "seq": seq, "pid": 5000, "tid": 5001,
                "waking_ns": ts, "waker_pid": hooks[5]["pid"], "waker_tid": hooks[5]["pid"],
                "ts_ns": timestamp, "enq_flags": 1, "boosted": False})
        stats = next(row["stats"] for row in scheduler if row["type"] == "stats")
        for key in ("runtime_wake", "runtime_running", "enqueue", "normal_enqueue", "normal_dispatch", "running"):
            stats[key] += 1
        result = self.verify()
        attempt = next(row for row in result["model_attempt_observations"]
                       if row["target_pid"] == 5000 and row["pre_hook_entry_ns"] == pre_model["entry_ns"])
        self.assertEqual(attempt["all_phase_pairs_between_hook_entries"], 2)
        self.assertEqual(attempt["model_phase_pairs_before_post_hook"], 1)
        self.assertEqual(attempt["non_model_phase_pairs_between_hook_entries"], 1)
        self.assertTrue(attempt["first_waker_context_matches_pre_helper"])

    def test_gap_accounting_stays_with_each_concurrent_target(self):
        result = self.verify()
        gaps = result["observation_gaps"]
        self.assertEqual(gaps["all_consecutive_windows"], {"count": 12, "total_ns": 108, "max_ns": 9})
        self.assertEqual(gaps["same_hook_phase_transitions"], gaps["all_consecutive_windows"])
        self.assertIn("not an uninterrupted", result["observation_scope"])

    def test_phase_reports_distinguish_empty_windows_and_helper_context(self):
        result = self.verify()
        self.assertEqual(result["phases"]["model"]["unique_target_tids"], 2)
        self.assertEqual(result["phases"]["model"]["first_waker_context_matches_opening_helper"], 4)
        for window in result["phase_window_observations"]:
            if window["phase"] == "continuation":
                self.assertEqual(window["unique_target_tids"], 0)
                self.assertIsNone(window["first_waker_context_matches_opening_helper"])
            else:
                self.assertEqual(window["unique_target_tids"], 1)
                self.assertTrue(window["first_waker_context_matches_opening_helper"])

    def test_root_agent_rejected(self):
        self.data[2][0]["tasks"][0]["euid"] = 0
        with self.assertRaises(verifier.EvidenceError): self.verify()

    def test_failed_acceptance_or_unchanged_source_rejected(self):
        self.data[2][0]["acceptance"]["changed_implementation"] = []
        with self.assertRaises(verifier.EvidenceError): self.verify()

    def test_trace_loss_rejected(self):
        self.data[0][-2]["stats"]["runtime_trace_dropped"] = 1
        with self.assertRaises(verifier.EvidenceError): self.verify()

    def test_silent_lease_expiry_rejects_completeness(self):
        end = next(row for row in reversed(self.data[0]) if row.get("action") == "END")
        end["committed_ns"] += verifier.LEASE_NS
        with self.assertRaisesRegex(verifier.EvidenceError, "observation lease"):
            self.verify()

    def test_foreign_phase_bridge_rejected(self):
        self.data[2][0]["hooks"][0]["bridges"][0]["request_key"] = "f" * 64
        with self.assertRaises(verifier.EvidenceError): self.verify()

    def test_raw_tool_payload_rejected(self):
        self.data[2][0]["hooks"][1]["tool_input"] = {"command": "private text"}
        with self.assertRaises(verifier.EvidenceError): self.verify()

    def test_model_overlap_violation_rejected(self):
        self.data[2][0]["hooks"][0]["guard"]["violations"] = ["overlapping_model_requests"]
        with self.assertRaises(verifier.EvidenceError): self.verify()

    def test_unmatched_tool_outcome_rejected(self):
        self.data[2][0]["hooks"][3]["tool_key"] = "f" * 64
        with self.assertRaises(verifier.EvidenceError): self.verify()

    def test_boosted_live_workflow_rejected(self):
        self.data[0][-2]["stats"]["boost_dispatch"] = 1
        with self.assertRaises(verifier.EvidenceError): self.verify()

    def test_disabled_network_configuration_required(self):
        self.data[3]["config_arguments"].remove("sandbox_workspace_write.network_access=false")
        with self.assertRaises(verifier.EvidenceError): self.verify()

    def test_scoped_native_fixture_permissions_are_exact(self):
        settings = verifier.hosted_tool_settings("<codex-executable>", "<fixture>")
        run = {"config_arguments": verifier.config_arguments(hosted_settings=settings),
               "hosted_tool_scope": "native-fixture-v1", "model_transport": "local-responses-http",
               "workloads": ["intervals"], "record_model": True,
               "sandbox": "native named fixture profile; command network disabled"}
        verifier.verify_configuration(run)
        verifier.verify_configuration({**run, "record_model": False})
        for change in ({"hosted_tool_scope": "unrecognized"}, {"sandbox": "full"},
                       {"config_arguments": verifier.config_arguments()}, {"model_transport": "other"},
                       {"config_arguments": ["permissions.fixture.network.enabled=true"]},
                       {"workloads": ["intervals", "ledger"]}):
            with self.subTest(change=change), self.assertRaises(verifier.EvidenceError):
                verifier.verify_configuration({**run, **change})
        del run["hosted_tool_scope"]
        with self.assertRaises(verifier.EvidenceError):
            verifier.verify_configuration(run)

    def test_denied_attempt_does_not_count_as_executed_tool(self):
        hooks = self.data[2][0]["hooks"]
        rejected = copy.deepcopy(hooks[4])
        rejected["entry_ns"] = 4500
        rejected["parsed_ns"] = 4501
        rejected["write_ns"] = 4502
        rejected["tool_name"] = "mcp__external__request"
        rejected["phase_before"] = "continuation"
        rejected["guard"]["decision"] = "deny"
        rejected["guard"]["reason"] = "unsupported_tool"
        rejected["activity"] = copy.deepcopy(hooks[3]["activity"])
        rejected["bridges"] = []
        hooks.insert(4, rejected)
        result = self.verify()
        self.assertEqual(result["agents"][0]["rejected_tool_attempts"], {"unsupported_tool": 1})
        self.assertEqual(result["agents"][0]["completed_tools"], 2)

    def test_missing_running_pair_rejected(self):
        scheduler = self.data[0]
        scheduler.pop(next(i for i, row in enumerate(scheduler) if row.get("kind") == "running"))
        with self.assertRaises(verifier.EvidenceError): self.verify()

    def add_process_sample(self):
        tasks = self.data[2][0]["tasks"]
        process = {"pid": 5000, "ppid": 200, "pgrp": 5000, "session": 5000,
                   "start_ticks": 555, "uid": 1000, "euid": 1000, "policy": 7, "exe": "codex"}
        sample = {"type": "process_tree_snapshot", "root_pid": 5000, "task_id": 1,
                  "ts_ns": 1000, "processes": [process], "truncated": False, "errors": [], "complete": True}
        cleanup = {"type": "sampled_descendant_cleanup", "root_pid": 5000, "task_id": 1,
                   "ts_ns": 9000, "include_root": False, "killed": [], "gone": [],
                   "identity_mismatch": [], "skipped": [], "errors": []}
        tasks.extend((sample, cleanup))
        return sample, cleanup

    def test_sampling_errors_are_reported_without_universal_absence_claim(self):
        sample, _ = self.add_process_sample()
        sample["errors"] = [{"pid": 5001, "stage": "metadata", "error_class": "ProcessLookupError"}]
        sample["complete"] = False
        result = self.verify()
        summary = result["agents"][0]["process_sampling"]
        self.assertEqual(summary["sampling_errors"], 1)
        self.assertEqual(summary["complete_sampling_points"], 0)
        self.assertIn("may be missed", summary["coverage"])

    def test_descendant_cleanup_error_rejected(self):
        _, cleanup = self.add_process_sample()
        cleanup["errors"] = [{"pid": 5001, "stage": "cleanup", "error_class": "PermissionError"}]
        with self.assertRaises(verifier.EvidenceError): self.verify()

    def test_privileged_sampled_descendant_rejected(self):
        sample, _ = self.add_process_sample()
        sample["processes"][0]["euid"] = 0
        with self.assertRaises(verifier.EvidenceError): self.verify()


if __name__ == "__main__":
    unittest.main()
