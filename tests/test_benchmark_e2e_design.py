from collections import Counter, defaultdict
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_e2e_design as design


def receipt(row, durations, offsets=None):
    ids = design.compositions()[row["composition"]]
    offsets = offsets or [0] * len(ids)
    return {**row, "ok": True, "agents": [
        {"instance_id": instance, "ok": True, "started_ns": 100 + offset, "finished_ns": 100 + offset + duration}
        for instance, duration, offset in zip(ids, durations, offsets, strict=True)]}


class DesignTests(unittest.TestCase):
    def test_compositions_cover_ten_and_mix_both_ranks(self):
        ids = design.compositions()
        self.assertEqual({len(set(group)) for group in ids.values()}, {5})
        self.assertEqual(len(set(ids["tool_only"]) | set(ids["transition_only"])), 10)
        self.assertEqual(len(set(ids["mixed"]) & set(ids["tool_only"])), 3)
        self.assertEqual(len(set(ids["mixed"]) & set(ids["transition_only"])), 2)

    def test_schedule_balances_position_within_settings_and_all_six_orders(self):
        rows = design.trial_order()
        self.assertEqual(rows, design.trial_order())
        self.assertEqual(len(set(r["trial_id"] for r in rows)), 54)
        blocks = [rows[i:i + 3] for i in range(0, 54, 3)]
        permutations, positions = Counter(), defaultdict(Counter)
        for block in blocks:
            self.assertEqual(len({(r["composition"], r["contention"], r["repetition"]) for r in block}), 1)
            permutations[tuple(r["policy"] for r in block)] += 1
            for pos, r in enumerate(block):
                positions[r["composition"], r["contention"], r["policy"]][pos] += 1
        self.assertEqual(len(permutations), 6)
        self.assertEqual(set(permutations.values()), {3})
        self.assertTrue(all(dict(counts) == {0: 1, 1: 1, 2: 1} for counts in positions.values()))

    def setUp(self):
        self.settings = design.characterization_settings([2, 4])

    def observation(self, index, waiting, busy, delay=300_000):
        return {"setting": self.settings[index]["name"], "composition": "mixed", "policy": "B1", "ok": True,
                "pressure": {"busy_fraction": busy, "mean_waiting_per_cpu": waiting, "mean_runqueue_delay_ns": delay,
                             "sample_count": 17, "elapsed_ns": 100_000_000}}

    def test_natural_then_adaptive_workers_and_no_completion_time_input(self):
        low = self.observation(0, 0.09, 0.2)
        first = self.observation(1, 0.16, 0.9)
        self.assertIsNone(design.freeze_contention(self.settings, [low, first]))
        loaded = self.observation(2, 0.32, 0.99)
        frozen = design.freeze_contention(self.settings, [low, first, loaded])
        self.assertEqual(frozen["low"]["workload_cpus"], [2, 4])
        self.assertEqual((frozen["high"]["workers"], frozen["high"]["workload_cpus"]), (1, [2]))
        low["makespan_ns"], loaded["makespan_ns"] = 10, 100000
        self.assertEqual(frozen, design.freeze_contention(self.settings, [low, first, loaded]))

    def test_delay_corroborates_pressure_and_requires_absolute_and_relative_change(self):
        low = self.observation(0, 0.1, 0.80, 2_000_000)
        high = self.observation(1, 0.4, 0.82, 2_200_000)
        self.assertIsNone(design.freeze_contention(self.settings, [low, high]))
        high["pressure"]["mean_runqueue_delay_ns"] = 2_600_000
        self.assertEqual(design.freeze_contention(self.settings, [low, high])["high"]["name"], "natural_one")

    def test_no_separation_and_nonbaseline_or_out_of_order(self):
        obs = [self.observation(i, 0.1, 0.2) for i in range(4)]
        with self.assertRaisesRegex(ValueError, "did not meet"):
            design.freeze_contention(self.settings, obs)
        for wrong in (dict(obs[0], policy="B3"), dict(obs[0], ok=False), obs[1]):
            with self.assertRaises(ValueError):
                design.freeze_contention(self.settings, [wrong])

    def test_fallback_only_compares_like_metrics(self):
        low, high = self.observation(0, 0.0, 0.20), self.observation(1, 3.0, 0.72)
        low["pressure"]["counters_available"] = False
        with self.assertRaisesRegex(ValueError, "comparable"):
            design.freeze_contention(self.settings, [low, high])
        for row, measure in ((low, 0.04), (high, 0.31)):
            row["pressure"]["sampled_excess_runnable_per_cpu"] = measure
        self.assertEqual(design.freeze_contention(self.settings, [low, high])["comparison"]["pressure_metric"],
                         "sampled_excess_runnable_per_cpu")

    def test_fixed_medians_matching_instances_settings_and_first_last_makespan(self):
        block = [r for r in design.trial_order() if r["composition"] == "mixed" and r["contention"] == "low"]
        trials = []
        for row in block:
            factor = ([1, 3, 2][row["repetition"] - 1] if row["policy"] == "B1" else 4)
            trials.append(receipt(row, [factor * i for i in (1, 2, 3, 4, 5)], offsets=[0, 1, 2, 3, 4]))
        analyzed = design.analyze(trials[::-1])
        comparison = [r for r in analyzed["individuals"] if r["policy"] == "B3"]
        self.assertEqual({r["normalized"] for r in comparison}, {2.0})
        self.assertEqual({r["workload_type"] for r in comparison}, {"tool_intensive", "transition_intensive"})
        self.assertEqual(len(analyzed["b1_individual_references"]), 5)
        self.assertEqual(analyzed["b1_makespan_references"][0]["b1_reference_ns"], 14)
        self.assertEqual([r for r in analyzed["makespans"] if r["policy"] == "B3"][0]["normalized"], 24 / 14)
        summary = next(r for r in analyzed["summary"] if r["composition"] == "mixed" and
                       r["contention"] == "low" and r["policy"] == "B3")
        self.assertEqual(summary["normalized_individual_n"], 15)
        self.assertAlmostEqual(summary["normalized_individual_geomean"], 2.0)

    def test_divergence_and_unrun_settings_never_supply_a_reference(self):
        one, two = design.trial_order()[:2]
        bad = receipt(one, [5] * 5)
        bad.update(ok=False, reason="divergent")
        result = design.analyze([bad, receipt(two, [8] * 5)])
        self.assertEqual(len(result["individuals"]), 5)
        self.assertTrue(all(r["normalized"] is None for r in result["individuals"] + result["makespans"]))
        self.assertEqual(result["trials"][0]["agents"][0]["elapsed_ns"], 5)
        self.assertEqual(result["trials"][0]["status"], "failed")
        self.assertEqual(result["trials"][0]["makespan_ns"], 5)
        self.assertEqual(result["trials"][2]["status"], "not_run")
        with self.assertRaises(ValueError):
            design.analyze([bad, bad])

    def test_matching_baseline_isolated_by_composition_and_contention(self):
        rows = {(r["composition"], r["contention"], r["policy"], r["repetition"]): r
                for r in design.trial_order()}
        data = [receipt(rows[key], [ns] * 5) for key, ns in (
            (("tool_only", "low", "B1", 1), 1), (("tool_only", "high", "B1", 1), 2),
            (("mixed", "low", "B1", 1), 10), (("mixed", "low", "B1", 2), 11),
            (("mixed", "low", "B2", 1), 21), (("mixed", "high", "B2", 1), 21))]
        result = design.analyze(data)
        rows = [r for r in result["individuals"] if r["policy"] == "B2"]
        self.assertEqual({(r["b1_reference_ns"], r["normalized"]) for r in rows if r["contention"] == "low"},
                         {(10.5, 2.0)})
        self.assertTrue(all(r["normalized"] is None for r in rows if r["contention"] == "high"))

    def test_partial_and_mismatched_success_fail_closed(self):
        trial = receipt(design.trial_order()[0], [5] * 5)
        for override in ({"agents": trial["agents"][:3]}, {"composition": "mixed"},
                         {"agents": [dict(a, ok=False) for a in trial["agents"]]},
                         {"agents": [dict(a, replay_ok=False) for a in trial["agents"]]},
                         {"agents": [dict(a, grade_ok=False) for a in trial["agents"]]},
                         {"agents": [dict(a, grade="unresolved") for a in trial["agents"]]}):
            with self.assertRaises(ValueError):
                design.analyze([{**trial, **override}])


if __name__ == "__main__":
    unittest.main()
