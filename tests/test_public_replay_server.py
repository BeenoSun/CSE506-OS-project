"""The public Responses pilot reserves spend before sending anonymous native requests."""
from contextlib import contextmanager
from email.message import Message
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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import replay_server
from replay_private_controls import item_metadata_frame_digest
from replay_tape import validate_public_api_event


MODEL = "gpt-5.4-mini"
RETURNED = "gpt-5.4-mini-2026-03-17"
FIXTURE_KEY = "sk-proj-" + "synthetic-not-an-api-key" * 2


def key_pipe():
    reader, writer = os.pipe()
    with os.fdopen(writer, "wb") as out:
        out.write((FIXTURE_KEY + "\n").encode())
    return reader


def native_request(**changes):
    return {"input": [{"type": "message", "role": "user", "content": "public fixture"}],
            "model": MODEL, "stream": True, "max_output_tokens": 100, **changes}


def event(kind, response):
    return b"data: " + json.dumps({"type": kind, "response": response}).encode() + b"\n\n"


def receipt(model=RETURNED):
    return {"model": model, "service_tier": "default",
            "usage": {"input_tokens": 120, "input_tokens_details": {"cached_tokens": 8},
                      "output_tokens": 12, "output_tokens_details": {"reasoning_tokens": 0}, "total_tokens": 132}}


class PublicReplayServerTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        # Tripwires apply even if the provider's implementation changes.
        for channel in ("socket.create_connection", "socket.socket.connect"):
            guard = patch(channel, side_effect=AssertionError("external I/O in offline test"))
            guard.start()
            self.addCleanup(guard.stop)
        self.journal = self.root / "journal.jsonl"
        self.log = self.journal.open("w")
        self.addCleanup(self.log.close)
        self.ledger = self.root / "budget.jsonl"
        self.ledger_fd = os.open(self.ledger, os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_EXCL, 0o600)
        self.addCleanup(os.close, self.ledger_fd)

    def args(self, **changes):
        return SimpleNamespace(**{"mode": "record", "public_api": True, "api_key_fd": None,
                                  "api_model": MODEL, "api_budget_ledger_fd": self.ledger_fd,
                                  "max_requests": 2, "workspace": self.root, "workload": "intervals",
                                  "private_controls": True, "local_upstream": None,
                                  "tape": self.root / "tape.json", **changes})

    def open_session(self, **changes):
        return replay_server.Session(self.args(api_key_fd=key_pipe(), **changes), self.log)

    def post(self, session, request=None, headers=None):
        payload = json.dumps(request or native_request()).encode()
        handler = replay_server.Handler.__new__(replay_server.Handler)
        handler.server = SimpleNamespace(endpoint="/session/responses", session=session)
        handler.path = handler.server.endpoint
        handler.requestline = "POST /session/responses HTTP/1.1"
        handler.request_version = "HTTP/1.1"
        handler.command = "POST"
        handler.headers = Message()
        handler.headers["Content-Length"] = str(len(payload))
        for name, value in (headers or {}).items():
            handler.headers[name] = value
        handler.rfile = io.BytesIO(payload)
        handler.wfile = io.BytesIO()
        handler.do_POST()
        return handler

    def journal_rows(self):
        return [json.loads(line) for line in self.journal.read_text().splitlines()]

    def test_public_recording_rejects_client_auth_before_read_and_before_reservation(self):
        session = self.open_session()
        with patch.object(replay_server, "upstream_api_response") as upstream:
            handler = self.post(session, headers={"Authorization": "Bearer private-client-header"})
        upstream.assert_not_called()
        self.assertEqual(handler.rfile.tell(), 0)
        self.assertIn(b"400", handler.wfile.getvalue().splitlines()[0])
        self.assertFalse(session.finish())
        self.assertNotIn("private-client-header", self.journal.read_text())
        self.assertNotIn(FIXTURE_KEY, self.journal.read_text())

    def test_offline_and_other_recording_modes_cannot_take_the_api_key(self):
        alternatives = ({"mode": "replay"}, {"mode": "replay", "public_api": False},
                        {"local_upstream": "http://127.0.0.1:10001/v1/responses"}, {"public_api": False})
        for options in alternatives:
            with self.subTest(options=options), os.fdopen(key_pipe(), "rb") as source:
                with self.assertRaises(ValueError):
                    replay_server.Session(self.args(api_key_fd=source.fileno(), **options), self.log)
                self.assertEqual(source.read().strip().decode(), FIXTURE_KEY)
        self.assertFalse((self.root / "tape.json").exists())

    def test_public_recording_requires_a_model_limit_and_ledger(self):
        for field in ("api_model", "max_requests", "api_budget_ledger_fd"):
            with self.subTest(field=field), os.fdopen(key_pipe(), "rb") as source:
                with self.assertRaises((TypeError, ValueError, RuntimeError)):
                    replay_server.Session(self.args(api_key_fd=source.fileno(), **{field: None}), self.log)
                self.assertEqual(source.read().strip().decode(), FIXTURE_KEY)

    def fake_api(self, observed, *, returned_model=RETURNED, fail_after_post=False, reject_completion=False):
        @contextmanager
        def provider(body, headers, key, observation, *, private_controls=False):
            # Record the on-disk reservation visible at the moment the transport is invoked.
            observed.append((json.loads(body), key == FIXTURE_KEY, self.ledger.read_text()))
            observation["post_attempted"] = True
            observation["upstream_media_family"] = "event_stream"
            if fail_after_post:
                raise TimeoutError("synthetic private transport failure")
            envelope = {"id": "resp_public_fixture", "status": "completed", "output": [], **receipt(returned_model)}
            def frames():
                yield event("response.created", {"id": envelope["id"], "status": "in_progress", "model": returned_model, "output": []})
                observation["api_response_receipt"] = receipt(returned_model)
                if reject_completion:
                    raise replay_server.TapeError("unsupported provider control metadata")
                yield event("response.completed", envelope)
            yield frames()
        return provider

    def test_public_post_is_reserved_and_the_effective_output_cap_reaches_transport(self):
        session = self.open_session()
        seen = []
        with patch.object(replay_server, "upstream_api_response", self.fake_api(seen)):
            self.post(session, native_request(max_output_tokens=99999))
        self.assertTrue(session.finish(), self.journal_rows())
        (outbound, key_matches, predispatch), = seen
        self.assertTrue(key_matches)
        self.assertIs(outbound["store"], False)
        self.assertEqual(outbound["service_tier"], "default")
        self.assertEqual(outbound["model"], MODEL)
        self.assertEqual(outbound["max_output_tokens"], 4096)
        self.assertTrue(predispatch.strip())
        self.assertNotEqual(predispatch, self.ledger.read_text())
        exchange, = [row for row in self.journal_rows() if row["type"] == "exchange"]
        self.assertEqual(exchange["api_usage"]["cost_nanousd"], 138600)
        self.assertEqual(exchange["api_usage"]["model"], RETURNED)
        summary = self.journal_rows()[-1]["api_budget"]
        self.assertEqual(summary["known_cost_nanousd"], 138600)
        self.assertEqual(summary["unsettled_attempts"], 0)
        self.assertNotIn(FIXTURE_KEY, self.ledger.read_text() + self.journal.read_text())
        self.assertNotIn(FIXTURE_KEY, (self.root / "tape.json").read_text())

    def test_received_usage_survives_failure_to_export_an_otherwise_complete_stream(self):
        session = self.open_session()
        seen = []
        with patch.object(replay_server, "upstream_api_response", self.fake_api(seen)), \
                patch.object(replay_server, "make_exchange", side_effect=replay_server.TapeError("invalid exchange")):
            self.post(session)
        self.assertFalse(session.finish())
        self.assertFalse((self.root / "tape.json").exists())
        self.assertEqual(len(seen), 1)
        self.assertTrue(seen[0][2].strip())
        self.assertNotEqual(seen[0][2], self.ledger.read_text())
        divergence, = [row for row in self.journal_rows() if row["type"] == "divergence"]
        self.assertEqual(divergence["api_usage"]["cost_nanousd"], 138600)
        self.assertEqual(self.journal_rows()[-1]["outbound_post_attempts"], 1)

    def test_settlement_write_failure_preserves_observed_usage_and_full_reservation(self):
        session = self.open_session()
        seen = []
        with patch.object(replay_server, "upstream_api_response", self.fake_api(seen)), \
                patch.object(session.api_budget, "complete", side_effect=OSError("private-ledger-location")) as settle:
            self.post(session)
        settle.assert_called_once()
        self.assertFalse(session.finish())
        self.assertFalse((self.root / "tape.json").exists())
        rows = self.journal_rows()
        self.assertFalse(any(row["type"] == "exchange" for row in rows))
        divergence, = [row for row in rows if row["type"] == "divergence"]
        observed = divergence["api_observed_usage"]
        self.assertEqual((observed["model"], observed["input_tokens"], observed["cached_input_tokens"],
                          observed["output_tokens"], observed["reasoning_tokens"], observed["total_tokens"]),
                         (RETURNED, 120, 8, 12, 0, 132))
        self.assertNotIn("api_usage", divergence)
        self.assertNotIn("private-ledger-location", self.journal.read_text())
        self.assertEqual(self.ledger.read_text(), seen[0][2])
        budget = rows[-1]["api_budget"]
        self.assertEqual((budget["known_cost_nanousd"], budget["unsettled_attempts"]), (0, 1))
        self.assertEqual(budget["upper_cost_nanousd"], 318432000)
        self.assertEqual(budget["ledger_upper_cost_nanousd"], budget["upper_cost_nanousd"])

    def schema_error(self, invalid_event=None):
        if invalid_event is None:
            unknown = {"private-fixture-property": {"private-object-key": "private fixture contents"}}
            envelope = {"id": "resp_fixture", "status": "in_progress", "output": [], **unknown}
            invalid_event = {"type": "response.created", "response": envelope}
        with self.assertRaises(replay_server.TapeError) as raised:
            validate_public_api_event(invalid_event)
        self.assertIsInstance(raised.exception.api_schema_shape, dict)
        return raised.exception

    def test_shape_diagnostic_is_confined_to_the_private_public_api_failure_journal(self):
        self.journal.chmod(0o600)
        error = self.schema_error()
        session = self.open_session()
        with patch.object(replay_server, "upstream_api_response", side_effect=error):
            handler = self.post(session)
        self.assertFalse(session.finish())
        divergence, = [row for row in self.journal_rows() if row["type"] == "divergence"]
        shape = divergence["api_schema_shape"]
        self.assertEqual(shape, error.api_schema_shape)
        self.assertEqual(shape["event"], "response.created")
        self.assertEqual(shape["layer"], "response")
        for value in ("private-fixture-property", "private-object-key", "private fixture contents", "resp_fixture"):
            self.assertNotIn(value, self.journal.read_text())
        self.assertNotIn("api_schema_shape", self.ledger.read_text())
        self.assertNotIn(b"api_schema_shape", handler.wfile.getvalue())
        self.assertNotIn("api_schema_shape", self.journal_rows()[-1])
        self.assertFalse((self.root / "tape.json").exists())

    def test_private_journal_classifies_invalid_tool_arguments_and_unknown_events(self):
        self.journal.chmod(0o600)
        tool = {"type": "function_call", "name": "private-fixture-tool-name",
                "call_id": "private-fixture-call-id", "arguments": {"private-argument-key": "private argument text"}}
        unknown = {"type": "unknown-provider-fixture-event", "private-event-key": "private event value"}
        for rejected, expected in (
                ({"type": "response.output_item.done", "output_index": 0, "item": tool},
                 ("response.output_item.done", "item", "field_value", "function_call", "unspecified")),
                (unknown, ("unknown", "event", "event_kind", "unspecified", "unspecified"))):
            with self.subTest(check=expected[2]):
                error = self.schema_error(rejected)
                session = self.open_session()
                with patch.object(replay_server, "upstream_api_response", side_effect=error):
                    handler = self.post(session)
                self.assertFalse(session.finish())
                failure = [row for row in self.journal_rows() if row["type"] == "divergence"][-1]
                shape = failure["api_schema_shape"]
                self.assertEqual(tuple(shape[k] for k in ("event", "layer", "check", "item_type", "part_type")), expected)
                self.assertEqual(shape, error.api_schema_shape)
                if expected[2] == "field_value":
                    self.assertEqual(shape["fields"], ["arguments"])
                    self.assertEqual(shape["value_kinds"], ["object"])
                self.assertNotIn(b"api_schema_shape", handler.wfile.getvalue())
        retained = self.journal.read_text()
        for private in ("private-fixture-tool-name", "private-fixture-call-id", "private-argument-key",
                        "private argument text", "unknown-provider-fixture-event", "private-event-key",
                        "private event value"):
            self.assertNotIn(private, retained)
        self.assertNotIn("api_schema_shape", self.ledger.read_text())
        self.assertFalse((self.root / "tape.json").exists())

    def test_another_reviewed_reason_and_a_tape_error_subclass_cannot_borrow_a_valid_shape(self):
        self.journal.chmod(0o600)
        wrong_item = {"type": "function_call", "arguments": {"private key": "private value"}}
        original = self.schema_error({"type": "response.output_item.done", "output_index": 0, "item": wrong_item})
        class OtherTapeError(replay_server.TapeError):
            pass
        for alternate in (replay_server.TapeError("unsupported public API response fields"),
                          OtherTapeError(str(original))):
            with self.subTest(error_type=type(alternate).__name__):
                alternate.api_schema_shape = original.api_schema_shape
                session = self.open_session()
                with patch.object(replay_server, "upstream_api_response", side_effect=alternate):
                    self.post(session)
                self.assertFalse(session.finish())
                if type(alternate) is OtherTapeError:
                    failure = [row for row in self.journal_rows() if row["type"] == "divergence"][-1]
                    self.assertEqual(failure["error_type"], "other_error")
        self.assertNotIn("OtherTapeError", self.journal.read_text())
        self.assertNotIn("api_schema_shape", self.journal.read_text())

    def test_unreviewed_shapes_or_unrelated_error_reasons_are_never_retained(self):
        self.journal.chmod(0o600)
        valid = self.schema_error()
        poison = "private-unreviewed-marker"
        cases = ((str(valid), {**valid.api_schema_shape, "extra": poison}),
                 (str(valid), {**valid.api_schema_shape, "event": poison}),
                 (str(valid), {**valid.api_schema_shape, "check": poison}),
                 (str(valid), {**valid.api_schema_shape, "check": "event_kind"}),
                 (str(valid), {**valid.api_schema_shape, "item_type": "function_call"}),
                 (str(valid), {**valid.api_schema_shape, "item_type": poison}),
                 (str(valid), {**valid.api_schema_shape, "part_type": poison}),
                 (str(valid), {**valid.api_schema_shape, "fields": [poison], "value_kinds": ["string"]}),
                 (str(valid), {**valid.api_schema_shape, "fields": ["arguments"], "value_kinds": [poison]}),
                 (str(valid), {**valid.api_schema_shape, "other_field_count": 1000000}),
                 (str(valid), {"fields": [poison] * 200}),
                 ("private-unreviewed-error", valid.api_schema_shape))
        for index, (reason, shape) in enumerate(cases):
            with self.subTest(case=index):
                error = replay_server.TapeError(reason)
                error.api_schema_shape = shape
                session = self.open_session()
                with patch.object(replay_server, "upstream_api_response", side_effect=error) as provider:
                    self.post(session)
                provider.assert_called_once()
                self.assertFalse(session.finish())
                failure = [row for row in self.journal_rows() if row["type"] == "divergence"][-1]
                self.assertNotIn("api_schema_shape", failure)
                self.assertNotIn(poison, self.journal.read_text())
                self.assertNotIn("private-unreviewed-error", self.journal.read_text())

    def test_malformed_nested_shape_values_fail_closed_without_losing_diagnostic(self):
        self.journal.chmod(0o600)
        error = self.schema_error()
        error.api_schema_shape.update(fields=["model"], value_kinds=[{"private-key": ["private nested value"]}])
        session = self.open_session()
        with patch.object(replay_server, "upstream_api_response", side_effect=error):
            self.post(session)
        self.assertFalse(session.finish())
        failure, = [row for row in self.journal_rows() if row["type"] == "divergence"]
        self.assertNotIn("api_schema_shape", failure)
        self.assertNotIn("private nested value", self.journal.read_text())

    def test_permissive_or_redirected_journal_cannot_receive_schema_shape(self):
        error = self.schema_error()
        for insecure in ("journal-mode", "parent-mode", "hardlink", "replaced", "symlink"):
            with self.subTest(insecure=insecure):
                self.root.chmod(0o755 if insecure == "parent-mode" else 0o700)
                self.journal.chmod(0o644 if insecure == "journal-mode" else 0o600)
                actual = self.journal
                if insecure == "hardlink":
                    os.link(self.journal, self.root / "alias")
                elif insecure in ("symlink", "replaced"):
                    actual = self.root / "same-open-file"
                    self.journal.rename(actual)
                    if insecure == "symlink":
                        self.journal.symlink_to(actual)
                    else:
                        self.journal.touch(mode=0o600)
                session = self.open_session()
                with patch.object(replay_server, "upstream_api_response", side_effect=error):
                    self.post(session)
                self.assertFalse(session.finish())
                self.assertNotIn("api_schema_shape", actual.read_text())
                if insecure == "hardlink":
                    (self.root / "alias").unlink()
                elif actual != self.journal:
                    self.journal.unlink()
                    actual.rename(self.journal)

    def test_legacy_local_and_offline_transports_cannot_publish_public_schema_shape(self):
        self.journal.chmod(0o600)
        error = self.schema_error()
        def other_args(**changes):
            return self.args(public_api=False, api_model=None, api_key_fd=None, api_budget_ledger_fd=None,
                             **changes)
        for provider, opts in (("upstream_response", {"private_controls": True}),
                               ("upstream_local_response", {"private_controls": False,
                                "local_upstream": "http://127.0.0.1:31738/v1/responses"})):
            with self.subTest(provider=provider):
                session = replay_server.Session(other_args(**opts), self.log)
                with patch.object(replay_server, provider, side_effect=error):
                    self.post(session)
                self.assertFalse(session.finish())
        actual = self.open_session()
        with patch.object(replay_server, "upstream_api_response", self.fake_api([])):
            self.post(actual)
        self.assertTrue(actual.finish())
        offline = replay_server.Session(other_args(mode="replay", private_controls=True), self.log)
        with patch.object(replay_server.Handler, "replay", side_effect=error):
            self.post(offline)
        self.assertFalse(offline.finish())
        self.assertNotIn("api_schema_shape", self.journal.read_text())
        self.assertNotIn("api_schema_shape", (self.root / "tape.json").read_text())

    def test_wrong_requested_model_is_rejected_without_upstream_or_reservation(self):
        session = self.open_session()
        initial = self.ledger.read_text()
        with patch.object(replay_server, "upstream_api_response") as provider:
            self.post(session, native_request(model="another-model"))
        provider.assert_not_called()
        self.assertFalse(session.finish())
        self.assertEqual(self.ledger.read_text(), initial)

    def test_request_limit_blocks_the_second_post(self):
        session = self.open_session(max_requests=1)
        seen = []
        with patch.object(replay_server, "upstream_api_response", self.fake_api(seen)):
            self.post(session)
            settled = self.ledger.read_text()
            denied = self.post(session)
        self.assertEqual(len(seen), 1)
        self.assertEqual(denied.rfile.tell(), 0)
        self.assertEqual(self.ledger.read_text(), settled)
        self.assertFalse(session.finish())

    def test_foreign_returned_model_fails_recording_and_preserves_post_evidence(self):
        session = self.open_session()
        seen = []
        with patch.object(replay_server, "upstream_api_response",
                          self.fake_api(seen, returned_model="private-unrecognized-model-name")):
            self.post(session)
        self.assertFalse(session.finish())
        self.assertEqual(len(seen), 1)
        self.assertTrue(self.ledger.read_text().startswith(seen[0][2]))
        self.assertFalse((self.root / "tape.json").exists())
        self.assertEqual(self.journal_rows()[-1]["api_budget"]["unsettled_attempts"], 1)
        self.assertNotIn("private-unrecognized-model-name", self.ledger.read_text() + self.journal.read_text())
        self.assertEqual(self.journal_rows()[-1]["outbound_post_attempts"], 1)

    def test_loss_of_receipt_leaves_the_reservation_durable(self):
        session = self.open_session()
        seen = []
        with patch.object(replay_server, "upstream_api_response", self.fake_api(seen, fail_after_post=True)):
            self.post(session)
        self.assertFalse(session.finish())
        self.assertEqual(len(seen), 1)
        self.assertTrue(seen[0][2].strip())
        self.assertTrue(self.ledger.read_text().startswith(seen[0][2]))
        self.assertNotIn("synthetic private transport failure", self.ledger.read_text() + self.journal.read_text())
        self.assertFalse((self.root / "tape.json").exists())

    def test_last_provider_receipt_is_accounted_if_control_validation_prevents_delivery(self):
        session = self.open_session()
        seen = []
        with patch.object(replay_server, "upstream_api_response", self.fake_api(seen, reject_completion=True)):
            result = self.post(session)
        self.assertFalse(session.finish())
        self.assertNotIn(b"response.completed", result.wfile.getvalue())
        summary = self.journal_rows()[-1]["api_budget"]
        self.assertEqual(summary["known_cost_nanousd"], 138600)
        self.assertEqual(summary["unsettled_attempts"], 0)
        self.assertFalse((self.root / "tape.json").exists())

    def test_offline_replay_of_public_response_uses_no_credential_or_budget(self):
        recorded = self.open_session()
        seen = []
        with patch.object(replay_server, "upstream_api_response", self.fake_api(seen)):
            self.post(recorded)
        self.assertTrue(recorded.finish())
        frozen = self.ledger.read_bytes()
        replay_args = self.args(mode="replay", public_api=False, api_key_fd=None,
                                api_model=None, api_budget_ledger_fd=None)
        with patch.object(replay_server, "upstream_api_response") as provider, \
                patch.object(replay_server, "read_api_key") as credential:
            with (self.root / "replay.jsonl").open("x") as log:
                replayed = replay_server.Session(replay_args, log)
                emitted = self.post(replayed)
                self.assertTrue(replayed.finish())
        self.assertIn(b"response.completed", emitted.wfile.getvalue())
        provider.assert_not_called()
        credential.assert_not_called()
        self.assertEqual(self.ledger.read_bytes(), frozen)
        rows = [json.loads(line) for line in (self.root / "replay.jsonl").read_text().splitlines()]
        self.assertNotIn("api_budget", rows[-1])

    def private_annotation_exchange(self, annotation, output_item=None):
        annotated = {**(output_item or {"type": "message", "id": "msg_fixture", "role": "assistant",
                                        "content": []}), "metadata": annotation}
        item = b"data: " + json.dumps({"type": "response.output_item.added", "output_index": 0,
                                        "item": annotated}).encode() + b"\n\n"
        response = {"id": "resp_private_fixture", "status": "in_progress"}
        complete = event("response.completed", {**response, "status": "completed", "output": [annotated],
                                                "instructions": "synthetic fixture echo", **receipt()})
        source = event("response.created", response) + item + complete
        sock = Mock()
        sock.makefile.return_value = io.BytesIO(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\n" + source)
        upstream = http.client.HTTPResponse(sock)
        upstream.begin()
        self.addCleanup(upstream.close)
        with patch("replay_record.http.client.HTTPSConnection") as connect:
            connect.return_value.getresponse.return_value = upstream
            recorded = self.open_session()
            live = self.post(recorded)
            connect.return_value.request.assert_called_once()
        return recorded, live, item, complete

    def test_message_accounting_metadata_round_trips_on_private_replay_only(self):
        recorded, live, item, complete = self.private_annotation_exchange({"content_token_count": 7, "create_time": 1.5})
        self.assertTrue(recorded.finish(), self.journal_rows())
        self.assertIn(item, live.wfile.getvalue())
        rows = self.journal_rows()[0]["frames"]
        self.assertNotIn("private_message_metadata_sha256", rows[1])
        self.assertEqual(rows[2]["private_message_metadata_sha256"], item_metadata_frame_digest(complete))
        args = self.args(mode="replay", public_api=False, api_model=None, api_budget_ledger_fd=None)
        with self.assertRaises(replay_server.TapeError):
            replay_server.Session(SimpleNamespace(**{**vars(args), "private_controls": False}), self.log)
        with patch.object(replay_server, "upstream_api_response") as provider:
            replayed = replay_server.Session(args, self.log)
            replay = self.post(replayed)
            self.assertTrue(replayed.finish())
            self.assertIn(item, replay.wfile.getvalue())
            provider.assert_not_called()
        self.assertNotIn("create_time", self.journal.read_text())
        self.assertNotIn("create_time", self.ledger.read_text())

    def test_message_control_blocks_delivery_and_tape_creation(self):
        recorded, live, item, _ = self.private_annotation_exchange({"guardian": {"requires_review": True}})
        self.assertFalse(recorded.finish())
        self.assertIn(b"response.created", live.wfile.getvalue())
        self.assertNotIn(item, live.wfile.getvalue())
        self.assertNotIn(b"response.completed", live.wfile.getvalue())
        self.assertFalse(recorded.path.exists())
        self.assertEqual(self.journal_rows()[0]["error_type"], "TapeError")
        self.assertEqual(self.journal_rows()[-1]["api_budget"]["unsettled_attempts"], 1)

    def test_function_annotation_is_bound_to_the_original_native_action(self):
        call = {"type": "function_call", "id": "fc_fixture", "name": "exec_command", "call_id": "call_fixture",
                "arguments": '{"cmd":"pwd"}'}
        recorded, live, item, complete = self.private_annotation_exchange({"content_token_count": 5}, call)
        self.assertTrue(recorded.finish(), self.journal_rows())
        self.assertIn(item, live.wfile.getvalue())
        digest = self.journal_rows()[0]["frames"][-1]["private_message_metadata_sha256"]
        self.assertEqual(digest, item_metadata_frame_digest(complete))
        self.assertNotEqual(digest, item_metadata_frame_digest(complete.replace(b"pwd", b"uname")))
        self.assertNotIn("call_fixture", self.journal.read_text())
        args = self.args(mode="replay", public_api=False, api_model=None, api_budget_ledger_fd=None)
        replayed = replay_server.Session(args, self.log)
        self.assertIn(item, self.post(replayed).wfile.getvalue())
        self.assertTrue(replayed.finish())


if __name__ == "__main__":
    unittest.main()
