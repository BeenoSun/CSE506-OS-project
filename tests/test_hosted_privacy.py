import json
from collections import Counter
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from audit_replay_artifacts import inspect_tape
from replay_fidelity import permitted_projection
from replay_tape import TapeError, frame_bytes, make_exchange, request_signature, write_tape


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
                         {"type": "safety_buffering", "reasons": ["fixture"]}):
            with self.subTest(metadata=metadata), self.assertRaises(TapeError):
                make_exchange(self.request, enumerate([self.start, frame("response.metadata", metadata=metadata), self.end]))

    def test_split_function_argument_json_checks_explicit_identity_fields(self):
        frames = [frame("response.function_call_arguments.delta", item_id="fc", delta=chunk)
                  for chunk in ['{"session_', 'id":"fixture-private"}']]
        self.assertIn("sensitive_field", self.archive([self.start, *frames, self.end]))


if __name__ == "__main__":
    unittest.main()
