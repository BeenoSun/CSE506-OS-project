"""Public Responses lifecycle envelopes for the bounded text/tool pilot.

Synthetic values follow OpenTelemetry's test_responses_create_streaming_iteration
cassette and the OpenAI HTTP streaming-events reference's completed example.
"""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from replay_tape import TapeError, frame_bytes, make_exchange, request_signature, validate_public_api_event


def lifecycle(kind, **fields):
    completed = kind == "response.completed"
    body = {
        "id": "resp_synthetic", "object": "response", "created_at": 100,
        "completed_at": 101 if completed else None, "status": "completed" if completed else "in_progress",
        "background": False, "error": None, "incomplete_details": None, "instructions": None,
        "max_output_tokens": 128, "max_tool_calls": None, "model": "gpt-test",
        "output": [], "parallel_tool_calls": True, "previous_response_id": None,
        "prompt_cache_key": None, "prompt_cache_retention": None,
        "reasoning": {"effort": None, "summary": None}, "safety_identifier": None,
        "service_tier": "default", "store": False, "temperature": 1.0,
        "text": {"format": {"type": "text"}}, "tool_choice": "auto", "tools": [],
        "top_logprobs": 0, "top_p": 1.0, "truncation": "disabled",
        "usage": {"input_tokens": 8, "output_tokens": 0, "total_tokens": 8} if completed else None,
        "user": None, "metadata": {}, **fields,
    }
    return {"type": kind, "sequence_number": 2 if completed else 0, "response": body}


class PublicEnvelopeTests(unittest.TestCase):
    def test_public_recording_shape_keeps_passive_fields_and_stream_offsets(self):
        fields = {"frequency_penalty": 0.0, "presence_penalty": 0.0, "billing": {"payer": "developer"},
                  "access_programs": {"cyber": "standard"}, "content_filters": None}
        events = [lifecycle("response.created", **fields),
                  lifecycle("response.completed", **fields, input=[], reasoning_effort=None)]
        frames = [(offset, b"data: " + json.dumps(e).encode() + b"\n\n")
                  for offset, e in zip((11, 43), events, strict=True)]
        signature = request_signature({"input": "public fixture"}, public_api=True)
        self.assertEqual(list(frame_bytes(make_exchange(signature, frames, headers_ns=3))), frames)

    def test_numeric_sampling_penalties_remain_bounded_and_typed(self):
        for name in ("frequency_penalty", "presence_penalty"):
            for allowed in (None, -2, -0.25, 0, 0.75, 2):
                with self.subTest(name=name, allowed=allowed):
                    validate_public_api_event(lifecycle("response.created", **{name: allowed}))
            for invalid in (True, False, -2.1, 2.1, float("nan"), float("inf"), "0", {"active": True}):
                with self.subTest(name=name, invalid=invalid), self.assertRaises(TapeError):
                    validate_public_api_event(lifecycle("response.created", **{name: invalid}))

    def test_passive_billing_does_not_authorize_arbitrary_account_metadata(self):
        for allowed in (None, {"payer": "developer"}):
            with self.subTest(allowed=allowed):
                validate_public_api_event(lifecycle("response.completed", billing=allowed))
        for invalid in ("developer", {"payer": "private-fixture-value"},
                        {"payer": "developer", "organization_id": "fixture"}):
            with self.subTest(invalid=invalid), self.assertRaises(TapeError):
                validate_public_api_event(lifecycle("response.completed", billing=invalid))

    def test_active_filter_and_unreviewed_access_program_still_stop(self):
        for fields in ({"content_filters": {"blocked": False}}, {"content_filters": []},
                       {"access_programs": {"cyber": "elevated"}},
                       {"access_programs": {"cyber": "standard", "extra": "fixture"}},
                       {"unrecognized_future_control": {}}):
            with self.subTest(fields=fields), self.assertRaises(TapeError):
                validate_public_api_event(lifecycle("response.created", **fields))

    def test_legacy_completion_echo_keeps_input_private(self):
        for fields in ({"input": [], "reasoning_effort": "low"},
                       {"input": None, "reasoning_effort": None}):
            with self.subTest(fields=fields):
                validate_public_api_event(lifecycle("response.completed", **fields))
        for fields in ({"input": [{"role": "user", "content": "private fixture"}]},
                       {"reasoning_effort": {"private": "fixture"}}):
            with self.subTest(fields=fields), self.assertRaises(TapeError):
                validate_public_api_event(lifecycle("response.completed", **fields))


if __name__ == "__main__":
    unittest.main()
