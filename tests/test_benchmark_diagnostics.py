"""Check which parts of an untrusted private relay journal may reach the cohort report."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_diagnostics import MAX_SIGNATURE_LABELS, relay_diagnostics


MARKER = "private-unreviewed-content-should-never-appear"
START = {"type": "server_start", "mode": "record", "source": "openai_responses_api",
         "model": "gpt-6.2-sol", "max_requests": 4}


def summary(requests, errors, attempts):
    return {"type": "summary", "mode": "record", "ok": errors == 0 and requests > 0,
            "requests": requests, "expected": requests, "errors": errors,
            "outbound_post_attempts": attempts}


class BenchmarkDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        private = tempfile.TemporaryDirectory()
        self.addCleanup(private.cleanup)
        self.path = Path(private.name) / "journal.jsonl"

    def write(self, *rows):
        self.path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        self.path.chmod(0o600)

    def test_provider_failure_exposes_reviewed_categories_and_counts(self):
        exchange = {"type": "exchange", "mode": "record", "index": 0,
                    "frames": [{"data": MARKER}], "request_sha256": MARKER}
        error = {"type": "divergence", "mode": "record", "index": 1, "reason": "stream_error",
                 "upstream_reason": "upstream_http_400", "upstream_status": 400,
                 "error_type": "UpstreamError", "api_error_class": "unsupported_parameter",
                 "api_error_parameter": "reasoning.mode", "outbound_post_attempts": 2,
                 "api_request": {"input": MARKER}, "api_schema_shape": {"message": MARKER}}
        self.write(START, exchange, error, summary(1, 1, 2))
        result = relay_diagnostics(self.path)
        self.assertEqual(result["journal_status"], "complete")
        self.assertEqual(result["exchange_count"], 1)
        self.assertEqual(result["divergence_count"], 1)
        self.assertEqual(result["outbound_post_attempts"], 2)
        for field in ("reason", "upstream_reason", "error_type", "api_error_class", "api_error_parameter"):
            self.assertEqual(result["categories"][field], {error[field]: 1})
        self.assertNotIn(MARKER, json.dumps(result))

    def test_unknown_values_and_types_stay_private(self):
        error = {"type": "divergence", "mode": "record", "index": 0, "reason": "stream_error",
                 "error_type": [MARKER], "api_error_parameter": MARKER, "api_error_class": {MARKER: 1},
                 "upstream_reason": f"upstream_transport_{MARKER}", "budget_reason": MARKER,
                 "upstream_status": True, "tape_error_category": MARKER, MARKER: "session detail"}
        self.write(START, error, summary(0, 1, 0))
        result = relay_diagnostics(self.path)
        self.assertEqual(result["categories"]["reason"], {"stream_error": 1})
        self.assertNotIn(MARKER, json.dumps(result))
        self.assertFalse(result["categories"].get("upstream_status"))

    def test_incomplete_journal_does_not_establish_zero_or_a_final_count(self):
        self.write(START, {"type": "divergence", "mode": "record", "index": 0, "reason": "stream_error",
                           "outbound_post_attempts": 0})
        result = relay_diagnostics(self.path)
        self.assertEqual(result["journal_status"], "incomplete")
        self.assertEqual(result["divergence_count"], 1)
        self.assertNotIn("outbound_post_attempts", result)

    def test_explicit_final_zero_is_distinct_from_missing_evidence(self):
        self.write(START, {"type": "divergence", "mode": "record", "index": 0, "reason": "stream_error",
                           "budget_reason": "benchmark_request_size_limit", "outbound_post_attempts": 0},
                   summary(0, 1, 0))
        result = relay_diagnostics(self.path)
        self.assertEqual(result["journal_status"], "complete")
        self.assertEqual(result["outbound_post_attempts"], 0)
        self.assertEqual(result["categories"]["budget_reason"], {"benchmark_request_size_limit": 1})

    def test_nonterminal_summary_does_not_certify_the_final_count(self):
        self.write(START, summary(0, 0, 0), {"type": "divergence", "mode": "record", "index": 0,
                                             "reason": "stream_error", "outbound_post_attempts": 1})
        self.assertNotIn("outbound_post_attempts", relay_diagnostics(self.path))

    def test_summary_zero_cannot_contradict_a_completed_record_exchange(self):
        self.write(START, {"type": "exchange", "mode": "record", "index": 0},
                   summary(1, 0, 0))
        self.assertNotIn("outbound_post_attempts", relay_diagnostics(self.path))

    def test_complete_offline_replay_can_have_one_exchange_and_zero_posts(self):
        self.write({**START, "mode": "replay", "source": "tape"},
                   {"type": "exchange", "mode": "replay", "index": 0},
                   {**summary(1, 0, 0), "mode": "replay"})
        result = relay_diagnostics(self.path)
        self.assertEqual(result["journal_status"], "complete")
        self.assertEqual(result["exchange_count"], 1)
        self.assertEqual(result["outbound_post_attempts"], 0)

    def test_replay_signature_differences_expose_only_exact_fields_and_bounded_indices(self):
        error = {"type": "divergence", "mode": "replay", "reason": "request_signature_mismatch",
                 "fields": ["model", "input_length", "other_fields", "input[0]", "input[4095]",
                            "input[4096]", "input[-1]", "input[01]", MARKER, {"data": MARKER}]}
        self.write({**START, "mode": "replay", "source": "tape"}, error, {**summary(0, 1, 0), "mode": "replay"})
        result = relay_diagnostics(self.path)
        self.assertEqual(result["categories"]["signature_mismatch_fields"],
                         {"model": 1, "input_length": 1, "other_fields": 1, "input[0]": 1, "input[4095]": 1})
        self.assertEqual(result["signature_mismatch_omitted_count"], 5)
        self.assertEqual(result["outbound_post_attempts"], 0)
        self.assertNotIn(MARKER, json.dumps(result))

    def test_e2e_breakdown_exposes_only_reviewed_values(self):
        exchange = {"type": "exchange", "mode": "replay", "initial_git_enrichment": {MARKER: MARKER},
                    "patch_display_order": {MARKER: MARKER}}
        error = {"type": "divergence", "mode": "replay", "reason": "request_signature_mismatch",
                 "initial_git_check": "git_projection_matched_unreviewed_shape", "initial_git_unknown_key_count": 1,
                 "initial_git_unreviewed_known_fields": ["turn_trigger", MARKER],
                 "patch_display_diagnostic": {"input_index": 21, "item_kind": "custom_tool_call_output",
                                            "wrapper_kind": MARKER, "verified_success_paths": 123,
                                            "matching_display_orders": True, "retained_order_equal": False,
                                            "retained_nonpath_bytes_equal": MARKER, MARKER: MARKER}}
        self.write({**START, "mode": "replay", "source": "tape"}, exchange, error,
                   {**summary(1, 1, 0), "mode": "replay"})
        result = relay_diagnostics(self.path)
        self.assertEqual(result["journal_status"], "complete")
        self.assertEqual(result["patch_display_diagnostic"], {"input_index": 21, "item_kind": "custom_tool_call_output",
                                                              "retained_order_equal": False})
        self.assertEqual(result["initial_git_unreviewed_known_fields"], ["turn_trigger"])
        for field in ("initial_git_diagnostic_count", "patch_display_diagnostic_count",
                      "initial_git_unknown_key_count", "relay_initial_git_matched_exchanges",
                      "relay_patch_display_matched_exchanges"):
            self.assertEqual(result[field], 1)
        self.assertNotIn(MARKER, json.dumps(result))

    def test_signature_differences_bound_unique_output_and_ignore_other_divergence_reasons(self):
        fields = [f"input[{i}]" for i in range(MAX_SIGNATURE_LABELS + 1)] + ["input[0]"]
        error = {"type": "divergence", "mode": "replay", "reason": "request_signature_mismatch", "fields": fields}
        self.write({**START, "mode": "replay", "source": "tape"}, error,
                   {**error, "fields": ["input[2]"], "reason": "unexpected_extra_request"},
                   {**summary(0, 2, 0), "mode": "replay"})
        result = relay_diagnostics(self.path)
        counts = result["categories"]["signature_mismatch_fields"]
        self.assertEqual(len(counts), MAX_SIGNATURE_LABELS)
        self.assertEqual((counts["input[0]"], counts["input[2]"]), (2, 1))
        self.assertEqual(result["signature_mismatch_omitted_count"], 1)

    def test_patch_receipts_publish_only_bounded_counts_across_complete_and_failed_exchanges(self):
        statuses = {"source_sidecar_available": True, "qualified_witness_available": True, "proved_durations": 2,
                    "proved_orders": False, "unrecognized_original": 9000, "missing_originals": MARKER, MARKER: MARKER}
        matched = {"type": "exchange", "mode": "replay", "patch_timing_observations": [{MARKER: MARKER}],
                   "patch_capture_observations": [{"output": MARKER}], "patch_timing_diagnostic": statuses}
        failed = {"type": "divergence", "mode": "replay", "reason": "request_signature_mismatch",
                  "patch_timing_diagnostic": {"source_sidecar_available": False, "missing_originals": 1}}
        self.write({**START, "mode": "replay", "source": "tape"}, matched, failed,
                   {**summary(1, 1, 0), "mode": "replay"})
        report = relay_diagnostics(self.path)
        self.assertEqual(report["qualification_signed_patch_items"], 1)
        self.assertEqual(report["relay_patch_timing_matched_exchanges"], 1)
        self.assertEqual(report["patch_timing_diagnostic"], {"exchanges_with_sidecar": 1,
                         "exchanges_without_sidecar": 1, "exchanges_with_qualification_witness": 1,
                         "proved_durations": 2, "missing_originals": 1})
        self.assertNotIn(MARKER, json.dumps(report))

    def test_summary_zero_cannot_contradict_a_divergence_post_count(self):
        self.write(START, {"type": "divergence", "mode": "record", "index": 0, "reason": "stream_error",
                           "outbound_post_attempts": 1}, summary(0, 1, 0))
        self.assertNotIn("outbound_post_attempts", relay_diagnostics(self.path))

    def test_terminal_count_requires_start_source_and_consistent_modes(self):
        conflicting = {"type": "divergence", "mode": "replay", "index": 0, "reason": "stream_error"}
        for rows in ((summary(0, 0, 0),), ({**START, "source": "tape"}, summary(0, 0, 0)),
                     (START, conflicting, summary(0, 1, 0))):
            with self.subTest(rows=rows):
                self.write(*rows)
                self.assertNotIn("outbound_post_attempts", relay_diagnostics(self.path))

    def test_invalid_terminal_counters_never_reach_the_report(self):
        for attempts in (False, -1, "0", 1 << 100):
            with self.subTest(attempts=attempts):
                self.write(START, summary(0, 0, attempts))
                self.assertNotIn("outbound_post_attempts", relay_diagnostics(self.path))

    def test_missing_or_unparseable_journal_has_no_outbound_count(self):
        self.assertEqual(relay_diagnostics(self.path)["journal_status"], "unavailable")
        self.path.write_text("not JSON " + MARKER + "\n")
        self.path.chmod(0o600)
        result = relay_diagnostics(self.path)
        self.assertEqual(result["journal_status"], "invalid")
        self.assertNotIn("outbound_post_attempts", result)
        self.assertNotIn(MARKER, json.dumps(result))

    def test_partial_last_line_is_incomplete(self):
        self.write(START)
        with self.path.open("a") as journal:
            journal.write('{"type":"summary","private":"' + MARKER)
        result = relay_diagnostics(self.path)
        self.assertEqual(result["journal_status"], "incomplete")
        self.assertNotIn("outbound_post_attempts", result)
        self.assertNotIn(MARKER, json.dumps(result))

    def test_journal_symlink_is_rejected(self):
        self.write(START, summary(0, 0, 0))
        alias = self.path.with_name("alias")
        alias.symlink_to(self.path)
        result = relay_diagnostics(alias)
        self.assertIn(result["journal_status"], {"unavailable", "invalid"})
        self.assertNotIn("outbound_post_attempts", result)
