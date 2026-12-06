import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_trial import (CONFIG, FOREGROUND_PROFILE, WORKFLOW_COUNTS, client_summary,
                             grade_summary, measure, parser, wait_for_start)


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

    def test_failed_client_retains_measured_settings_and_screened_workflow_counts(self):
        counts = dict.fromkeys(WORKFLOW_COUNTS, 0)
        result = dict(CONFIG, ok=False, timed_out=False, codex_sha256="a" * 64, workflow_profile=FOREGROUND_PROFILE,
                      error="foreground_measurement_invalid", workflow_counts=dict(counts, raw_output="private"),
                      runtime_image="swebench/sweb.eval.x86_64.example@sha256:" + "b" * 64,
                      outcomes=[{"exit_code": 1, "output_sha256": "c" * 64, "output": "private"}])
        summary = client_summary(result)
        self.assertEqual(summary["workflow_counts"], counts)
        self.assertEqual(summary["reason"], "foreground_measurement_invalid")
        for key in (*CONFIG, "workflow_profile", "codex_sha256", "runtime_image"):
            self.assertEqual(summary[key], result[key])
        self.assertNotIn("private", str(summary))
        with self.assertRaises(ValueError):
            client_summary(dict(result, workflow_counts=dict(counts, unfinished_at_stop=True)))

    def test_cli_passes_only_explicit_new_profile_to_native(self):
        with tempfile.TemporaryDirectory() as root:
            issue = Path(root) / "issue.txt"
            issue.write_text("A public issue.")
            common = ["measure", "--workspace", root, "--prompt-file", str(issue), "--codex", "/bin/false",
                      "--run-dir", root, "--endpoint", "http://127.0.0.1:1234/v1", "--cpu", "0"]
            for extra in ([], ["--profile", "legacy"], ["--profile", FOREGROUND_PROFILE]):
                with self.subTest(extra=extra), patch("benchmark_client.run_client") as client:
                    opts = {"profile": FOREGROUND_PROFILE} if extra == ["--profile", FOREGROUND_PROFILE] else {}
                    reply = {"ok": False, "error": "native_exit"}
                    if opts:
                        reply["workflow_profile"] = FOREGROUND_PROFILE
                    client.return_value = reply
                    result, code = measure(parser().parse_args(common + extra))
                    self.assertEqual(code, 1)
                    self.assertEqual({key: client.call_args.kwargs[key] for key in ("profile",)
                                      if key in client.call_args.kwargs}, opts)
                    self.assertEqual(result.get("workflow_profile"), opts.get("profile"))
            with patch("benchmark_client.run_client", return_value={"ok": False, "error": "native_exit"}):
                with self.assertRaisesRegex(ValueError, "requested_workflow_profile_differs"):
                    measure(parser().parse_args(common + ["--profile", FOREGROUND_PROFILE]))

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
