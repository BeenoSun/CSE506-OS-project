"""A rejected recording can demonstrate replay without becoming a ranked workload."""
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest

import test_benchmark_trial_fidelity as accepted
from benchmark_metrics import ARCHIVE
from benchmark_rejected_fidelity import verify_rejected_pair
from benchmark_tape import save_tape
from replay_tape import make_exchange, request_signature
from restricted_hook import advance, digest, initial_state


COMMANDS = ("printf first_private_result", "printf second_private_result", "printf denied_private_result")


def rejected_exchanges():
    exchanges = []
    for index, command in enumerate((*COMMANDS, None)):
        inputs = {"input": str(index), "model": accepted.MODEL, "stream": True}
        output = [] if command is None else [{
            "type": "function_call", "id": f"fc_{index}", "call_id": f"call_{index}",
            "name": "exec_command", "arguments": json.dumps({"cmd": command}),
        }]
        response = {"status": "completed", "model": accepted.MODEL, "usage": accepted.TOKEN_COUNTS,
                    "reasoning": accepted.REASONING, "id": f"resp_{index}", "output": output}
        data = ("data: " + json.dumps({"type": "response.completed", "response": response}) + "\n\n").encode()
        exchanges.append(make_exchange(request_signature(inputs, public_api=True), [(10, data)],
                                       headers_ns=5, private_controls=True))
    return exchanges


def rejected_hooks(mode, client):
    session = "session_" + mode
    state = initial_state()
    rows = []

    def emit(event, when, index):
        turn = "turn_0"
        ancestor = {"pid": client["pid"], "uid": client["uid"], "exe": "codex", "start_ticks": client["pid"]}
        payload = {"session_id": session, "turn_id": turn}
        row = {"event": event, "valid_json": True, "synthetic": False, "entry_ns": when, "write_ns": when + 1,
               "uid": client["uid"], "euid": client["uid"], "policy": client["policy"], "affinity": [client["cpu"]],
               "nearest_codex_ancestor": ancestor, "request_key": digest([session, turn, None]),
               "session_id": session, "turn_id": turn, "model": accepted.MODEL}
        if event == "PostModelRequest":
            row.update(status="completed", error_present=False)
        if event in {"PreToolUse", "PostToolUse"}:
            call_id = f"call_{index}"
            payload.update(tool_name="Bash", tool_input={"command": COMMANDS[index]})
            row.update(tool_name="Bash", tool_use_id=digest(call_id), tool_key=digest([session, turn, call_id]),
                       command_sha256=sha256(COMMANDS[index].encode()).hexdigest(),
                       tool_response_present=event == "PostToolUse")
        advance(row, payload, state)
        rows.append(row)

    for index in range(4):
        origin = 200_000_000 + 400_000_000 * index
        emit("PreModelRequest", origin - 10, index)
        emit("PostModelRequest", origin + 100, index)
        if index < len(COMMANDS):
            emit("PreToolUse", origin + 200, index)
        if index == 0:
            emit("PostToolUse", origin + 300, index)
    emit("Stop", 1_500_000_000, 3)
    return rows


class RejectedBenchmarkFidelityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name)
        self.tape = directory / "private.json"
        turns = rejected_exchanges()
        save_tape(self.tape, accepted.INSTANCE, turns)
        inventory, candidate = accepted.candidate_row(accepted.INSTANCE)
        image, grader = accepted.grading_pins(inventory, candidate)
        self.args = {}
        self.hooks = {}
        self.journals = {}
        for mode in ("record", "replay"):
            record = mode == "record"
            client = {"ok": False, "reason": "invalid_native_workflow", "uid": 1000, "pid": 12 if record else 13,
                      "policy": 0, "cpu": 2, "returncode": 0, "timed_out": False, "started_ns": 1,
                      "finished_ns": 1_600_000_000, "model_requests": len(turns), "tool_calls": 1}
            self.hooks[mode] = rejected_hooks(mode, client)
            self.journals[mode] = accepted.journal(mode, turns, 30)
            self.journals[mode][-1].update(requests=len(turns), expected=len(turns), monotonic_ns=1_700_000_000,
                                           outbound_post_attempts=len(turns) if record else 0)
            self.args[mode + "_client"] = client
            (directory / mode).mkdir()
            self.args[mode + "_hooks"] = directory / mode / "hooks.jsonl"
            self.args[mode + "_journal"] = directory / (mode + "-journal")
            self.args[mode + "_grade"] = {
                "instance_id": accepted.INSTANCE, "status": "accepted", "base_commit": candidate["base_commit"],
                "grader_commit": grader["commit"], "dataset_revision": inventory["revision"],
                "image_manifest": image["platform_manifest_digest"], "official_run_id": "pilot-" + ("c" if record else "d") * 32,
                "patch_bytes": 100, "patch_sha256": "0" * 64,
                "tests": {k: {"passed": 1, "expected": 1, "failed": 0} for k in ("FAIL_TO_PASS", "PASS_TO_PASS")},
            }

    def verify(self):
        for mode in ("record", "replay"):
            accepted.write_rows(self.args[mode + "_hooks"], self.hooks[mode])
            accepted.write_rows(self.args[mode + "_journal"], self.journals[mode])
        return verify_rejected_pair(accepted.INSTANCE, self.tape, **self.args)

    def test_pair_preserves_the_rejection_and_missing_exit_statuses(self):
        report = self.verify()
        self.assertTrue(report["ok"])
        self.assertIs(report["ranking_eligible"], False)
        self.assertIsNone(report["matching_binary_sha256"])
        self.assertIsNone(report["record_cli_outcomes"])
        self.assertIsNone(report["matching_exit_codes"])
        self.assertIsNone(report["record_local_evidence"]["matched_cpu_receipts"])
        self.assertEqual(report["replay_outbound_requests"], 0)
        for command in COMMANDS:
            self.assertNotIn(command, json.dumps(report))

    def test_matches_archived_wait4_receipts_only_to_the_completed_shell(self):
        for mode in ("record", "replay"):
            closed = next(row for row in self.hooks[mode] if row["event"] == "PostToolUse")
            directory = self.args[mode + "_hooks"].parent / ARCHIVE
            directory.mkdir()
            key = closed["tool_key"]
            path = directory / (key + ".json")
            receipt = {"tool_key": key, "command_sha256": closed["command_sha256"], "reaped": 1, "cpu_ns": 1,
                       "start_ns": closed["entry_ns"] - 20, "end_ns": closed["entry_ns"] - 2}
            path.write_text(json.dumps(receipt))
        report = self.verify()
        for mode in ("record", "replay"):
            self.assertEqual(report[mode + "_local_evidence"]["matched_cpu_receipts"], 1)
        receipt["command_sha256"] = "0" * 64
        path.write_text(json.dumps(receipt))
        with self.assertRaises(ValueError):
            self.verify()

    def test_rejects_a_hook_from_a_different_native_process(self):
        self.hooks["replay"][0]["nearest_codex_ancestor"]["pid"] += 1
        with self.assertRaises(ValueError):
            self.verify()

    def test_rejects_an_unbound_tool_even_when_both_runs_agree(self):
        for mode in ("record", "replay"):
            tool = next(row for row in self.hooks[mode] if row["event"] == "PreToolUse")
            tool["command_sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            self.verify()

    def test_rejects_a_changed_decision_on_the_overlapping_tool(self):
        denial = next(row for row in self.hooks["replay"] if row["guard"]["decision"] == "deny")
        denial["guard"].update(decision="allow", reason="ok")
        with self.assertRaises(ValueError):
            self.verify()

    def test_rejects_changed_reported_configuration(self):
        for mode in ("record", "replay"):
            self.args[mode + "_client"].update(model=accepted.MODEL, effort="medium", mode="standard",
                                               codex_sha256="a" * 64)
        self.args["replay_client"]["effort"] = "high"
        with self.assertRaises(ValueError):
            self.verify()

    def test_rejects_a_provider_attempt_on_replay(self):
        self.journals["replay"][-1]["outbound_post_attempts"] = 1
        with self.assertRaises(ValueError):
            self.verify()
