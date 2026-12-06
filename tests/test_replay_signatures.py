"""Adversarial request comparisons using the public intervals task."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from replay_tape import request_signature


def completed_request(workspace, chunk, seconds, test_time):
    return {
        "model": "fixture-model",
        "stream": True,
        "tools": [{"type": "function", "name": "exec_command",
                   "parameters": {"type": "object", "properties": {"cmd": {"type": "string"}}}}],
        "input": [
            {"role": "user", "content": [{"type": "input_text", "text": "Run the intervals tests."}]},
            {"type": "function_call", "name": "exec_command", "call_id": "call_tests",
             "arguments": '{"cmd":"python3 -m unittest -v"}'},
            {"type": "function_call_output", "call_id": "call_tests", "output":
                f"Chunk ID: {chunk}\nWall time: {seconds} seconds\nProcess exited with code 1\n"
                f"Original token count: 34\nOutput:\n"
                f'  File "{workspace}/test_intervals.py", line 4, in test_empty\n'
                f"IndexError: list index out of range\n"
                f"----------------------------------------------------------------------\n"
                f"Ran 3 tests in {test_time}s\n\nFAILED (errors=1)\n"}
        ],
    }


class ReplaySignatureTests(unittest.TestCase):
    def setUp(self):
        self.project = "/tmp/cse506-restricted-123/project-1"
        self.request = completed_request(self.project, "42afed", "0.0041", "0.001")

    def sign(self, body):
        return request_signature(body, workspace=self.project)

    def test_only_known_runtime_measurements_and_workspace_move_match(self):
        other = "/tmp/cse506-restricted-456/project-1"
        replay = completed_request(other, "abcdef", "0.0208", "0.007")
        self.assertEqual(self.sign(self.request), request_signature(replay, workspace=other))

    def test_failure_evidence_and_return_status_remain_bound_to_call(self):
        for old, new in [
                ("code 1", "code 0"), ("IndexError", "KeyError"), ("line 4", "line 7"),
                ("Ran 3 tests", "Ran 4 tests"), ("errors=1", "errors=2"),
                ("test_intervals.py", "intervals.py")]:
            with self.subTest(old=old):
                changed = deepcopy(self.request)
                output = changed["input"][-1]["output"]
                changed["input"][-1]["output"] = output.replace(old, new)
                self.assertNotEqual(self.sign(self.request), self.sign(changed))

    def test_model_tools_call_arguments_order_and_result_identity_are_bound(self):
        for field in ["model", "schema", "arguments", "tool_name", "call_id", "order", "user"]:
            with self.subTest(field=field):
                changed = deepcopy(self.request)
                if field == "model":
                    changed["model"] = "different-model"
                elif field == "schema":
                    changed["tools"][0]["parameters"]["properties"]["cmd"]["type"] = "number"
                elif field == "arguments":
                    changed["input"][1]["arguments"] = '{"cmd":"python3 -m unittest -q"}'
                elif field == "tool_name":
                    changed["input"][1]["name"] = "apply_patch"
                elif field == "call_id":
                    changed["input"][2]["call_id"] = "call_unrelated"
                elif field == "order":
                    changed["input"][1:] = reversed(changed["input"][1:])
                else:
                    changed["input"][0]["content"][0]["text"] = "Run the ledger tests."
                self.assertNotEqual(self.sign(self.request), self.sign(changed))

    def test_user_text_resembling_tool_metadata_is_semantic(self):
        changed = deepcopy(self.request)
        first = deepcopy(self.request)
        first["input"][0]["content"][0]["text"] = "Chunk ID: abcdef\nWall time: 1.7 seconds"
        changed["input"][0]["content"][0]["text"] = "Chunk ID: 123456\nWall time: 3.0 seconds"
        self.assertNotEqual(self.sign(first), self.sign(changed))

    def test_command_stdout_resembling_wrapper_is_semantic(self):
        first = deepcopy(self.request)
        changed = deepcopy(self.request)
        first["input"][-1]["output"] += "Chunk ID: aaaaaa\nWall time: 1.0 seconds\n"
        changed["input"][-1]["output"] += "Chunk ID: bbbbbb\nWall time: 3.0 seconds\n"
        self.assertNotEqual(self.sign(first), self.sign(changed))

    def test_unknown_semantic_fields_are_retained(self):
        first = deepcopy(self.request)
        changed = deepcopy(self.request)
        first["test_future_option"] = {"labels": ["x", "y"]}
        changed["test_future_option"] = {"labels": ["y", "x"]}
        self.assertNotEqual(self.sign(first), self.sign(changed))

    def test_only_fresh_cache_routing_key_value_is_ignored(self):
        first = deepcopy(self.request)
        changed = deepcopy(self.request)
        first["prompt_cache_key"] = "46557672-3362-48d0-bcf1-639e5504b7d6"
        changed["prompt_cache_key"] = "a574f970-df92-4839-b706-f729aa0b6375"
        self.assertEqual(self.sign(first), self.sign(changed))
        self.assertNotEqual(self.sign(first), self.sign(self.request))
        first["previous_response_id"] = "resp_a"
        changed["previous_response_id"] = "resp_b"
        self.assertNotEqual(self.sign(first), self.sign(changed))


if __name__ == "__main__":
    unittest.main()
