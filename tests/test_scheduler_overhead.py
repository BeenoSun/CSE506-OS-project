"""Exercise lifetime accounting, kernel coverage and the cost figure's absolute scale."""
from copy import deepcopy
from importlib.util import find_spec
import json
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from overhead_taskstats import HookExits, attr
from report_scheduler_overhead import OUT, pool, programs, reduce_trial
sys.path.insert(0, str(OUT))


class SchedulerOverheadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = json.loads((OUT / "data.json").read_bytes())

    def test_exit_messages_do_not_double_count_thread_group_totals(self):
        listener = HookExits([2, 4], 1000)
        raw = bytearray(416)
        struct.pack_into("=4I", raw, 120, 1000, 1000, 953, 400)
        struct.pack_into("=2Q", raw, 152, 43_000, 17_000)
        struct.pack_into("=I", raw, 368, 953)
        entry = attr(1, struct.pack("=I", 953)) + attr(3, raw)
        listener.store(bytes(4) + attr(4, entry) + attr(5, entry))
        self.assertEqual(listener.usage(953, 400), (43_000, 17_000))
        with self.assertRaisesRegex(ValueError, "missing"):
            listener.usage(953, 401)
        listener.store(bytes(4) + attr(4, entry))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            listener.usage(953, 400)

    def test_missing_struct_ops_stats_are_distinct_from_setup_and_fallback(self):
        a, b = deepcopy(self.data["receipts"][0]["measurement"]["snapshots"])
        for k in ("ns", "count"):
            b["programs"]["agent_enqueue"][k] = a["programs"]["agent_enqueue"][k]
        missing = programs(a, b)
        self.assertIsNone(missing["agent_enqueue"]["ns"])
        self.assertEqual(missing["agent_init"]["method"], "outside interval")
        a["inner_enabled"] = b["inner_enabled"] = True
        b["programs"]["agent_enqueue"].update(inner_ns=435, inner_count=10)
        covered = programs(a, b)["agent_enqueue"]
        self.assertEqual((covered["method"], covered["ns"], covered["count"]), ("callback body", 435, 10))
        b["programs"]["agent_enqueue"]["id"] += 1
        with self.assertRaisesRegex(ValueError, "identity"):
            programs(a, b)

    def test_validated_measurements_reproduce_per_trial_and_pooled_costs(self):
        trials = [reduce_trial(r) for r in self.data["receipts"]]
        self.assertEqual(trials, self.data["trials"])
        self.assertEqual(pool(trials), self.data["pooled"])
        reference = sum(t["tree_ns"] - t["hook_total_ns"] for t in trials)
        for key in ("kernel", "userspace"):
            self.assertEqual(self.data["pooled"]["percent"][key], 100 * sum(t["costs_ns"][key] for t in trials) / reference)
        for r, t in zip(self.data["receipts"], trials):
            h = r["measurement"]["hooks"]
            self.assertEqual(h["method"], "taskstats_exit")
            self.assertEqual(t["hook_total_ns"], 1000*(h["user_us"] + h["system_us"]))
            self.assertEqual(t["costs_ns"]["userspace"], t["loader_ns"] + h["cpu_ns"] - h["validation_tree_ns"])
            self.assertLess(abs(t["wait4_ns"] - t["tree_ns"]), .02*t["tree_ns"])
            self.assertTrue(all(a["grade"] == "accepted" for a in r["agents"]))

    @unittest.skipUnless(find_spec("matplotlib"), "paper figure requires Matplotlib")
    def test_bars_share_one_absolute_axis_and_end_at_the_pooled_percentages(self):
        from plot_scheduler_overhead import draw, plt
        pooled = self.data["pooled"]
        fig, ax = draw(pooled)
        self.addCleanup(plt.close, fig)
        self.assertEqual(len(fig.axes), 1)
        self.assertIsNone(ax.get_legend())
        self.assertEqual(ax.get_title(), "")
        bars = {}
        for patch in ax.patches:
            bars.setdefault(patch.get_y(), []).append(patch)
        self.assertEqual(len(bars), 2)
        for group, key in zip(sorted(bars, reverse=True), ("kernel", "userspace")):
            x = 0
            for patch in bars[group]:
                self.assertAlmostEqual(patch.get_x(), x)
                x += patch.get_width()
            self.assertAlmostEqual(x, pooled["percent"][key])
            self.assertIn(f"{x:.2f}%", [text.get_text() for text in ax.texts])
