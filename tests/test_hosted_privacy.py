import json
from collections import Counter
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from audit_replay_artifacts import audit_archive, audit_private_hosted_archive, inspect_tape
from replay_fidelity import permitted_projection
from replay_tape import HOSTED_SIGNATURE, ITEM_METADATA, TapeError, frame_bytes, make_exchange, request_signature, write_tape


def frame(kind, **fields):
    return ("data: " + json.dumps({"type": kind, **fields}) + "\n\n").encode()


class HostedPrivacyTests(unittest.TestCase):
    def setUp(self):
        self.start = frame("response.created", response={"id": "resp_fixture"})
        self.end = frame("response.completed", response={"id": "resp_fixture"})
        self.request = request_signature({"input": "public intervals task"})

    def archive(self, frames):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "intervals.json"
        write_tape(path, "intervals", [make_exchange(self.request, enumerate(frames))])
        issues = set()
        inspect_tape(path, issues, Counter())
        return issues

    def test_projects_account_routing_and_reasoning_signatures_without_changing_tool_ids(self):
        private = "synthetic-private-value"
        item = {"type": "reasoning", "id": "rs_fixture", "reasoning_signature": private,
                "summary": [{"type": "summary_text", "text": "checking tests"}]}
        done = frame("response.completed", response={
            "id": "resp_fixture", "output": [item], "client_metadata": {"x": private},
            "conversation": {"id": private}, "thread_id": private, "account_id": private})
        exchange = make_exchange(self.request, enumerate([self.start, frame("response.output_item.done", item=item), done]))
        public = [data for _, data in frame_bytes(exchange)]
        self.assertNotIn(private.encode(), b"".join(public))
        self.assertIn(b"rs_fixture", public[1])
        self.assertIn(b"checking tests", public[1])
        self.assertTrue(permitted_projection(public[1]))
        projected_item = json.loads(public[1][6:])["item"]
        self.assertEqual(request_signature({"input": [item]}), request_signature({"input": [projected_item]}))

    def test_does_not_publish_unreviewed_raw_reasoning(self):
        for event in [frame("response.reasoning_text.delta", delta="private synthetic"),
                      frame("response.output_item.done", item={"type": "reasoning", "content": [
                          {"type": "reasoning_text", "text": "private synthetic"}]}),
                      frame("response.output_item.done", item={"type": "function_call",
                            "encrypted_function_args": "opaque synthetic"})]:
            with self.subTest(event=event), self.assertRaises(TapeError):
                make_exchange(self.request, enumerate([self.start, event, self.end]))

    def test_public_multiline_projection_and_unexpected_sse_labels(self):
        multi = b'data: {"type":"response.output_item.done",\ndata: "item":{"type":"reasoning","encrypted_content":"x"}}\n\n'
        self.assertEqual(self.archive([self.start, multi, self.end]), set())
        unexpected = b"event: fixture-private-label\n" + frame("response.output_text.delta", delta="ok")
        self.assertIn("non_model_sse_event", self.archive([self.start, unexpected, self.end]))

    def test_both_native_header_locations_keep_only_model_identity_on_export(self):
        headers = {"x-codex-turn-state": "fixture-opaque-state", "OpenAI-Model": ["gpt-6.2-sol"],
                   "unknown-account-header": "fixture-private", "x-openai-model": "fixture-secret!"}
        for raw in (frame("response.metadata", headers=headers, metadata={"unknown": "fixture-private"},
                          response={"headers": headers}, response_id="resp_fixture"),
                    frame("response.created", headers=headers, response={"id": "resp_fixture", "headers": headers})):
            kind = json.loads(raw[6:])["type"]
            sequence = [raw, self.end] if kind == "response.created" else [self.start, raw, self.end]
            parsed = [data for _, data in frame_bytes(make_exchange(self.request, enumerate(sequence)))]
            public = next(item for item in parsed if json.loads(item[6:])["type"] == kind)
            event = json.loads(public[6:])
            self.assertEqual(event["headers"], {"OpenAI-Model": ["gpt-6.2-sol"]})
            self.assertEqual(event["response"]["headers"], event["headers"])
            self.assertNotIn(b"fixture-private", public)
            self.assertNotIn(b"fixture-opaque-state", public)
            self.assertTrue(permitted_projection(public))
            self.assertEqual(self.archive(parsed), set())

    def test_consequential_control_metadata_is_never_silently_dropped_on_replay(self):
        for metadata in ({"openai_verification_recommendation": ["test-only"]},
                         {"guardian": {"requires_review": True, "item_id": "fc_fixture"}},
                         {"type": "safety_buffering", "reasons": ["fixture"]}):
            with self.subTest(metadata=metadata), self.assertRaises(TapeError):
                make_exchange(self.request, enumerate([self.start, frame("response.metadata", metadata=metadata), self.end]))

    def test_native_action_assessment_copies_existing_false_with_bound_ids(self):
        guardian = {'requires_review': False, 'item_id': 'action.7:fixture'}
        data = frame('response.metadata', response_id='resp_fixture', metadata={'guardian': {
                     **guardian, 'extra_provider_routing':'fixture-private'}},
                     headers={'x-codex-turn-state': 'fixture-private'})
        item = frame('response.output_item.done', item={'type': 'function_call', 'id': guardian['item_id'],
                     'name':'exec_command', 'arguments':'{"cmd":"pwd"}', 'call_id':'call_fixture'})
        exchange = make_exchange(self.request, enumerate([self.start, data, item, self.end]))
        public = [v for _, v in frame_bytes(exchange)]
        parsed = json.loads(public[1][6:])
        self.assertEqual(parsed['metadata'], {'guardian':guardian})
        self.assertEqual(parsed['response_id'], 'resp_fixture')
        self.assertNotIn(b'fixture-private', public[1])
        self.assertEqual(self.archive(public), set())
        for wrong in ({'requires_review': True, 'item_id': 'fc_fixture'},
                      {'requires_review': 0, 'item_id': 'fc_fixture'},
                      {'item_id': 'fc_fixture'}, {'requires_review': False, 'item_id': 'not a public ID'},
                      {'requires_review':False, 'item_id':'unrelated-item'}):
            with self.subTest(guardian=wrong), self.assertRaises(TapeError):
                make_exchange(self.request, enumerate([self.start, frame('response.metadata',
                    response_id='resp_fixture', metadata={'guardian':wrong}), item, self.end]))
        with self.assertRaises(TapeError):
            make_exchange(self.request, enumerate([self.start, data, item,
                          frame('response.completed', response={'id':'different-response'})]))

    def test_native_encrypted_argument_vector_does_not_change_executable_arguments(self):
        item = {"type": "function_call", "name": "exec_command", "call_id": "call_fixture",
                "arguments": '{"cmd":"pwd"}', "encrypted_function_args": ["opaque-a", "opaque-b"],
                ITEM_METADATA: {"turn_id": "private-turn", "create_time": 1.25}}
        row = frame("response.output_item.done", item=item)
        exchange = make_exchange(self.request, enumerate([self.start, row, self.end]))
        frames = [b for _, b in frame_bytes(exchange)]
        self.assertEqual(self.archive(frames), set())
        public = json.loads(frames[1][6:])['item']
        self.assertEqual(public[ITEM_METADATA], {})
        for key in ('name', 'call_id', 'arguments'):
            self.assertEqual(item[key], public[key])
        self.assertEqual(len(set(public['encrypted_function_args'])), 2)
        self.assertNotIn(b'opaque-', frames[1])
        self.assertTrue(permitted_projection(frames[1]))
        sign = lambda i: request_signature({'input': [i]}, hosted=True)
        self.assertEqual(sign(item)['normalization'], HOSTED_SIGNATURE)
        self.assertEqual(sign(item), sign(public))
        self.assertEqual(sign(item), sign({**public, ITEM_METADATA: {'turn_id':'fresh', 'create_time': 2.25}}))
        self.assertNotEqual(sign(item), sign({**public, 'arguments': '{"cmd":"ls"}'}))
        self.assertNotEqual(sign(item), sign({**public, 'encrypted_function_args': ['changed']}))
        self.assertNotEqual(sign(item), sign({**public, ITEM_METADATA: {'meaningful_new_field': 'new'}}))
        self.assertNotIn('normalization', request_signature({'input': [item]}))

    def test_empty_private_reasoning_shell_preserves_event_count_and_bytes(self):
        parts = [self.start, frame("response.reasoning_text.delta", delta=""),
                 frame("response.output_item.done", item={"type":"reasoning",
                       "content":[{"type":"reasoning_text","text":""}]}), self.end]
        exchange = make_exchange(self.request, enumerate(parts))
        self.assertEqual([b for _, b in frame_bytes(exchange)], parts)

    def test_split_function_argument_json_checks_explicit_identity_fields(self):
        frames = [frame("response.function_call_arguments.delta", item_id="fc", delta=chunk)
                  for chunk in ['{"session_', 'id":"fixture-private"}']]
        self.assertIn("sensitive_field", self.archive([self.start, *frames, self.end]))

    def test_withheld_marker_alone_blocks_public_audit_even_for_a_public_tape(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'tapes').mkdir()
            write_tape(root/'tapes'/'intervals.json', 'intervals',
                       [make_exchange(self.request, enumerate([self.start, self.end]))])
            for manifest in ({'private_controls': True}, {'publication_status': 'withheld'}):
                (root/'batch.json').write_text(json.dumps(manifest))
                self.assertEqual(audit_archive(root)['findings'], [{'issues':['private_archive_withheld']}])
                self.assertFalse(audit_private_hosted_archive(root)['ok'])

    def test_private_audit_screens_visible_deltas_and_exports_only_aggregate_counts(self):
        presentation = frame('response.metadata', response_id='resp_fixture',
                             metadata={'openai_chatgpt_moderation_metadata':{'presentation':'inline'}})
        for visible, expected_ok in ((['working'], True), (['Bearer ', 'synthetic-test-value'], False)):
            with self.subTest(expected_ok=expected_ok), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root/'tapes').mkdir(mode=0o700)
                parts = [self.start, presentation, *[frame('response.output_text.delta', item_id='m', delta=d)
                         for d in visible], self.end]
                exchange = make_exchange(self.request, enumerate(parts), private_controls=True)
                tape = root/'tapes'/'intervals.json'
                write_tape(tape, 'intervals', [exchange], private_controls=True)
                (root/'batch.json').write_text(json.dumps({'private_controls':True, 'publication_status':'withheld'}))
                result = audit_private_hosted_archive(root)
                self.assertIs(result['ok'], expected_ok)
                self.assertEqual(result['counts']['private_control_frames'], 1)
                self.assertEqual(result['counts']['frames'], len(parts))
                self.assertNotRegex(json.dumps(result), 'resp_fixture|synthetic-test-value|[0-9a-f]{32}')
                self.assertFalse(audit_archive(root)['ok'])

    def test_private_quarantine_audit_does_not_leak_owner_ids_or_reopen_execution(self):
        from replay_tape import load_tape
        obj = {'account_id': 'synthetic-owner', 'email': 'synthetic@example.invalid', 'decision': 'deny'}
        control = frame('response.metadata', response_id='resp_fixture',
                        metadata={'openai_chatgpt_moderation_metadata': obj})
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'tapes').mkdir(mode=0o700)
            exchange = make_exchange(self.request, enumerate([self.start, control, self.end]), private_controls=True)
            tape = root/'tapes'/'intervals.json'
            write_tape(tape, 'intervals', [exchange], private_controls=True)
            (root/'batch.json').write_text(json.dumps({'private_controls':True, 'publication_status':'withheld'}))
            result = audit_private_hosted_archive(root)
            self.assertTrue(result['ok'])
            self.assertEqual(result['counts']['private_control_frames'], 1)
            self.assertNotRegex(json.dumps(result), 'synthetic|decision|deny|resp_fixture|[0-9a-f]{32}')
            self.assertFalse(audit_archive(root)['ok'])
            with self.assertRaises(TapeError):
                load_tape(tape, private_controls=True)

    def test_private_api_item_annotations_are_counted_once_per_frame(self):
        signature = request_signature({"input": "public fixture"}, public_api=True)
        metadata = {"content_token_count": 7}
        message = {"type": "message", "role": "assistant", "content": [], "metadata": metadata}
        function = {"type": "function_call", "name": "exec_command", "call_id": "call_test",
                    "arguments": '{"cmd":"pwd"}', "metadata": metadata}
        custom = {"type": "custom_tool_call", "name": "apply_patch", "call_id": "patch_test",
                  "input": "fixture", "metadata": metadata}
        reasoning = {"type": "reasoning", "id": "rs_test", "summary": [], "metadata": metadata}
        parts = [self.start, frame("response.output_item.added", item=message),
                 frame("response.output_item.done", item={**message, "metadata": {}}),
                 frame("response.output_item.done", item=function), frame("response.output_item.done", item=custom),
                 frame("response.output_item.done", item=reasoning),
                 frame("response.completed", response={"id": "resp_fixture", "output": [message, function, reasoning]})]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tapes").mkdir(mode=0o700)
            exchange = make_exchange(signature, enumerate(parts), private_controls=True)
            write_tape(root / "tapes" / "intervals.json", "intervals", [exchange], private_controls=True)
            (root / "batch.json").write_text(json.dumps({"private_controls": True, "publication_status": "withheld"}))
            result = audit_private_hosted_archive(root)
            self.assertTrue(result["ok"])
            self.assertEqual(result["counts"]["private_message_metadata_frames"], 2)
            self.assertEqual(result["counts"]["private_item_metadata_frames"], 5)
            self.assertEqual(result["counts"]["private_control_frames"], 0)
            self.assertNotIn("content_token_count", json.dumps(result))
            self.assertFalse(audit_archive(root)["ok"])


if __name__ == "__main__":
    unittest.main()
