"""Offline Responses item checks for the bounded, single-agent public API workload."""
import hashlib
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from replay_tape import (TapeError, frame_bytes, make_exchange, request_signature,
                         validate_public_api_event)


CALL = {"type": "function_call", "id": "fc_fixture", "call_id": "call_fixture",
        "status": "completed", "name": "exec_command", "arguments": '{"cmd":"pwd"}'}
CUSTOM = {"type": "custom_tool_call", "id": "ctc_fixture", "call_id": "call_patch",
          "name": "apply_patch", "input": "*** Begin Patch\n*** End Patch"}
REASON = {"type": "reasoning", "id": "rs_fixture", "summary": []}
MESSAGE = {"type": "message", "id": "msg_fixture", "role": "assistant", "status": "completed",
           "phase": "final_answer", "content": [{"type": "output_text", "text": "fixture", "annotations": []}]}


def item_event(item, *, done=True):
    return {"type": "response.output_item." + ("done" if done else "added"),
            "output_index": 0, "item": item, "sequence_number": 1}


def finished(item):
    return {"type": "response.completed", "sequence_number": 2,
            "response": {"id": "resp_fixture", "status": "completed", "output": [item]}}


def frame(event):
    return b"data: " + json.dumps(event, separators=(",", ":")).encode() + b"\n\n"


class PublicApiItems(unittest.TestCase):
    def test_plain_native_cassette_shapes_and_namespace(self):
        # Actual gpt-5.4 tool calls can name a namespace. A final assistant
        # message carries its phase. Both are part of replayed content.
        for item in (CALL, {**CALL, "namespace": "functions"}, MESSAGE):
            with self.subTest(item=item["type"], namespace=item.get("namespace")):
                raw = [(6, frame(item_event(item))), (91, frame(finished(item)))]
                signature = request_signature({"input": "public fixture"}, public_api=True)
                self.assertEqual(list(frame_bytes(make_exchange(signature, raw))), raw)

    def test_regular_assistant_channels_and_recipient_are_preserved(self):
        for channel in (None, "final", "commentary"):
            for recipient in (None, "all"):
                item = {**MESSAGE, "channel": channel, "recipient": recipient}
                with self.subTest(channel=channel, recipient=recipient):
                    validate_public_api_event(item_event(item))

    def test_agent_routing_and_analysis_channels_are_denied(self):
        for item in (
                {**MESSAGE, "channel": "analysis"}, {**MESSAGE, "recipient": "another_agent"},
                {"type": "agent_message", "id": "item_fixture"}):
            for event in (item_event(item, done=False), item_event(item), finished(item)):
                with self.subTest(item=item["type"], kind=event["type"]):
                    with self.assertRaises(TapeError) as failure:
                        validate_public_api_event(event)
                    if item["type"] == "agent_message":
                        shape = failure.exception.api_schema_shape
                        self.assertEqual((shape["check"], shape["item_type"]), ("item_kind", "agent_message"))

    def test_opaque_companions_do_not_replace_plain_tool_or_assistant_content(self):
        opaque = "synthetic-provider-opaque-data"
        for original in (CALL, CUSTOM, MESSAGE, REASON):
            item = {**original, "encrypted_content": opaque}
            with self.subTest(item=original["type"]):
                raw = [(1, frame(item_event(item))), (3, frame(finished(item)))]
                signature = request_signature({"input": "public fixture"}, public_api=True)
                stored = list(frame_bytes(make_exchange(signature, raw)))
                self.assertEqual([offset for offset, _ in stored], [1, 3])
                for _, payload in stored:
                    self.assertNotIn(opaque.encode(), payload)
                    decoded = json.loads(payload[6:])
                    final = decoded.get("item") or decoded["response"]["output"][0]
                    marker = final.pop("encrypted_content")
                    self.assertEqual(marker, "cse506-replay-sha256:" + hashlib.sha256(opaque.encode()).hexdigest())
                    self.assertEqual(final, original)

    def test_encrypted_arguments_require_complete_plaintext_at_done(self):
        item = {**CALL, "encrypted_function_args": ["opaque-synthetic-arguments"]}
        validate_public_api_event(item_event(item))
        validate_public_api_event(finished(item))
        for partial in ("", '{"cmd":'):
            with self.subTest(partial=partial):
                pending = {**item, "arguments": partial, "status": "in_progress"}
                validate_public_api_event(item_event(pending, done=False))
                frames = [(2, frame(item_event(pending, done=False))), (4, frame(item_event(item))),
                          (7, frame(finished(item)))]
                signature = request_signature({"input": "public fixture"}, public_api=True)
                saved = list(frame_bytes(make_exchange(signature, frames)))
                self.assertEqual([offset for offset, _ in saved], [2, 4, 7])
                first = json.loads(saved[0][1][6:])["item"]
                final = json.loads(saved[-1][1][6:])["response"]["output"][0]
                self.assertEqual(first["arguments"], partial)
                self.assertEqual(final["arguments"], CALL["arguments"])
                digest = hashlib.sha256(b"opaque-synthetic-arguments").hexdigest()
                self.assertEqual(final["encrypted_function_args"], ["cse506-replay-sha256:" + digest])
                invalid_final = {**item, "arguments": partial}
                with self.assertRaises(TapeError):
                    validate_public_api_event(item_event(invalid_final))
                with self.assertRaises(TapeError):
                    validate_public_api_event(finished(invalid_final))

    def test_unrecognized_active_item_metadata_is_denied(self):
        key = "internal_chat_message_metadata_passthrough"
        fields = {"turn_id": "turn_fixture", "create_time": 23.2, "content_token_count": 8}
        for metadata in (None, {}, fields):
            validate_public_api_event(item_event({**MESSAGE, key: metadata}))
        for metadata in ({"requires_review": True}, {"unsafe_extra": "fixture"},
                         {"turn_id": []}, {"content_token_count": False}, {"create_time": "23"}):
            with self.subTest(metadata=metadata), self.assertRaises(TapeError):
                validate_public_api_event(item_event({**MESSAGE, key: metadata}))

    def test_message_metadata_cannot_disclose_an_unknown_payload(self):
        for metadata in (None, {}):
            validate_public_api_event(item_event({**MESSAGE, "metadata": metadata}, done=False))
        item = {**MESSAGE, "metadata": {"fixture_private_field": "fixture_private_value"}}
        for event in (item_event(item, done=False), item_event(item), finished(item)):
            with self.subTest(event=event["type"]), self.assertRaises(TapeError) as failure:
                validate_public_api_event(event)
            shape = failure.exception.api_schema_shape
            self.assertEqual(shape["fields"], ["metadata"])
            self.assertNotIn("fixture_private", json.dumps(shape))


if __name__ == "__main__":
    unittest.main()
