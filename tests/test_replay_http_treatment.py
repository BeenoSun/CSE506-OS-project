"""Ensure hosted replay preserves native header treatment using only reviewed values."""
import hashlib
import http.client
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from replay_http_treatment import (
    ENABLED, FASTER_MODEL, private_treatment, read_treatment, treatment_digest, validate_treatment,
)
from replay_record import UpstreamError, _response_stream
from replay_tape import TapeError, load_tape, make_exchange, request_signature, write_tape


TERMINAL = b'data: {"type":"response.completed","response":{"id":"resp_fixture"}}\n\n'
MODEL = "gpt-6.2-sol"
PRIVATE = "fixture-private-account-value"


def fake_upstream(test_case, headers=()):
    # Use the real HTTPResponse header parser so repeated fields have wire semantics.
    wire = io.BytesIO((
        "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
        + "".join(f"{key}: {value}\r\n" for key, value in headers) + "\r\n"
    ).encode("ascii") + TERMINAL)
    socket = Mock()
    socket.makefile.return_value = wire
    response = http.client.HTTPResponse(socket)
    response.begin()
    test_case.addCleanup(response.close)
    return response, wire


class HttpTreatmentTests(unittest.TestCase):
    def test_absent_and_presence_only_native_header_have_distinct_representations(self):
        self.assertIsNone(read_treatment(fake_upstream(self)[0]))
        for enabled in ("false", "true", "", PRIVATE):
            with self.subTest(enabled=enabled):
                observed = read_treatment(fake_upstream(self, [(ENABLED, enabled)])[0])
                self.assertEqual(observed, {"enabled_header_present": True, "faster_model": None})
                self.assertTrue(validate_treatment(observed))

    def test_recognized_fallback_is_reproduced_without_retaining_header_values_or_other_headers(self):
        for enabled in (False, True):
            headers = [(FASTER_MODEL.title(), MODEL), ("x-request-id", PRIVATE), ("set-cookie", PRIVATE)]
            if enabled:
                headers.append((ENABLED, PRIVATE))
            response, source = fake_upstream(self, headers)
            start = source.tell()
            connection, observed = Mock(), {}
            connection.getresponse.return_value = response
            with _response_stream(connection, "/responses", b"{}", {}, hosted=True,
                                  media_observation=observed) as frames:
                self.assertEqual(source.tell(), start)
                self.assertEqual(next(frames), TERMINAL)
            expected = {"enabled_header_present": enabled, "faster_model": MODEL}
            self.assertEqual(observed, {"post_attempted": True, "upstream_media_family": "event_stream",
                                        "http_safety_treatment": expected})
            encoded = json.dumps(expected, sort_keys=True, separators=(",", ":")).encode()
            self.assertEqual(treatment_digest(expected), hashlib.sha256(encoded).hexdigest())
            self.assertNotIn(PRIVATE, json.dumps(observed))
            connection.close.assert_called_once()

    def test_public_empty_and_first_physical_fallback_match_native_values(self):
        for values, expected in [
            ([""], ""),
            (["", MODEL], ""),
            ([MODEL, MODEL], MODEL),
            ([MODEL, PRIVATE], MODEL),
            (["gpt-5.4-mini", MODEL], "gpt-5.4-mini"),
        ]:
            with self.subTest(values=values):
                response, _ = fake_upstream(self, [(FASTER_MODEL, value) for value in values])
                result = read_treatment(response)
                self.assertEqual(result, {"enabled_header_present": False, "faster_model": expected})
                self.assertTrue(validate_treatment(result))
                self.assertFalse(private_treatment(result))
        response, _ = fake_upstream(self)
        self.assertIsNone(read_treatment(response))
        # Separately present but empty differs from a missing faster-model field.
        response, _ = fake_upstream(self, [(ENABLED, "false"), (FASTER_MODEL, "")])
        self.assertEqual(read_treatment(response), {"enabled_header_present": True, "faster_model": ""})

    def test_public_aliases_and_private_native_model_are_kept_separate(self):
        for model in ("gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-sol", "gpt-6.1-terra",
                      "gpt-6-sol", "gpt-6-astra", "gpt-5.4", "gpt-5.4-mini"):
            expected = {"enabled_header_present": False, "faster_model": model}
            self.assertTrue(validate_treatment(expected))
            self.assertTrue(validate_treatment(expected, private_controls=True))
            self.assertFalse(private_treatment(expected))
        for model in ("gpt-6.2-course-preview", "research-faster-model"):
            headers = [(FASTER_MODEL, model), (FASTER_MODEL, MODEL), ("set-cookie", PRIVATE)]
            expected = {"enabled_header_present": False, "faster_model": model}
            self.assertFalse(validate_treatment(expected))
            self.assertTrue(validate_treatment(expected, private_controls=True))
            self.assertTrue(private_treatment(expected))
            response, source = fake_upstream(self, headers)
            with self.assertRaisesRegex(ValueError, "^unsupported HTTP safety treatment$"):
                read_treatment(response)
            self.assertEqual(read_treatment(response, private_controls=True), expected)
            start = source.tell()
            connection, observed = Mock(), {}
            connection.getresponse.return_value = response
            with _response_stream(connection, "/responses", b"{}", {}, hosted=True,
                                  private_controls=True, media_observation=observed) as frames:
                self.assertEqual(start, source.tell())
                self.assertEqual(list(frames), [TERMINAL])
            self.assertEqual(observed["http_safety_treatment"], expected)
            self.assertNotIn(PRIVATE, json.dumps(observed))

    def test_unsupported_fallback_fails_before_body_and_evidence_excludes_the_raw_value(self):
        def assert_refused(wire_values, private_controls, issue):
            headers = [(FASTER_MODEL, value) for value in wire_values]
            response, source = fake_upstream(self, headers)
            start = source.tell()
            connection, observed = Mock(), {}
            connection.getresponse.return_value = response
            with self.assertRaises(UpstreamError) as caught:
                with _response_stream(connection, "/responses", b"{}", {}, hosted=True,
                                      private_controls=private_controls, media_observation=observed):
                    self.fail("unsupported header was accepted")
            self.assertEqual(str(caught.exception), "upstream_unsupported_http_safety_treatment")
            self.assertEqual((caught.exception.status, caught.exception.media_family), (200, "event_stream"))
            self.assertEqual(caught.exception.treatment_issue, issue)
            self.assertEqual(source.tell(), start)
            self.assertTrue(observed["post_attempted"])
            self.assertEqual(observed["upstream_media_family"], "event_stream")
            self.assertNotIn("http_safety_treatment", observed)
            self.assertNotIn(wire_values[0], json.dumps(observed))
            self.assertNotIn(wire_values[0], str(vars(caught.exception)))
            connection.close.assert_called_once()

        # A second physical field cannot make an invalid first value valid.
        assert_refused(["research-faster-model", MODEL], False, "private_scope_required")
        for values in ([MODEL + ", gpt-5.4"], ["https://fixture.invalid/" + PRIVATE],
                       ["a@fixture.invalid"], ["path:fixture/model"], ["Research-Faster-Model"],
                       ["-".join(["abc"] * 21)], ["a1b2c3d4" * 6], ["sk-fixture-credential-secret"]):
            for private_controls in (False, True):
                with self.subTest(shape=values[0][:7], private=private_controls):
                    assert_refused(values, private_controls, "unsafe_or_unrepresentable")

        for model in ("tier\nother", "tier\x00other", b"gpt-5.4"):
            self.assertFalse(validate_treatment({"enabled_header_present": True, "faster_model": model},
                                                private_controls=True))

    def test_known_treatment_cannot_be_silently_lost_without_capture(self):
        response, stream = fake_upstream(self, [(FASTER_MODEL, MODEL)])
        connection = Mock()
        connection.getresponse.return_value = response
        start = stream.tell()
        with self.assertRaises(UpstreamError) as caught:
            with _response_stream(connection, "/responses", b"{}", {}, hosted=True):
                self.fail("treatment was silently dropped")
        self.assertEqual(caught.exception.treatment_issue, "treatment_capture_unavailable")
        self.assertEqual(stream.tell(), start)

    def test_tape_rejects_injected_or_noncanonical_treatment(self):
        signature = request_signature({"input": "public fixture"}, hosted=True)
        exchange = make_exchange(signature, [(1, TERMINAL)])
        candidates = (
            None,
            {},
            {"enabled_header_present": False, "faster_model": None},
            {"enabled_header_present": 1, "faster_model": MODEL},
            {"enabled_header_present": True, "faster_modle": MODEL},
            {"enabled_header_present": False, "faster_model": PRIVATE},
            {"enabled_header_present": True, "faster_model": {"ref": PRIVATE}},
            {"enabled_header_present": False, "faster_model": MODEL, "raw_id": PRIVATE},
        )
        accepted = {"enabled_header_present": False, "faster_model": MODEL}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tape.json"
            write_tape(path, "intervals", [{**exchange, "http_safety_treatment": accepted}])
            tape = load_tape(path)
            self.assertEqual(tape["exchanges"][0]["http_safety_treatment"], accepted)
            for bad in candidates:
                with self.subTest(bad=bad):
                    self.assertFalse(validate_treatment(bad))
                    tape["exchanges"][0]["http_safety_treatment"] = bad
                    path.write_text(json.dumps(tape))
                    with self.assertRaisesRegex(TapeError, "^invalid exchange$"):
                        load_tape(path)


if __name__ == "__main__":
    unittest.main()
