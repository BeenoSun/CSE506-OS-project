from pathlib import Path
from types import SimpleNamespace
import json
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_e2e_patch_inventory as inventory


class OriginalPatchResultsTests(unittest.TestCase):
    def test_counts_signed_actions_once_and_keeps_unavailable_output_distinct(self):
        groups = [[{"kind": "direct_patch", "actual_kind": "file_change", "call_id_sha256": "first"},
                   {"kind": "shell", "actual_kind": "command_execution", "call_id_sha256": "ordinary"}],
                  [{"kind": "intercepted_patch", "actual_kind": "file_change", "call_id_sha256": "second"}], []]
        receipts = [{"call_id_sha256": "first", "status": "executed_success"}]
        exchanges = [{"request_components": {"tool_results": r}} for r in
                     [[], receipts, receipts + [{"call_id_sha256": "second", "status": "unknown"}]]]
        raw = json.dumps({"output": "private patch path", "metadata": {"duration_seconds": 0.03, "exit_code": 0}})
        entry = SimpleNamespace(output=[{"type": "input_text", "text": raw}], model_index=0)
        result = inventory.coverage(groups, exchanges, {"first": entry})
        self.assertEqual(result["patch_actions"], 2)
        self.assertEqual(result["sealed_patch_results"], 1)
        self.assertEqual(result["patch_actions_without_sealed_result"], 1)
        self.assertEqual(result["signed_result_statuses"], {"executed_success": 1, "unknown": 1})
        self.assertEqual(result["wrapper_grammar"], {"patch_json_with_duration": 1})
        self.assertEqual(result["recognized_timed_wrappers"], 1)
        self.assertNotIn("private", json.dumps(result))

    def test_unrecognized_raw_text_is_never_reported_as_a_timed_wrapper(self):
        for text, wrapper in (
                ("Exit code: 0\nWall time: 0.4 seconds\nOutput:\nSuccess. Updated the following files:\nM private\n",
                 "patch_text_with_wall_time"),
                ("Chunk ID: 0dec\nWall time: 1 seconds\nProcess exited with code 0\nOutput:\nprivate",
                 "shell_text_with_wall_time"),
                ("Process exited with code 0\nOutput:\nprivate", "shell_exit_header"),
                ("private\nWall time: 3 seconds\n", "unrecognized")):
            self.assertEqual(inventory.result_shape(SimpleNamespace(output=text)), ("string", wrapper))

    def test_invalid_seal_reports_unknown_not_zero_and_fixed_ten_only(self):
        ids = [f"repo__package-{i + 1}" for i in range(10)]
        valid = {"instance_id": ids[1], "sidecar": "absent", **inventory.coverage([], [], {})}
        runner = Mock(jobs=Path("/fixed/private/tasks"))
        with patch.object(inventory, "compositions", return_value={"tool_only": ids[:5], "transition_only": ids[5:]}), \
                patch.object(inventory, "inspect_recording", side_effect=[ValueError("private raw")] + [valid] * 9):
            result = inventory.inspect_inventory(runner)
        runner.prepare.assert_not_called()
        self.assertFalse(result["ok"])
        self.assertEqual(result["instances"][0], {"instance_id": ids[0], "sidecar": "unverified"})
        self.assertEqual(result["totals"]["sidecars"], {"absent": 9, "unverified": 1})
        self.assertNotIn("private raw", json.dumps(result))


if __name__ == "__main__":
    unittest.main()
