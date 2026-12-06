"""Offline coverage of the public Responses events accepted for Codex fixture tapes."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from replay_tape import (TapeError, frame_bytes, load_tape, make_exchange, project_frame, request_signature,
                         safe_api_schema_shape, validate_public_api_event, write_tape)


def frame(event):
    return ("event: " + event["type"] + "\r\ndata: " +
            json.dumps(event, ensure_ascii=False) + "\r\n\r\n").encode()


def response(status, items=()):
    return {"id": "resp_fixture", "object": "response", "status": status,
            "output": list(items), "error": None, "incomplete_details": None}


def assistant(part):
    return {"id": "msg_fixture", "type": "message", "role": "assistant", "status": "completed",
            "content": [part]}


def complete(*items):
    return {"type": "response.completed", "response": response("completed", items)}


def item_event(item, *, done=True):
    return {"type": "response.output_item." + ("done" if done else "added"),
            "output_index": 0, "item": item}


class PublicApiTapeTests(unittest.TestCase):
    def test_inert_null_metric_and_lifecycle_padding_roundtrip_losslessly(self):
        event = {**complete(), 'obfuscation': 'abcXYZ123'}
        event['response']['response_latency_ms'] = None
        raw = frame(event)
        exchange = make_exchange(request_signature({'input': 'Fixture.'}, public_api=True), [(31, raw)])
        self.assertEqual(list(frame_bytes(exchange)), [(31, raw)])
        event['response']['response_latency_ms'] = 2
        with self.assertRaisesRegex(TapeError, 'unsupported public API response fields'):
            validate_public_api_event(event)

    def test_schema_rejections_report_only_bounded_field_names_and_json_kinds(self):
        for layer, extension, reason in (
            ('event', {'model': 'private-fixture'}, 'unsupported public API lifecycle event fields'),
            ('response', {'cache_duration_metrics': 1, 'owner@example.invalid': ['private-fixture']},
             'unsupported public API response fields'),
            ('response', {'content_filters': {'unknown': 'private-fixture'}},
             'unsupported public API response control'),
            ('response', {'billing': {'payer': 'private-fixture'}}, 'invalid public API response field'),
        ):
            event = complete()
            (event if layer == 'event' else event['response']).update(extension)
            with self.subTest(reason=reason), self.assertRaisesRegex(TapeError, reason) as caught:
                validate_public_api_event(event)
            shape = caught.exception.api_schema_shape
            self.assertTrue(safe_api_schema_shape(shape))
            self.assertEqual((shape['event'], shape['layer']), ('response.completed', layer))
            self.assertNotIn('private-fixture', json.dumps(shape))
            self.assertNotIn('owner@', json.dumps(shape))
            self.assertFalse(safe_api_schema_shape({**shape, 'fields': ['secret_project_name']}))
            if 'cache_duration_metrics' in extension:
                self.assertEqual(shape['fields'], ['cache_duration_metrics'])
                self.assertEqual(shape['value_kinds'], ['number'])
                self.assertEqual((shape['other_field_count'], shape['other_kinds']), (1, {'array': 1}))

    def test_client_text_and_tool_arguments_survive_with_original_offsets(self):
        args = '{"cmd":"python3 -m unittest -v"}'
        source = "*** Begin Patch\n*** End Patch"
        content = {"type": "output_text", "text": "Fixture ✓", "annotations": []}
        message = assistant(content)
        function = {"id": "fc_fixture", "type": "function_call", "call_id": "call_test",
                    "name": "exec_command", "arguments": args, "status": "completed"}
        custom = {"id": "ctc_fixture", "type": "custom_tool_call", "call_id": "call_patch",
                  "name": "apply_patch", "input": source, "status": "completed"}
        text_fields = {"item_id": message["id"], "output_index": 0, "content_index": 0}
        fn_fields = {"item_id": function["id"], "output_index": 1}
        custom_fields = {"item_id": custom["id"], "output_index": 2}
        events = [
            {"type": "response.created", "response": response("in_progress")},
            {"type": "response.in_progress", "response": response("in_progress")},
            {"type": "response.content_part.added", "part": {**content, "text": ""}, **text_fields},
            {"type": "response.output_text.delta", "delta": content["text"], **text_fields},
            {"type": "response.output_text.done", "text": content["text"], **text_fields},
            {"type": "response.content_part.done", "part": content, **text_fields},
            item_event(message),
            {"type": "response.function_call_arguments.delta", "delta": args, **fn_fields},
            {"type": "response.function_call_arguments.done", "name": "exec_command",
             "arguments": args, **fn_fields},
            {**item_event(function), "output_index": 1},
            {"type": "response.custom_tool_call_input.delta", "delta": source, **custom_fields},
            {"type": "response.custom_tool_call_input.done", "input": source, **custom_fields},
            {**item_event(custom), "output_index": 2}, complete(message, function, custom),
        ]
        original = []
        for seq, value in enumerate(events):
            event = {**value, "sequence_number": seq}
            validate_public_api_event(event)
            wire = frame(event)
            self.assertEqual(project_frame(wire), wire)
            original.append((11 + 17 * seq, wire))
        signature = request_signature({"input": "Disposable fixture."}, public_api=True)
        exchange = make_exchange(signature, original, headers_ns=10)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "intervals.json"
            write_tape(path, "intervals", [exchange])
            found = list(frame_bytes(load_tape(path)["exchanges"][0]))
            self.assertEqual(found, original)

    def test_opaque_reasoning_input_is_valid_and_gets_the_existing_digest_projection(self):
        opaque = "fixture-opaque-provider-bytes"
        item = {"type": "reasoning", "id": "rs_fixture", "summary": [], "encrypted_content": opaque}
        for event in (item_event(item), complete(item)):
            with self.subTest(kind=event["type"]):
                validate_public_api_event(event)
                encoded = project_frame(frame(event))
                self.assertNotIn(opaque.encode(), encoded)
                self.assertIn(hashlib.sha256(opaque.encode()).hexdigest().encode(), encoded)

    def test_refusal_is_detected_at_each_documented_output_location(self):
        part = {"type": "refusal", "refusal": "fixture refusal"}
        message = assistant(part)
        for event in (
            {"type": "response.refusal.delta", "delta": "fixture"},
            {"type": "response.refusal.done", "refusal": part["refusal"]},
            {"type": "response.content_part.added", "part": part},
            {"type": "response.content_part.done", "part": part},
            item_event(message, done=False), item_event(message), complete(message),
        ):
            with self.subTest(kind=event["type"]), self.assertRaises(TapeError):
                validate_public_api_event(event)

    def test_terminal_status_must_agree_with_successful_completion(self):
        for kind, status in (("response.failed", "failed"), ("response.incomplete", "incomplete"),
                             ("response.cancelled", "cancelled"), ("response.canceled", "canceled"),
                             ("error", "failed")):
            with self.subTest(kind=kind), self.assertRaises(TapeError):
                validate_public_api_event({"type": kind, "response": response(status)})
        for status in ("failed", "incomplete", "cancelled", "canceled", "queued", "in_progress"):
            with self.subTest(status=status), self.assertRaises(TapeError):
                validate_public_api_event({"type": "response.completed", "response": response(status)})

    def test_empty_response_controls_and_active_treatment_have_distinct_outcomes(self):
        fields = (("moderation", {}, {"status": "review"}),
                  ("access_programs", [], ["fixture-access-program"]),
                  ("input_transformations", [], [{"type": "fixture-transformation"}]))
        for kind, status in (("response.created", "in_progress"), ("response.completed", "completed")):
            for name, empty, active in fields:
                for allowed in (None, empty):
                    with self.subTest(kind=kind, name=name, allowed=allowed):
                        validate_public_api_event({"type": kind, "response": {**response(status), name: allowed}})
                with self.subTest(kind=kind, name=name, active=True), self.assertRaises(TapeError):
                    validate_public_api_event({"type": kind, "response": {**response(status), name: active}})

    def test_unknown_events_items_and_tool_approval_requests_stop_validation(self):
        with self.assertRaises(TapeError):
            validate_public_api_event({"type": "response.future.event"})
        for kind in ("mcp_approval_request", "future_output_item"):
            item = {"type": kind, "id": "item_fixture"}
            for event in (item_event(item, done=False), item_event(item), complete(item)):
                with self.subTest(item=kind, event=event["type"]), self.assertRaises(TapeError):
                    validate_public_api_event(event)

    def test_unsupported_control_envelope_stops_even_with_ordinary_output(self):
        regular = {"type": "response.output_text.delta", "item_id": "msg_fixture",
                   "content_index": 0, "output_index": 0, "delta": "Fixture text"}
        for control in ({"safety_buffering": {"enabled": True}},
                        {"metadata": {"guardian": {"requires_review": True}}},
                        {"metadata": {"future_provider_control": {"requires_review": True}}}):
            with self.subTest(control=control), self.assertRaises(TapeError):
                validate_public_api_event({**regular, **control})

    def test_failed_early_event_prevents_publishing_an_otherwise_completed_exchange(self):
        signature = request_signature({"input": "Disposable fixture."}, public_api=True)
        refused = {"type": "response.refusal.delta", "delta": "fixture"}
        frames = [(1, frame(refused)), (2, frame(complete()))]
        with self.assertRaises(TapeError):
            make_exchange(signature, frames)

    def test_lifecycle_events_share_one_response_and_sse_name_matches_the_json(self):
        signature = request_signature({"input": "Disposable fixture."}, public_api=True)
        created = frame({"type": "response.created", "response": {"id": "first"}})
        completed = frame(complete())
        with self.assertRaises(TapeError):
            make_exchange(signature, [(1, created), (2, completed)])
        mislabeled = completed.replace(b"event: response.completed", b"event: response.failed", 1)
        with self.assertRaises(TapeError):
            make_exchange(signature, [(1, mislabeled)])

    def test_imported_exchange_is_revalidated_even_with_a_matching_content_hash(self):
        signature = request_signature({"input": "Disposable fixture."}, public_api=True)
        exchange = make_exchange(signature, [(1, frame(complete()))])
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "intervals.json"
            write_tape(path, "intervals", [exchange])
            tape = json.loads(path.read_text())
            denied = frame(complete(assistant({"type": "refusal", "refusal": "fixture refusal"})))
            tape["exchanges"][0]["frames"][0]["data"] = denied.decode()
            tape["exchanges"][0]["response_sha256"] = hashlib.sha256(denied).hexdigest()
            path.write_text(json.dumps(tape))
            with self.assertRaises(TapeError):
                load_tape(path)


if __name__ == "__main__":
    unittest.main()
