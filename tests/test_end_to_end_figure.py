"""Guard the paper figure's two different baselines, native timing eligibility and box statistics."""
from collections import Counter
from importlib.util import find_spec
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from prepare_end_to_end_data import NS, Trial, live_trial, normalize, tukey


class EndToEndFigureTests(unittest.TestCase):
    def test_task_references_precede_pooling_and_makespan_has_its_own_reference(self):
        def trial(policy, fast, slow, span):
            return Trial(policy, 2, 2, Counter(accepted=2), {"fast": fast, "slow": slow}, span)
        failed = Trial("B1", 2, 1, Counter(accepted=2), {}, None)
        result = normalize([trial("B1", 4, 20, 25), trial("B1", 6, 30, 35), failed, trial("B3", 10, 25, 45)],
                           ["fast", "slow"], ("B1", "B3"))
        self.assertEqual(result["reference"]["tasks"]["fast"], {"n": 2, "median_s": 5 / NS})
        self.assertEqual(result["reference"]["tasks"]["slow"]["median_s"], 25 / NS)
        self.assertEqual(result["reference"]["makespan"]["median_s"], 30 / NS)
        self.assertEqual(result["policies"]["B1"]["individual"]["n"], 4)
        self.assertEqual(result["policies"]["B1"]["attempts"], 3)
        self.assertEqual(result["policies"]["B3"]["individual"]["q1"], 1.25)
        self.assertEqual(result["policies"]["B3"]["makespan"]["med"], 1.5)
        with self.assertRaisesRegex(ValueError, "B1 reference"):
            normalize([failed], ["fast", "slow"], ("B1",))

    def test_whiskers_use_observations_and_keep_every_outlier(self):
        self.assertEqual(tukey([9, 3, 2, 4, 2, 3, 3, 2, 1]),
                         dict(n=9, q1=2, med=3, q3=3, whislo=1, whishi=4, fliers=[9]))
        flat = tukey([2] * 8 + [9, 9])
        self.assertEqual((flat["whislo"], flat["whishi"], flat["fliers"]), (2, 2, [9, 9]))

    def test_live_incomplete_turn_contributes_to_makespan_and_grades(self):
        tasks = list("abcde")
        agents = [dict(instance_id=task, started_ns=(10+i)*NS, finished_ns=end*NS, lifetime_verified=True,
                       execution_completed=i != 4, turn_completed=i != 4, returncode=int(i == 4), timed_out=False,
                       grade=grade) for i, (task, end, grade) in
                  enumerate(zip(tasks, (30, 32, 34, 36, 52), ["accepted"]*3 + ["unresolved", "empty_patch"]))]
        report = dict(policy="B3", measured=5, makespan_s=42, completed=4, detached=True, enrollment_verified=True,
                      issue=None, grades={"accepted": 3, "unresolved": 1, "empty_patch": 1},
                      timing=dict(n=5, mean_s=24.8, median_s=22, p90_s=32),
                      completed_timing=dict(n=4, mean_s=21.5, median_s=21.5, p90_s=22.7))
        result = live_trial({"agents": agents}, report, tasks)
        self.assertEqual(result.makespan, 42*NS)
        self.assertEqual(list(result.individuals), list("abcd"))
        self.assertEqual(result.individuals["d"], 23*NS)
        self.assertEqual(result.grades["empty_patch"], 1)
        with self.assertRaisesRegex(ValueError, "makespan"):
            live_trial({"agents": agents}, dict(report, makespan_s=26), tasks)
        with self.assertRaisesRegex(ValueError, "roster"):
            live_trial({"agents": agents[::-1]}, report, tasks)


@unittest.skipUnless(find_spec("matplotlib"), "paper rendering requires Matplotlib")
class MainTextFigureTests(unittest.TestCase):
    def test_standalone_medians_and_all_individual_outliers(self):
        import plot_end_to_end_figure as plot
        from matplotlib.container import ErrorbarContainer

        data = json.loads((plot.OUT / "plot-data.json").read_bytes())
        fig = plot.plt.figure(figsize=(plot.PANEL_W, plot.PANEL_H))
        self.addCleanup(plot.plt.close, fig)
        for name, group in data["panels"].items():
            with self.subTest(panel=name):
                panel = {k: group[k] for k in ("low", "moderate")}
                cells = [c for g in panel.values() for c in g["policies"].values()]
                live = name == "live-mixed"
                limits = plot.bounds([panel], .5, makespan_ranges=False) if live else plot.MAIN_REPLAY_LIMITS
                ax = plot.draw_panel(fig, 0, 0, panel, limits, .5 if live else plot.MAIN_REPLAY_STEP, main_text=True)
                self.assertEqual([t.get_text() for t in ax.get_xticklabels()], ["Low", "Mod."])
                self.assertFalse(any(isinstance(c, ErrorbarContainer) for c in ax.containers))
                diamonds = [line for line in ax.lines if line.get_marker() == "D"]
                self.assertEqual([list(m.get_ydata()) for m in diamonds], [[c["makespan"]["med"]] for c in cells])
                self.assertTrue(all(m.get_linestyle() == "None" for m in diamonds))
                fliers = [list(line.get_ydata()) for line in ax.lines if line.get_marker() == "o"]
                self.assertEqual(fliers, [c["individual"]["fliers"] for c in cells])
                if not live:
                    ticks = [t.get_text() for t in ax.get_yticklabels()]
                    self.assertEqual([tick for tick in ticks if limits[0] <= float(tick) <= limits[1]],
                                     ["0.96", "0.98", "1.00", "1.02"])
                ax.remove()
        plot.shared_legend(fig, 0, main_text=True)
        self.assertEqual([label.get_text() for label in fig.legends[0].get_texts()],
                         ["B1 EEVDF", "B2 Shared FIFO", "B3 Ours"])
        self.assertEqual(fig.axes, [])

    def test_fixed_replay_view_detects_an_out_of_bounds_observation(self):
        import plot_end_to_end_figure as plot

        data = json.loads((plot.OUT / "plot-data.json").read_bytes())
        cell = data["panels"]["replay-mixed"]["moderate"]["policies"]["B1"]
        cell["individual"]["fliers"].append(.959)
        with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(ValueError, "exceed the main-text axis"):
            plot.render(data, Path(tmp), main_text=True)
