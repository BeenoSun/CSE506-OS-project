"""Validate native source receipts independently from the replay-side directory comparator."""
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_directory_result_fidelity import clip_shape, render_clipped, verify_equal_clipped_result, verify_result_pair
from benchmark_listing_model import model_stdout
from benchmark_result_match import canonical_tool_output, tool_result_evidence
from benchmark_tool_result_evidence import SealedToolResult
from restricted_hook import digest


def sha(text):
    return sha256(text.encode()).hexdigest()


class DirectoryResultTests(unittest.TestCase):
    command = "ls -la ."
    workspace = "/tmp/synthetic-directory-workspace"
    call = {"type": "function_call", "name": "exec_command", "namespace": "functions", "call_id": "test-id",
            "arguments": json.dumps({"cmd": command})}

    def result(self, text, display=None, *, wrapped=False, code=0):
        header = f"Chunk ID: a013\nWall time: 0.002 seconds\nProcess exited with code {code}\nOutput:\n"
        output = header + (text if display is None else display)
        if wrapped:
            output = [{"type": "input_text", "text": output}]
        receipt = self.receipt(output)
        action = {"actual_kind": "command_execution", "call_id_sha256": digest(self.call["call_id"]),
                  "command_sha256": sha(self.command), "exit_code": code, "output_sha256": sha(text)}
        return output, receipt, action

    def receipt(self, output):
        item = {"type": "function_call_output", "call_id": self.call["call_id"], "output": output}
        return tool_result_evidence(canonical_tool_output(item, self.call, self.workspace), self.call)

    def arguments(self, original, replay, *args, **kwargs):
        old = self.result(original, *args, **kwargs)
        new = self.result(replay, *args, **kwargs)
        return dict(zip(("record_output", "record_receipt", "record_action", "replay_output", "replay_receipt", "replay_action"),
                        old + new, strict=True))

    def check(self, args, **flags):
        return verify_result_pair(self.call, self.workspace, **args, **flags)

    def test_scalar_and_typed_ordinary_outputs_bind_actual_native_raw(self):
        for structured in (False, True):
            for code in (0, 1):
                with self.subTest(structured=structured, code=code):
                    args = self.arguments("08:19 original\n", "08:20 original\n", wrapped=structured, code=code)
                    self.assertEqual(self.check(args), {"full_raw_verified": True, "model_visible_only": False})

    def test_disallows_mismatched_command_id_exit_or_full_and_structured_hashes(self):
        fields = ("call_id_sha256", "command_sha256", "exit_code", "output_sha256", "structured_receipt", "action_kind")
        for field in fields:
            with self.subTest(field=field):
                args = self.arguments("08:19 original\n", "08:20 original\n")
                if field == "structured_receipt":
                    args["replay_receipt"] = deepcopy(args["record_receipt"])
                elif field == "action_kind":
                    args["replay_action"]["actual_kind"] = "file_change"
                else:
                    args["replay_action"][field] = 1 if field == "exit_code" else "e" * 64
                with self.assertRaises(ValueError):
                    self.check(args, allow_model_visible_only=True)

    def test_clipped_results_label_missing_bytes_only_when_explicitly_requested(self):
        old = "A" * 12000 + "at 09:25\n"
        new = old.replace("09:25", "09:27")
        args = self.arguments(old, new)
        for prefix, source in (("record", old), ("replay", new)):
            args[prefix + "_output"], args[prefix + "_receipt"], _ = self.result(source, model_stdout(source))
        with self.assertRaises(ValueError):
            self.check(args)
        self.assertEqual(self.check(args, allow_model_visible_only=True),
                         {"full_raw_verified": False, "model_visible_only": True})
        self.assertEqual(self.check(args, record_full=old, replay_full=new),
                         {"full_raw_verified": True, "model_visible_only": False})
        # Changing one byte in the discarded middle preserves both model-visible results.
        different = new[:6000] + "Z" + new[6001:]
        args["replay_action"]["output_sha256"] = sha(different)
        with self.assertRaises(ValueError):
            self.check(args, record_full=old, replay_full=different, allow_model_visible_only=True)

    def test_rejects_forged_clipping_unequal_size_counts_or_missing_native_receipts(self):
        old, new = ("A" * 12001 + mark for mark in ("08:21\n", "09:23\n"))
        args = self.arguments(old, new)
        for prefix, source in (("record", old), ("replay", new)):
            args[prefix + "_output"], args[prefix + "_receipt"], _ = self.result(source, model_stdout(source))
        for failure in ("incorrect_omission", "line_count", "wrong_token_count", "partial_head", "native_same",
                        "native_missing", "one_sided", "wrong_explicit_full"):
            with self.subTest(failure=failure):
                altered = deepcopy(args)
                if failure in ("native_same", "native_missing"):
                    altered["replay_action"]["output_sha256"] = args["record_action"]["output_sha256"] if failure == "native_same" else None
                elif failure == "wrong_explicit_full":
                    altered["replay_full"] = new + "!"
                else:
                    body = model_stdout(new)
                    if failure == "incorrect_omission":
                        body = body.replace("2007 chars truncated", "2009 chars truncated")
                    elif failure == "line_count":
                        body = body.replace("output lines: 1", "output lines: 2")
                    elif failure == "wrong_token_count":
                        body = body.replace("token count: 3002", "token count: 9999")
                    elif failure == "partial_head":
                        body = body.replace("A" * 5000, "A" * 4999, 1)
                    else:
                        body = new
                    altered["replay_output"], altered["replay_receipt"], _ = self.result(new, body)
                with self.assertRaises(ValueError):
                    self.check(altered, allow_model_visible_only=True)

    def test_lower_signed_token_budget_changes_unit_and_retained_range(self):
        old = "A" * 9990 + "09:27\n"
        new = old.replace("09:27", "09:36")
        self.call = {**self.call, "arguments": json.dumps({"cmd": self.command, "max_output_tokens": 2000})}
        args = self.arguments(old, new)
        for side, raw in (("record", old), ("replay", new)):
            # A 2,000-token request takes precedence over the 10,000-byte catalog cap.
            # The native formatter retains 4,000 chars at each end; 1,996 bytes represent 499 missing tokens.
            visible = ("Warning: truncated output (original token count: 2499)\nTotal output lines: 1\n\n" +
                       raw[:4000] + "…499 tokens truncated…" + raw[-4000:])
            self.assertEqual(render_clipped(raw, 2000), visible)
            self.assertEqual(clip_shape(visible, 2000), (2499, 1, 499, 8000, "tokens"))
            args[side + "_output"], args[side + "_receipt"], _ = self.result(raw, visible)
        self.assertTrue(self.check(args, allow_model_visible_only=True)["model_visible_only"])
        self.assertTrue(self.check(args, record_full=old, replay_full=new)["full_raw_verified"])
        for invalid_limit in (None, 1900, 2300, 2500, True, -1):
            with self.subTest(limit=invalid_limit), self.assertRaises(ValueError):
                clip_shape(visible, invalid_limit)
        with self.assertRaises(ValueError):
            clip_shape(visible.replace("499 tokens truncated", "1996 chars truncated"), 2000)

    def test_equal_clipped_receipts_bind_same_model_decision_and_distinct_cli_streams(self):
        original = "A" * 12000 + "\n"
        current = original[:6000] + "B" + original[6001:]
        visible = model_stdout(original)
        self.assertEqual(visible, model_stdout(current))
        for wrapped in (False, True):
            with self.subTest(wrapped=wrapped):
                output, old_receipt, old = self.result(original, visible, wrapped=wrapped)
                _, new_receipt, new = self.result(current, visible, wrapped=wrapped)
                old.update(model_index=1, status="completed")
                new.update(model_index=1, status="completed")
                entry = SealedToolResult(1, self.call, 2, sha("strict-receiving-request"), digest(output), output)
                self.assertIs(verify_equal_clipped_result(entry, self.workspace, old_receipt, new_receipt, old, new), True)
                for fault in ("source_digest", "receiving_order", "decision_order", "missing_status", "different_receipt",
                              "changed_native_command", "same_native_hash", "forged_clipping", "ordinary_result"):
                    with self.subTest(fault=fault):
                        source, first, second, replay = entry, old_receipt, new_receipt, dict(new)
                        if fault == "source_digest":
                            source = replace(entry, raw_sha256="0" * 64)
                        elif fault == "receiving_order":
                            source = replace(entry, exchange_index=1)
                        elif fault == "decision_order":
                            replay["model_index"] += 1
                        elif fault == "missing_status":
                            del replay["status"]
                        elif fault == "different_receipt":
                            second = dict(second, output_sha256="1" * 64)
                        elif fault == "changed_native_command":
                            replay["command_sha256"] = sha("another command")
                        elif fault == "same_native_hash":
                            replay["output_sha256"] = old["output_sha256"]
                        else:
                            body = visible.replace(" chars truncated…", " tokens truncated…") if fault == "forged_clipping" else "identical untruncated output"
                            forged, first, _ = self.result(original, body, wrapped=wrapped)
                            second = first
                            source = replace(entry, output=forged, raw_sha256=digest(forged))
                        with self.assertRaises(ValueError):
                            verify_equal_clipped_result(source, self.workspace, first, second, old, replay)


if __name__ == "__main__":
    unittest.main()
