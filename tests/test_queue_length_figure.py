"""Checks for event weighting, capped tails and the queue-length panel encodings."""
from importlib.util import find_spec
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from plot_queue_length import DATA, LAST_BIN, OUT, cdf, draw, pooled_queue


def bins_at(depth, count):
    bins = [0] * (LAST_BIN + 1)
    bins[min(depth, LAST_BIN)] = count
    return bins


class QueueLengthFigureTests(unittest.TestCase):
    def test_trials_contribute_dispatches_in_proportion_to_their_counts(self):
        rows = [dict(both={"normal": bins_at(d, n)}, max={"both": {"normal": d}}) for d, n in ((1, 1), (3, 9))]
        pooled = pooled_queue(rows, "normal")
        self.assertEqual((pooled["median_bin"], pooled["p95_bin"]), (3, 3))
        self.assertEqual(cdf(pooled["counts"], 10)[:4], [0, .1, .1, 1])
        with self.assertRaisesRegex(ValueError, "denominator"):
            cdf(pooled["counts"], 25)
        with self.assertRaisesRegex(ValueError, "conditional"):
            cdf(bins_at(0, 10), 10)

    def test_overflow_retains_its_exact_mass_and_the_observed_maximum(self):
        rows = [dict(both={"normal": bins_at(d, n)}, max={"both": {"normal": d}}) for d, n in ((2, 9), (79, 1))]
        pooled = pooled_queue(rows, "normal")
        self.assertEqual((pooled["p95_bin"], pooled["overflow_samples"], pooled["maximum_tasks"]), (64, 1, 79))
        self.assertEqual(cdf(pooled["counts"], 10)[-2:], [.9, 1])

    @unittest.skipUnless(find_spec("matplotlib"), "figure rendering requires Matplotlib")
    def test_four_right_continuous_curves_match_the_published_counts(self):
        import matplotlib.pyplot as plt

        data = json.loads((OUT / DATA).read_bytes())
        fig = draw(data)
        self.addCleanup(plt.close, fig)
        ax = fig.axes[0]
        self.assertEqual(len(ax.lines), 4)
        for line, (load, lane) in zip(ax.lines, ((l, q) for l in ("moderate", "low")
                                                 for q in ("normal", "preferred")), strict=True):
            g = data["loads"][load]
            counts = g["queues"][lane]["counts"]
            self.assertEqual(line.get_drawstyle(), "steps-post")
            self.assertEqual(line.is_dashed(), load == "low")
            self.assertEqual(list(line.get_ydata()[:-1]),
                             [sum(counts[:x+1]) / g["both_nonempty"] for x in map(int, line.get_xdata()[:-1])])
        palette = [line.get_color() for line in ax.lines]
        self.assertEqual(palette[:2], palette[2:])
        self.assertNotEqual(palette[0], palette[1])
        self.assertEqual(ax.get_title(), "")
