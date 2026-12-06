import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_trial import client_summary, grade_summary, wait_for_start


class BenchmarkTrialTests(unittest.TestCase):
    def test_publish_decisions_without_tool_output(self):
        digest = "d" * 64
        result = client_summary({
            "ok": True, "model": "gpt-6.2-sol", "mode": "standard", "effort": "medium",
            "codex_sha256": digest, "metrics": {"tool_cpu_ns": 1000000000, "wall_ns": 2000000000,
                                              "llm_to_tool": 1, "tool_to_llm": 1},
            "events": ["PreModelRequest", "PostModelRequest", "PreToolUse", "PostToolUse", "Stop"],
            "command_sha256": [digest], "outcomes": [{"exit_code": 0, "output_sha256": digest,
                                                     "private_output": "sensitive"}]})
        self.assertEqual(result["C"], 0.5)
        self.assertEqual(result["F"], 60)
        self.assertNotIn("sensitive", str(result))
        self.assertEqual(result["codex_sha256"], digest)

    def test_unexpected_error_and_raw_grade_notes_are_omitted(self):
        self.assertEqual(client_summary({"ok": False, "error": "privatestuff"})["reason"], "native_failed")
        self.assertEqual(grade_summary({"status": "grader_error", "details": "private diagnostic"}),
                         {"ok": False, "status": "grader_error"})
        with self.assertRaises(ValueError):
            grade_summary({"status": "accepted", "patch_bytes": 0, "patch_sha256": "0" * 64})

    def test_start_gate_consumes_one_permitted_token_and_closes_descriptor(self):
        for token in (b"1", b"0", b""):
            reader, writer = os.pipe()
            os.write(writer, token)
            os.close(writer)
            if token == b"1":
                wait_for_start(reader)
            else:
                with self.assertRaises(ValueError):
                    wait_for_start(reader)
            with self.assertRaises(OSError):
                os.fstat(reader)


if __name__ == "__main__":
    unittest.main()
