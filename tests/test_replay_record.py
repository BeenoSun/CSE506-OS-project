import hashlib
import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import replay_record


class Response(io.BytesIO):
    def __init__(self, stream, status=200, **headers):
        super().__init__(stream)
        self.status = status
        self.headers = {"Content-Type": "text/event-stream", **headers}

    def getheader(self, name, default=None):
        return self.headers.get(name, default)


class RecorderTransportTests(unittest.TestCase):
    auth = {"Authorization": "Bearer fixture-token", "ChatGPT-Account-Id": "fixture-id"}

    def test_complete_frames_keep_timing_boundaries_and_payload(self):
        first = b'event: response.output_text.delta\r\ndata: {"type":"response.output_text.delta",\r\ndata: "delta":"sample"}\r\n\r\n'
        client_headers = {**self.auth, "Cookie": "fixture-cookie", "Host": "example.invalid",
                          "x-codex-turn-metadata": "fixture-turn", "Content-Encoding": "identity"}
        with patch.object(replay_record.http.client, "HTTPSConnection") as connect:
            connection = connect.return_value
            source = Response(first + b"data: [DONE]\n\n")
            connection.getresponse.return_value = source
            with replay_record.upstream_response(b"{}", client_headers) as frames:
                self.assertEqual(next(frames), first)
                self.assertEqual(source.tell(), len(first))
                self.assertEqual(list(frames), [b"data: [DONE]\n\n"])
            self.assertEqual(connect.call_args.args, ("chatgpt.com",))
            self.assertEqual(connection.request.call_args.args, ("POST", "/backend-api/codex/responses"))
            forwarded = connection.request.call_args.kwargs
            self.assertEqual(forwarded["body"], b"{}")
            self.assertEqual(forwarded["headers"]["authorization"], self.auth["Authorization"])
            self.assertEqual(forwarded["headers"]["Accept-Encoding"], "identity")
            self.assertEqual(forwarded["headers"]["x-codex-turn-metadata"], "fixture-turn")
            self.assertNotIn("host", {k.lower() for k in forwarded["headers"]})
            self.assertNotIn("cookie", {k.lower() for k in forwarded["headers"]})
            connection.close.assert_called_once()

    def test_non_model_metadata_is_not_forwarded_or_recorded(self):
        raw = (b": keepalive\r\n\r\nevent: codex.rate_limits\n"
               b'data: {"type":"codex.rate_limits","account":"fixture-id"}\n\n'
               b'event: ignored\ndata: {"type":"account.updated"}\n\n'
               b'id: service-id\n: private\ndata: {"type":"response.completed"}\n\n')
        self.assertEqual(list(replay_record._events(io.BytesIO(raw))),
                         [b'data: {"type":"response.completed"}\n\n'])

    def test_auth_and_encoding_errors_precede_any_connection(self):
        with patch.object(replay_record.http.client, "HTTPSConnection") as connect:
            for headers, reason in (({}, "upstream_auth_missing"),
                                    ({**self.auth, "CONTENT-ENCODING": "zstd"}, "upstream_request_compressed")):
                with self.assertRaisesRegex(replay_record.UpstreamError, reason):
                    with replay_record.upstream_response(b"{}", headers):
                        self.fail("invalid headers accepted")
            connect.assert_not_called()

    def test_redirects_and_non_sse_fail_without_reading_or_exposing_error_body(self):
        for response, reason in ((Response(b"provider secret", 307, Location="https://example.invalid"), "upstream_http_307"),
                                 (Response(b"provider secret", 401), "upstream_http_401"),
                                 (Response(b"provider secret", **{"Content-Type": "text/html"}), "upstream_not_event_stream"),
                                 (Response(b"", **{"Content-Encoding": "gzip"}), "upstream_response_compressed")):
            with patch.object(replay_record.http.client, "HTTPSConnection") as connect:
                connection = connect.return_value
                connection.getresponse.return_value = response
                with self.assertRaises(replay_record.UpstreamError) as exc:
                    with replay_record.upstream_response(b"{}", self.auth):
                        self.fail("invalid response")
                self.assertEqual(str(exc.exception), reason)
                self.assertEqual(response.tell(), 0)
                self.assertEqual(connect.call_count, 1)
                connection.close.assert_called_once()

    def test_truncated_invalid_and_oversized_events_fail_closed(self):
        for raw, expected in ((b'data: {"type":"response.done"}\n', "upstream_incomplete_event"),
                              (b"data: return a secret string\n\n", "upstream_invalid_event"),
                              (b"event: \xff\ndata: {}\n\n", "upstream_invalid_event"),
                              (b"data: " + b"x"*100, "upstream_event_too_large")):
            with patch.object(replay_record, "_MAX_EVENT_BYTES", 48), self.assertRaises(replay_record.UpstreamError) as exc:
                list(replay_record._events(io.BytesIO(raw)))
            self.assertEqual(str(exc.exception), expected)

    def test_client_write_errors_are_distinct_from_upstream_read_errors(self):
        with patch.object(replay_record.http.client, "HTTPSConnection") as connect:
            connect.return_value.getresponse.return_value = Response(b"")
            with self.assertRaises(BrokenPipeError):
                with replay_record.upstream_response(b"{}", self.auth):
                    raise BrokenPipeError
        with patch.object(replay_record.http.client, "HTTPSConnection") as connect:
            connect.return_value.getresponse.side_effect = OSError("private upstream error")
            with self.assertRaises(replay_record.UpstreamError) as exc:
                with replay_record.upstream_response(b"{}", self.auth):
                    self.fail("transport error")
            self.assertEqual(str(exc.exception), "upstream_transport_OSError")

    def test_local_upstream_is_anonymous_and_preserves_original_model_request(self):
        request = b'{"model":"local-model","input":[{"type":"function_call_output","output":"tool result"}]}'
        frame = b'data: {"type":"response.output_text.delta","delta":"actual output"}\n\n'
        with patch.object(replay_record.http.client, "HTTPConnection") as local, \
                patch.object(replay_record.http.client, "HTTPSConnection") as remote:
            local.return_value.getresponse.return_value = Response(frame)
            with replay_record.upstream_local_response(request, {"session-id":"fixture-session"},
                    "http://127.0.0.1:4321/v1/responses") as events:
                self.assertEqual(list(events), [frame])
            self.assertEqual(local.call_args.args, ("127.0.0.1", 4321))
            call = local.return_value.request.call_args
            self.assertEqual(call.args, ("POST", "/v1/responses"))
            self.assertEqual(call.kwargs["body"], request)
            self.assertEqual(set(call.kwargs["headers"]), {"Content-Type", "Accept", "Accept-Encoding"})
            remote.assert_not_called()

    def test_local_url_rejects_dns_redirects_ports_and_credentials(self):
        invalid = ("http://evil.invalid:80/v1/responses", "http://localhost:8080/v1/responses",
                   "http://127.0.0.1:65536/v1/responses", "http://127.0.0.1:0/v1/responses",
                   "https://127.0.0.1:80/v1/responses", "http://127.0.0.1:80@evil.invalid/v1/responses",
                   "http://user:pass@127.0.0.1:80/v1/responses", "http://127.0.0.1:80/v1/responses?u=x",
                   "http://127.0.0.1:80/v1/responses#frag", "http://127.0.0.1:80/v1/responses\n")
        with patch.object(replay_record.http.client, "HTTPConnection") as local:
            for url in invalid:
                with self.subTest(url=url), self.assertRaisesRegex(replay_record.UpstreamError, "upstream_invalid_local_url"):
                    replay_record.upstream_local_response(b"{}", {}, url)
            for header in ("authorization", "PROXY-AUTHORIZATION", "Cookie", "ChatGPT-Account-Id", "X-API-Key", "API-KEY"):
                with self.subTest(header=header), self.assertRaisesRegex(replay_record.UpstreamError, "upstream_local_auth_forbidden"):
                    replay_record.upstream_local_response(b"{}", {header: "ignored"}, "http://127.0.0.1:80/v1/responses")
            local.assert_not_called()
            redirect = Response(b"private diagnostic", 302, Location="https://example.invalid")
            local.return_value.getresponse.return_value = redirect
            with self.assertRaisesRegex(replay_record.UpstreamError, "upstream_http_302"):
                with replay_record.upstream_local_response(b"{}", {}, "http://127.0.0.1:80/v1/responses"):
                    self.fail("redirect accepted")
            self.assertEqual(redirect.tell(), 0)
            self.assertEqual(local.call_count, 1)

    def test_qwen_only_narrows_exec_declaration_and_fingerprints_both_requests(self):
        native = {"type": "function", "name": "exec_command", "strict": False,
                  "parameters": {"type": "object", "properties": {
                       "cmd": {"type": "string", "description": "Run this command"},
                       "workdir": {"type": "string"}, "yield_time_ms": {"type": "number"}},
                       "required": ["cmd"]}}
        other = {"type": "function", "name": "write_stdin", "parameters": {"type": "object"}}
        history = [{"type": "function_call", "name": "exec_command", "arguments": '{"cmd":"pwd"}'},
                   {"type": "function_call_output", "output": "unchanged tool result"}]
        source = {"model": "qwen3-4b-local", "tools": [other, native], "input": history}
        def fingerprint(value):
            return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                  separators=(",", ":")).encode()).hexdigest()
        for alias in ("qwen3-4b-local", "qwen3.5-4b-local"):
            body = {**source, "model": alias}
            encoded = json.dumps(body).encode()
            with patch.object(replay_record.http.client, "HTTPConnection") as local:
                local.return_value.getresponse.return_value = Response(b"data: [DONE]\n\n")
                with replay_record.upstream_local_response(encoded, {}, "http://127.0.0.1:4321/v1/responses") as events:
                    self.assertEqual(list(events), [b"data: [DONE]\n\n"])
                request = json.loads(local.return_value.request.call_args.kwargs["body"])
            schemas = request["tools"]
            self.assertEqual(request, {**body, "tools": schemas})
            self.assertEqual(schemas[0], other)
            self.assertEqual(schemas[1], {**native, "strict": True, "parameters": {
                "type": "object", "properties": {"cmd": native["parameters"]["properties"]["cmd"]},
                "required": ["cmd"], "additionalProperties": False}})
            self.assertEqual(replay_record.local_schema_evidence(body), {
                "profile": "qwen_exec_cmd_only_v1", "native_exec_sha256": fingerprint(native),
                "effective_exec_sha256": fingerprint(schemas[1]), "native_request_sha256": fingerprint(body),
                "effective_request_sha256": fingerprint(request)})
            self.assertEqual(json.loads(encoded), body)
        self.assertEqual(replay_record.local_schema_evidence({**source, "model": "other"}), {})
        source["tools"] = [native, native]
        with self.assertRaisesRegex(replay_record.UpstreamError, "upstream_local_exec_schema"):
            replay_record.local_schema_evidence(source)

    def test_qwen35_folds_only_leading_instruction_text_in_order_across_turns(self):
        prefix = [{"type": "message", "role": "developer", "id": "id1", "content": [
                      {"type": "input_text", "text": " first α \n"}]},
                  {"role": "system", "content": "system text\n"},
                  {"role": "developer", "content": [{"type": "input_text", "text": "part 1"},
                                                    {"type": "input_text", "text": "part 2"}]}]
        user = [{"role": "user", "content": [{"type": "input_text", "text": "original task"}]}]
        history = [{"type": "function_call", "name": "exec_command", "arguments": '{"cmd":"pwd"}'},
                   {"type": "function_call_output", "output": "actual output"}]
        tool = {"name": "exec_command", "type": "function", "parameters": {
                "type": "object", "properties": {"cmd": {"type": "string"}}, "required": ["cmd"]}}
        for tail in (user, user + history):
            body = {"model": "qwen3.5-4b-local", "input": prefix + tail, "tools": [tool],
                    "instructions": "native instructions\n"}
            expected = ("native instructions\n\n\n[Codex developer message 1]\n first α \n"
                        "\n\n[Codex system message 2]\nsystem text\n"
                        "\n\n[Codex developer message 3]\npart 1\n[Next text part]\npart 2")
            mapped, _, _ = replay_record._qwen_exec_request(body)
            self.assertEqual(mapped["instructions"], expected)
            self.assertEqual(mapped["input"], tail)
            self.assertEqual(body["input"], prefix + tail)
            self.assertEqual(body["instructions"], "native instructions\n")
            audit = replay_record.local_schema_evidence(body)
            self.assertEqual(audit["profile"], "qwen35_exec_cmd_only_leading_instructions_v1")
            self.assertEqual(audit["effective_request_sha256"], hashlib.sha256(
                             replay_record._json_bytes(mapped)).hexdigest())
            old, _, _ = replay_record._qwen_exec_request({**body, "model": "qwen3-4b-local"})
            self.assertEqual(old["instructions"], body["instructions"])
            self.assertEqual(old["input"], body["input"])
        self.assertIs(replay_record._leading_qwen35_instructions({"input":[]}).get("instructions"), None)

    def test_qwen35_rejects_interleaved_roles_and_nontext_instructions(self):
        system = {"type": "message", "role": "system", "content": "later system text"}
        user = {"role": "user", "content": "task"}
        model = {"model": "qwen3.5-4b-local"}
        for items, reason in (([user, system], "upstream_local_role_order"),
                              ([{**system, "content": [{"type": "input_image"}]}, user], "upstream_local_instruction_format"),
                              ([{**system, "unhandled": True}, user], "upstream_local_instruction_format")):
            with self.assertRaisesRegex(replay_record.UpstreamError, reason):
                replay_record._qwen_exec_request({**model, "input": items})
