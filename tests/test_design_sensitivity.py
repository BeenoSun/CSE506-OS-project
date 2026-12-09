"""Freeze the Follow-up 11 matrix and verify the public reducer against independent examples."""
from collections import Counter
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_e2e_policy import SchedulerSettings, verify_attachment
from report_design_sensitivity import cell_key, contrasts, quantile_bin, summary, trial_metrics, verify_debits
from run_design_sensitivity import assignments
from verify_refined_events import COUNTERS


class DesignSensitivityTests(unittest.TestCase):
    def test_randomized_complete_blocks_reuse_reference_cells(self):
        order = assignments()
        self.assertEqual(order, assignments())
        self.assertEqual([x["order"] for x in order], list(range(1, 49)))
        self.assertEqual(len({x["session_id"] for x in order}), 48)
        blocks = [[(x["contention"], *x["settings"].values()) for x in order if x["repetition"] == i]
                  for i in (1, 2, 3)]
        self.assertEqual(len(set(blocks[0])), 16)
        self.assertEqual(set(blocks[0]), set(blocks[1]))
        self.assertEqual(set(blocks[1]), set(blocks[2]))
        self.assertNotEqual(blocks[0], blocks[1])
        self.assertEqual(Counter(x[0] for x in blocks[0]), {"moderate": 6, "high": 10})
        for x in order:
            s = SchedulerSettings(**x["settings"])
            self.assertEqual(s.arguments("off" if x["policy"] == "B2" else "refined")[-1], str(s.slice_ms))

    def test_attachment_uses_requested_values_and_validates_disabled_preference(self):
        s = SchedulerSettings("response", 4, 2)
        header = dict(type="attached", protocol_version=2, name="agent_demo", partial=True, boosts_enabled=False,
                      wake_paths=True, classify_wakes=True, queue_depths=True, real_policy="refined",
                      slice_ns=2_000_000, lease_ns=50_000_000, cooldown_ns=100_000_000, policy_response_budget=4,
                      policy_request_budget=None, policy_expiry_ns=1_000_000_000, prefer_response=True, prefer_request=False)
        verify_attachment(header, "refined", s)
        with self.assertRaises(RuntimeError):
            verify_attachment(header, "refined", s, matched=True)
        verify_attachment(dict(header, classify_after_observation_limit=True), "refined", s, matched=True)
        for change in (dict(prefer_request=True), dict(slice_ns=4_000_000), dict(policy_response_budget=8),
                       dict(classify_wakes=False)):
            with self.assertRaises(RuntimeError):
                verify_attachment(dict(header, **change), "refined", s)
        for invalid in (SchedulerSettings("neither", 8, 2), SchedulerSettings("both", 4, 3)):
            with self.assertRaises(ValueError):
                invalid.arguments("refined")

    def test_matched_moderate_extension_uses_fresh_complete_blocks(self):
        original = assignments()
        control = assignments(True)
        self.assertEqual(len(control), 12)
        self.assertTrue({r["session_id"] for r in original}.isdisjoint(r["session_id"] for r in control))
        for rep in (1, 2, 3):
            cells = [r for r in control if r["repetition"] == rep]
            self.assertEqual({r["settings"]["preferences"] for r in cells}, {"neither", "response", "request", "both"})
            self.assertTrue(all(r["contention"] == "moderate" and r["settings"]["budget"] == 4 and
                                r["settings"]["slice_ms"] == 2 for r in cells))

    def test_post_limit_witness_requires_actual_classification_and_eligible_enqueues(self):
        receipt = dict(order=1, repetition=1, contention="moderate", settings=dict(preferences="neither", budget=4,
                       slice_ms=2), native_valid=False, stats=dict(postcap_classifications=17,
                       postcap_response_candidates=4, postcap_request_candidates=0))
        archive = dict(scheduler=dict(status="unavailable", coverage=dict(runtime_budget_exhausted=16)))
        def witnessed():
            return trial_metrics(receipt, archive, matched=True)[0]["checks"]["postcap_witness"]
        self.assertTrue(witnessed())
        # sched_waking and enqueue count separate callbacks.
        receipt["stats"]["postcap_response_candidates"] = 18
        self.assertFalse(witnessed())
        receipt["stats"]["postcap_response_candidates"] = 0
        receipt["stats"]["postcap_classifications"] = 0
        self.assertFalse(witnessed())
        receipt["stats"]["postcap_classifications"] = 17
        archive["scheduler"]["coverage"]["runtime_budget_exhausted"] = 0
        self.assertFalse(witnessed())

    def test_balance_eight_and_disabled_or_missing_admissions(self):
        base = dict(window_id=1, pid=12, tid=14, candidate=1, revision=1, ordinal=0, waking_ns=0, enq_flags=0,
                    activation_ns=100, ts_ns=100, signal_ns=0)
        seed = dict(base, kind="activate", remaining_before=0, remaining_after=8, signal_ns=100)
        rows = [seed] + [dict(base, kind="admit", ordinal=i, remaining_before=9-i, remaining_after=8-i,
                               ts_ns=100+i) for i in range(1, 9)]
        rows.append(dict(rows[-1], kind="budget"))
        def audit(events, pref="both"):
            counts = Counter(r["kind"] for r in events)
            stats = {v: counts[k] for k, v in COUNTERS.items()}
            stats.update(policy_dropped=0, policy_conflicts=0)
            return verify_debits(events, stats, dict(preferences=pref, budget=8))
        self.assertEqual(audit(rows)["max_response_ordinal"], 8)
        self.assertEqual(audit(rows)["admissions"]["RESPONSE_READY"], 8)
        for invalid in (rows[:-1], rows[:4] + rows[5:]):
            with self.assertRaises(ValueError):
                audit(invalid)
        with self.assertRaisesRegex(ValueError, "disabled"):
            audit(rows, "request")

    def test_interaction_uses_complete_matched_repetitions(self):
        cells = {}
        for mechan, values in (("neither", [10, 20, 30]), ("response", [9, 17, 28]),
                               ("request", [8, 16, 27]), ("both", [6, None, 22])):
            cells[cell_key("moderate", mechan)] = {"trials": [
                dict(repetition=i, series={"makespan_s": {"median": sec}}) for i, sec in enumerate(values, 1)]}
        d = contrasts(cells)
        self.assertEqual(d["moderate/interaction"]["by_repetition_s"], [-1, -3])
        self.assertEqual(d["moderate/interaction"]["mean_s"], -2)
        self.assertEqual(d["moderate/both minus neither"]["mean_s"], -6)
        self.assertEqual(d["high/B3 minus B2 at 4 ms"]["n"], 0)
        self.assertEqual(summary([1, 3, 4, 9])["median"], 3.5)
        self.assertEqual(quantile_bin([90, 5, 5], .95), 1)
