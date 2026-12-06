"""Exercise the separate acquire, private-audit and replay decisions for ignored message data."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from replay_tape import (TapeError, frame_bytes, load_tape, load_tape_for_private_audit,
                         make_exchange, request_signature, safe_api_schema_shape, validate_public_api_event,
                         write_tape)


def event_sequence(metadata):
    item = {"type": "message", "role": "assistant", "id": "msg_test", "content": [],
            "metadata": metadata}
    return [{"type": "response.output_item.added", "item": item},
            {"type": "response.output_item.done", "item": item},
            {"type": "response.completed", "response": {"id": "resp_test", "output": [item]}}]


class PrivateMessageAnnotations(unittest.TestCase):
    def test_direct_telemetry_roundtrips_on_native_calls_and_reasoning(self):
        telemetry = {"content_token_count": 3, "create_time": 1.25}
        for item in ({"type": "function_call", "arguments": '{"cmd":"pwd"}', "call_id": "call_1",
                      "name": "exec_command", "namespace": "functions"},
                     {"type": "custom_tool_call", "input": "fixture", "call_id": "call_2", "name": "patch"},
                     {"type": "reasoning", "summary": [], "encrypted_content": None}):
            events = event_sequence(telemetry)
            for event in events:
                candidate = {**item, "metadata": telemetry}
                if "item" in event:
                    event["item"] = candidate
                else:
                    event["response"]["output"] = [candidate]
                with self.subTest(kind=item["type"], event=event["type"]):
                    self.assertEqual(validate_public_api_event(event, private_controls=True), 1)
                    with self.assertRaises(TapeError):
                        validate_public_api_event(event)
                    for unknown, issue in (({"measurement": 1}, "unreviewed_item_annotation"),
                                           ({"action_review": "pass"}, "potential_intervention")):
                        candidate["metadata"] = unknown
                        with self.assertRaises(TapeError) as failure:
                            validate_public_api_event(event, private_controls=True, archive=True)
                        shape = failure.exception.api_schema_shape
                        self.assertEqual((shape['item_type'], shape['check']), (item['type'], issue))
                        self.assertTrue(safe_api_schema_shape(shape, reason=str(failure.exception)))
                    candidate["metadata"] = telemetry
            wire = [(n * 10, ("data: " + json.dumps(e) + "\n\n").encode()) for n, e in enumerate(events, 1)]
            exchange = make_exchange(request_signature({"input": "fixture"}, public_api=True), wire,
                                     private_controls=True)
            self.assertEqual(list(frame_bytes(exchange)), wire)

    def test_known_and_unreviewed_data_have_distinct_private_dispositions(self):
        for meta, visibility in [
                ({"content_token_count": 13, "create_time": 1.5,
                  "turn_id": "12345678-aaaa-bbbb-cccc-123456789012"}, "private_provider_controls"),
                ({"unfamiliar_measurement": [2, None]}, "private_archive_only"),
                ({"content_token_count": False}, "private_archive_only")]:
            with self.subTest(visibility=visibility), tempfile.TemporaryDirectory() as tmp:
                wire = [(index * 10, ("data: " + json.dumps(event) + "\n\n").encode())
                        for index, event in enumerate(event_sequence(meta), 1)]
                signature = request_signature({"input": "fixture"}, public_api=True)
                exchange = make_exchange(signature, wire, private_controls=True)
                self.assertEqual(list(frame_bytes(exchange)), wire)
                with self.assertRaises(TapeError):
                    make_exchange(signature, wire)
                path = Path(tmp) / "private.json"
                write_tape(path, "intervals", [exchange], private_controls=True)
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                audit = load_tape_for_private_audit(path)
                self.assertEqual((audit["version"], audit["visibility"]), (2, visibility))
                self.assertEqual(list(frame_bytes(audit["exchanges"][0])), wire)
                if visibility == "private_archive_only":
                    with self.assertRaisesRegex(TapeError, "offline review"):
                        load_tape(path, private_controls=True)
                    audit["visibility"] = "private_provider_controls"
                    path.write_text(json.dumps(audit))
                    with self.assertRaisesRegex(TapeError, "offline review"):
                        load_tape(path, private_controls=True)
                else:
                    self.assertEqual(load_tape(path, private_controls=True), audit)
                audit.pop("visibility")
                audit["version"] = 1
                path.write_text(json.dumps(audit))
                with self.assertRaisesRegex(TapeError, "unsupported public API output item"):
                    load_tape(path)

    def test_seen_controls_and_ambiguous_data_stop_even_during_acquisition(self):
        for meta, reason in (({"future": [{"requires_sign_in": True}]}, "potential_intervention"),
                             ({"foo": "verification_required"}, "potential_intervention"),
                             ({"guardian": {"requires_review": False}}, "potential_intervention"),
                             ({"password": "fixture"}, "sensitive_or_private_data"),
                             ({"note": "arbitrary prose in a fixture"}, "unbounded_or_ambiguous")):
            for event in event_sequence(meta):
                with self.subTest(reason=reason, event=event["type"]):
                    with self.assertRaises(TapeError) as error:
                        validate_public_api_event(event, private_controls=True, archive=True)
                    shape = error.exception.api_schema_shape
                    self.assertTrue(safe_api_schema_shape(shape, reason=str(error.exception)))
                    self.assertEqual((shape["layer"], shape["check"]), ("item_metadata", reason))
                    self.assertNotIn("fixture", json.dumps(shape))

    def test_metadata_exception_cannot_alter_role_item_or_control_scope(self):
        generic = {"content_token_count": 1}
        first, _, last = event_sequence(generic)
        for event in ({**first, "item": {**first["item"], "role": "user"}},
                      {**first, "item": {"type": "function_call", "name": "shell", "metadata": generic}},
                      {**first, "metadata": generic},
                      {**last, "response": {**last["response"], "moderation": {"required": True}}},
                      {**first, "item": {**first["item"], "content": [{"type": "refusal", "refusal": "fixture"}]}}):
            with self.subTest(event=event["type"]), self.assertRaises(TapeError):
                validate_public_api_event(event, private_controls=True, archive=True)
