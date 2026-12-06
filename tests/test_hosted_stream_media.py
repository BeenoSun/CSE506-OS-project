"""Hosted media fallback at the native Responses HTTP boundary, without network access."""
import io
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import replay_record


CREATED = (b"event: response.created\r\n"
           b'data: {"type":"response.created","response":{"id":"fixture"}}\r\n\r\n')
COMPLETED = b'data: {"type":"response.completed","response":{"id":"fixture"}}\n\n'
AUTH = {"Authorization": "Bearer fixture-token", "X-OpenAI-Internal-Codex-Responses-Lite": "true"}


class FakeResponse(io.BytesIO):
    def __init__(self, body, headers=(), status=200):
        super().__init__(body)
        self.headers = {name.lower(): value for name, value in dict(headers).items()}
        self.status = status

    def getheader(self, name, default=None):
        return self.headers.get(name.lower(), default)


class HostedStreamMediaTests(unittest.TestCase):
    def test_generic_media_probe_is_lazy_and_keeps_complete_frame_boundaries(self):
        preamble = (b": keepalive\r\n\r\n" + b"event: codex.rate_limits\n"
                    b'data: {"type":"codex.rate_limits","note":"private-control"}\n\n')
        for headers, family in (({}, "missing"), ({"Content-Type": ""}, "missing"),
                ({"Content-Type": "Application/Octet-Stream; charset=utf-8"}, "octet_stream")):
            with self.subTest(headers=headers), patch.object(replay_record.http.client, "HTTPSConnection") as connect:
                source = FakeResponse(preamble + CREATED + COMPLETED, headers)
                connection = connect.return_value
                connection.getresponse.return_value = source
                observed = {}
                with replay_record.upstream_response(b'{"stream":true}', AUTH, observed) as frames:
                    self.assertEqual(source.tell(), 0)
                    self.assertEqual(observed, {"upstream_media_family": family})
                    self.assertEqual(next(frames), CREATED)
                    self.assertEqual(source.tell(), len(preamble + CREATED))
                    self.assertEqual(next(frames), COMPLETED)
                    self.assertEqual(list(frames), [])
                self.assertEqual(connection.request.call_args.kwargs["headers"]
                                 ["x-openai-internal-codex-responses-lite"], "true")
                connection.close.assert_called_once()

    def test_declared_errors_challenges_compression_and_redirects_never_probe_the_body(self):
        cases = [
            (200, {"Content-Type": "text/html; charset=utf-8"}, "html", "upstream_not_event_stream"),
            (200, {"Content-Type": "application/problem+json"}, "json", "upstream_not_event_stream"),
            (200, {"Content-Type": "text/plain"}, "other", "upstream_not_event_stream"),
            (200, {"CF-Mitigated": "Challenge"}, "missing", "upstream_access_challenge"),
            (200, {"Content-Type": "text/event-stream", "CF-Mitigated": "challenge"},
             "event_stream", "upstream_access_challenge"),
            (200, {"Content-Type": "application/octet-stream", "Content-Encoding": "gzip"},
             "octet_stream", "upstream_response_compressed"),
            (307, {"Location": "https://fixture.invalid/"}, "missing", "upstream_http_307"),
        ]
        for status, headers, family, reason in cases:
            with self.subTest(headers=headers), patch.object(replay_record.http.client, "HTTPSConnection") as connect:
                source = FakeResponse(CREATED + b"private-error-body", headers, status)
                connection = connect.return_value
                connection.getresponse.return_value = source
                with self.assertRaises(replay_record.UpstreamError) as caught:
                    with replay_record.upstream_response(b"{}", AUTH):
                        self.fail("unexpected accepted upstream")
                self.assertEqual(str(caught.exception), reason)
                self.assertEqual((caught.exception.status, caught.exception.media_family), (status, family))
                self.assertEqual(source.tell(), 0)
                connect.assert_called_once()
                connection.close.assert_called_once()

    def test_body_probe_rejects_invalid_erased_or_incomplete_first_message(self):
        cases = [
            (b"<html>private-page</html>", "upstream_unrecognized_sse"),
            (b'{"error":"private-json"}', "upstream_unrecognized_sse"),
            (b"data: private-message\n\n", "upstream_invalid_event"),
            (b"data: []\n\n", "upstream_invalid_event"),
            (b"data: [DONE]\n\n", "upstream_unrecognized_sse"),
            (COMPLETED + CREATED, "upstream_unrecognized_sse"),
            (b'event: misleading\ndata: {"type":"response.created","response":{}}\n\n',
             "upstream_unrecognized_sse"),
            (b'data: {"type":"response.created","response":"private-payload"}\n\n',
             "upstream_unrecognized_sse"),
            (b'data: {"type":"response.created"}\n\n', "upstream_unrecognized_sse"),
            (b"", "upstream_unrecognized_sse"),
            (b": keepalive\n\n", "upstream_unrecognized_sse"),
            (CREATED[:-2], "upstream_unrecognized_sse"),
        ]
        for media, family in (({}, "missing"), ({"Content-Type": "application/octet-stream"}, "octet_stream")):
            for body, reason in cases:
                with self.subTest(family=family, body=body[:24]), patch.object(
                        replay_record.http.client, "HTTPSConnection") as connect:
                    connection = connect.return_value
                    connection.getresponse.return_value = FakeResponse(body, media)
                    with self.assertRaises(replay_record.UpstreamError) as caught:
                        with replay_record.upstream_response(b"{}", AUTH) as frames:
                            next(frames)
                    self.assertEqual(str(caught.exception), reason)
                    self.assertEqual((caught.exception.status, caught.exception.media_family), (200, family))
                    connection.close.assert_called_once()

    def test_probe_byte_budget_includes_discarded_keepalives(self):
        limit = 100
        too_long = b": private-prefix" * 100 + b"\n\n"
        repeated = b": keepalive\n\n" * 100
        for prefix in (too_long, repeated):
            with self.subTest(prefix=prefix[:16]), patch.object(replay_record, "_MAX_SSE_PROBE_BYTES", limit), \
                    patch.object(replay_record.http.client, "HTTPSConnection") as connect:
                source = FakeResponse(prefix + CREATED)
                connect.return_value.getresponse.return_value = source
                with self.assertRaises(replay_record.UpstreamError) as caught:
                    with replay_record.upstream_response(b"{}", AUTH) as frames:
                        next(frames)
                self.assertEqual(str(caught.exception), "upstream_unrecognized_sse")
                self.assertLessEqual(source.tell(), limit + 1)

    def test_local_transport_still_requires_event_stream(self):
        for headers in ({}, {"Content-Type": "application/octet-stream"}):
            with self.subTest(headers=headers), patch.object(replay_record.http.client, "HTTPConnection") as connect:
                source = FakeResponse(CREATED, headers)
                connect.return_value.getresponse.return_value = source
                with self.assertRaisesRegex(replay_record.UpstreamError, "^upstream_not_event_stream$"):
                    with replay_record.upstream_local_response(b"{}", {}, "http://127.0.0.1:4321/v1/responses"):
                        self.fail("unexpected local media fallback")
                self.assertEqual(source.tell(), 0)


if __name__ == "__main__":
    unittest.main()
