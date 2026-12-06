"""Public Responses transport and accounting at an in-memory HTTP boundary."""
import http.client
import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from replay_record import UpstreamError, upstream_api_response
from replay_tape import TapeError, safe_api_schema_shape


MODEL = "gpt-5.4-mini"
KEY = "fixture-key"
PRIVATE = "fixture-private-text"
REQUEST = (b'{ "stream":true, "store":false, "model":"gpt-5.4-mini", "service_tier":"default",'
           b' "max_output_tokens":64, "input":"fixture", "future_public_field":"keep" }')
USAGE = {"input_tokens": 16, "output_tokens": 4, "total_tokens": 20,
         "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}}


def frame(kind, **payload):
    return ("event: " + kind + "\r\ndata: " + json.dumps({"type": kind, **payload}) + "\r\n\r\n").encode()


def terminal(kind="completed", **overrides):
    return frame("response." + kind, response={"id": "resp_fixture", "model": MODEL, "status": kind,
                                               "usage": USAGE.copy(), **overrides})


class Response(io.BytesIO):
    def __init__(self, body, status=200, media="text/event-stream", headers=None):
        super().__init__(body)
        self.status = status
        self.headers = dict(headers or {})
        if media is not None:
            self.headers["content-type"] = media

    def getheader(self, name, default=None):
        return self.headers.get(name.lower(), default)


class PublicApiTransportTests(unittest.TestCase):
    def connection(self, source):
        patcher = patch("replay_record.http.client.HTTPSConnection")
        connect = patcher.start()
        self.addCleanup(patcher.stop)
        connect.return_value.getresponse.return_value = source
        return connect

    def test_posts_only_budgeted_bytes_and_relay_key_to_api_and_keeps_native_frames(self):
        created = frame("response.created", response={"id": "resp_fixture", "status": "in_progress"})
        delta = frame("response.output_text.delta", delta="α fixture")
        model = "gpt-5.4-mini-2026-03-17"
        done = terminal(model=model, service_tier="default")
        source = Response(created + delta + done + b"private trailer")
        connect = self.connection(source)
        observed = {}
        headers = {"session-id": PRIVATE, "x-codex-turn-state": PRIVATE, "Host": "fixture.invalid",
                   "OpenAI-Beta": PRIVATE, "originator": PRIVATE}
        with upstream_api_response(REQUEST, headers, KEY, observed) as stream:
            self.assertEqual(source.tell(), 0)
            self.assertEqual(next(stream), created)
            self.assertEqual(source.tell(), len(created))
            self.assertNotIn("api_response_receipt", observed)
            self.assertEqual(list(stream), [delta, done])
        self.assertEqual(source.tell(), len(created + delta + done))
        self.assertEqual(connect.call_args.args, ("api.openai.com",))
        conn = connect.return_value
        self.assertEqual(conn.request.call_count, 1)
        posted = conn.request.call_args
        self.assertEqual(posted.args, ("POST", "/v1/responses"))
        self.assertEqual(posted.kwargs["body"], REQUEST)
        self.assertEqual(posted.kwargs["headers"], {"Authorization": "Bearer " + KEY,
                         "Content-Type": "application/json", "Accept": "text/event-stream",
                         "Accept-Encoding": "identity"})
        self.assertEqual(observed["api_response_receipt"], {"model": model, "service_tier": "default", "usage": USAGE})
        self.assertNotIn(PRIVATE, json.dumps(observed))
        self.assertNotIn(KEY, json.dumps(observed))
        conn.close.assert_called_once()

    def test_client_auth_or_bad_relay_key_rejected_before_opening_connection(self):
        with patch("replay_record.http.client.HTTPSConnection") as connect:
            for name in ("Authorization", "Proxy-Authorization", "Cookie", "ChatGPT-Account-Id", "X-API-Key",
                         "OpenAI-Organization", "OpenAI-Project"):
                with self.subTest(name=name), self.assertRaisesRegex(UpstreamError, "^upstream_api_client_auth_forbidden$"):
                    with upstream_api_response(REQUEST, {name: PRIVATE}, KEY, {}):
                        self.fail("client credentials accepted")
            for key in (None, "", "token with space", "x\r\ny", "a"*4097, "fixturë"):
                with self.subTest(invalid_key=type(key).__name__), self.assertRaisesRegex(
                        UpstreamError, "^upstream_api_invalid_credential$"):
                    with upstream_api_response(REQUEST, {}, key, {}):
                        self.fail("invalid relay key accepted")
            connect.assert_not_called()

    def test_private_recording_delivers_data_annotations_intact_and_stops_control_metadata(self):
        def message(metadata):
            return frame("response.output_item.added", item={
                "type": "message", "id": "msg_fixture", "role": "assistant", "content": [], "metadata": metadata})

        telemetry = message({"content_token_count": 24})
        pending_review = message({"fixture_counter": 19})
        control = message({"requires_approval": True})
        for private in (False, True):
            with self.subTest(private=private):
                source = Response(telemetry + pending_review + control + terminal())
                self.connection(source)
                with upstream_api_response(REQUEST, {}, KEY, {}, private_controls=private) as stream:
                    if private:
                        self.assertEqual(next(stream), telemetry)
                        self.assertEqual(next(stream), pending_review)
                    with self.assertRaises(TapeError):
                        next(stream)
                expected = telemetry + pending_review + control if private else telemetry
                self.assertEqual(source.tell(), len(expected))

    def test_invalid_media_compression_redirect_and_challenge_fail_before_body_is_read(self):
        for status, media, headers, reason in [
            (200, None, {}, "upstream_not_event_stream"),
            (200, "application/octet-stream", {}, "upstream_not_event_stream"),
            (200, "application/json", {}, "upstream_not_event_stream"),
            (200, "text/event-stream", {"content-encoding": "gzip"}, "upstream_response_compressed"),
            (307, "application/json", {"location":"https://fixture.invalid"}, "upstream_http_307"),
            (403, "application/json", {"cf-mitigated":"challenge"}, "upstream_access_challenge"),
        ]:
            with self.subTest(status=status, media=media, reason=reason):
                source = Response(terminal(), status, media, headers)
                conn = self.connection(source).return_value
                with self.assertRaisesRegex(UpstreamError, "^" + reason + "$"):
                    with upstream_api_response(REQUEST, {}, KEY, {}):
                        self.fail("invalid response accepted")
                self.assertEqual(source.tell(), 0)
                self.assertEqual(conn.request.call_count, 1)
                conn.close.assert_called_once()

    def test_terminal_charge_is_independent_of_failure_or_incomplete_disposition(self):
        basic_usage = {key: value for key, value in USAGE.items() if type(value) is int}
        for kind in ("completed", "failed", "incomplete"):
            for usage in (basic_usage, USAGE):
                with self.subTest(kind=kind, usage=usage):
                    payload = terminal(kind, usage=usage)
                    self.connection(Response(payload))
                    observed = {}
                    if kind == "completed":
                        with upstream_api_response(REQUEST, {}, KEY, observed) as frames:
                            self.assertEqual(list(frames), [payload])
                    else:
                        with self.assertRaises((TapeError, UpstreamError)):
                            with upstream_api_response(REQUEST, {}, KEY, observed) as frames:
                                next(frames)
                    self.assertEqual(observed.get("api_response_receipt"), {"model": MODEL, "usage": usage})

    def test_missing_or_invalid_accounting_blocks_completed_response(self):
        base = {"id": "resp_fixture", "model": MODEL, "status":"completed"}
        for override in ({}, {"usage": None}, {"usage": {"total_tokens":0}},
                         {"usage": {**USAGE, "total_tokens":19}}, {"usage": {**USAGE, "output_tokens":True}},
                         {"usage": {**USAGE, "input_tokens_details":{"cached_tokens":17}}},
                         {"model":"unpriced-fixture", "usage": USAGE}, {"service_tier":"priority", "usage": USAGE}):
            with self.subTest(override=override):
                source = Response(frame("response.completed", response={**base, **override}))
                self.connection(source)
                observed = {}
                with self.assertRaisesRegex(UpstreamError, "^upstream_api_invalid_receipt$"):
                    with upstream_api_response(REQUEST, {}, KEY, observed) as frames:
                        next(frames)
                self.assertNotIn("api_response_receipt", observed)

    def test_duplicate_nonfinite_and_unsupported_control_data_fail_before_delivery(self):
        for raw, error in [
            (b'data: {"type":"response.created","type":"response.completed"}\n\n', UpstreamError),
            (b'data: {"type":"response.output_text.delta","delta":NaN}\n\n', UpstreamError),
            (frame("response.metadata", metadata={"unrecognized": True}), TapeError),
            (frame("response.refusal.delta", delta=PRIVATE), TapeError),
        ]:
            with self.subTest(raw=raw[:30]):
                self.connection(Response(raw))
                observed = {}
                with self.assertRaises(error) as caught:
                    with upstream_api_response(REQUEST, {}, KEY, observed) as stream:
                        next(stream)
                if error is UpstreamError:
                    self.assertEqual(str(caught.exception), "upstream_invalid_event")
                self.assertNotIn(PRIVATE, str(caught.exception))
                self.assertNotIn("api_response_receipt", observed)

    def test_lifecycle_schema_diagnostic_preserves_frames_and_never_exposes_body(self):
        first = frame("response.created", response={"id": "resp_fixture", "status": "in_progress"})
        delta = frame("response.output_text.delta", delta="public fixture delta")
        unknown = "alice@fixture.invalid"
        hidden = PRIVATE + "-nested-value"
        marker = "sk-fixture-private/key"
        for kind, layer in (("response.in_progress", "event"), ("response.completed", "response")):
            with self.subTest(kind=kind):
                response = {"id": "resp_fixture", "model": MODEL}
                fields = {unknown: hidden, marker: {"token": hidden}}
                extra = {}
                if layer == "response":
                    response.update(status="completed", usage=USAGE, safety_buffering={"opaque": hidden}, **fields)
                    reviewed, value_kinds = ["safety_buffering"], ["object"]
                else:
                    response["status"] = "in_progress"
                    extra.update(model=hidden, **fields)
                    reviewed, value_kinds = ["model"], ["string"]
                rejected = frame(kind, response=response, **extra)
                body = first + delta + rejected + b"private-unread-trailer"
                headers = f"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nContent-Length: {len(body)}\r\n\r\n"
                wire = io.BytesIO(headers.encode("ascii") + body)
                sock = Mock()
                sock.makefile.return_value = wire
                upstream = http.client.HTTPResponse(sock)
                upstream.begin()
                self.addCleanup(upstream.close)
                conn = self.connection(upstream).return_value
                seen = {}
                with (patch("builtins.open", side_effect=AssertionError("unexpected file access")),
                      patch("io.open", side_effect=AssertionError("unexpected file access")),
                      self.assertRaises(TapeError) as caught):
                    with upstream_api_response(REQUEST, {}, KEY, seen) as frames:
                        self.assertEqual(next(frames), first)
                        self.assertEqual(next(frames), delta)
                        next(frames)
                shape = caught.exception.api_schema_shape
                self.assertEqual(shape["event"], kind)
                self.assertEqual(shape["layer"], layer)
                self.assertEqual(shape["fields"], reviewed)
                self.assertEqual(shape["value_kinds"], value_kinds)
                self.assertLessEqual(len(shape["fields"]), 8)
                self.assertEqual(shape["other_kinds"], {"string": 1, "object": 1})
                self.assertEqual(shape["other_field_count"], 2)
                self.assertEqual(wire.tell(), len(headers.encode("ascii") + first + delta + rejected))
                retained = repr(caught.exception) + repr(vars(caught.exception)) + json.dumps([shape, seen])
                for value in (unknown, marker, hidden, "private-unread-trailer", KEY):
                    self.assertNotIn(value, retained)
                if kind == "response.completed":
                    self.assertEqual(seen["api_response_receipt"], {"model": MODEL, "usage": USAGE})
                else:
                    self.assertNotIn("api_response_receipt", seen)
                self.assertEqual(conn.request.call_count, 1)
                conn.close.assert_called_once()

    def test_schema_shape_caps_named_fields_even_when_many_public_fields_appear_at_the_wrong_level(self):
        fields = ("id", "model", "status", "output", "tools", "reasoning", "text", "store",
                  "truncation", "temperature", "top_p", "usage")
        bad = frame("response.created", response={"id": "resp_fixture", "status": "in_progress"},
                    **dict.fromkeys(fields, PRIVATE))
        connect = self.connection(Response(bad))
        with self.assertRaises(TapeError) as caught:
            with upstream_api_response(REQUEST, {}, KEY, {}) as stream:
                next(stream)
        shape = caught.exception.api_schema_shape
        self.assertLessEqual(len(shape["fields"]), 8)
        self.assertEqual(len(shape["fields"]), len(shape["value_kinds"]))
        self.assertTrue(set(shape["fields"]).issubset(fields))
        self.assertNotIn(PRIVATE, json.dumps(shape))
        self.assertEqual(connect.return_value.request.call_count, 1)

    def test_third_response_item_frame_and_nested_terminal_report_only_safe_schema(self):
        response_id = "resp_fixture_private_identifier"
        item_id = "item_fixture_private_identifier"
        tool_id = "call_fixture_private_identifier"
        tool_name = "fixture_unreviewed_tool_name"
        arguments = '{"fixture_arguments":"private tool arguments"}'
        unknown = "private@fixture.invalid/unreviewed_descriptor"
        private_text = "private nested fixture content"
        first = frame("response.created", response={"id": response_id, "status": "in_progress"})
        second = frame("response.in_progress", response={"id": response_id, "status": "in_progress"})
        tool = {"type": "function_call", "id": item_id, "call_id": tool_id, "name": tool_name,
                "arguments": arguments, "status": "in_progress"}
        part = {"type": "output_text", "text": private_text}
        message = {"id": item_id, "type": "message", "role": "assistant", "content": [{**part, unknown: private_text}]}
        cases = [
            ("response.output_item.added", {"item": {**tool, "caller": {"type": unknown}}},
             "item", "field_value", "function_call", "unspecified"),
            ("response.output_item.added", {"item": {**tool, unknown: private_text}},
             "item", "unexpected_fields", "function_call", "unspecified"),
            ("response.output_item.added", {"item": {**tool, "type": unknown}},
             "item", "item_kind", "unknown", "unspecified"),
            ("response.content_part.added", {"part": {**part, "type": unknown}},
             "part", "part_kind", "unspecified", "unknown"),
            ("response.completed", {"response": {"id": response_id, "status": "completed", "output": [message],
                                                  "usage": USAGE, "model": MODEL}},
             "part", "unexpected_fields", "message", "output_text"),
        ]
        for kind, payload, layer, check, item_kind, part_kind in cases:
            with self.subTest(kind=kind, check=check):
                third = frame(kind, **payload)
                trailer = b"private unread trailer"
                source = Response(first + second + third + trailer)
                connection = self.connection(source).return_value
                seen = {}
                with self.assertRaises(TapeError) as caught:
                    with upstream_api_response(REQUEST, {}, KEY, seen) as stream:
                        self.assertEqual(next(stream), first)
                        self.assertEqual(next(stream), second)
                        next(stream)
                shape = caught.exception.api_schema_shape
                self.assertTrue(safe_api_schema_shape(shape, reason=str(caught.exception)))
                self.assertEqual((shape["event"], shape["layer"], shape["check"], shape["item_type"], shape["part_type"]),
                                 (kind, layer, check, item_kind, part_kind))
                self.assertLessEqual(len(shape["fields"]), 8)
                if check == "field_value":
                    self.assertEqual(shape["fields"], ["caller"])
                    self.assertEqual(shape["value_kinds"], ["object"])
                retained = repr(caught.exception) + json.dumps([vars(caught.exception), seen])
                for value in (response_id, item_id, tool_id, tool_name, "private tool arguments",
                              unknown, private_text, trailer.decode(), KEY):
                    self.assertNotIn(value, retained)
                self.assertEqual(source.tell(), len(first + second + third))
                if kind == "response.completed":
                    self.assertEqual(seen["api_response_receipt"], {"model": MODEL, "usage": USAGE})
                else:
                    self.assertNotIn("api_response_receipt", seen)
                connection.request.assert_called_once()
                connection.close.assert_called_once()

    def test_http_errors_report_only_reviewed_categories_and_parameter_names(self):
        cases = [(400, "unknown_parameter", "client_metadata", "unsupported_parameter", "client_metadata"),
                 (400, "unknown_parameter", PRIVATE, "unsupported_parameter", None),
                 (401, "invalid_api_key", None, "invalid_api_key", None),
                 (429, "insufficient_quota", None, "insufficient_quota", None),
                 (404, "model_not_found", "model", "model_not_found", None),
                 (400, "unrecognized_fixture_code", PRIVATE, None, None)]
        for status, code, param, category, public_param in cases:
            with self.subTest(status=status, code=code):
                body = json.dumps({"error": {"code": code, "param": param, "message": PRIVATE}}).encode()
                source = Response(body, status, "application/json; charset=utf-8")
                conn = self.connection(source).return_value
                observed = {}
                with self.assertRaisesRegex(UpstreamError, f"^upstream_http_{status}$") as caught:
                    with upstream_api_response(REQUEST, {}, KEY, observed):
                        self.fail("HTTP error accepted")
                self.assertEqual(observed.get("api_error_class"), category)
                self.assertEqual(observed.get("api_error_parameter"), public_param)
                self.assertNotIn(PRIVATE, json.dumps(observed))
                self.assertNotIn(PRIVATE, str(vars(caught.exception)))
                self.assertNotIn(KEY, json.dumps(observed))
                self.assertEqual(conn.request.call_count, 1)
                conn.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
