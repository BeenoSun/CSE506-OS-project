"""Hosted media fallback at the native Responses HTTP boundary, without network access."""
import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import replay_record
from replay_server import hosted_tape_diagnostic
from replay_private_controls import MODERATION, is_archivable_control_event, private_archive_rejection
from replay_tape import TapeError, project_frame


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
    def test_rejected_control_subtypes_reveal_no_metadata_values(self):
        frames = [(0, b'data: {"type":"response.metadata","metadata":{"detail":"private field value"}}\n\n')]
        for subtype in ("guardian", "verification", "moderation", "safety buffering", "control"):
            reason = "unsupported provider " + subtype + " metadata"
            safe = hosted_tape_diagnostic(TapeError(reason), frames)
            self.assertEqual(safe["tape_error_category"], reason.replace(" ", "_"))
            self.assertEqual(safe["delivered_events"], {"response.metadata": 1})
            self.assertNotIn("private field value", json.dumps(safe))
            unknown = hosted_tape_diagnostic(TapeError(reason + " private exception value"), frames)
            self.assertEqual(unknown["tape_error_category"], "other_tape_error")
            self.assertNotIn("private exception value", json.dumps(unknown))

    def test_mixed_private_metadata_rejection_reports_no_sibling_name_or_value(self):
        # Native Responses permits mixed metadata. This project continues rejecting
        # an unknown sibling instead of presuming its replay semantics.
        secret = "fixture-never-in-diagnostic"
        event = {
            "type": "response.metadata",
            "metadata": {MODERATION: {"presentation": "inline"}, secret: {"placeholder": secret}},
        }
        frame = b'data: ' + json.dumps(event).encode() + b'\n\n'
        with self.assertRaisesRegex(TapeError, '^unsupported provider moderation metadata$') as raised:
            project_frame(frame, private_controls=True)
        diagnostic = hosted_tape_diagnostic(raised.exception, [(1, CREATED), (2, frame)], private_controls=True)
        self.assertEqual(diagnostic['private_moderation_rejection'], 'extra_metadata_fields')
        self.assertEqual(diagnostic['tape_error_category'], 'unsupported_provider_moderation_metadata')
        self.assertNotIn(secret, json.dumps(diagnostic))
        self.assertNotIn('private_moderation_rejection', hosted_tape_diagnostic(raised.exception, [(2, frame)]))
        self.assertNotIn('private_moderation_rejection', hosted_tape_diagnostic(
            TapeError('unsupported provider moderation metadata'), [(2, frame)], private_controls=True))

    def test_private_archive_failure_codes_follow_existing_guards(self):
        base = {"type":"response.metadata", "metadata":{MODERATION:{"presentation":"inline"}}}
        self.assertTrue(is_archivable_control_event(base))
        self.assertIsNone(private_archive_rejection(base))
        for event, code in [
                ({**base,"type":"fixture-unrecognized"}, "event_shape"),
                ({**base,"carrier-fixture":"private"}, "extra_envelope_fields"),
                ({**base,"metadata":[]}, "metadata_shape"),
                ({**base,"metadata":{MODERATION:["fixture"]}}, "moderation_value_kind"),
                ({**base,"metadata":{MODERATION:{"input":"fixture"}}}, "payload_not_storable"),
                ({**base,"response_id":"invalid identity value"}, "invalid_event_identity"),
                ({**base,"sequence_number":False}, "invalid_event_identity")]:
            with self.subTest(code=code):
                self.assertFalse(is_archivable_control_event(event))
                self.assertEqual(private_archive_rejection(event), code)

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
                    self.assertEqual(observed, {"post_attempted": True, "upstream_media_family": family})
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

    def test_hosted_completion_stops_at_the_terminal_frame_and_leaves_trailer_unread(self):
        trailer = b"data: private-trailer-not-valid-json\n\n"
        accepted = CREATED + COMPLETED
        for media in ({}, {"Content-Type": "text/event-stream"}, {"Content-Type": "application/octet-stream"}):
            with self.subTest(media=media), patch.object(replay_record.http.client, "HTTPSConnection") as connect:
                source = FakeResponse(accepted + trailer, media)
                connect.return_value.getresponse.return_value = source
                with replay_record.upstream_response(b"{}", AUTH) as frames:
                    self.assertEqual(list(frames), [CREATED, COMPLETED])
                self.assertEqual(source.tell(), len(accepted))

        # Codex accepts a completion-only typed stream. Its native SSE transport
        # need not wait for an optional response.created or a transport EOF.
        with patch.object(replay_record.http.client, "HTTPSConnection") as connect:
            source = FakeResponse(COMPLETED + trailer, {"Content-Type": "text/event-stream"})
            connect.return_value.getresponse.return_value = source
            with replay_record.upstream_response(b"{}", AUTH) as frames:
                self.assertEqual(list(frames), [COMPLETED])
            self.assertEqual(source.tell(), len(COMPLETED))

    def test_hosted_completion_requires_a_response_object_and_nonempty_string_id(self):
        invalid = ({}, {"response": None}, {"response": []}, {"response": {}},
                   {"response": {"id": 42}}, {"response": {"id": ""}})
        for envelope in invalid:
            event = {"type": "response.completed", **envelope, "private": "fixture-only"}
            terminal = b"data: " + json.dumps(event).encode() + b"\n\n"
            with self.subTest(envelope=envelope), patch.object(replay_record.http.client, "HTTPSConnection") as connect:
                source = FakeResponse(CREATED + terminal + COMPLETED, {"Content-Type": "text/event-stream"})
                connect.return_value.getresponse.return_value = source
                with self.assertRaises(replay_record.UpstreamError) as caught:
                    with replay_record.upstream_response(b"{}", AUTH) as frames:
                        self.assertEqual(next(frames), CREATED)
                        next(frames)
                self.assertEqual(str(caught.exception), "upstream_invalid_completion")
                self.assertEqual((caught.exception.status, caught.exception.media_family), (200, "event_stream"))
                self.assertEqual(source.tell(), len(CREATED + terminal))

    def test_local_endpoint_still_delivers_frames_through_eof(self):
        trailer = b"data: [DONE]\n\n"
        body = CREATED + COMPLETED + trailer
        with patch.object(replay_record.http.client, "HTTPConnection") as connect:
            source = FakeResponse(body, {"Content-Type": "text/event-stream"})
            connect.return_value.getresponse.return_value = source
            with replay_record.upstream_local_response(b"{}", {}, "http://127.0.0.1:4321/v1/responses") as frames:
                self.assertEqual(list(frames), [CREATED, COMPLETED, trailer])
            self.assertEqual(source.tell(), len(body))

    def test_local_transport_still_requires_event_stream(self):
        for headers in ({}, {"Content-Type": "application/octet-stream"}):
            with self.subTest(headers=headers), patch.object(replay_record.http.client, "HTTPConnection") as connect:
                source = FakeResponse(CREATED, headers)
                connect.return_value.getresponse.return_value = source
                with self.assertRaisesRegex(replay_record.UpstreamError, "^upstream_not_event_stream$"):
                    with replay_record.upstream_local_response(b"{}", {}, "http://127.0.0.1:4321/v1/responses"):
                        self.fail("unexpected local media fallback")
                self.assertEqual(source.tell(), 0)




    def test_hosted_uses_json_type_for_metadata_and_terminal_controls(self):
        meta = (b'event: codex.unrelated-label\n'
                b'data: {"type":"response.metadata","metadata":{"presentation":"fixture"}}\n\n')
        terminal = (b'event: account.unrelated-label\n'
                    b'data: {"type":"response.completed","response":{"id":"resp_1"},'
                    b'"metadata":{"presentation":"terminal-fixture"}}\n\n')
        source = io.BytesIO(CREATED + meta + terminal + b"unread trailer")
        self.assertEqual(list(replay_record._events(source, hosted=True)), [CREATED, meta, terminal])
        self.assertEqual(source.tell(), len(CREATED + meta + terminal))

    def test_hosted_failure_delivers_denial_and_stops_before_subsequent_frames(self):
        for kind in ("error", "response.failed", "response.incomplete", "response.cancelled"):
            denied = b'event: codex.other-label\ndata: ' + json.dumps({"type": kind}).encode() + b'\n\n'
            source = io.BytesIO(CREATED + denied + COMPLETED)
            frames = replay_record._events(source, hosted=True)
            self.assertEqual([next(frames), next(frames)], [CREATED, denied])
            with self.assertRaisesRegex(replay_record.UpstreamError, "^upstream_terminal_failure$"):
                next(frames)
            self.assertEqual(source.tell(), len(CREATED + denied))
        control = io.BytesIO(b'data: {"type":"codex.account","safety_buffering":{"fixture":true}}\n\n')
        with self.assertRaisesRegex(replay_record.UpstreamError, "^upstream_unsupported_control_envelope$"):
            list(replay_record._events(control, hosted=True))


if __name__ == "__main__":
    unittest.main()
