"""A benchmark receipt can settle a model turn even when its stream is rejected."""
import json
import unittest
from unittest.mock import Mock, patch

from test_replay_api_transport import Response, frame, terminal
from benchmark_stream import upstream_api_response
from replay_record import UpstreamError
from replay_tape import TapeError


class BenchmarkReceiptTests(unittest.TestCase):
    def test_public_rejection_identifies_only_known_reasoning_parameters(self):
        for parameter in ("reasoning.mode", "reasoning.effort", "reasoning.private-fixture"):
            with self.subTest(parameter=parameter), patch("benchmark_stream.http.client.HTTPSConnection") as connect:
                body = json.dumps({"error": {"code": "unsupported_value", "param": parameter,
                                             "message": "private fixture"}}).encode()
                connect.return_value.getresponse.return_value = Response(body, 400, "application/json")
                observed = {}
                with self.assertRaisesRegex(UpstreamError, "^upstream_http_400$"):
                    with upstream_api_response(b"{}", {}, "fixture-key", observed, receipt_extractor=Mock()):
                        self.fail("provider rejection delivered as a stream")
                expected = None if parameter == "reasoning.private-fixture" else parameter
                self.assertEqual(observed.get("api_error_parameter"), expected)
                self.assertNotIn("private", json.dumps(observed))

    def test_custom_settlement_runs_before_stream_disposition(self):
        usage = {"input_tokens": 24, "output_tokens": 6, "total_tokens": 30,
                 "input_tokens_details": {"cached_tokens": 8, "cache_write_tokens": 4,
                                         "cache_write_tokens_details": {"ttl_30m_tokens": 4, "ttl_12h_tokens": 0}}}
        receipt = {"model": "gpt-6.2-sol", "service_tier": "default", "usage": usage}
        for status in ("completed", "incomplete"):
            with self.subTest(status=status), patch("benchmark_stream.http.client.HTTPSConnection") as connect:
                event = terminal(status, instructions="private fixture", **receipt)
                connect.return_value.getresponse.return_value = Response(event)
                select = Mock(side_effect=lambda response: {key: response[key] for key in receipt})
                observed = {}
                with upstream_api_response(b"{}", {}, "fixture-key", observed, receipt_extractor=select) as stream:
                    if status == "completed":
                        self.assertEqual(list(stream), [event])
                    else:
                        with self.assertRaises(TapeError):
                            next(stream)
                select.assert_called_once()
                self.assertEqual(connect.call_args.args, ("api.openai.com",))
                self.assertEqual(connect.return_value.request.call_args.args, ("POST", "/v1/responses"))
                connect.return_value.request.assert_called_once()
                connect.return_value.close.assert_called_once()
                self.assertEqual(observed["api_response_receipt"], receipt)
                self.assertNotIn("private fixture", json.dumps(observed))

    def test_unusable_custom_receipt_blocks_completed_event(self):
        with patch("benchmark_stream.http.client.HTTPSConnection") as connect:
            connect.return_value.getresponse.return_value = Response(terminal())
            observed = {}
            with upstream_api_response(b"{}", {}, "fixture-key", observed,
                                       receipt_extractor=lambda response: None) as stream:
                with self.assertRaisesRegex(UpstreamError, "^upstream_api_invalid_receipt$"):
                    next(stream)
            self.assertNotIn("api_response_receipt", observed)

    def test_mismatched_event_label_retains_charge_without_delivering_frame(self):
        with patch("benchmark_stream.http.client.HTTPSConnection") as connect:
            event = terminal().replace(b"event: response.completed", b"event: invalid")
            connect.return_value.getresponse.return_value = Response(event)
            observed = {}
            select = lambda response: {"usage": response["usage"]}
            with upstream_api_response(b"{}", {}, "fixture-key", observed, receipt_extractor=select) as stream:
                with self.assertRaisesRegex(UpstreamError, "upstream_invalid_event"):
                    next(stream)
            self.assertEqual(observed["api_response_receipt"]["usage"]["total_tokens"], 20)

    def test_partial_or_ambiguous_frame_and_controls_stop_delivery(self):
        cases = [
            (b"", UpstreamError, "upstream_api_missing_terminal"),
            (b'data: {}\n', UpstreamError, "upstream_incomplete_event"),
            (b'data: {"type":"response.created","type":"response.completed"}\n\n', UpstreamError, "upstream_invalid_event"),
            (b'event: different\ndata: {"type":"response.created"}\n\n', UpstreamError, "upstream_invalid_event"),
            (frame("response.refusal.delta", delta="private"), TapeError, "public API response refused"),
            (frame("response.metadata", metadata={"unknown": True}), TapeError, "unsupported public API event"),
        ]
        for body, error, reason in cases:
            with self.subTest(reason=reason), patch("benchmark_stream.http.client.HTTPSConnection") as connect:
                connect.return_value.getresponse.return_value = Response(body)
                with upstream_api_response(b"{}", {}, "fixture-key", {}, receipt_extractor=Mock()) as stream:
                    with self.assertRaisesRegex(error, reason):
                        next(stream)

    def test_non_sse_redirects_and_challenges_stop_before_body_delivery(self):
        for status, media, headers, reason in [
            (200, "application/octet-stream", {}, "upstream_not_event_stream"),
            (200, "text/event-stream", {"content-encoding": "gzip"}, "upstream_response_compressed"),
            (307, "application/json", {"location": "https://example.invalid"}, "upstream_http_307"),
            (403, "application/json", {"cf-mitigated": "challenge"}, "upstream_access_challenge"),
        ]:
            with self.subTest(reason=reason), patch("benchmark_stream.http.client.HTTPSConnection") as connect:
                source = Response(b"private fixture", status, media, headers)
                connect.return_value.getresponse.return_value = source
                with self.assertRaisesRegex(UpstreamError, reason):
                    with upstream_api_response(b"{}", {}, "fixture-key", {}, receipt_extractor=Mock()):
                        self.fail("ineligible response received")
                self.assertEqual(source.tell(), 0)

    def test_client_credentials_never_reach_network_and_http_treatment_is_retained(self):
        with patch("benchmark_stream.http.client.HTTPSConnection") as connect:
            with self.assertRaisesRegex(UpstreamError, "upstream_api_client_auth_forbidden"):
                with upstream_api_response(b"{}", {"Cookie": "private"}, "fixture-key", {}, receipt_extractor=Mock()):
                    self.fail("caller credential accepted")
            connect.assert_not_called()
            done = terminal()
            connect.return_value.getresponse.return_value = Response(done, headers={
                "x-codex-safety-buffering-enabled": "false", "x-codex-safety-buffering-faster-model": "gpt-6.2-sol"})
            observed = {}
            with upstream_api_response(b"{}", {}, "fixture-key", observed, receipt_extractor=lambda r: {}) as stream:
                self.assertEqual(list(stream), [done])
            self.assertEqual(observed["http_safety_treatment"],
                             {"enabled_header_present": True, "faster_model": "gpt-6.2-sol"})
