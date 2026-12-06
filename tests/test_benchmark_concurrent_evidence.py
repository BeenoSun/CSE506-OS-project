import copy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_concurrent_evidence import summarize_concurrent


TCP = ["ep_poll_callback", "sock_def_readable", "tcp_data_ready", "net_rx_action", "handle_softirqs"]
PIPE = ["ep_poll_callback", "pipe_release", "do_exit"]


def replay(number, start):
    pid = 100 + number
    codex = {"pid": pid, "start_ticks": number + 1, "exe": "codex", "uid": 1000}
    shell = {"tool_name": "Bash", "tool_use_id": "b" * 64, "command_sha256": "c" * 64}
    model_done = {"status": "completed", "error_present": False}
    hooks = []
    for step, (offset, event, extra) in enumerate([
        (10, "PreModelRequest", {}), (28, "PostModelRequest", model_done),
        (31, "PreToolUse", shell), (49, "PostToolUse", {**shell, "tool_response_present": True}),
        (71, "PreModelRequest", {}), (90, "PostModelRequest", model_done), (97, "Stop", {}),
    ]):
        helper = {"pid": 1000 * number + step, "start_ticks": step + 1, "exe": "python3",
                  "ppid": pid, "uid": 1000}
        hooks.append({"event": event, "pid": helper["pid"], "ancestors": [helper, codex],
                      "nearest_codex_ancestor": codex, "session_id": f"private-session-{number}",
                      "uid": 1000, "euid": 1000, "synthetic": False, "valid_json": True,
                      "entry_ns": start + offset, "write_ns": start + offset + 1,
                      "guard": {"violations": [], "decision": "allow", "phase_overlap": False},
                      "request_key": "a" * 64, **extra})
    return {"instance_id": f"acme__example-{number}", "workspace": f"/private/instance-{number}",
            "validated": True, "native": {"ok": True, "pid": pid, "started_ns": start,
                                          "finished_ns": start + 200},
            "hooks": hooks, "stream_start_ns": start + 13, "stream_end_ns": start + 86}


def wake(row, offset, frames):
    codex = row["hooks"][0]["nearest_codex_ancestor"]
    opener = row["hooks"][3]["ancestors"][0]
    return {"waking_ns": row["native"]["started_ns"] + offset,
            "target_pid": codex["pid"], "target_start_ticks": codex["start_ticks"],
            "waker_pid": opener["pid"] if frames == PIPE else 555,
            "waker_start_ticks": opener["start_ticks"] if frames == PIPE else 888,
            "frames": frames}


class ConcurrentEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.rows = [replay(1, 100), replay(2, 160)]
        self.observer = {"ok": True, "lost_events": 0}
        self.wakes = [wake(row, offset, frames) for row in self.rows
                      for offset, frames in [(14, TCP), (65, PIPE), (82, TCP)]]

    def test_distinct_sessions_both_classifiers_and_overlap_counts(self):
        result = summarize_concurrent(self.rows, self.wakes, self.observer)
        self.assertTrue(result["ok"])
        self.assertEqual(result["concurrent_task_overlap_ns"], 140)
        self.assertEqual(result["concurrent_stream_span_overlap_ns"], 13)
        self.assertEqual(result["lost_events"], 0)
        agents = {agent["instance_id"]: agent for agent in result["agents"]}
        for row, overlap_tcp in zip(self.rows, (1, 2)):
            output = agents[row["instance_id"]]
            self.assertEqual(output["tcp_readable_wakes"], 2)
            self.assertEqual(output["post_tool_wakes"], 1)
            self.assertEqual(output["tcp_readable_wakes_during_overlap"], overlap_tcp)
            self.assertEqual(output["post_tool_wakes_during_overlap"], 1)
        public = json.dumps(result)
        for private_field in ("private-session", "/private/", "pid", "start_ticks", "frames", "ep_poll_callback"):
            self.assertNotIn(private_field, public)

    def test_half_open_window_boundaries_and_helper_identity(self):
        first = self.rows[0]
        extra = [wake(first, offset, frames) for offset, frames in
                 [(10, TCP), (11, TCP), (28, TCP), (49, PIPE), (50, PIPE), (71, PIPE)]]
        extra += [{**wake(first, 52, PIPE), "waker_pid": 555},
                  {**wake(first, 52, PIPE), "waker_start_ticks": 9},
                  {**wake(first, 15, TCP), "target_start_ticks": 99},
                  {**wake(first, 15, TCP), "target_pid": 999}]
        result = summarize_concurrent(self.rows, self.wakes + extra, self.observer)
        output = next(agent for agent in result["agents"] if agent["instance_id"] == first["instance_id"])
        self.assertEqual((output["tcp_readable_wakes"], output["post_tool_wakes"]), (3, 2))

    def test_both_strict_stack_classes_required_for_each_target(self):
        for wrong in (["ep_poll_callback", "tcp_data_ready"],
                      ["ep_poll_callback", "sock_def_readable", "asm_common_interrupt", "tcp_data_ready"]):
            incomplete = [dict(event, frames=wrong) if event["target_pid"] == 101 and event["frames"] == TCP
                          else event for event in self.wakes]
            with self.subTest(frames=wrong), self.assertRaises(ValueError):
                summarize_concurrent(self.rows, incomplete, self.observer)
        without_second_helper = [event for event in self.wakes
                                 if event["target_pid"] != 102 or event["frames"] != PIPE]
        with self.assertRaises(ValueError):
            summarize_concurrent(self.rows, without_second_helper, self.observer)

    def test_requires_validated_independent_sessions_and_active_stream_overlap(self):
        for change in ("instance", "workspace", "session", "native", "validation", "stream", "tasks"):
            first, other = copy.deepcopy(self.rows)
            if change == "instance":
                other["instance_id"] = first["instance_id"]
            elif change == "workspace":
                other["workspace"] = first["workspace"]
            elif change == "session":
                for row in other["hooks"]:
                    row["session_id"] = first["hooks"][0]["session_id"]
            elif change == "native":
                other["native"]["ok"] = False
            elif change == "validation":
                other["validated"] = False
            elif change == "stream":
                other["stream_start_ns"] = first["stream_end_ns"]
            else:
                other = replay(2, first["native"]["finished_ns"])
            with self.subTest(change=change), self.assertRaises(ValueError):
                summarize_concurrent([first, other], self.wakes, self.observer)

    def test_incomplete_kernel_observation_fails_closed(self):
        for observer in ({"ok": False, "lost_events": 0}, {"ok": True, "lost_events": 2},
                         {"ok": True}):
            with self.subTest(observer=observer), self.assertRaises(ValueError):
                summarize_concurrent(self.rows, self.wakes, observer)

    def test_consumed_kernel_rows_match_observer_counters(self):
        # The observer can also record wakes from unrelated processes.
        unrelated = {**self.wakes[0], "target_pid": 9999}
        wakes = self.wakes + [unrelated]
        counters = dict(wake_events=len(wakes), kernel_wake_events=len(wakes))
        self.assertTrue(summarize_concurrent(self.rows, wakes, dict(self.observer, **counters))["ok"])
        for field in counters:
            for value in (len(wakes) - 1, str(len(wakes)), True, None):
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    summarize_concurrent(self.rows, wakes, {**self.observer, **counters, field: value})

    def test_back_to_back_tools_bind_only_the_helper_before_the_next_model_request(self):
        first = self.rows[0]
        next_tool = copy.deepcopy(first["hooks"][2:4])
        for hook, entry in zip(next_tool, (161, 167)):
            hook.update(entry_ns=entry, write_ns=entry + 1, tool_use_id="d" * 64, pid=hook["pid"] + 303)
            hook["ancestors"][0]["pid"] = hook["pid"]
        first["hooks"][4:4] = next_tool
        exact_helper = dict(wake(first, 69, PIPE), waker_pid=next_tool[1]["pid"],
                            waker_start_ticks=next_tool[1]["ancestors"][0]["start_ticks"])
        first_helper_during_second_tool = wake(first, 65, PIPE)
        stale_helper_after_second_tool = wake(first, 69, PIPE)
        output = summarize_concurrent(self.rows, self.wakes + [first_helper_during_second_tool,
                                      stale_helper_after_second_tool, exact_helper], self.observer)
        self.assertEqual(output["agents"][0]["post_tool_wakes"], 1)


