"""Verify the live extension's frozen inputs, cumulative ledger and pressure evidence."""
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_budget import _reservation
from benchmark_live_audit import compile_audit, ledger_exposure
from benchmark_live_results import high_pressure, trial_summary
from report_live_evaluation import EVIDENCE, combined_report, published_bundle, summarize, validate
from run_live_evaluation import assignments, design, original_receipt


def example():
    spec = design(high=True)
    original = original_receipt(EVIDENCE / "status.json")["design"]
    spec.update({k: original[k] for k in ("commits", "codex_sha256", "loader_sha256")})
    row = assignments(spec)[0]
    opening = spec["opening_budget"]
    after = dict(opening)
    for k in ("total_provider_attempts", "reserved_attempts", "settled_attempts"):
        after[k] += 1
    for k in ("lower_cost_nanousd", "upper_cost_nanousd"):
        after[k] += 70000
    def window(start, end, ticks):
        return dict(start_ns=start, end_ns=end, elapsed_ns=end-start, busy_ticks=ticks, total_ticks=ticks,
                    busy_fraction=1.0, mean_waiting_per_cpu=2, mean_runqueue_delay_ns=2_000_000,
                    sampled_runnable_per_cpu=2.5, runnable_sample_coverage=0.98)
    end = 6_000_000_001
    pressure = dict(window(1, end, 1200), windows=[window(1, 5_000_000_001, 1000), window(5_000_000_001, end, 200)],
                    per_cpu={str(c): {"busy_fraction": 1.0} for c in (2, 4)})
    worker = dict(load_mode="continuous", target_duty_fraction=1, policy=0, affinity=[2, 4], enrollment={"ok": True},
                  started_ns=0, finished_ns=end, stopped_by_driver=True, iterations=8, cpu_ns=30)
    raw = dict(agents=[dict(instance_id=i, started_ns=1, finished_ns=end, requests=[], grade="accepted", policy=0,
                            affinity=[2,4], lifetime_verified=True, execution_completed=True) for i in spec["roster"]],
               background=[worker.copy() for _ in range(4)], pressure=pressure, budget_before=opening, budget_after=after)
    raw["agents"][0]["requests"] = [dict(posted=True, reservation=after["reserved_attempts"], received_ns=1,
        start_ns=12, end_ns=60, terminal_ns=55, hold_denials=1, hold_wait_ns=7, returned_tier="default",
        usage={"input_tokens": 10, "output_tokens": 5}, reasoning_echo={"mode":"standard","effort":"medium"},
        amounts={"lower_cost_nanousd": 70000, "upper_cost_nanousd": 70000, "model": spec["model"]})]
    state = dict(design=spec, state="measured_" + row["id"], budget=after, attempts=[trial_summary(row, raw)])
    return row, raw, state


