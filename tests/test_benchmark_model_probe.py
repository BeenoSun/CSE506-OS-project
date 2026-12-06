import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import probe_benchmark_model as gate


class ModelVisibilityTests(unittest.TestCase):
    def seen(self, http_status, body):
        result = {}
        connection = Mock()
        response = connection.getresponse.return_value
        response.status = http_status
        response.read.return_value = body
        with patch.object(gate.http.client, "HTTPSConnection", return_value=connection) as factory:
            outcome = gate.probe(b"dummy", result)
        self.assertEqual(factory.call_args.args, ("api.openai.com",))
        ctx = factory.call_args.kwargs["context"]
        self.assertTrue(ctx.check_hostname)
        self.assertEqual(ctx.verify_mode, gate.ssl.CERT_REQUIRED)
        connection.request.assert_called_once_with("GET", "/v1/models/gpt-6.2-sol",
                                                    headers={"Authorization": b"Bearer dummy"})
        connection.close.assert_called_once()
        response.read.assert_called_once_with(gate.LIMIT + 1)
        return outcome, result

    def test_exact_identity(self):
        for identifier, expected in ((gate.MODEL, "model_visible"), ("another-model", "metadata_response_mismatch")):
            with self.subTest(identifier=identifier):
                outcome, result = self.seen(200, json.dumps({"object": "model", "id": identifier}).encode())
                self.assertEqual((outcome, result), (expected, {"metadata_get_attempts": 1, "http_status": 200}))

    def test_redaction_and_redirect(self):
        for status, code, expected in ((404, "model_not_found", "model_not_visible"),
                                       (403, "sensitive-unrecognized-code", "access_denied"),
                                       (302, None, "metadata_http_error")):
            with self.subTest(status=status):
                body = {"error": {"code": code, "message": "private detail"}}
                outcome, result = self.seen(status, json.dumps(body).encode())
                self.assertEqual(outcome, expected)
                self.assertNotIn("private detail", str(result))
                self.assertNotIn("sensitive-unrecognized-code", str(result))
                self.assertEqual(result.get("provider_error_code"), code if status == 404 else None)

    def test_oversize_response_is_inconclusive(self):
        outcome, _ = self.seen(200, b" " * (gate.LIMIT + 1))
        self.assertEqual(outcome, "metadata_response_too_large")
        outcome, _ = self.seen(200, b"{")
        self.assertEqual(outcome, "metadata_response_mismatch")


if __name__ == "__main__":
    unittest.main()