MS = 1_000_000


def native_record(number, kinds, *, direct_patch_hooks=False):
    """One tool-using model turn followed by a second model turn with no tool calls."""
    base = replay(number, 100 + number * 10)
    start = base["native"]["started_ns"]
    original = base["hooks"]
    codex = original[0]["nearest_codex_ancestor"]
    base["native"].update(workflow_profile="native-tools-v3", tool_calls=len(kinds), model_requests=2,
                          started_ns=start * MS, finished_ns=(start + 200) * MS)
    base["stream_start_ns"] *= MS
    base["stream_end_ns"] *= MS
    group, items, tool_hooks = [], [], []
    for index, kind in enumerate(kinds):
        call_id = ("d" if index else "b") * 64
        name = "apply_patch" if kind == "direct_patch" else "Bash"
        cli_kind = "command_execution" if kind == "shell" else "file_change"
        group.append({"kind": kind, "actual_kind": cli_kind, "name": name,
                      "call_id_sha256": call_id, "argument_sha256": "c" * 64})
        offset = 31 + 16 * index
        if kind != "direct_patch" or direct_patch_hooks:
            templates = original[2:3] if kind == "intercepted_patch" else original[2:4]
            for step, template in enumerate(templates):
                row = copy.deepcopy(template)
                row["pid"] += index * 10
                row["ancestors"][0]["pid"] = row["pid"]
                at = start + offset + 10 * step
                row.update(entry_ns=at, write_ns=at + 1, tool_use_id=call_id, tool_key=call_id, tool_name=name)
                tool_hooks.append(row)
        result = ({"command_sha256": "c" * 64, "output_sha256": "0" * 64, "exit_code": 0}
                  if kind == "shell" else {"changes_sha256": "9" * 64, "change_count": 1})
        for event, at in [("item.started", offset + 2), ("item.completed", offset + 8)]:
            item = {"event": event, "item_id": f"item_{index}", "kind": cli_kind, "ts_ns": (start + at) * MS}
            if event == "item.completed":
                item.update(status="completed", **result)
            items.append(item)
    base["hooks"] = original[:2] + tool_hooks + original[4:]
    for row in base["hooks"]:
        row["entry_ns"] *= MS
        row["write_ns"] *= MS
        row["type"] = "codex_hook"
        row["guard"].update(reason="ok", decision="allow" if row["event"] == "PreToolUse" else "observe",
                            model_overlap=False, tool_overlap=False)
        if row["entry_ns"] >= (start + 71) * MS:
            row["request_key"] = "f" * 64
    for row in [*base["hooks"], *items]:
        clock = row.get("entry_ns", row.get("ts_ns"))
        row["native_cpu"] = {"root_pid": codex["pid"], "root_start_ticks": codex["start_ticks"],
                             "cpu_ns": (clock - start * MS) // (10 * MS) * (10 * MS),
                             "quantum_ns": 10 * MS, "processes": 2}
    base.update(tool_groups=[group, []], model_call_ids=[[call["call_id_sha256"] for call in group], []],
                native_tools=items)
    return base


def native_wake(record, offset, frames, helper=None):
    target = record["hooks"][0]["nearest_codex_ancestor"]
    return {"waking_ns": record["native"]["started_ns"] + offset * MS, "target_pid": target["pid"],
            "target_start_ticks": target["start_ticks"], "waker_pid": helper["pid"] if helper else 999,
            "waker_start_ticks": helper["start_ticks"] if helper else 33, "frames": frames}