class LiveHighTests(unittest.TestCase):
    def test_twenty_high_only_assignments_carry_the_pinned_original_ledger(self):
        high, old = design(high=True), design()
        order = assignments(high)
        self.assertEqual((len(order), sum(r["agents"] for r in order)), (20, 100))
        self.assertEqual({r["load"] for r in order}, {"high"})
        self.assertEqual(Counter(r["policy"] for r in order[::2]), {"B1":5,"B3":5})
        for b in range(10):
            self.assertEqual({r["block"] for r in order[2*b:2*b+2]}, {b+1})
            self.assertEqual({r["policy"] for r in order[2*b:2*b+2]}, {"B1","B3"})
        self.assertFalse({r["id"] for r in order} & {r["id"] for r in assignments(old)})
        self.assertEqual(high["high_setting"], {"name":"heavy_continuous_4","workers":4,"workload_cpus":[2,4]})
        for key in ("roster","model","mode","effort","host","timeout_s","requests_per_agent","max_output_tokens","ceiling_usd"):
            self.assertEqual(high[key], old[key])
        baseline = original_receipt(EVIDENCE / "status.json")
        self.assertEqual((baseline["budget"], baseline["state"]), (high["opening_budget"], "completed"))
        with tempfile.TemporaryDirectory() as folder:
            altered = Path(folder) / "altered.json"
            altered.write_text(json.dumps(dict(baseline, state="running")))
            with self.assertRaisesRegex(ValueError, "original completed"):
                original_receipt(altered)

    def test_raw_high_budget_reconciliation_uses_opening_balance_and_actual_reservations(self):
        row, raw, state = example()
        validate(state)
        audit = compile_audit(state, lambda _: raw)
        self.assertTrue(audit["ledger_reconciled_including_holds"])
        self.assertFalse(audit["all_charges_settled"])
        self.assertTrue(audit["extension_charges_settled"])
        self.assertEqual(audit["opening_upper_nanousd"], state["design"]["opening_budget"]["upper_cost_nanousd"])
        self.assertEqual((audit["high_trials_reconstructed"], audit["receipt_posts"], audit["terminal_lower_nanousd"]), (1,1,70000))
        self.assertEqual((audit["outstanding_hold_nanousd"], state["budget"]["unsettled_attempts"]), (0, 1))
        stats = audit["groups"]["high-B1"]
        self.assertEqual(stats["distributions"]["blocked_hold_wait_s"]["median"], 7e-9)
        self.assertEqual(stats["checks"]["pressure_intervals_reconciled"], 1)
        raw["agents"][0]["requests"][0]["reservation"] -= 1
        self.assertFalse(compile_audit(state, lambda _: raw)["ledger_reconciled_including_holds"])
        raw["agents"][0]["requests"][0]["hold_wait_ns"] = 100
        state["attempts"] = [trial_summary(row, raw)]
        with self.assertRaisesRegex(ValueError, "hold wait"):
            compile_audit(state, lambda _: raw)

    def test_sustained_pressure_requires_complete_windows_and_continuous_workers(self):
        row, raw, state = example()
        result = summarize(state)["high"]["pressure_and_holds"]["B1"]
        self.assertEqual((result["windows"], result["window_seconds"], result["total_seconds"]), (1,5,6))
        self.assertEqual((result["windows_above_busy_threshold"], result["workers_verified"]), (1,4))
        raw["background"][0]["load_mode"] = "periodic"
        raw["background"][1]["finished_ns"] = 2
        self.assertEqual(high_pressure(raw,"B1")["continuous_workers_verified"], 2)
        raw["pressure"]["windows"][0]["busy_ticks"] -= 1
        state["attempts"] = [trial_summary(row, raw)]
        with self.assertRaisesRegex(ValueError, "do not partition"):
            compile_audit(state, lambda _: raw)

    def test_ordered_ledger_checks_transient_exposure_and_inherited_hold(self):
        hold = _reservation(100)
        entries = [{"ledger":"followup10-live-standard-v1"}, {"attempt":1, "phase":"screening", "cap":100},
                   {"attempt":2, "phase":"screening", "cap":100}, {"attempt":2, "lower_cost_nanousd":7, "upper_cost_nanousd":7}]
        opening = dict(reserved_attempts=1, settled_attempts=0, unsettled_attempts=1,
                       lower_cost_nanousd=0, upper_cost_nanousd=hold)
        closing = dict(opening, reserved_attempts=2, settled_attempts=1, lower_cost_nanousd=7,
                       upper_cost_nanousd=hold+7, authorized_max_nanousd=60_000_000_000, output_token_limit=16384)
        proof = ledger_exposure(iter(entries), opening, closing)
        self.assertEqual((proof["high_peak_upper_nanousd"], proof["high_peak_simultaneous_holds"]), (2*hold, 2))
        with self.assertRaisesRegex(ValueError, "between checkpoints"):
            ledger_exposure(iter(entries), opening, dict(closing, authorized_max_nanousd=2*hold-1))
        with self.assertRaisesRegex(ValueError, "cumulative checkpoint"):
            ledger_exposure(iter(entries), dict(opening, upper_cost_nanousd=0), closing)

    def test_report_rejects_cumulative_reset_uncovered_windows_and_changed_baseline(self):
        _, _, state = example()
        for change in ("budget","windows"):
            bad = deepcopy(state)
            if change == "budget":
                bad["attempts"][0]["budget_checkpoints"]["before"]["unsettled_attempts"] = 0
            else:
                bad["attempts"][0]["pressure"]["windows"].pop()
            with self.assertRaisesRegex(ValueError, "budget checkpoints|cover the trial"):
                validate(bad)
        original = published_bundle(EVIDENCE)
        text = combined_report(original, (state, summarize(state), None, None))
        self.assertIn("1 of 20 trials", text)
        self.assertIn("40 of 40 comparative trials", text)
        state["design"]["original_status_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "different baseline"):
            combined_report(original, (state, summarize(state), None, None))
