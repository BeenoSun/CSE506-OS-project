"""Reject changed local tool behavior while matching disposable Codex sessions."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from replay_tape import request_signature, signature_differences


class ReplayToolDriftTests(unittest.TestCase):
    def test_custom_patch_and_result_items_bind_to_their_own_calls(self):
        patch = "*** Begin Patch\n*** Update File: intervals.py\n@@\n-old\n+new\n*** End Patch"
        request = {"input": [
            {"type": "custom_tool_call", "name": "apply_patch", "call_id": "call_edit", "input": patch},
            {"type": "custom_tool_call_output", "call_id": "call_edit", "output": [
                {"type": "input_text", "text": "Success. Updated intervals.py."}]},
            {"type": "custom_tool_call", "name": "apply_patch", "call_id": "call_test",
             "input": patch.replace("intervals.py", "test_intervals.py")},
            {"type": "custom_tool_call_output", "call_id": "call_test", "output": [
                {"type": "input_text", "text": "Success. Updated test_intervals.py."}]}]}
        expected = request_signature(request)
        for index, key, value in [
                (0, "input", patch.replace("+new", "+different")),
                (2, "input", patch),
                (3, "call_id", "call_edit"),
                (3, "output", [{"type": "input_text", "text": "Patch failed."}])]:
            with self.subTest(index=index, key=key):
                changed = deepcopy(request)
                changed["input"][index][key] = value
                self.assertEqual(signature_differences(request_signature(changed), expected), [f"input[{index}]"])

    def test_hosted_custom_result_ignores_only_native_wrapper_uuid(self):
        patch = {"type": "custom_tool_call", "id": "ctc_recorded", "name": "apply_patch",
                 "call_id": "call_fixture", "input": "public patch"}
        result = {"type": "custom_tool_call_output", "call_id": "call_fixture",
                  "output": [{"type": "input_text", "text": "Success. Updated intervals.py."}]}

        def signature(n, *, hosted=True, call=patch, **overrides):
            item = {**result, "id": f"ctco_06027775-b462-4fa2-a0ab-{n:012d}", **overrides}
            return request_signature({"input": [call, item]}, hosted=hosted)

        expected = signature(1)
        self.assertEqual(expected, signature(2))
        self.assertNotEqual(signature(1, hosted=False), signature(2, hosted=False))
        for overrides in [{"call_id": "call_other"}, {"output": "Failed."}, {"id": "ctco_non_uuid"},
                          {"type": "function_call_output"}, {"call": {**patch, "input": "different patch"}}]:
            with self.subTest(overrides=overrides):
                self.assertNotEqual(expected, signature(2, **overrides))

    def test_non_exec_tool_preserves_wrapper_looking_result(self):
        request = {"input": [
            {"type": "custom_tool_call", "name": "apply_patch", "call_id": "call_edit", "input": "fixture"},
            {"type": "custom_tool_call_output", "call_id": "call_edit",
             "output": "Chunk ID: a1\nWall time: 1 seconds\nProcess exited with code 0\nOutput:\nfixture"}]}
        changed = deepcopy(request)
        changed["input"][1]["output"] = changed["input"][1]["output"].replace("1 seconds", "2 seconds")
        self.assertNotEqual(request_signature(request), request_signature(changed))

    def test_printed_fixture_report_keeps_literal_test_time(self):
        request = {"input": [
            {"type": "function_call", "name": "exec_command", "call_id": "call_read",
             "arguments": '{"cmd":"cat saved-test-report.txt"}'},
            {"type": "function_call_output", "call_id": "call_read", "output":
             "Chunk ID: a1\nWall time: 1 seconds\nProcess exited with code 0\nOutput:\n"
             "Ran 3 tests in 0.012s\n\nOK\n"}]}
        changed = deepcopy(request)
        changed["input"][1]["output"] = changed["input"][1]["output"].replace("0.012s", "0.053s")
        self.assertNotEqual(request_signature(request), request_signature(changed))


if __name__ == "__main__":
    unittest.main()
