import re
import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_protocol import CURRENT_PROFILE, LEGACY_PROFILE, previous_profile_attempts, report_scopes
from report_benchmark_workloads import render_results, render_snapshot


FIRST, SECOND = "demo__repo-101", "demo__repo-102"
INVENTORY = {"candidates": [{"position": 1, "instance_id": FIRST}, {"position": 2, "instance_id": SECOND}]}


def accepted():
    return {"instance_id": FIRST, "screening": "accepted", "replay": "passed", "stage": "done",
            "wall_ns": 60_000_000_000, "tool_cpu_ns": 0, "llm_to_tool": 0, "tool_to_llm": 0}


def profile_snapshot():
    legacy_rows = [
        {"instance_id": FIRST, "screening": "accepted", "replay": "passed", "stage": "done",
         "model_requests": 2, "independent_grade": "accepted"},
        {"instance_id": SECOND, "screening": "rejected", "reason": "local_tool_guard_rejected",
         "replay": "pending", "stage": "done", "independent_grade": "accepted"},
    ]
    return {**report_scopes(CURRENT_PROFILE), "budget": None,
            "candidates": [{"instance_id": i, "screening": "pending", "replay": "pending"}
                           for i in (FIRST, SECOND)],
            "previous_profile_attempts": previous_profile_attempts(legacy_rows)}