class NativeToolConcurrentEvidenceTests(unittest.TestCase):
    observer = {"ok": True, "lost_events": 0}

    def check_pair(self, first, first_wakes):
        second = native_record(2, ["shell"])
        post = next(row for row in second["hooks"] if row["event"] == "PostToolUse")
        wakes = [*first_wakes, native_wake(first, 15, TCP), native_wake(second, 15, TCP),
                 native_wake(second, 67, PIPE, post["ancestors"][0])]
        return summarize_concurrent([first, second], wakes, self.observer)

    def test_hookless_edit_then_shell_uses_final_genuine_helper(self):
        for kind in ("direct_patch", "intercepted_patch"):
            with self.subTest(kind=kind):
                first = native_record(1, [kind, "shell"])
                final_hook = next(row for row in first["hooks"] if row["event"] == "PostToolUse")
                helper = final_hook["ancestors"][0]
                result = self.check_pair(first, [native_wake(first, 66, PIPE),
                                                  native_wake(first, 67, PIPE, helper)])
                self.assertTrue(result["ok"])
                agent = result["agents"][0]
                self.assertEqual((agent["native_patch_actions"], agent["post_tool_opportunities"],
                                  agent["post_tool_helper_windows"], agent["post_tool_wakes"]), (1, 1, 1, 1))

    def test_dedicated_patch_can_supply_its_own_genuine_post_hook(self):
        first = native_record(1, ["direct_patch"], direct_patch_hooks=True)
        post = next(row for row in first["hooks"] if row["event"] == "PostToolUse")
        helper = post["ancestors"][0]
        reused_pid = dict(helper, start_ticks=helper["start_ticks"] + 1)
        result = self.check_pair(first, [native_wake(first, 62, PIPE, reused_pid),
                                         native_wake(first, 66, PIPE, helper)])
        self.assertTrue(result["ok"])
        self.assertEqual(result["agents"][0]["post_tool_helper_windows"], 1)
        self.assertEqual(result["agents"][0]["post_tool_wakes"], 1)

    def test_patch_cannot_borrow_previous_shell_helper_or_cli_identity(self):
        for kinds in (["shell", "direct_patch"], ["direct_patch"], ["intercepted_patch"]):
            with self.subTest(kinds=kinds):
                first = native_record(1, kinds)
                old_helper = next((row["ancestors"][0] for row in first["hooks"]
                                   if row["event"] == "PostToolUse"), None)
                result = self.check_pair(first, [native_wake(first, 66, PIPE, old_helper)])
                self.assertFalse(result["ok"])
                self.assertEqual(result["reason"], "missing_readiness_signal")
                agent = result["agents"][0]
                self.assertEqual((agent["tcp_readable_wakes"], agent["post_tool_opportunities"],
                                  agent["post_tool_helper_windows"], agent["post_tool_wakes"]), (1, 1, 0, 0))

    def test_unverified_action_inputs_cannot_become_partial_signal_evidence(self):
        for problem in ("missing_completion", "denied_tool", "wrong_model_group", "wrong_call_id"):
            first = native_record(1, ["shell"])
            if problem == "missing_completion":
                first["native_tools"].pop()
            elif problem == "denied_tool":
                first["hooks"][2]["guard"].update(decision="deny", violations=["denied_tool"])
            elif problem == "wrong_model_group":
                first["tool_groups"].reverse()
            else:
                first["tool_groups"][0][0]["call_id_sha256"] = "1" * 64
            with self.subTest(problem=problem), self.assertRaises(ValueError):
                self.check_pair(first, [])

    def test_later_rejected_tool_invalidates_earlier_helper_as_final_decision(self):
        first = native_record(1, ["shell"])
        first["model_call_ids"][0].append("8" * 64)
        earlier_helper = next(row["ancestors"][0] for row in first["hooks"] if row["event"] == "PostToolUse")
        result = self.check_pair(first, [native_wake(first, 66, PIPE, earlier_helper)])
        self.assertFalse(result["ok"])
        self.assertEqual(result["agents"][0]["post_tool_helper_windows"], 0)
        self.assertEqual(result["agents"][0]["post_tool_wakes"], 0)


if __name__ == "__main__":
    unittest.main()
