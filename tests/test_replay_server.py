"""Exercise the replay endpoint over TCP with a small two-response SSE tape."""
from contextlib import contextmanager
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from threading import Thread
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import replay_server
from replay_record import UpstreamError
from replay_tape import frame_bytes, load_tape, make_exchange, request_signature, write_tape


def request(label):
    return {"model": "test-model", "stream": True, "input": [{"role": "user", "content": label}]}


def event(kind, response_id):
    data = {"type": f"response.{kind}", "response": {"id": response_id}}
    return b"data: " + json.dumps(data, separators=(",", ":")).encode() + b"\n\n"


class ReplayServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.bind(("127.0.0.1", 0))
        except PermissionError as exc:
            raise unittest.SkipTest("loopback TCP unavailable in this sandbox") from exc

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.workspace = self.directory / "workspace"
        self.workspace.mkdir()
        self.journal = self.directory / "journal.jsonl"
        self.requests = [request("first fixture turn"), request("second fixture turn")]
        self.contents = [[event("created", f"resp_{i}"), event("completed", f"resp_{i}")]
                         for i in range(len(self.requests))]

    def launch(self, local_upstream=None, *, existing_tape=None, private_controls=False, record=False):
        tape_path = existing_tape or self.directory / "tape.json"
        ready_path = self.directory / "ready.json"
        mode = "record" if local_upstream or record else "replay"
        if mode == "replay" and existing_tape is None:
            # A paced response gives the client a chance to run between the two events.
            exchanges = [make_exchange(request_signature(body, str(self.workspace)),
                                       [(15_000_000, frames[0]), (115_000_000, frames[1])])
                         for body, frames in zip(self.requests, self.contents)]
            write_tape(tape_path, "intervals", exchanges)
        self.cpu = min(os.sched_getaffinity(0))
        command = [sys.executable, str(ROOT / "scripts/replay_server.py"), "--mode", mode,
                   "--tape", str(tape_path), "--workspace", str(self.workspace), "--ready", str(ready_path),
                   "--journal", str(self.journal), "--workload", "intervals", "--cpu", str(self.cpu)]
        if private_controls:
            command.append("--private-controls")
        if local_upstream is not None:
            command.extend(["--local-upstream", local_upstream])
        self.process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.process.stderr.close)
        self.addCleanup(self.stop)
        deadline = time.monotonic() + 5
        while not ready_path.is_file() and self.process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.01)
        if not ready_path.is_file():
            self.stop()
            self.fail(f"endpoint failed to start: {self.process.stderr.read()}")
        self.base = urlsplit(json.loads(ready_path.read_text())["base_url"])

    def stop(self):
        if self.process.poll() is None:
            self.process.terminate()
        try:
            return self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=5)
            raise

    def post(self, body, extra_headers=None):
        connection = http.client.HTTPConnection(self.base.hostname, self.base.port, timeout=5)
        self.addCleanup(connection.close)
        connection.request("POST", self.base.path + "/responses", body=json.dumps(body),
                           headers={"Content-Type": "application/json", "X-Fixture": "private-header-marker",
                                    **(extra_headers or {})})
        return connection.getresponse()

    def journal_rows(self):
        return [json.loads(line) for line in self.journal.read_text().splitlines()]

    def test_each_request_restarts_its_own_stream_clock(self):
        self.launch()
        for index, body in enumerate(self.requests):
            if index:
                # Per-session or process-start scheduling would emit the entire second response at once.
                time.sleep(0.13)
            started = time.monotonic()
            response = self.post(body)
            self.assertEqual(response.status, 200)
            self.assertTrue(response.getheader("Content-Type").startswith("text/event-stream"))
            self.assertEqual(response.readline() + response.readline(), self.contents[index][0])
            first_arrival = time.monotonic()
            self.assertEqual(response.read(), self.contents[index][1])
            finished = time.monotonic()
            self.assertGreaterEqual(finished - started, 0.10)
            self.assertGreaterEqual(finished - first_arrival, 0.03)
        self.assertEqual(self.stop(), 0)
        rows = self.journal_rows()
        self.assertTrue(rows[-1]["ok"])
        self.assertEqual(rows[-1]["requests"], 2)
        self.assertEqual(rows[-1]["cpu_affinity"], [self.cpu])
        delivered = [row for row in rows if row["type"] == "exchange"]
        self.assertEqual(len(delivered), 2)
        self.assertTrue(all("local_tools" not in row for row in delivered))
        self.assertFalse(any(row["type"] == "local_tool_results" for row in rows))
        self.assertGreater(delivered[1]["request_ns"], delivered[0]["request_ns"])
        for row in delivered:
            self.assertEqual([frame["target_ns"] for frame in row["frames"]], [15_000_000, 115_000_000])
            for frame in row["frames"]:
                self.assertGreaterEqual(frame["actual_ns"], frame["target_ns"])

    def test_wrong_turn_fails_closed_and_journal_omits_request_text(self):
        self.launch()
        for bad in (self.requests[1], request("private-unexpected-request-marker"), self.requests[0]):
            response = self.post(bad)
            self.assertEqual(response.status, 409)
            self.assertNotIn(b"response.completed", response.read())
        self.assertNotEqual(self.stop(), 0)
        journal = self.journal.read_text()
        self.assertNotIn("private-header-marker", journal)
        self.assertNotIn("private-unexpected-request-marker", journal)
        self.assertNotIn("second fixture turn", journal)
        rows = self.journal_rows()
        self.assertFalse(rows[-1]["ok"])
        self.assertFalse(any(row["type"] == "exchange" for row in rows))

    def test_replay_rejects_auth_on_matching_request_without_consuming_the_tape(self):
        self.launch()
        response = self.post(self.requests[0], {"cHaTgPt-AcCoUnT-iD": "private-account-marker"})
        self.assertEqual(response.status, 400)
        self.assertNotIn(b"private-account-marker", response.read())
        followup = self.post(self.requests[0])
        self.assertEqual(followup.status, 409)
        followup.read()
        self.assertNotEqual(self.stop(), 0)
        rows = self.journal_rows()
        self.assertEqual(rows[-1]["requests"], 0)
        self.assertEqual([r["reason"] for r in rows if r["type"] == "divergence"], ["unexpected_auth_headers"])
        self.assertFalse(any(r["type"] == "exchange" for r in rows))
        self.assertNotIn("private-account-marker", self.journal.read_text())

    def record_turn(self, directory, upstream, expect_incomplete=False, private_controls=False, captured_headers=None):
        tape_path = directory / "recording.json"
        journal_path = directory / "recording.jsonl"
        args = SimpleNamespace(mode="record", workspace=self.workspace, workload="intervals", tape=tape_path,
                               private_controls=private_controls)
        with journal_path.open("x", encoding="utf-8") as journal:
            session = replay_server.Session(args, journal)
            with HTTPServer(("127.0.0.1", 0), replay_server.Handler) as server:
                server.timeout = 2
                server.endpoint = "/session/v1/responses"
                server.session = session
                self.base = urlsplit(f"http://127.0.0.1:{server.server_port}/session/v1")
                with patch.object(replay_server, "upstream_response", upstream):
                    serving = Thread(target=server.handle_request, daemon=True)
                    serving.start()
                    response = self.post(self.requests[0])
                    status = response.status
                    if captured_headers is not None:
                        captured_headers.update(dict(response.getheaders()))
                    if expect_incomplete:
                        with self.assertRaises(http.client.IncompleteRead) as error:
                            response.read()
                        data = error.exception.partial
                    else:
                        data = response.read()
                    serving.join(timeout=5)
                    self.assertFalse(serving.is_alive(), "the recording request did not finish")
            ok = session.finish()
        rows = [json.loads(line) for line in journal_path.read_text().splitlines()]
        return tape_path, rows, status, data, ok

    def test_recorded_frames_match_delivery_and_private_fields_stay_out_of_tape(self):
        seen = []
        public_event = self.contents[0][0]
        private_response = {"type": "response.completed", "response": {"id": "resp_0",
                            "instructions": "private-instructions-marker",
                            "output": [{"type": "message", "content": [{"type": "output_text", "text": "done"}]}]}}
        wire_event = b"data: " + json.dumps(private_response).encode() + b"\n\n"

        @contextmanager
        def upstream(body, headers, media, *, private_controls):
            media.update(upstream_media_family="missing", post_attempted=True)
            seen.append((json.loads(body), headers.get("X-Fixture")))
            yield iter([public_event, wire_event])

        path, rows, status, data, ok = self.record_turn(self.directory, upstream)
        self.assertTrue(ok)
        self.assertEqual(status, 200)
        self.assertEqual(data, public_event + wire_event)
        self.assertEqual(seen, [(self.requests[0], "private-header-marker")])
        self.assertTrue(rows[-1]["ok"])
        self.assertEqual(rows[-1]["requests"], 1)
        self.assertEqual(rows[0].get("upstream_media_family"), "missing")
        self.assertEqual(rows[-1]["outbound_post_attempts"], 1)
        self.assertNotIn("local_tools", rows[0])
        self.assertFalse(any(row["type"] == "local_tool_results" for row in rows))
        exchange, = load_tape(path)["exchanges"]
        self.assertEqual(exchange["request"], request_signature(self.requests[0], str(self.workspace), hosted=True))
        archived = list(frame_bytes(exchange))
        self.assertEqual(len(archived), 2)
        self.assertEqual(archived[0][1], public_event)
        completion = json.loads(archived[1][1].split(b"data: ", 1)[1])
        self.assertEqual(completion["response"]["output"], private_response["response"]["output"])
        self.assertNotIn("instructions", completion["response"])
        timings = rows[0]["frames"]
        self.assertEqual(exchange["response_sha256"], hashlib.sha256(b"".join(frame for _, frame in archived)).hexdigest())
        for (offset, frame), timing in zip(archived, timings, strict=True):
            self.assertEqual(timing["target_ns"], offset)
            self.assertGreaterEqual(timing["actual_ns"], offset)
            self.assertEqual(timing["sha256"], hashlib.sha256(frame).hexdigest())
        self.assertEqual(timings[1]["wire_sha256"], hashlib.sha256(wire_event).hexdigest())
        for marker in ("private-instructions-marker", "private-header-marker", "first fixture turn"):
            self.assertNotIn(marker, path.read_text() + json.dumps(rows))

    def test_post_delivery_tape_failure_discloses_only_reviewed_categories(self):
        events = [{"type": "response.created", "response": {"id": "resp_01"}},
                  {"type": "unknown-private-label", "value": "private-stream-value"},
                  {"type": "response.completed", "response": {"id": "resp_01", "output": []}}]
        wire = [b"data: " + json.dumps(event).encode() + b"\n\n" for event in events]

        @contextmanager
        def upstream(body, headers, media, *, private_controls):
            media.update(upstream_media_family="octet_stream", post_attempted=True)
            yield iter(wire)

        for message, category in (("unsupported provider control metadata", "unsupported_provider_control_metadata"),
                                  ("unexpected raw private-exception-value", "other_tape_error")):
            with tempfile.TemporaryDirectory() as tmp, patch.object(
                    replay_server, "make_exchange", side_effect=replay_server.TapeError(message)):
                path, rows, status, data, ok = self.record_turn(Path(tmp), upstream, expect_incomplete=True)
                self.assertFalse(ok)
                self.assertFalse(path.exists())
                self.assertEqual((status, data), (200, b"".join(wire)))
                diagnostic, summary = rows
                self.assertEqual(diagnostic["tape_error_category"], category)
                self.assertEqual(diagnostic["upstream_media_family"], "octet_stream")
                self.assertEqual(diagnostic["delivered_frame_count"], 3)
                self.assertEqual(diagnostic["delivered_events"], {
                    "response.created": 1, "other_event": 1, "response.completed": 1})
                self.assertEqual(summary["requests"], 0)
                self.assertEqual(diagnostic["outbound_post_attempts"], 1)
                self.assertEqual(summary["outbound_post_attempts"], 1)
                self.assertNotIn("private-", json.dumps(rows))

    def test_final_tape_error_keeps_safe_summary_after_successful_exchange(self):
        @contextmanager
        def upstream(body, headers, media, *, private_controls):
            media.update(upstream_media_family="event_stream", post_attempted=True)
            yield iter(self.contents[0])
        with patch.object(replay_server, "write_tape", side_effect=replay_server.TapeError("tape exceeds size limit")):
            path, rows, _, _, ok = self.record_turn(self.directory, upstream)
        self.assertFalse(ok)
        self.assertFalse(path.exists())
        self.assertEqual(rows[-2]["reason"], "final_tape_invalid")
        self.assertEqual(rows[-2]["tape_error_category"], "tape_exceeds_size_limit")
        self.assertEqual(rows[-1]["requests"], 1)
        self.assertEqual(rows[-1]["outbound_post_attempts"], 1)

    def test_private_record_and_replay_preserve_only_supported_presentation(self):
        metadata = b'data: {"type":"response.metadata","metadata":{"openai_chatgpt_moderation_metadata":{"presentation":"inline"}}}\n\n'
        frames = [self.contents[0][0], metadata, self.contents[0][1]]
        @contextmanager
        def upstream(body, headers, media, *, private_controls):
            self.assertTrue(private_controls)
            media.update(upstream_media_family="event_stream", post_attempted=True,
                         http_safety_treatment={"enabled_header_present": True, "faster_model": "fixture-fast-model"})
            yield iter(frames)

        captured = {}
        path, journal, status, live_bytes, ok = self.record_turn(
            self.directory, upstream, private_controls=True, captured_headers=captured)
        self.assertEqual(captured["x-codex-safety-buffering-enabled"], "true")
        self.assertEqual(captured["x-codex-safety-buffering-faster-model"], "fixture-fast-model")
        self.assertTrue(ok)
        self.assertEqual(status, 200)
        self.assertEqual(live_bytes, b"".join(frames))
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(load_tape(path, private_controls=True)["version"], 2)
        with self.assertRaises(replay_server.TapeError):
            load_tape(path)
        self.launch(existing_tape=path, private_controls=True)
        response = self.post(self.requests[0])
        self.assertEqual((response.status, response.read()), (200, live_bytes))
        for name in ("x-codex-safety-buffering-enabled", "x-codex-safety-buffering-faster-model"):
            self.assertEqual(response.getheader(name), captured[name])
        self.assertEqual(self.stop(), 0)
        self.assertIs(self.journal_rows()[0]["private_controls"], True)
        self.assertEqual(journal[0]["http_safety_treatment_sha256"],
                         self.journal_rows()[1]["http_safety_treatment_sha256"])
        self.assertNotIn("fixture-fast-model", json.dumps(journal + self.journal_rows()))

    def test_explicitly_empty_faster_model_survives_public_record_and_replay(self):
        @contextmanager
        def upstream(body, headers, media, *, private_controls):
            self.assertFalse(private_controls)
            media.update(http_safety_treatment={"enabled_header_present": False, "faster_model": ""})
            yield iter(self.contents[0])

        captured = {}
        path, journal, _, live_bytes, ok = self.record_turn(
            self.directory, upstream, captured_headers=captured)
        self.assertTrue(ok)
        self.assertNotIn("x-codex-safety-buffering-enabled", captured)
        self.assertEqual(captured["x-codex-safety-buffering-faster-model"], "")
        self.assertEqual(load_tape(path)["version"], 1)
        self.launch(existing_tape=path)
        response = self.post(self.requests[0])
        self.assertIsNone(response.getheader("x-codex-safety-buffering-enabled"))
        self.assertEqual(response.getheader("x-codex-safety-buffering-faster-model"), "")
        self.assertEqual(response.read(), live_bytes)
        self.assertEqual(self.stop(), 0)
        self.assertEqual(journal[0]["http_safety_treatment_sha256"],
                         self.journal_rows()[1]["http_safety_treatment_sha256"])

    def test_projected_private_envelope_binds_exact_moderation_value(self):
        from replay_private_controls import moderation_frame_digest
        note = {"type": "response.metadata", "metadata": {"openai_chatgpt_moderation_metadata": {
                "presentation": "inline"}}, "headers": {"x-unrelated": "fixture-routing-marker"}}
        wire = b"data: " + json.dumps(note).encode() + b"\n\n"
        @contextmanager
        def upstream(body, headers, media, *, private_controls):
            media.update(upstream_media_family="event_stream", post_attempted=True)
            yield iter([self.contents[0][0], wire, self.contents[0][1]])

        path, journal, _, live_bytes, ok = self.record_turn(self.directory, upstream, private_controls=True)
        self.assertTrue(ok)
        self.assertIn(wire, live_bytes)
        exchange = load_tape(path, private_controls=True)["exchanges"][0]
        _, stored = list(frame_bytes(exchange))[1]
        self.assertNotIn(b"fixture-routing-marker", stored)
        self.assertNotEqual(stored, wire)
        self.assertEqual(moderation_frame_digest(wire), moderation_frame_digest(stored))
        self.assertEqual(journal[0]["frames"][1]["private_moderation_sha256"], moderation_frame_digest(wire))
        self.assertNotIn("fixture-routing-marker", json.dumps(journal))

    def test_private_record_startup_is_marked_and_local_combination_is_rejected(self):
        self.launch(record=True, private_controls=True)
        self.stop()  # Do not submit any request to the recording endpoint.
        start = self.journal_rows()[0]
        self.assertEqual((start["mode"], start["private_controls"]), ("record", True))
        with self.assertRaisesRegex(ValueError, "cannot be combined"):
            replay_server.Session(SimpleNamespace(mode="record", private_controls=True,
                                  tape=self.directory / "unused-tape.json",
                                  local_upstream="http://127.0.0.1:8000/v1/responses"), None)

    def test_recording_errors_keep_only_reviewed_diagnostics(self):
        treatment_error = "upstream_unsupported_http_safety_treatment"
        for error, expected_reason in ((UpstreamError("upstream_http_403", status=403), "upstream_http_403"),
                                       (UpstreamError("upstream_unrecognized_sse", 200, "octet_stream"), "upstream_unrecognized_sse"),
                                       (UpstreamError(treatment_error, 200, "event_stream",
                                                      treatment_issue="unsafe_or_unrepresentable"), treatment_error),
                                       (UpstreamError(treatment_error, 200, "event_stream",
                                                      treatment_issue="private_marker"), treatment_error),
                                       (UpstreamError("upstream_unreviewed_private_marker", 9999, "private_marker"), None),
                                       (ValueError("sensitive request payload"), None)):
            with self.subTest(error=type(error).__name__), tempfile.TemporaryDirectory() as temporary:
                def upstream(body, headers, media, *, private_controls):
                    raise error

                path, rows, status, data, ok = self.record_turn(Path(temporary), upstream)
                self.assertFalse(ok)
                self.assertFalse(path.exists())
                self.assertEqual(status, 502)
                self.assertEqual(rows[0]["reason"], "stream_error")
                self.assertEqual(rows[0].get("upstream_reason"), expected_reason)
                expected_issue = "unsafe_or_unrepresentable" if (
                    getattr(error, "treatment_issue", None) == "unsafe_or_unrepresentable") else None
                self.assertEqual(rows[0].get("treatment_issue"), expected_issue)
                if expected_reason == "upstream_unrecognized_sse":
                    self.assertEqual(rows[0]["upstream_media_family"], "octet_stream")
                    self.assertEqual(rows[0]["upstream_status"], 200)
                retained = json.dumps(rows) + data.decode()
                for marker in ("private_marker", "sensitive request payload", "private-header-marker"):
                    self.assertNotIn(marker, retained)
                self.assertFalse(rows[-1]["ok"])

    def test_records_from_a_local_http_provider_and_replay_disallows_an_upstream(self):
        seen = []
        tool = {"type": "function_call", "name": "exec_command", "namespace": "functions",
                "call_id": "diag-call-1", "arguments": json.dumps({"cmd": "pwd"})}
        completed = {"type": "response.completed", "response": {"id": "resp_0", "output": [tool]}}
        stream = self.contents[0][0] + b"data: " + json.dumps(completed).encode() + b"\n\n"

        streams = [stream, b"".join(self.contents[1])]
        followup = {**self.requests[1], "input": [tool, {"type": "function_call_output", "call_id": "diag-call-1",
                    "output": "Wall time: 0.1 seconds\nProcess exited with code 0\nOutput:\nprivate-result-body"}]}
        bodies = [self.requests[0], followup]

        class Provider(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                response_stream = streams[len(seen)]
                seen.append((self.path, body, {key.lower(): value for key, value in self.headers.items()}))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(response_stream)))
                self.end_headers()
                self.wfile.write(response_stream)

            def log_message(self, *unused):
                pass

        with HTTPServer(("127.0.0.1", 0), Provider) as provider:
            url = f"http://127.0.0.1:{provider.server_port}/v1/responses"
            self.launch(local_upstream=url)
            serve = Thread(target=provider.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
            serve.start()
            try:
                for request_body, expected_stream in zip(bodies, streams):
                    response = self.post(request_body)
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.read(), expected_stream)
            finally:
                provider.shutdown()
                serve.join(timeout=3)
        self.assertEqual(self.stop(), 0)
        self.assertEqual([body for _, body, _ in seen], bodies)
        for path, _, headers in seen:
            self.assertEqual(path, "/v1/responses")
            for key in ("authorization", "chatgpt-account-id", "cookie", "x-fixture"):
                self.assertNotIn(key, headers)
        tape = self.directory / "tape.json"
        recorded = load_tape(tape)["exchanges"]
        self.assertEqual([b"".join(data for _, data in frame_bytes(ex)) for ex in recorded], streams)
        rows = self.journal_rows()
        self.assertTrue(rows[-1]["ok"])
        exchanges = [row for row in rows if row["type"] == "exchange"]
        diagnostic, = exchanges[0]["local_tools"]
        self.assertEqual(diagnostic["name"], "exec_command")
        self.assertEqual(diagnostic["cmd_sha256"], hashlib.sha256(b"pwd").hexdigest())
        result, = [row for row in rows if row["type"] == "local_tool_results"]
        self.assertEqual(result["results"], ["command_succeeded"])
        self.assertNotIn("private-result-body", self.journal.read_text())
        self.assertNotIn("diag-call-1", self.journal.read_text())

        ready = self.directory / "unexpected-ready.json"
        rejected = subprocess.run(
            [sys.executable, str(ROOT / "scripts/replay_server.py"), "--mode", "replay",
             "--tape", str(tape), "--workload", "intervals", "--ready", str(ready),
             "--journal", str(self.directory / "optional-upstream.jsonl"), "--local-upstream", url],
            capture_output=True, text=True, timeout=3)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertFalse(ready.exists())

    def test_local_recording_rejects_client_credentials_without_contacting_provider(self):
        # An idle listener makes an attempted upstream connection observable even if
        # the recorder connects and then immediately drops it.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            listener.setblocking(False)
            url = f"http://127.0.0.1:{listener.getsockname()[1]}/v1/responses"
            self.launch(local_upstream=url)
            response = self.post(self.requests[0], {"Authorization": "Bearer fixture-private-auth-marker"})
            self.assertGreaterEqual(response.status, 400)
            self.assertNotIn(b"fixture-private-auth-marker", response.read())
            with self.assertRaises(BlockingIOError):
                listener.accept()
        self.assertNotEqual(self.stop(), 0)
        self.assertNotIn("fixture-private-auth-marker", self.journal.read_text())
        self.assertFalse((self.directory / "tape.json").exists())

    def test_early_shutdown_reports_missing_exchanges(self):
        self.launch()
        response = self.post(self.requests[0])
        self.assertEqual(response.status, 200)
        response.read()
        self.assertNotEqual(self.stop(), 0)
        summary = self.journal_rows()[-1]
        self.assertFalse(summary["ok"])
        self.assertEqual(summary["requests"], 1)
        self.assertEqual(summary["expected"], 2)


if __name__ == "__main__":
    unittest.main()
