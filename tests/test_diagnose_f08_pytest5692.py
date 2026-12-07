import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import diagnose_f08_pytest5692 as diagnostic


class CappedMissingProgramDiagnosticTests(unittest.TestCase):
    def diagnose(self, *, unrelated=False, mismatched_wire=False):
        args = {"cmd": "python --version", "max_output_tokens": 8192}
        command_hash = diagnostic.string_sha(args["cmd"])
        call = {"type": "function_call", "name": "exec_command", "call_id": "shell1", "arguments": json.dumps(args)}
        from restricted_hook import digest
        key = digest(call["call_id"])
        original_lines = [f"line {i}: " + "x" * 140 + "\n" for i in range(100)]
        failed_lines = list(original_lines)
        original_lines.insert(98, diagnostic.MISSING)
        failed_lines.insert(96, diagnostic.MISSING)
        if unrelated:
            # This change remains inside the omitted middle of the model-visible result.
            failed_lines[50] = failed_lines[50].replace("x", "y", 1)
        old, failed = "".join(original_lines), "".join(failed_lines)
        def project(raw):
            value = "Process exited with code 0\nOutput:\n" + diagnostic.render_clipped(raw, args["max_output_tokens"])
            item = {"type": "function_call_output", "call_id": "shell1", "output": value}
            sig, comp = diagnostic.practical_request({"input": [call, item]}, "/tmp/fixture")
            return value, sig["input"][-1], comp["tool_results"][0]
        output, signed, old_result = project(old)
        _, _, failed_result = project(failed + "x" if mismatched_wire else failed)
        stamp = "b" * 64
        archive = {"recording_sha256": stamp,
                   "observation": {"model_index": 2, "exchange_index": 3, "input_index": 10, "call_id_sha256": key,
                                   "command_sha256": command_hash, "output": output, "has_result_id": False,
                                   "observed_item_sha256": signed},
                   "native": {"output": old, "output_sha256": diagnostic.string_sha(old),
                              "command_sha256": command_hash, "exit_code": 0}}
        exchanges = [{}, {}, {}, {"request": {"input": ["0" * 64] * 10 + [signed]},
                                  "request_components": {"tool_results": [old_result]}}]
        def rows(path, _uid):
            if path.name == "journal.jsonl":
                return [{"type": "divergence", "reason": "request_signature_mismatch", "index": 3,
                         "request_components": {"tool_results": [failed_result]}},
                        {"type": "summary", "outbound_post_attempts": 0}]
            raw = failed if path.parent.name == diagnostic.TRIAL + "-client" else old
            action = {"event": "item.completed", "kind": "command_execution", "status": "completed",
                      "exit_code": 0, "command_sha256": command_hash, "output_sha256": diagnostic.string_sha(raw)}
            return [action, action, action]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fixture.json"
            path.write_text(json.dumps(archive))
            with (patch.object(diagnostic, "ARCHIVE", path), patch.object(diagnostic, "COMMAND", command_hash),
                  patch.object(diagnostic, "_read", return_value=(archive, None)),
                  patch.object(diagnostic, "read_tape_with_digest", return_value=(exchanges, stamp)),
                  patch.object(diagnostic, "_sealed_calls", return_value={key: call}),
                  patch.object(diagnostic, "frozen_reference", return_value=(stamp, {})),
                  # The fixture has no archived production witness. Keep the real adapter's pin checks.
                  patch("benchmark_e2e_shell_witness.load_shell_witness", return_value={}) as load_witness,
                  patch.object(diagnostic, "rows", side_effect=rows)):
                result = diagnostic.diagnose({})
                self.assertEqual(load_witness.call_count, int(result["failed_model_receipt_verified"]))
                return result

    def test_original_and_failed_native_and_clipped_result_all_bound(self):
        result = self.diagnose()
        self.assertTrue(result["original_full_native_verified"] and result["original_wire_verified"])
        self.assertTrue(result["visible_clipped"] and result["original_clipping_reproduced"])
        self.assertTrue(result["failed_native_order_verified"] and result["failed_model_receipt_verified"])
        self.assertIs(result["archived_item_adapter_confirmed"], False)
        self.assertEqual((result["original_position"], result["failed_position"]), (98, 96))
        self.assertEqual(result["family"], "bash_missing_python")
        self.assertIn("archive_sha256", result)

    def test_hidden_full_output_change_and_separate_wire_mismatch_rejected(self):
        hidden = self.diagnose(unrelated=True)
        self.assertFalse(hidden["failed_native_order_verified"])
        different = self.diagnose(mismatched_wire=True)
        self.assertTrue(different["failed_native_order_verified"])
        self.assertFalse(different["failed_model_receipt_verified"])
        self.assertNotIn("archive_sha256", different)
