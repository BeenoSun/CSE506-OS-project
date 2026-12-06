"""Exercise native-shaped HTTP requests through the benchmark recorder and replay."""
import http.client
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
from benchmark_budget import MODEL
from benchmark_relay import BenchmarkHandler, BenchmarkSession
from benchmark_tape import read_tape
from replay_tape import frame_bytes
from test_replay_api_transport import Response, frame, terminal


INSTANCE = "pallets__Flask-4045"
SNAPSHOT = MODEL + "-2026-12-01"
REASONING = {"effort": "medium", "mode": "standard"}
REQUEST = {"model": MODEL, "stream": True, "reasoning": {"effort": "medium"},
           "instructions": "private instruction marker",
           "input": [{"role": "user", "content": "repair the example"}],
           "tools": [{"type": "function", "name": "exec_command", "parameters": {"type": "object"}}]}


def post(session, body):
    """Run both standard-library HTTP parsers on the bytes exchanged by the handler."""
    endpoint = "/fixture/v1/responses"
    server = SimpleNamespace(endpoint=endpoint, session=session)
    encoded = json.dumps(body).encode()
    headers = (f"POST {endpoint} HTTP/1.1\r\nHost: localhost\r\n"
               f"Content-Length: {len(encoded)}\r\nConnection: close\r\n\r\n").encode()
    wire = bytearray()
    accepted = Mock()
    accepted.makefile.return_value = io.BytesIO(headers + encoded)
    accepted.sendall.side_effect = wire.extend
    BenchmarkHandler(accepted, ("127.0.0.1", 12345), server)
    client = Mock()
    client.makefile.return_value = io.BytesIO(wire)
    with http.client.HTTPResponse(client) as response:
        response.begin()
        return response.status, response.read()


def rows(session):
    return [json.loads(line) for line in session.journal.getvalue().splitlines()]


class BenchmarkRelayTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.tape = self.directory / "tape.json"
        self.ledger = self.directory / "ledger.jsonl"
        self.ledger_fd = os.open(self.ledger, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600)
        self.addCleanup(os.close, self.ledger_fd)
        factory = patch("benchmark_stream.http.client.HTTPSConnection")
        self.provider = factory.start()
        self.addCleanup(factory.stop)

    def session(self, mode):
        args = SimpleNamespace(mode=mode, instance=INSTANCE, tape=self.tape, workspace=self.directory,
                               max_requests=3, phase="feasibility")
        if mode == "record":
            args.api_key_fd, writer = os.pipe()
            with os.fdopen(writer, "wb") as w:
                w.write(b"fixture-key-for-benchmark")
            args.api_budget_ledger_fd = self.ledger_fd
        return BenchmarkSession(args, io.StringIO())

    def test_records_effective_body_and_replays_native_request_with_zero_provider_calls(self):
        usage = {"input_tokens": 24, "output_tokens": 6, "total_tokens": 30,
                 "input_tokens_details": {"cached_tokens": 8, "cache_write_tokens": 4,
                                         "cache_write_tokens_details": {"ttl_30m_tokens": 4, "ttl_12h_tokens": 0}}}
        created = frame("response.created", response={"id": "resp_fixture", "status": "in_progress"})
        done = terminal(model=SNAPSHOT, reasoning=REASONING, usage=usage)
        self.provider.return_value.getresponse.return_value = Response(created + done)
        rec = self.session("record")
        self.assertEqual(post(rec, REQUEST), (200, created + done))
        self.assertTrue(rec.finish(), rows(rec))
        self.provider.assert_called_once_with("api.openai.com", timeout=45)
        self.provider.return_value.request.assert_called_once()
        sent = self.provider.return_value.request.call_args
        self.assertEqual(sent.args, ("POST", "/v1/responses"))
        effective = json.loads(sent.kwargs["body"])
        for key in ("model", "input", "tools", "instructions"):
            self.assertEqual(effective[key], REQUEST[key])
        self.assertEqual(effective["reasoning"], REASONING)
        recorded, summary = rows(rec)
        self.assertEqual(summary["outbound_post_attempts"], 1)
        self.assertEqual(summary["api_budget"]["settled_attempts"], 1)
        self.assertEqual(recorded["api_usage"]["model"], SNAPSHOT)
        self.assertEqual(recorded["api_usage"]["reasoning_echo"], REASONING)
        self.assertEqual(recorded["api_usage"]["upper_cost_nanousd"], 94800)
        self.assertEqual(recorded["api_usage"]["lower_cost_nanousd"], 94800)
        self.assertNotIn("fixture-key-for-benchmark", self.tape.read_text() + rec.journal.getvalue())
        self.assertNotIn(REQUEST["instructions"], self.tape.read_text() + rec.journal.getvalue())

        self.provider.reset_mock()
        ledger_before = self.ledger.read_bytes()
        replay = self.session("replay")
        self.assertIsNone(replay.api_key)
        self.assertIsNone(replay.api_budget)
        exchange, = read_tape(self.tape, INSTANCE)
        self.assertEqual(post(replay, REQUEST), (200, b"".join(data for _, data in frame_bytes(exchange))))
        self.assertTrue(replay.finish())
        replayed, summary = rows(replay)
        self.assertEqual(summary["outbound_post_attempts"], 0)
        self.assertEqual(replayed["request_sha256"], recorded["request_sha256"])
        for a, b in zip(recorded["frames"], replayed["frames"], strict=True):
            self.assertEqual((a["target_ns"], a["sha256"]), (b["target_ns"], b["sha256"]))
            self.assertGreaterEqual(b["actual_ns"], b["target_ns"])

        mismatch = self.session("replay")
        self.assertEqual(post(mismatch, dict(REQUEST, input="different task"))[0], 409)
        self.assertFalse(mismatch.finish())
        self.assertEqual(rows(mismatch)[0]["reason"], "request_signature_mismatch")
        self.assertEqual(ledger_before, self.ledger.read_bytes())
        self.provider.assert_not_called()

    def test_wrong_mode_stops_before_reservation_and_leaves_no_tape(self):
        record = self.session("record")
        self.assertEqual(post(record, dict(REQUEST, reasoning={"effort": "medium", "mode": "other"}))[0], 502)
        self.assertFalse(record.finish())
        self.provider.assert_not_called()
        self.assertEqual(rows(record)[-1]["api_budget"]["reserved_attempts"], 0)
        self.assertFalse(self.tape.exists())

    def test_existing_recording_is_never_replaced(self):
        self.tape.write_bytes(b"existing artifact")
        args = SimpleNamespace(mode="record", instance=INSTANCE, tape=self.tape, workspace=self.directory,
                               max_requests=3)
        with self.assertRaisesRegex(ValueError, "fresh tape path"):
            BenchmarkSession(args, io.StringIO())
        self.assertEqual(self.tape.read_bytes(), b"existing artifact")
        self.provider.assert_not_called()


if __name__ == "__main__":
    unittest.main()
