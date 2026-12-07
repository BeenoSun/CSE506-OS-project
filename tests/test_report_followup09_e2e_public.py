"""Acceptance and publication boundaries for clean, grouped Follow-up 09 timing."""
import gzip
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from report_followup09_e2e_public import epoch, rejection_counts, report, stage_counts, timing_cells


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

    def test_fixed_pilot_uses_counts_and_cpu_ratios_require_three_verified_repetitions(self):
        agent = dict(ok=True, replay_ok=True, grade_ok=True, fixed_trajectory=True, matching_tool_calls=2,
                     matching_exit_codes=1, matching_patch_actions=1, matching_raw_output_digests=0,
                     fixed_varied_results=1, fixed_varied_requests=3,
                     fixed_replay_tool_cpu_ns=5, fixed_record_tool_cpu_ns=4)
        run = dict(ok=True, agents=[agent], composition="mixed", policy="B1")
        state = dict(state="measuring", fixed_trajectory=True, pilot_attempts=[dict(run, qualified=True)],
                     gate_ok=True, validation=[], diagnostics=[], prior_attempts=[],
                     trials=[dict(run, repetition=i) for i in (1, 2)])
        sample = epoch(state)
        self.assertEqual(sample["pilot"]["fixed_work"]["fixed_varied_requests"], 3)
        self.assertNotIn("fixed_record_tool_cpu_ns", json.dumps(sample))
        self.assertEqual(sample["tool_cpu_sanity"], [])
        state["trials"].append(dict(run, repetition=3))
        self.assertEqual(epoch(state)["tool_cpu_sanity"], [
            dict(composition="mixed", policy="B1", trials=3, median_replay_to_record_ratio=1.25)])

    def test_first_rejection_checks_digest_and_distinguishes_carried_signed_output(self):
        row = dict(session_id="example", protocol_sha256="a" * 64, composition="mixed", contention="high",
                   policy="B1", stage="validation", trial_id="trial")
        native = {"matched_actions": 1, "exit": 0, "output_sha256": "2" * 64}
        delta = dict(original_signed_output_sha256="3" * 64, observed_signed_output_sha256="4" * 64,
                     tool_kind="shell", recorded_native=native, observed_native=dict(native, output_sha256="5"*64),
                     same_native_output=False, same_native_exit=True)
        changes = [dict(delta, issued_exchange=i, call_id_sha256=str(i)*64) for i in (2, 3)]
        record = dict(instance_id="A", read_complete=True, signature_mismatch=True, tool_components_available=True,
                      same_call_order=True, exchange_index=4, tool_differences=changes)
        blob = gzip.compress(json.dumps(dict(row, failure_receipt={"agents": [record]})).encode())
        with TemporaryDirectory() as temp:
            events = Path(temp)
            file = events / "example.json.gz"
            file.write_bytes(blob)
            row.update(agents=[{"instance_id": "A", "ok": False}], event_export={
                "ok": True, "file": file.name, "sha256": sha256(blob).hexdigest()})
            result = rejection_counts([row], events)
            self.assertEqual(result["preceding_signed_outputs"], 1)
            self.assertEqual(result["carried_signed_outputs"], 1)
            self.assertEqual(result["same_order_different_signed_outputs"], 1)
            self.assertEqual(result["same_exit_changed_output"], 2)
            file.write_bytes(blob + b"x")
            with self.assertRaisesRegex(ValueError, "digest differs"):
                rejection_counts([row], events)
