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


if __name__ == "__main__":
    unittest.main()
