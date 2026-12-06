import json
import os
import re
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_protocol import (CURRENT_PROFILE, LEGACY_PROFILE, NATIVE_PROFILE, STABLE_HOME_PROFILE,
                                STABLE_NATIVE_HOME_LAYOUT, previous_profile_attempts, report_scopes, workflow_profile)
import benchmark_reserve as reserve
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


def reserve_snapshot(inventory):
    rows = []
    cpu_by_position = {1: 250, 31: 500, 41: 750}
    for candidate in inventory["candidates"]:
        row = {"instance_id": candidate["instance_id"], "screening": "rejected", "replay": "pending",
               "workflow_profile": NATIVE_PROFILE, "native_home_layout": STABLE_NATIVE_HOME_LAYOUT,
               "stage": "done", "client_cpu": 0, "relay_cpu": 2}
        if candidate["position"] in cpu_by_position:
            row.update(screening="accepted", replay="passed", wall_ns=1000,
                       tool_cpu_ns=cpu_by_position[candidate["position"]], llm_to_tool=1, tool_to_llm=1)
        rows.append(row)
    return {**report_scopes(STABLE_HOME_PROFILE), "previous_profile_attempts": [], "candidates": rows, "budget": None}


class BenchmarkWorkloadReportTests(unittest.TestCase):
    def test_frozen_group_medians_and_ranges_use_only_the_selected_recordings(self):
        rows = [{**accepted(), "instance_id": f"demo__pkg-{i}", "tool_cpu_ns": i * 600_000_000,
                 "llm_to_tool": 14 - i, "tool_to_llm": 14 - i} for i in range(1, 13)]
        # This unselected recording is above the cohort median C. Its F belongs to neither group.
        rows[6].update(llm_to_tool=1000, tool_to_llm=1000)
        inventory = {"candidates": [{"position": i, "instance_id": row["instance_id"]}
                                    for i, row in enumerate(rows, 1)]}
        header = ("| Category | Selected | Median C (% of agent wall time) | C range (%) | "
                  "Median F (transitions/min) | F range (transitions/min) |")
        report = render_results(inventory, rows)
        self.assertIn(header, report)
        self.assertIn("| Tool-intensive | 5 | 10.000 | 8.000 – 12.000 | 8.000 | 4.000 – 12.000 |", report)
        self.assertIn("| Transition-intensive | 5 | 3.000 | 1.000 – 5.000 | 22.000 | 18.000 – 26.000 |", report)
        rows[-1]["replay"] = "pending"
        report = render_results(inventory, rows)
        self.assertIn("Pool status is **provisional**", report)
        self.assertNotIn(header, report)

    def expanded_snapshot(self, *batches):
        evidence = Path(__file__).resolve().parents[1] / "docs/evidence"
        reports = Path(self.enterContext(tempfile.TemporaryDirectory()))
        inventory = reserve.draw(evidence, 30)
        admissions = []
        for through in batches:
            inventory = reserve.admit(evidence, reports, STABLE_HOME_PROFILE, through, reserve_snapshot(inventory),
                                      check_ready=lambda rows: None, group=os.getgid(), lanes=[(0, 2)])
            admissions.append(json.loads((reports / f"reserve-{through}/admission.json").read_bytes()))
        return inventory, {**reserve_snapshot(inventory), "reserve_admissions": admissions}

    def test_reserve_admissions_preserve_draw_order_and_distinguish_each_prior_cohort(self):
        for batches in ((40,), (40, 50), (50,)):
            with self.subTest(batches=batches):
                inventory, snapshot = self.expanded_snapshot(*batches)
                report = render_snapshot(inventory, snapshot)
                self.assertIn("| Prior draw | Expanded draw | Prior median C | Prior tool-intensive shortfall | "
                              "Prior transition-intensive shortfall |", report)
                self.assertIn(f"| 30 | {batches[0]} | 0.250000 | 4 | 5 |", report)
                if batches == (40, 50):
                    self.assertIn("| 40 | 50 | 0.375000 | 3 | 5 |", report)
                if batches[-1] == 50:
                    self.assertIn("with median 0.500000", report)
                observed = re.findall(r"^\| (\d+) \| `([^`]+)` \|", report, re.MULTILINE)
                self.assertEqual(observed, [(str(r["position"]), r["instance_id"]) for r in inventory["candidates"]])

    def test_extended_draw_requires_matching_prior_and_active_admission_digests(self):
        original, snapshot = self.expanded_snapshot()
        del snapshot["reserve_admissions"]
        self.assertIn("Of 30 sampled instances", render_snapshot(original, snapshot))
        for through in (40, 50):
            inventory, snapshot = self.expanded_snapshot(through)
            for corrupt in (None, "prior_inventory_sha256", "inventory_sha256"):
                with self.subTest(through=through, corrupt=corrupt), self.assertRaises(ValueError):
                    changed = snapshot.copy()
                    if corrupt is None:
                        del changed["reserve_admissions"]
                    else:
                        receipt, = changed["reserve_admissions"]
                        changed["reserve_admissions"] = [{**receipt, corrupt: "f" * 64}]
                    render_snapshot(inventory, changed)
            # A consistently reordered snapshot and inventory still differ from the fixed draw.
            rows = inventory["candidates"].copy()
            rows[-2], rows[-1] = dict(rows[-1], position=through - 1), dict(rows[-2], position=through)
            altered = {**inventory, "candidates": rows}
            with self.subTest(through=through, corrupt="draw_order"), self.assertRaises(ValueError):
                render_snapshot(altered, {**reserve_snapshot(altered), "reserve_admissions": snapshot["reserve_admissions"]})

    def test_stable_home_ranks_its_own_native_execution_and_retains_three_prior_profiles(self):
        history = profile_snapshot()["previous_profile_attempts"]
        old = {"instance_id": FIRST, "screening": "accepted", "replay": "passed", "stage": "done",
               "workflow_profile": NATIVE_PROFILE, "independent_grade": "accepted"}
        history += previous_profile_attempts([{**old, "screening": "failed", "replay": "pending",
                                               "workflow_profile": CURRENT_PROFILE}], CURRENT_PROFILE)
        history += previous_profile_attempts([old], NATIVE_PROFILE)
        stable = {"workflow_profile": workflow_profile(STABLE_HOME_PROFILE),
                  "native_home_layout": STABLE_NATIVE_HOME_LAYOUT}
        current = [{"instance_id": FIRST, "screening": "rejected", "replay": "pending", **stable},
                   {**accepted(), "instance_id": SECOND, "tool_cpu_ns": 12_000_000_000, **stable}]
        report = render_snapshot(INVENTORY, {**report_scopes(STABLE_HOME_PROFILE), "candidates": current,
                                             "budget": None, "previous_profile_attempts": history})
        self.assertIn(f"The current characterization uses `{STABLE_HOME_PROFILE}`", report)
        for profile in (LEGACY_PROFILE, CURRENT_PROFILE, NATIVE_PROFILE):
            self.assertIn(f"| `{profile}` 1 | `{FIRST}`", report)
        self.assertIn(f"| `{NATIVE_PROFILE}` 1 | `{FIRST}` | accepted | passed |", report)
        self.assertIn("Pool status is **frozen**", report)
        self.assertIn(f"| Tool-intensive | `{SECOND}` | 4 |", report)
        self.assertIn("Screening outcomes are 1 accepted, 1 rejected", report)

    def test_native_profile_keeps_same_instance_and_attempt_number_in_both_earlier_profiles(self):
        row = {"instance_id": FIRST, "replay": "pending", "stage": "done"}
        old = previous_profile_attempts([{**row, "screening": "rejected", "reason": "local_tool_guard_rejected",
                                          "independent_grade": "accepted"}], LEGACY_PROFILE)
        revised = previous_profile_attempts([{**row, "screening": "failed", "reason": "recording_relay_failed",
                                              "independent_grade": "empty_patch"}], CURRENT_PROFILE)
        snapshot = {**profile_snapshot(), **report_scopes(NATIVE_PROFILE), "previous_profile_attempts": revised + old}
        report = render_snapshot(INVENTORY, snapshot)
        lines = [line for line in report.splitlines() if FIRST in line and any(
            name in line for name in (LEGACY_PROFILE, CURRENT_PROFILE))]
        self.assertEqual(len(lines), 2)
        self.assertIn(f"`{LEGACY_PROFILE}` 1", lines[0])
        self.assertIn("local_tool_guard_rejected", lines[0])
        self.assertTrue(lines[0].endswith("| accepted |"))
        self.assertIn(f"`{CURRENT_PROFILE}` 1", lines[1])
        self.assertIn("recording_relay_failed", lines[1])
        self.assertTrue(lines[1].endswith("| empty_patch |"))
        self.assertIn("0 have a screening status receipt", report)
        self.assertIn("C has no eligible observations", report)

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

    def test_official_timeout_is_distinct_from_completed_unresolved_tests(self):
        row = {"instance_id": FIRST, "screening": "rejected", "reason": "official_test_timeout",
               "independent_grade": "unresolved", "grade_reason": "official_test_timeout", "grade_timeout_seconds": 600}
        self.assertIn("unresolved (recording suite timed out at 600 s)", render_results(INVENTORY, [row]))
        del row["grade_timeout_seconds"]
        with self.assertRaises(ValueError):
            render_results(INVENTORY, [row])

    def test_archived_offline_replay_retains_its_own_grade_without_duplicating_paid_usage(self):
        offline = {"instance_id": FIRST, "screening": "accepted", "replay": "failed",
                   "replay_reason": "independent_replay_rejected", "attempt_scope": "offline_replay",
                   "replay_transport": {"outbound_post_attempts": 0}, "execution_elapsed_ns": 12_000_000_000,
                   "tool_calls": 2, "independent_replay_grade": "empty_patch"}
        paid = {**accepted(), "workflow_profile": NATIVE_PROFILE, "independent_grade": "accepted", "tool_calls": 3,
                "recorded_usage": {"outbound_post_attempts": 4, "settled_receipts": 4,
                                   "input_tokens": 31001, "output_tokens": 2003}, "previous_attempts": [offline]}
        budget = {"capability_probe_attempts": 1, "capability_probe_cost_nanousd": 70_000,
                  "total_provider_attempts": 5, "reserved_attempts": 4, "settled_attempts": 4,
                  "unsettled_attempts": 0, "lower_cost_nanousd": 82_102_000, "upper_cost_nanousd": 82_102_000}
        pending = {"instance_id": SECOND, "screening": "pending", "replay": "pending"}
        report = render_snapshot(INVENTORY, {**report_scopes(NATIVE_PROFILE), "candidates": [paid, pending],
                                             "previous_profile_attempts": [], "budget": budget})
        lines = report.splitlines()
        replay_row = next(line for line in lines if line.startswith("| Earlier 1 (offline replay)"))
        self.assertIn("failed (`independent_replay_rejected`)", replay_row)
        self.assertTrue(replay_row.endswith("| 12.000 | 0 | — | — | — | 2 | empty_patch |"))
        paid_row = next(line for line in lines if line.startswith(f"| Current | `{FIRST}`"))
        self.assertTrue(paid_row.endswith("| 60.000 | 4 | 4 | 31001 | 2003 | 3 | accepted |"))
        self.assertEqual(report.count("31001"), 1)
        self.assertIn("1 direct probe and 4 native request reservations", report)
        self.assertIn("combined cost at published rates is $0.082102,", report)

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
        self.assertIn("1 has a screening status receipt", report)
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

    def test_native_concurrent_missing_signal_preserves_counts_as_an_incomplete_result(self):
        first = {"instance_id": FIRST, "tcp_readable_wakes": 12, "post_tool_wakes": 0,
                 "tcp_readable_wakes_during_overlap": 8, "post_tool_wakes_during_overlap": 0,
                 "post_tool_opportunities": 3, "post_tool_helper_windows": 1, "native_patch_actions": 2}
        second = {"instance_id": SECOND, "tcp_readable_wakes": 9, "post_tool_wakes": 5,
                  "tcp_readable_wakes_during_overlap": 6, "post_tool_wakes_during_overlap": 4,
                  "post_tool_opportunities": 6, "post_tool_helper_windows": 4, "native_patch_actions": 1}
        proof = {"ok": False, "reason": "missing_readiness_signal", "lost_events": 0,
                 "concurrent_task_overlap_ns": 1_750_000_000, "concurrent_stream_span_overlap_ns": 625_000_000,
                 "agents": [first, second]}
        candidates = [{**accepted(), "instance_id": i, "workflow_profile": NATIVE_PROFILE} for i in (FIRST, SECOND)]
        snapshot = {**report_scopes(NATIVE_PROFILE), "candidates": candidates, "budget": None,
                    "previous_profile_attempts": [], "concurrent": proof}
        report = render_snapshot(INVENTORY, snapshot)
        self.assertIn("Pool status is **frozen**", report)
        self.assertIn("1.750 s of task overlap and 0.625 s", report)
        self.assertIn("zero lost events", report)
        self.assertIn("Post-tool opportunities | Observed helper windows | Native patches", report)
        self.assertIn(f"| `{FIRST}` | 12 | 0 | 8 | 0 | 3 | 1 | 2 |", report)
        self.assertIn(f"| `{SECOND}` | 9 | 5 | 6 | 4 | 6 | 4 | 1 |", report)
        self.assertIn("two-classifier demonstration incomplete", report)
        for override in ({"ok": True}, {"reason": "observer_failed"}):
            with self.subTest(override=override), self.assertRaises(ValueError):
                render_snapshot(INVENTORY, {**snapshot, "concurrent": {**proof, **override}})


if __name__ == "__main__":
    unittest.main()
