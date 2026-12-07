"""Exercise the full local HTTP matcher and independent verifier on cumulative native history."""
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_e2e_gnu_result as gnu
from benchmark_e2e_gnu_fidelity import verify_gnu_rows
from benchmark_e2e_patch_fidelity import verify_patch_timing
from benchmark_e2e_patch_timing import parse_patch_display
from benchmark_relay import BenchmarkSession
from benchmark_tool_result_evidence import SealedToolResult, _sealed_calls
from restricted_hook import digest
from test_benchmark_e2e_gnu_result import COMMAND, HEADER, NEW, OLD
from test_benchmark_e2e_patch_timing import CALL, value
from test_benchmark_native_fidelity import exchange, shell_call, sha
from test_benchmark_practical_http import raw_post

WORK = "/tmp/example-workspace"
INSTANCE = "fixture__fixture-1"
TAPE = "f" * 64


class ReliabilityChainTests(unittest.TestCase):
    def fixture(self):
        shell = shell_call("test-shell", COMMAND)
        key = digest(shell["call_id"])
        self.enterContext(patch.dict(gnu.SCOPE, {INSTANCE: (TAPE, {0: 1})}))
        self.enterContext(patch.dict(gnu.CALL_PINS, {(INSTANCE, 0): (key, sha(COMMAND))}))
        self.enterContext(patch("benchmark_e2e_gnu_fidelity.frozen_reference", return_value=(TAPE, {})))
        self.enterContext(patch("benchmark_e2e_patch_fidelity.frozen_reference", return_value=(TAPE, {})))
        old = {"type": "function_call_output", "call_id": shell["call_id"], "output": HEADER + OLD}
        new = {**old, "output": HEADER + NEW}
        patch_old = {"type": "custom_tool_call_output", "call_id": CALL["call_id"], "output": value("0.1")}
        patch_new = {**patch_old, "output": value("0.4")}
        tail = {"type": "message", "role": "user", "content": "continue"}
        originals = [[], [shell, old], [shell, old, CALL, patch_old], [shell, old, CALL, patch_old, tail]]
        current = [[], [shell, new], [shell, new, CALL, patch_new], [shell, new, CALL, patch_new, tail]]
        exchanges = [exchange(calls, prior=prior) for calls, prior in zip(([shell], [CALL], [], []), originals)]
        entries = {}
        for i, source in enumerate((old, patch_old)):
            call_key = digest(source["call_id"])
            entries[call_key] = SealedToolResult(i, _sealed_calls(exchanges[i])[call_key], i+1,
                exchanges[i+1]["request"]["sha256"], digest(source["output"]), source["output"])
        self.enterContext(patch("benchmark_relay.read_tape_with_digest", return_value=(exchanges, TAPE)))
        session = BenchmarkSession(SimpleNamespace(mode="replay", workflow_profile="native-tools-v3",
            max_requests=4, tape=Path("/private-fixture"), workspace=Path(WORK), instance=INSTANCE,
            initial_git_head="b"*40, reliability_v2=True), io.StringIO())
        session.sealed_directory_results = entries
        shell_record = {"call_id_sha256": key, "actual_kind": "command_execution", "kind": "shell", "model_index": 0,
                        "status": "completed", "command_sha256": sha(COMMAND), "exit_code": 2, "output_sha256": sha(OLD)}
        actual = {**shell_record, "output_sha256": sha(NEW)}
        effect = parse_patch_display(CALL, patch_old["output"], WORK).effects
        patched = {"kind": "direct_patch", "actual_kind": "file_change", "status": "completed", "model_index": 1,
                   "call_id_sha256": digest(CALL["call_id"]), "argument_sha256": sha(CALL["input"]), **effect}
        return exchanges, current, entries, session, [shell_record, patched], [actual, patched]

    def post(self, session, items, **extra):
        req = {"input": items, "model": "gpt-6.2-sol", "stream": True, **extra}
        return raw_post(session, json.dumps(req).encode())

    def test_four_real_http_requests_compose_existing_patch_and_new_stream_order(self):
        exchanges, current, entries, session, record, repeated = self.fixture()
        for items in current:
            wire = self.post(session, items)
            self.assertIn(b"200 OK", wire)
            self.assertIn(b"response.completed", wire)
        rows = [json.loads(line) for line in session.journal.getvalue().splitlines()]
        self.assertEqual([r["index"] for r in rows], [0, 1, 2, 3])
        self.assertNotIn("gnu_order_observations", rows[0])
        self.assertIn("gnu_order_observations", rows[1])
        for row in rows[2:]:
            self.assertIn("patch_timing_observations", row)
            self.assertIn("gnu_order_observations", row)
        checks, intermediate = verify_gnu_rows(INSTANCE, TAPE, exchanges, rows, record, repeated, WORK, entries)
        self.assertEqual(checks, {"verified_gnu_order_actions": 1, "verified_gnu_order_exchanges": 3})
        self.assertEqual(next(iter(intermediate.values())), sha(OLD))
        checked = verify_patch_timing(INSTANCE, TAPE, exchanges, rows, record, repeated, WORK,
                                      {"policy": 0, "cpus": (2,), "service_cpu": 4}, retained=entries)
        self.assertEqual(checked["verified_patch_timing_actions"], 1)

    def test_unrelated_field_on_last_request_blocks_all_frames(self):
        _, current, _, session, _, _ = self.fixture()
        for items in current[:-1]:
            self.assertIn(b"200 OK", self.post(session, items))
        wire = self.post(session, current[-1], instructions="changed constraint")
        self.assertIn(b"409", wire)
        self.assertNotIn(b"response.completed", wire)


if __name__ == "__main__":
    unittest.main()