class BenchmarkWorkloadReportTests(unittest.TestCase):
    def test_profile_history_preserves_grades_without_entering_current_ranking(self):
        snapshot = profile_snapshot()
        self.assertNotIn("wall_ns", snapshot["previous_profile_attempts"][0])
        report = render_snapshot(INVENTORY, snapshot)
        self.assertIn("foreground-shell-v1", report)
        self.assertIn("0 have a screening status receipt", report)
        self.assertIn("0 recordings meet both the independent grade and workflow requirements", report)
        self.assertIn("C has no eligible observations", report)
        historical = next(line for line in report.splitlines() if SECOND in line and "local_tool_guard_rejected" in line)
        self.assertIn("accepted", historical)

    def test_profile_export_uses_the_round_ledger_including_the_probe_once(self):
        snapshot = profile_snapshot()
        snapshot["previous_profile_attempts"][0]["recorded_usage"] = {
            "settled_receipts": 1, "outbound_post_attempts": 1, "input_tokens": 25, "output_tokens": 5,
            "lower_cost_nanousd": 100_000, "upper_cost_nanousd": 100_000}
        snapshot["budget"] = {"capability_probe_attempts": 1, "capability_probe_cost_nanousd": 70_000,
                              "total_provider_attempts": 4, "reserved_attempts": 3, "settled_attempts": 3,
                              "unsettled_attempts": 0, "lower_cost_nanousd": 1_234_567_000,
                              "upper_cost_nanousd": 1_234_567_000}
        report = render_snapshot(INVENTORY, snapshot)
        self.assertIn("3 native request reservations", report)
        self.assertIn("combined cost at published rates is $1.234567,", report)
        self.assertNotIn("$1.234637", report)
        self.assertNotIn("$1.234667", report)

    def test_profile_history_rejects_foreign_profile_and_duplicate_attempt(self):
        for profile in ("unexpected-profile", CURRENT_PROFILE):
            with self.subTest(profile=profile), self.assertRaises(ValueError):
                snapshot = profile_snapshot()
                snapshot["previous_profile_attempts"][0]["protocol_profile"] = profile
                render_snapshot(INVENTORY, snapshot)
        snapshot = profile_snapshot()
        duplicate = snapshot["previous_profile_attempts"][0].copy()
        self.assertEqual((duplicate["protocol_profile"], duplicate["attempt"]), (LEGACY_PROFILE, 1))
        snapshot["previous_profile_attempts"].append(duplicate)
        with self.assertRaises(ValueError):
            render_snapshot(INVENTORY, snapshot)

    def test_measured_zero_and_missing_candidate_remain_distinct(self):
        report = render_results(INVENTORY, [accepted()])
        lines = [line for line in report.splitlines() if line.startswith("|")]
        self.assertTrue(any(FIRST in line and line.count("0.000") >= 2 for line in lines))
        self.assertTrue(any(SECOND in line and line.count("—") >= 2 for line in lines))
        self.assertIn("provisional", report.lower())

    def test_unsettled_cost_retains_both_ledger_bounds_and_counts_probe_once(self):
        budget = {"capability_probe_attempts": 1, "capability_probe_cost_nanousd": 70_000,
                  "total_provider_attempts": 3, "reserved_attempts": 2, "settled_attempts": 1,
                  "unsettled_attempts": 1, "lower_cost_nanousd": 1_234_567_000,
                  "upper_cost_nanousd": 9_876_543_000}
        report = render_results(INVENTORY, [], budget=budget)
        prices = {Decimal(value) for value in re.findall(r"\$([0-9]+(?:\.[0-9]+)?)", report)}
        self.assertIn(Decimal("1.234567"), prices)
        self.assertIn(Decimal("9.876543"), prices)
        self.assertNotIn(Decimal("1.234637"), prices)
        self.assertNotIn(Decimal("9.876613"), prices)

    def test_previous_attempt_retains_its_outcome_without_duplicate_selection(self):
        previous = [[{"instance_id": FIRST, "screening": "rejected", "replay": "pending",
                      "reason": "unresolved", "stage": "done"}]]
        current = [accepted(), {"instance_id": SECOND, "screening": "skipped", "replay": "pending"}]
        report = render_results(INVENTORY, current, previous=previous)
        self.assertIn("unresolved", report.lower())
        self.assertIn("accepted", report.lower())
        self.assertIn("frozen", report.lower())
        self.assertGreaterEqual(report.count(FIRST), 2)

    def test_unknown_status_fields_never_reach_markdown(self):
        secret = "PRIVATE RAW TOOL TRANSCRIPT"
        row = {**accepted(), "raw_response": {"output": secret}, "diagnostic": [secret]}
        self.assertNotIn(secret, render_results(INVENTORY, [row], previous=[[row]]))

    def test_pending_snapshot_placeholders_are_not_trial_receipts(self):
        placeholders = [{"instance_id": instance, "screening": "pending", "replay": "pending"}
                        for instance in (FIRST, SECOND)]
        snapshot = {"candidates": placeholders, "budget": None}
        report = render_snapshot(INVENTORY, snapshot)
        self.assertIn("0 have a screening status receipt", report)
        self.assertNotIn("### Trial receipts", report)
        placeholders[0]["stage"] = "recording"
        report = render_snapshot(INVENTORY, snapshot)
        self.assertIn("1 have a screening status receipt", report)
        self.assertIn(f"| Current | `{FIRST}`", report)
        self.assertNotIn(f"| Current | `{SECOND}`", report)

    def test_snapshot_joins_each_prior_attempt_to_the_correct_instance(self):
        def failed(instance, reason):
            return {"instance_id": instance, "screening": "failed", "replay": "pending",
                    "stage": "stopped", "reason": reason}

        first = {**accepted(), "previous_attempts": [failed(FIRST, "recording_relay_failed"),
                                                     failed(FIRST, "checkout_preparation_failed")]}
        second = {**accepted(), "instance_id": SECOND, "previous_attempts": [failed(SECOND, "native_failed")]}
        snapshot = {"candidates": [first, second], "budget": None}
        report = render_snapshot(INVENTORY, snapshot)
        self.assertIn(f"| Earlier 1 | `{FIRST}` | failed (`recording_relay_failed`)", report)
        self.assertIn(f"| Earlier 2 | `{FIRST}` | failed (`checkout_preparation_failed`)", report)
        self.assertIn(f"| Earlier 1 | `{SECOND}` | failed (`native_failed`)", report)
        self.assertNotIn(f"| Earlier 2 | `{SECOND}`", report)
        self.assertIn("2 recordings meet both the independent grade and workflow requirements", report)
        second["previous_attempts"] = [failed(FIRST, "native_failed")]
        with self.assertRaises(ValueError):
            render_snapshot(INVENTORY, snapshot)

    def test_correct_patch_excluded_by_workflow_survives_in_trial_evidence(self):
        row = {"instance_id": FIRST, "screening": "rejected", "reason": "local_tool_guard_rejected",
               "independent_grade": "accepted", "replay": "pending"}
        report = render_results(INVENTORY, [row])
        self.assertIn("0 recordings meet both the independent grade and workflow requirements", report)
        trial = next(line for line in report.splitlines() if line.startswith(f"| Current | `{FIRST}`"))
        self.assertIn("rejected (`local_tool_guard_rejected`)", trial)
        self.assertTrue(trial.endswith("| accepted |"))

    def test_concurrent_snapshot_requires_two_distinct_selected_instances(self):
        agents = [
            {"instance_id": FIRST, "tcp_readable_wakes": 14, "post_tool_wakes": 6,
             "tcp_readable_wakes_during_overlap": 3, "post_tool_wakes_during_overlap": 0},
            {"instance_id": SECOND, "tcp_readable_wakes": 7, "post_tool_wakes": 8,
             "tcp_readable_wakes_during_overlap": 2, "post_tool_wakes_during_overlap": 1},
        ]
        proof = {"ok": True, "concurrent_task_overlap_ns": 2_500_000_000,
                 "concurrent_stream_span_overlap_ns": 750_000_000, "lost_events": 0, "agents": agents}
        snapshot = {"candidates": [accepted(), {**accepted(), "instance_id": SECOND}], "budget": None,
                    "concurrent": proof}
        report = render_snapshot(INVENTORY, snapshot)
        self.assertIn("2.500 s of task overlap and 0.750 s", report)
        self.assertIn(f"| `{FIRST}` | 14 | 6 | 3 | 0 |", report)
        self.assertIn(f"| `{SECOND}` | 7 | 8 | 2 | 1 |", report)
        for wrong in (FIRST, "demo__repo-999"):
            with self.subTest(instance=wrong), self.assertRaises(ValueError):
                render_snapshot(INVENTORY, {**snapshot, "concurrent": {**proof, "agents": [
                    agents[0], {**agents[1], "instance_id": wrong}]}})


if __name__ == "__main__":
    unittest.main()
