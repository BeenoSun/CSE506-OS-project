"""Exercise native tool-result retention across the practical HTTP recording boundary."""
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_relay import BenchmarkSession
from benchmark_tape import read_tape
from benchmark_tool_result_evidence import verify_sidecar
from restricted_hook import digest
from test_benchmark_relay import INSTANCE, REASONING, REQUEST, SNAPSHOT, post, rows
from test_replay_api_transport import Response, frame, terminal


class ToolResultHTTPTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.tape = self.root / "tape.json"
        self.sidecar = self.root / "tool-results.json"
        self.ledger = self.root / "ledger.jsonl"
        self.ledger_fd = os.open(self.ledger, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600)
        self.addCleanup(os.close, self.ledger_fd)
        self.provider = self.enterContext(patch("benchmark_stream.http.client.HTTPSConnection"))
        self.command = "cat example.py"
        self.call = {"type": "function_call", "name": "exec_command", "id": "fc_fixture",
                     "call_id": "call_private_fixture", "arguments": json.dumps({"cmd": self.command})}
        self.result = "Chunk ID: fda7\nWall time: 0.71 seconds\nProcess exited with code 0\nOutput:\nsample source\n"
        returned = {"type": "function_call_output", "call_id": self.call["call_id"], "output": self.result}
        self.requests = [REQUEST, dict(REQUEST, input=[*REQUEST["input"], self.call, returned])]
        created = frame("response.created", response={"id": "resp_fixture", "status": "in_progress"})
        call_done = frame("response.output_item.done", output_index=0, item=self.call)
        self.wire = [created + call_done + terminal(model=SNAPSHOT, reasoning=REASONING, output=[self.call]),
                     created + terminal(model=SNAPSHOT, reasoning=REASONING, output=[])]
        self.provider.return_value.getresponse.side_effect = [Response(body) for body in self.wire]

    def session(self, mode, *, retain=None):
        args = SimpleNamespace(mode=mode, workflow_profile="native-tools-v3", instance=INSTANCE,
                               tape=self.tape, workspace=self.root, max_requests=2, phase="feasibility")
        if retain is not None:
            args.retain_tool_results = retain
        if mode == "record":
            args.api_key_fd, writer = os.pipe()
            with os.fdopen(writer, "wb") as stream:
                stream.write(b"fixture-key-for-benchmark")
            args.api_budget_ledger_fd = self.ledger_fd
        return BenchmarkSession(args, io.StringIO())

    def run_record(self, *, retain=None):
        session = self.session("record", retain=retain)
        for request, expected in zip(self.requests, self.wire, strict=True):
            self.assertEqual(post(session, request), (200, expected))
            self.assertFalse(self.sidecar.exists())
        self.assertTrue(session.finish(), rows(session))
        self.assertEqual(self.provider.return_value.request.call_count, 2)
        summary = rows(session)[-1]
        self.assertEqual(summary["outbound_post_attempts"], 2)
        return summary

    def test_opt_in_seals_only_the_native_returned_value_and_reports_coverage(self):
        summary = self.run_record(retain=True)
        seal = summary["tool_result_evidence"]
        payload = self.sidecar.read_bytes()
        self.assertEqual(stat.S_IMODE(self.sidecar.stat().st_mode), 0o600)
        self.assertEqual(sha256(payload).hexdigest(), seal["sidecar_sha256"])
        self.assertIs(seal["complete"], True)
        self.assertEqual(seal["retained_results"], 1)
        self.assertEqual(seal["eligible_results"], 1)
        self.assertEqual(verify_sidecar(self.tape, INSTANCE, str(self.root), expected_sha256=seal["sidecar_sha256"]),
                         seal)
        raw = json.loads(payload)
        self.assertEqual(raw["recording_sha256"], sha256(self.tape.read_bytes()).hexdigest())
        entry, = raw["entries"]
        turns = read_tape(self.tape, INSTANCE, workflow_profile="native-tools-v3")
        self.assertEqual(entry["exchange_index"], 1)
        self.assertEqual(entry["request_sha256"], turns[1]["request"]["sha256"])
        self.assertEqual(entry["call_id_sha256"], digest(self.call["call_id"]))
        self.assertEqual(entry["output"], self.result)
        self.assertEqual(entry["raw_sha256"], digest(self.result))
        for private in (self.command, self.call["call_id"], REQUEST["instructions"], "repair the example"):
            self.assertNotIn(private.encode(), payload)
        self.assertNotIn("sample source", json.dumps(summary))

    def test_default_record_and_replay_never_create_or_require_the_sidecar(self):
        self.assertNotIn("tool_result_evidence", self.run_record())
        self.assertFalse(self.sidecar.exists())
        self.provider.reset_mock()
        ledger = self.ledger.read_bytes()
        with self.assertRaisesRegex(ValueError, "fresh native recording"):
            self.session("replay", retain=True)
        replay = self.session("replay")
        for request in self.requests:
            status, wire = post(replay, request)
            self.assertEqual(status, 200)
            self.assertIn(b"response.completed", wire)
        self.assertTrue(replay.finish(), rows(replay))
        summary = rows(replay)[-1]
        self.assertNotIn("tool_result_evidence", summary)
        self.assertEqual(summary["outbound_post_attempts"], 0)
        self.assertEqual(self.ledger.read_bytes(), ledger)
        self.provider.assert_not_called()
        self.assertFalse(self.sidecar.exists())


if __name__ == "__main__":
    unittest.main()
