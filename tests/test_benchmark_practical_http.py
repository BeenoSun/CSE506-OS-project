"""Private v3 tape and HTTP integration with an in-memory provider and client."""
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
from benchmark_budget import MAX_REQUEST_BYTES
from benchmark_relay import BenchmarkHandler, BenchmarkSession
from benchmark_tape import read_tape
from test_benchmark_relay import INSTANCE, REASONING, REQUEST, SNAPSHOT, post, rows
from test_benchmark_context import environment, grant, message
from test_replay_api_transport import Response, frame, terminal


def raw_post(session, body, extra_headers=b""):
    endpoint = "/fixture/v1/responses"
    server = SimpleNamespace(endpoint=endpoint, session=session)
    line = f"POST {endpoint} HTTP/1.1\r\nHost: localhost\r\nContent-Length: {len(body)}\r\n".encode()
    stream = Mock()
    stream.makefile.return_value = io.BytesIO(line + extra_headers + b"Connection: close\r\n\r\n" + body)
    wire = bytearray()
    stream.sendall.side_effect = wire.extend
    BenchmarkHandler(stream, ("127.0.0.1", 12345), server)
    return bytes(wire)


class PracticalHTTPTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.tape = self.root / "private.json"
        self.ledger = self.root / "ledger.jsonl"
        self.ledger_fd = os.open(self.ledger, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600)
        self.addCleanup(os.close, self.ledger_fd)
        self.provider = self.enterContext(patch("benchmark_stream.http.client.HTTPSConnection"))
        self.created = frame("response.created", response={"id": "resp_fixture", "status": "in_progress"})
        self.done = terminal(model=SNAPSHOT, reasoning=REASONING)
        self.provider.return_value.getresponse.return_value = Response(self.created + self.done)

    def session(self, mode):
        args = SimpleNamespace(mode=mode, workflow_profile="native-tools-v3", instance=INSTANCE,
                               tape=self.tape, workspace=self.root, max_requests=3, phase="feasibility")
        if mode == "record":
            args.api_key_fd, writer = os.pipe()
            with os.fdopen(writer, "wb") as stream:
                stream.write(b"fixture-key-for-benchmark")
            args.api_budget_ledger_fd = self.ledger_fd
        return BenchmarkSession(args, io.StringIO())

    def context_request(self, entries, date="2026-12-06"):
        return dict(REQUEST, input=[message(environment(str(self.root), entries=entries, date=date)),
                                    *REQUEST["input"]])

    def test_practical_matching_keeps_native_wire_and_rejects_permission_change_before_any_frame(self):
        source, scratch = self.root / "source", self.root / "scratch"
        source.mkdir()
        scratch.mkdir()
        first, second = grant(str(source), "read"), grant(str(scratch), "write")
        request = self.context_request(first + second)
        record = self.session("record")
        self.assertEqual(post(record, request), (200, self.created + self.done))
        self.assertTrue(record.finish(), rows(record))
        native_sent = json.loads(self.provider.return_value.request.call_args.kwargs["body"])
        self.assertEqual(native_sent["input"], request["input"])
        self.assertEqual(native_sent["reasoning"], REASONING)
        exchange, = read_tape(self.tape, INSTANCE, workflow_profile="native-tools-v3")
        recorded, summary = rows(record)
        self.assertEqual(summary["outbound_post_attempts"], 1)
        self.assertTrue(exchange["request_components"])
        self.assertEqual(recorded["request_components"], exchange["request_components"])
        self.assertNotIn("<permission_profile", self.tape.read_text())

        self.provider.reset_mock()
        budget = self.ledger.read_bytes()
        replay = self.session("replay")
        equivalent = self.context_request(second + first, date="2027-01-19")
        status, body = post(replay, equivalent)
        self.assertEqual(status, 200)
        self.assertIn(b"response.completed", body)
        self.assertTrue(replay.finish(), rows(replay))
        replayed, summary = rows(replay)
        self.assertEqual(summary["outbound_post_attempts"], 0)
        self.assertEqual(recorded["request_sha256"], replayed["request_sha256"])
        self.assertEqual(replayed["request_components"], exchange["request_components"])

        mismatch = self.session("replay")
        changed = self.context_request(grant(str(source), "write") + second)
        status, body = post(mismatch, changed)
        self.assertEqual(status, 409)
        self.assertNotIn(b"response.", body)
        self.assertFalse(mismatch.finish())
        failure, summary = rows(mismatch)
        self.assertEqual(failure["reason"], "request_signature_mismatch")
        self.assertIn("environment.permissions", failure["fields"])
        self.assertNotEqual(failure["request_components"], exchange["request_components"])
        self.assertNotIn(str(source), mismatch.journal.getvalue())
        self.assertEqual(summary["outbound_post_attempts"], 0)
        self.assertEqual(budget, self.ledger.read_bytes())
        self.provider.assert_not_called()

    def test_ambiguous_overlarge_and_credentialed_requests_never_reserve(self):
        payload = json.dumps(REQUEST).encode()
        duplicate = payload.replace(b'"effort": "medium"', b'"effort": "high", "effort": "medium"')
        self.assertNotEqual(duplicate, payload)
        invalid_text = json.dumps(dict(REQUEST, input=[message({"unexpected": "private text marker"})])).encode()
        cases = [(duplicate, b""), (invalid_text, b""), (b" " * (MAX_REQUEST_BYTES + 1), b""),
                 (payload, b"Authorization: Bearer client-secret\r\n")]
        for data, header in cases:
            with self.subTest(size=len(data), credentialed=bool(header)):
                record = self.session("record")
                wire = raw_post(record, data, header)
                self.assertNotIn(b"text/event-stream", wire)
                self.assertFalse(record.finish(), rows(record))
                self.assertNotIn("client-secret", record.journal.getvalue())
                summary = rows(record)[-1]
                self.assertEqual(summary["api_budget"]["reserved_attempts"], 0)
                self.assertEqual(summary["outbound_post_attempts"], 0)
        self.provider.assert_not_called()
        self.assertFalse(self.tape.exists())

    def test_initial_git_enrichment_replays_only_with_frozen_clean_head_and_same_controls(self):
        from benchmark_e2e_git_metadata import PROOF, TURN, verified_git_exchanges
        head = "b" * 40
        settings = {"agent_name": "/root", "sandbox": "seccomp", "sandbox_mode": "workspace-write"}
        initial = {**REQUEST, "client_metadata": {TURN: json.dumps(settings)}}
        configured = {**settings, "workspaces": {str(self.root): {"latest_git_commit_hash": head,
                                                                  "has_changes": False}}}
        observed = {**initial, "client_metadata": {TURN: json.dumps(configured)}}
        record = self.session("record")
        self.assertEqual(post(record, initial)[0], 200)
        self.assertTrue(record.finish())
        self.provider.reset_mock()
        for pin, request, want in ((None, observed, 409), (head, observed, 200),
                                   (head, {**observed, "input": [{"role": "user", "content": "different"}]}, 409),
                                   (head, {**observed, "client_metadata": {TURN: json.dumps(
                                       {**configured, "sandbox_mode": "read-only"})}}, 409)):
            replay = self.session("replay")
            replay.initial_git_head = pin
            code, wire = post(replay, request)
            self.assertEqual(code, want)
            if code == 200:
                self.assertTrue(replay.finish())
                self.assertIn(PROOF, rows(replay)[0])
                self.assertEqual(verified_git_exchanges(replay.exchanges, rows(replay), self.root, head, {}), 1)
            else:
                self.assertNotIn(b"response.", wire)
        self.provider.assert_not_called()

    def test_refusal_and_following_frames_are_never_delivered_or_taped(self):
        blocked = frame("response.refusal.delta", delta="private-disposition")
        self.provider.return_value.getresponse.return_value = Response(self.created + blocked + self.done)
        record = self.session("record")
        wire = raw_post(record, json.dumps(REQUEST).encode())
        self.assertIn(self.created, wire)
        self.assertNotIn(b"private-disposition", wire)
        self.assertNotIn(self.done, wire)
        self.assertFalse(record.finish())
        failure, summary = rows(record)
        self.assertEqual(failure["tape_error_category"], "public_api_response_refused")
        self.assertEqual(summary["outbound_post_attempts"], 1)
        self.assertEqual(summary["api_budget"]["settled_attempts"], 1)
        self.assertNotIn("private-disposition", record.journal.getvalue())
        self.provider.return_value.request.assert_called_once()
        self.assertFalse(self.tape.exists())

    def test_qualification_captures_only_fully_matched_receiving_requests(self):
        from benchmark_e2e_patch_capture import PatchCapture
        from test_benchmark_e2e_patch_timing import CALL, body, value
        from test_benchmark_native_fidelity import exchange
        first = {"model": "gpt-6.2-sol", "input": [], "stream": True}
        second = {**first, "input": body(value("0.1"))["input"]}
        tape = [exchange([CALL], prior=first["input"]), exchange([], prior=second["input"])]
        with patch("benchmark_relay.read_tape_with_digest", return_value=(tape, "a" * 64)):
            for enabled, changed in ((True, False), (True, True), (False, False)):
                replay = self.session("replay")
                replay.initial_git_head = "b" * 40
                if enabled:
                    replay.patch_capture = PatchCapture(tape)
                self.assertEqual(post(replay, first)[0], 200)
                received = {**second, "instructions": "modified instruction"} if changed else second
                code, wire = post(replay, received)
                self.assertEqual(code, 409 if changed else 200)
                self.assertEqual("patch_capture_observations" in rows(replay)[-1], enabled and not changed)
                if changed:
                    self.assertNotIn(b"response.", wire)
        self.provider.assert_not_called()

    def test_fixed_trajectory_serves_sealed_frames_only_after_matching_actual_request(self):
        from benchmark_fixed_trajectory import FixedTrajectory
        from replay_tape import frame_bytes
        from test_benchmark_native_fidelity import exchange, shell_call
        call = shell_call("call_example", "ls")
        prefix = "Process exited with code 0\nOutput:\n"
        def body(output):
            return {"model": "gpt-6.2-sol", "stream": True, "input": [
                call, {"type": "function_call_output", "call_id": call["call_id"], "output": output}]}
        first = {"model": "gpt-6.2-sol", "stream": True, "input": []}
        tape = [exchange([call], prior=[]), exchange([], prior=body(prefix + "first")["input"])]
        with patch("benchmark_relay.read_tape_with_digest", return_value=(tape, "a" * 64)):
            for fixed, changed, accepted in ((True, prefix + "second", True), (False, prefix + "second", False),
                                             (True, "approval required", False)):
                replay = self.session("replay")
                if fixed:
                    replay.fixed_trajectory = FixedTrajectory(tape, [0])
                self.assertEqual(post(replay, first)[0], 200)
                status, wire = post(replay, body(changed))
                self.assertEqual(status, 200 if accepted else 409)
                if accepted:
                    self.assertEqual(wire, b"".join(frame for _, frame in frame_bytes(tape[1])))
                    self.assertIn("fixed_trajectory_match", rows(replay)[1])
                    self.assertTrue(replay.finish())
                else:
                    self.assertNotIn(b"response.", wire)
        self.provider.assert_not_called()


if __name__ == "__main__":
    unittest.main()
