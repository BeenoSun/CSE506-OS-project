"""Acceptance and publication boundaries for clean, grouped Follow-up 09 timing."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from report_followup09_e2e_public import epoch, report, stage_counts, timing_cells


class PublicEndToEnd(unittest.TestCase):
    def test_published_ratios_require_three_repetitions_of_both_arms(self):
        def summary(policy, n):
            return dict(contention="high", composition="mixed", policy=policy,
                        trials_passed=n, trials_failed=0, trials_missing=3-n,
                        normalized_individual_n=n*5, normalized_makespan_n=n,
                        normalized_individual_geomean=0.96, normalized_median_makespan=0.95)

        def sample(policy):
            return dict(contention="high", composition="mixed", policy=policy, elapsed_ns=2_000_000_000)

        rows = [sample("B1")] * 2 + [sample("B3")] * 3
        analysis = dict(summary=[summary("B1", 2), summary("B3", 3)], individuals=rows * 5, makespans=rows)
        baseline, preferred = timing_cells(analysis)
        self.assertNotIn("median_makespan_s", baseline)
        self.assertEqual(preferred["median_makespan_s"], 2)
        self.assertNotIn("median_makespan_ratio", preferred)
        analysis["summary"][0] = summary("B1", 3)
        analysis["makespans"] = rows + [sample("B1")]
        analysis["individuals"] = analysis["makespans"] * 5
        self.assertEqual(timing_cells(analysis)[1]["median_makespan_ratio"], 0.95)

    def test_reasons_are_fixed_categories_and_missing_post_counts_stay_visible(self):
        agent = dict(ok=False, grade_ok=True, replay_ok=False,
                     relay={"categories": {"reason": {"unreviewed-text": 1}}})
        counts = stage_counts([{"ok": False, "agents": [agent]}])
        self.assertEqual(counts["agent_failure_reasons"], {"other_or_unverified_replay": 1})
        self.assertEqual(counts["agents_with_outbound_counts"], 0)
        self.assertEqual(counts["accepted_patches"], 1)
        self.assertEqual(counts["verified_replays"], 0)

    def test_previous_moderate_diagnostics_remain_in_their_own_round(self):
        state = dict(state="planned", gate_ok=None, validation=[], trials=[], diagnostics=[], prior_attempts=[])
        previous = epoch(dict(state, state="completed_diagnostics_only", gate_ok=False, diagnostics=[
            {"contention": "moderate", "policy": "B2", "ok": False, "agents": []}]))
        current = dict(**epoch(state), previous_epochs=[previous], high_cells=[],
                       earlier_lower_loads=stage_counts([]), earlier_high=stage_counts([]))
        rendered = report(current)
        self.assertIn("| 1 | moderate | B2 | 0 / 1 | 0 / 0 |", rendered)
        self.assertIn("The checkpoint contains zero completed diagnostic runs", rendered)
