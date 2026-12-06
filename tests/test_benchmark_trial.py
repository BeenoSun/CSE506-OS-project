import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_native_catalog import CATALOG_SHA256
from benchmark_trial import (CONFIG, FOREGROUND_PROFILE, WORKFLOW_COUNTS, client_summary,
                             grade_summary, measure, parser, wait_for_start)
from benchmark_protocol import NATIVE_PROFILE, STABLE_NATIVE_HOME_LAYOUT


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

    def test_unresolved_official_timeout_exposes_no_target_results(self):
        report = {"status": "unresolved", "grade_reason": "official_test_timeout", "timeout_seconds": 600,
                  "official_run_id": "pilot-" + "a" * 32, "patch_bytes": 108, "patch_sha256": "d" * 64,
                  "note": "private output"}
        self.assertEqual(grade_summary(report, expected_timeout=600),
                         {"ok": False, "status": "unresolved", "grade_reason": "official_test_timeout",
                          "timeout_seconds": 600, "patch_bytes": 108, "patch_sha256": "d" * 64})
        with self.assertRaises(ValueError):
            grade_summary(report, expected_timeout=300)
        for change in ({"timeout_seconds": False}, {"timeout_seconds": 0}, {"timeout_seconds": 1201},
                       {"timeout_seconds": "600"}, {"grade_reason": None}, {"grade_reason": "private"},
                       {"status": "accepted"}, {"status": "grader_error"}, {"tests": {}}, {"patch_bytes": 0},
                       {"official_run_id": "private"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                grade_summary(dict(report, **change))
        for key in ("grade_reason", "timeout_seconds"):
            with self.subTest(missing=key), self.assertRaises(ValueError):
                grade_summary({k: v for k, v in report.items() if k != key})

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

    def native_result(self):
        return dict(CONFIG, ok=True, codex_sha256="f" * 64, catalog_sha256=CATALOG_SHA256,
                    workflow_profile=NATIVE_PROFILE, tool_calls=2,
                    events=["PreModelRequest", "PostModelRequest", "PreToolUse", "PostToolUse",
                            "PreModelRequest", "PostModelRequest", "Stop"],
                    actions=[{"kind": "command_execution", "status": "completed", "exit_code": 0,
                              "command_sha256": "a" * 64, "output_sha256": "b" * 64, "command": "private shell"},
                             {"kind": "file_change", "status": "completed", "change_count": 1,
                              "changes_sha256": "c" * 64, "decision_sha256": "d" * 64, "patch": "private patch"}],
                    metrics={"tool_cpu_ns": 21, "wall_ns": 1000, "llm_to_tool": 2, "tool_to_llm": 2,
                             "method": "native_tree_phase_cpu_v1", "tool_calls": 2, "measured_actions": 2,
                             "accounting": "Linux native process tree CPU across verified local action phases",
                             "shell_actions": 1, "patch_actions": 1, "shell_cpu_ns": 20, "patch_cpu_ns": 1,
                             "cpu_resolution_ns": 10000000})

    def test_v3_preserves_actual_shell_and_file_change_receipts(self):
        result = self.native_result()
        summary = client_summary(result)
        self.assertEqual(summary["actions"][1]["changes_sha256"], "c" * 64)
        self.assertEqual(summary["actions"][1]["decision_sha256"], "d" * 64)
        self.assertEqual([row["kind"] for row in summary["actions"]], ["command_execution", "file_change"])
        self.assertNotIn("private", str(summary))
        self.assertNotIn("outcomes", summary)
        for field, value in result["metrics"].items():
            self.assertEqual(summary[field], value)
        self.assertEqual(summary["C"], 0.021)

    def test_v3_success_and_failure_require_the_pinned_catalog_after_launch(self):
        for ok in (False, True):
            with self.subTest(ok=ok):
                result = dict(self.native_result(), ok=ok)
                self.assertEqual(client_summary(result)["catalog_sha256"], CATALOG_SHA256)
                result["catalog_sha256"] = "0" * 64
                with self.assertRaisesRegex(ValueError, "unexpected_native_catalog"):
                    client_summary(result)
                del result["catalog_sha256"]
                with self.assertRaisesRegex(ValueError, "unexpected_native_catalog"):
                    client_summary(result)

    def test_v3_missing_or_unmatched_cpu_and_action_evidence_fails(self):
        for key, bad in (("measured_actions", 1), ("patch_cpu_ns", 99999), ("shell_actions", 0),
                         ("cpu_resolution_ns", False), ("accounting", "private"), ("method", "elapsed")):
            with self.subTest(key=key):
                result = self.native_result()
                result["metrics"][key] = bad
                with self.assertRaises(ValueError):
                    client_summary(result)
        for key, bad in (("kind", "unmeasured"), ("status", "pending"), ("change_count", 0),
                         ("changes_sha256", "private-path"), ("decision_sha256", "invalid")):
            with self.subTest(key=key):
                result = self.native_result()
                result["actions"][1][key] = bad
                with self.assertRaises(ValueError):
                    client_summary(result)

    def test_v3_failed_native_trial_keeps_actual_failed_patch_without_synthetic_metrics(self):
        result = self.native_result()
        result.update(ok=False, error="invalid_native_workflow")
        result["actions"][1].update(status="failed", change_count=0)
        summary = client_summary(result)
        self.assertFalse(summary["ok"])
        self.assertNotIn("C", summary)
        self.assertNotIn("outcomes", summary)
        self.assertNotIn("private", str(summary))
        self.assertEqual(summary["actions"][1]["status"], "failed")

    def test_v3_native_observation_and_progress_failures_are_distinct(self):
        for reason in ("native_no_tool_progress", "native_observation_failed"):
            with self.subTest(reason=reason):
                result = client_summary({"ok": False, "error": reason, "workflow_profile": NATIVE_PROFILE})
                self.assertEqual(result["reason"], reason)
                self.assertFalse(result["ok"])

    def test_cli_passes_only_explicit_new_profile_to_native(self):
        with tempfile.TemporaryDirectory() as root:
            issue = Path(root) / "issue.txt"
            issue.write_text("A public issue.")
            common = ["measure", "--workspace", root, "--prompt-file", str(issue), "--codex", "/bin/false",
                      "--run-dir", root, "--endpoint", "http://127.0.0.1:1234/v1", "--cpu", "0"]
            for extra in ([], ["--profile", "legacy"], ["--profile", FOREGROUND_PROFILE], ["--profile", NATIVE_PROFILE]):
                with self.subTest(extra=extra), patch("benchmark_client.run_client") as client:
                    opts = {"profile": extra[-1]} if extra and extra[-1] != "legacy" else {}
                    reply = {"ok": False, "error": "native_exit"}
                    if opts:
                        reply["workflow_profile"] = opts["profile"]
                    client.return_value = reply
                    result, code = measure(parser().parse_args(common + extra))
                    self.assertEqual(code, 1)
                    self.assertEqual({key: client.call_args.kwargs[key] for key in ("profile",)
                                      if key in client.call_args.kwargs}, opts)
                    self.assertNotIn("native_home_layout", client.call_args.kwargs)
                    self.assertEqual(result.get("workflow_profile"), opts.get("profile"))
            with patch("benchmark_client.run_client", return_value={"ok": False, "error": "native_exit"}):
                with self.assertRaisesRegex(ValueError, "requested_workflow_profile_differs"):
                    measure(parser().parse_args(common + ["--profile", FOREGROUND_PROFILE]))

    def test_stable_home_requires_the_same_native_v3_receipt_on_success_and_failure(self):
        with tempfile.TemporaryDirectory() as root, patch("benchmark_client.run_client") as client:
            issue = Path(root) / "issue"
            issue.write_text("A public issue.")
            base = ["measure", "--workspace", root, "--prompt-file", str(issue), "--codex", "/bin/false",
                    "--run-dir", root, "--endpoint", "http://127.0.0.1:1234/v1", "--cpu", "0"]
            selected = ["--native-home-layout", STABLE_NATIVE_HOME_LAYOUT]
            for prior in ("legacy", FOREGROUND_PROFILE):
                with self.subTest(prior=prior), self.assertRaisesRegex(ValueError, "unexpected_native_home_layout"):
                    measure(parser().parse_args([*base, "--profile", prior, *selected]))
            client.assert_not_called()
            for ok in (False, True):
                with self.subTest(ok=ok):
                    args = parser().parse_args([*base, "--profile", NATIVE_PROFILE, *selected])
                    client.return_value = dict(self.native_result(), ok=ok, native_home_layout=STABLE_NATIVE_HOME_LAYOUT)
                    summary, status = measure(args)
                    self.assertEqual(status, 0 if ok else 1)
                    self.assertEqual(summary["native_home_layout"], STABLE_NATIVE_HOME_LAYOUT)
                    self.assertEqual(client.call_args.kwargs["native_home_layout"], STABLE_NATIVE_HOME_LAYOUT)
                    with self.assertRaisesRegex(ValueError, "requested_native_home_layout_differs"):
                        measure(parser().parse_args([*base, "--profile", NATIVE_PROFILE]))
                    client.return_value["native_home_layout"] = "/private/path"
                    with self.assertRaisesRegex(ValueError, "unexpected_native_home_layout"):
                        measure(args)
                    del client.return_value["native_home_layout"]
                    with self.assertRaisesRegex(ValueError, "requested_native_home_layout_differs"):
                        measure(args)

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
