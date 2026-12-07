import json
from hashlib import sha256
from pathlib import Path
import sys
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path[:0] = [str(SCRIPTS), str(SCRIPTS / "followup09")]
from benchmark_budget import encode_request
from transitions import extract_agent, frame_times


def hashed(value):
    return sha256(value.encode()).hexdigest()


def sse(kind, **values):
    return "data: " + json.dumps(dict(type=kind, **values)) + "\n\n"


def fixture():
    calls = [{"type": "function_call", "name": "exec_command", "call_id": f"call{i}",
              "arguments": json.dumps({"cmd": command})} for i, command in enumerate(("pwd", "ls"))]
    groups = [calls, []]
    exchanges, rows, native, hooks = [], [], [], []
    process = {"pid": 11, "start_ticks": 1, "cpu_affinity": [6], "mode": "replay"}
    agent = {"instance_id": "fixture", "pid": 5, "affinity": [2, 4], "started_ns": 5, "finished_ns": 100,
             "relay": {"exchange_count": 2, "divergence_count": 0}}
    sample = {"root_pid": 5, "root_start_ticks": 4}
    for i, group in enumerate(groups):
        when = [15, 72][i]
        raw = [": heartbeat\n\n" + sse("response.created"),
               "".join(sse("response.output_item.done", item=c) for c in group),
               sse("response.completed", response={"output": group}), "data: [DONE]\n\n"]
        # Split first event's terminator across two writes; completion and [DONE]
        # also have different flushes.
        raw = [raw[0][:-1], raw[0][-1:] + raw[1], raw[2], raw[3]]
        frames = [{"data": data, "offset_ns": a} for data, a in zip(raw, [2, 4, 10, 12])]
        outcomes = [{"call_id_sha256": hashed(c["call_id"]), "status": "executed_success"}
                    for c in (groups[i-1] if i else [])]
        ex = {"headers_ns": 1, "request": {"index": i}, "frames": frames,
              "request_components": {"tool_results": outcomes}}
        exchanges.append(ex)
        rows.append({"type": "exchange", "mode": "replay", "index": i, "request_ns": when,
                     "headers_ns": 1, "complete_ns": when + 18, "serving_tid": 11, "cpu_affinity": [6],
                     "request_sha256": sha256(encode_request(ex["request"])).hexdigest(),
                     "request_components": ex["request_components"],
                     "frames": [{"target_ns": f["offset_ns"], "actual_ns": f["offset_ns"] + 2,
                                 "sha256": hashed(f["data"])} for f in frames]})
        hooks.append({"event": "PreModelRequest", "entry_ns": when-5, "native_cpu": sample,
                      "valid_json": True, "synthetic": False, "nearest_codex_ancestor": {
                          "pid": 5, "start_ticks": 4, "exe": "codex"}})
    for n, (start, end) in enumerate(((24, 35), (41, 48))):
        common = {"native_cpu": sample, "item_id": f"item_{n}", "kind": "command_execution"}
        native.extend([dict(common, event="item.started", ts_ns=start),
                       dict(common, event="item.completed", ts_ns=end, status="completed", exit_code=0,
                            output_sha256=hashed("result"), command_sha256=hashed(["pwd", "ls"][n]))])
    journal = [dict(process, type="server_start", source="tape", instance="fixture", monotonic_ns=2), *rows,
               dict(process, type="summary", expected=2, requests=2, errors=0, outbound_post_attempts=0,
                    monotonic_ns=110)]
    return exchanges, journal, hooks, native, agent


class Transitions(unittest.TestCase):
    def test_fragmented_stream_event_boundaries_early_start_and_last_batch_action(self):
        args = fixture()
        self.assertEqual(frame_times(args[0][0], args[1][1]), (21, 27))
        result = extract_agent(*args)
        self.assertEqual(result["status"], "ok")
        row, = result["events"]
        self.assertEqual((row["m1_ns"], row["m2_signed_ns"], row["m3_ns"]), (3, -3, 24))
        self.assertEqual(row["tool_count"], 2)
        self.assertEqual(result["coverage"]["early_m2"], 1)

    def test_failed_next_request_does_not_replace_body_arrival_with_rejection_time(self):
        ex, journal, hooks, native, agent = fixture()
        journal[2] = {"type": "divergence", "mode": "replay", "index": 1, "rejected_ns": 84}
        journal[-1].update(errors=1, requests=1)
        agent["relay"].update(divergence_count=1, exchange_count=1)
        out = extract_agent(ex, journal, hooks, native, agent)
        self.assertEqual(out["status"], "partial")
        self.assertIsNone(out["events"][0]["m3_ns"])
        self.assertEqual(out["coverage"]["missing_next_request"], 1)

    def test_reject_corrupt_frame_and_misattributed_native_action(self):
        args = fixture()
        args[1][1]["frames"][0]["sha256"] = "0"*64
        self.assertEqual(extract_agent(*args)["exclusions"], {"unverified_response_events": 1})
        args = fixture()
        args[3][1]["command_sha256"] = hashed("different command")
        self.assertEqual(extract_agent(*args)["exclusions"], {"unmatched_model_native_batch": 1})
        args[3][1]["native_cpu"] = dict(root_pid=6)
        self.assertEqual(extract_agent(*args)["status"], "excluded")

    def test_delayed_cli_end_does_not_become_a_positive_m3(self):
        ex, journal, hooks, native, agent = fixture()
        native[-1]["ts_ns"] = 73
        out = extract_agent(ex, journal, hooks, native, agent)
        self.assertEqual(out["coverage"]["negative_m3"], 1)
        self.assertEqual(out["events"][0]["last_tool_end_ns"], 73)
        self.assertIsNone(out["events"][0]["m3_ns"])

    def test_m3_requires_next_ingress_to_match_corresponding_tape_request(self):
        args = fixture()
        args[1][2]["request_sha256"] = hashed("unrelated model request")
        out = extract_agent(*args)
        self.assertEqual(out["coverage"]["unverified_next_request"], 1)
        self.assertEqual(out["events"][0]["m2_signed_ns"], -3)
        self.assertIsNone(out["events"][0]["m3_ns"])
