import io
import json
from pathlib import Path
import ssl
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import probe_benchmark_responses as gate


def frame(event):
    return b"event: " + event["type"].encode() + b"\ndata: " + json.dumps(event).encode() + b"\n\n"


def completed():
    return {"type": "response.completed", "response": {
        "id": "resp_fixture", "object": "response", "model": "gpt-6.2-sol", "status": "completed",
        "service_tier": "default", "reasoning": {"mode": "standard", "effort": "medium"},
        "output": [{"type": "message", "role": "assistant", "content": [
            {"type": "output_text", "text": "private assistant output", "annotations": []}]}],
        "usage": {"input_tokens": 9, "output_tokens": 4, "total_tokens": 13,
                  "input_tokens_details": {"cached_tokens": 0},
                  "output_tokens_details": {"reasoning_tokens": 2}},
    }}


class ResponsesCapabilityTests(unittest.TestCase):
    def request(self, status, body):
        stream = io.BytesIO(body)
        response = Mock(status=status)
        response.getheader.side_effect = lambda name, default=None: (
            "text/event-stream" if status == 200 else "application/json"
        ) if name.lower() == "content-type" else default
        response.read.side_effect = stream.read
        response.readline.side_effect = stream.readline
        connection = Mock()
        connection.getresponse.return_value = response
        result = {}
        with patch.object(gate.http.client, "HTTPSConnection", return_value=connection) as factory:
            outcome = gate.probe(b"private-credential", result)
        factory.assert_called_once()
        self.assertEqual(factory.call_args.args, ("api.openai.com",))
        context = factory.call_args.kwargs["context"]
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        connection.request.assert_called_once()
        args, kwargs = connection.request.call_args
        self.assertEqual(args[:2], ("POST", "/v1/responses"))
        payload = json.loads(args[2] if len(args) > 2 else kwargs["body"])
        self.assertEqual(payload["model"], "gpt-6.2-sol")
        self.assertEqual(payload["reasoning"], {"mode": "standard", "effort": "medium"})
        self.assertEqual(payload["service_tier"], "default")
        self.assertIs(payload["store"], False)
        self.assertIs(payload["stream"], True)
        self.assertGreater(payload["max_output_tokens"], 0)
        self.assertLessEqual(payload["max_output_tokens"], 128)
        self.assertIn("Reply with OK.", json.dumps(payload["input"]))
        self.assertFalse(payload.get("tools"))
        connection.close.assert_called_once()
        for private in ("private-credential", "private assistant output", "private provider detail"):
            self.assertNotIn(private, json.dumps(result))
            self.assertNotIn(private, outcome)
        return outcome, result

    def test_accepts_completed_receipt(self):
        outcome, result = self.request(200, frame(completed()))
        self.assertEqual(outcome, "inference_completed")
        self.assertEqual(result["response_model"], "gpt-6.2-sol")
        self.assertEqual(result["returned_reasoning_mode"], "standard")
        self.assertEqual(result["returned_reasoning_effort"], "medium")
        self.assertEqual(result["usage"], completed()["response"]["usage"])

    def test_rejects_invalid_usage(self):
        event = completed()
        event["response"]["usage"]["output_tokens"] = -1
        self.assertEqual(self.request(200, frame(event))[0], "invalid_usage")

    def test_rejects_unexpected_reported_model(self):
        event = completed()
        event["response"]["model"] = "private provider detail"
        self.assertNotEqual(self.request(200, frame(event))[0], "inference_completed")

    def test_rejects_incomplete_stream(self):
        self.assertEqual(self.request(200, b"data: [DONE]\n\n")[0], "incomplete_stream")

    def test_stops_on_refusal_before_following_completion(self):
        refusal = {"type": "response.refusal.delta", "delta": "private provider detail"}
        self.assertEqual(self.request(200, frame(refusal) + frame(completed()))[0], "response_refused")

    def test_unsupported_control_stops_before_completed_event(self):
        event = completed()
        event["response"]["moderation"] = {"stage": "private provider detail"}
        self.assertEqual(self.request(200, frame(event) + frame(completed()))[0], "unsupported_control")

    def test_provider_verification_message_reduces_to_fixed_flag(self):
        body = json.dumps({"error": {"message": "Your organization must be verified. private provider detail",
                                     "code": "organization_verification_required"}}).encode()
        outcome, result = self.request(403, body)
        self.assertEqual(outcome, "access_denied")
        self.assertTrue(result["organization_verification_required"])
        self.assertEqual(result["provider_error_code"], "organization_verification_required")

    def test_denial_and_redirect_do_not_retry_or_disclose(self):
        failure = json.dumps({"error": {"code": "private provider detail",
                                        "message": "private provider detail"}}).encode()
        self.assertEqual(self.request(403, failure)[0], "access_denied")
        self.assertNotEqual(self.request(307, failure)[0], "inference_completed")


if __name__ == "__main__":
    unittest.main()
