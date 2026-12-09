"""Exercise exact paired comparisons, overflow handling and placement on the paper axes."""
from collections import Counter
from importlib.util import find_spec
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from joint_queues import CAP, LAST_BIN, ORDER, paired_counts
from plot_joint_queues import aggregate, display_cap, heatmaps, percent_grid, receipt_digest
from run_joint_queues import assignments


def sample(pairs):
    marginals = {q: [0] * (LAST_BIN + 1) for q in ("normal", "preferred")}
    orders, cells = Counter(), Counter()
    for n, p in pairs:
        marginals["normal"][min(n, LAST_BIN)] += 1
        marginals["preferred"][min(p, LAST_BIN)] += 1
        orders["preferred_shorter" if p < n else "preferred_longer" if p > n else "equal"] += 1
        cells[min(n, CAP), min(p, CAP)] += 1
    joint = {"cells": [[*xy, count] for xy, count in cells.items()], "overflow_bin": CAP,
             **{k: orders[k] for k in ORDER}}
    return joint, marginals


class JointQueueTests(unittest.TestCase):
    def test_order_counts_classify_both_overflowed_depths_before_binning(self):
        joint, marginals = sample([(16, 24), (18, 18), (79, 19), (23, 2), (2, 23), (1, 1)])
        cells = paired_counts(joint, 6, marginals)
        self.assertEqual(cells[CAP, CAP], 3)
        self.assertEqual(tuple(joint[k] for k in ORDER), (2, 2, 2))
        with self.assertRaisesRegex(ValueError, "exact ordering"):
            paired_counts(dict(joint, preferred_shorter=0, equal=4), 6, marginals)

    def test_rejects_marginal_mismatch_duplicate_or_dropped_pair(self):
        joint, marginals = sample([(17, 1), (2, 3), (2, 3)])
        with self.assertRaisesRegex(ValueError, "projection"):
            paired_counts(dict(joint, cells=[[16, 2, 1], [2, 3, 2]]), 3, marginals)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            paired_counts(dict(joint, cells=[[16, 1, 1], [2, 3, 1], [2, 3, 1]]), 3, marginals)
        with self.assertRaisesRegex(ValueError, "both-nonempty"):
            paired_counts(joint, 2, marginals)

    def test_six_balanced_assignments_and_pooled_event_weighting(self):
        assigned = assignments()
        rows = []
        for a in assigned:
            n = 7 if a["repetition"] == 2 else 1
            joint, both = sample([(3, 1)] * n if n > 1 else [(1, 1)])
            workers = 4 if a["contention"] == "moderate" else 0
            rows.append(dict(**a, native_valid=True, enrollment=True, cleanup=True, agents=5, accepted=5,
                             outbound_requests=0, loader_sha256="abc", workers=workers,
                             queue=dict(read_errors=0, cpus_reconciled=[2, 4], samples=n+1, both_nonempty=n,
                                        joint=joint, both=both)))
        data = dict(schema="cse506-joint-queues-v1", trials=rows,
                    design=dict(assignments=assigned, loader_sha256="abc", freeze={
                        "low": {"workers": 0}, "moderate": {"workers": 4}}))
        data["design_sha256"] = receipt_digest(data["design"])
        for row in rows:
            row["receipt_sha256"] = receipt_digest(row)
        pooled = aggregate(data)
        for g in pooled.values():
            self.assertEqual((g["samples"], g["both_nonempty"], g["ordering"]["preferred_shorter"]), (12, 9, 7))
        self.assertEqual([a["contention"] for a in assigned], ["low", "moderate", "moderate", "low", "low", "moderate"])
        rows[-1]["native_valid"] = False
        with self.assertRaisesRegex(ValueError, "unverified"):
            aggregate(data)
        rows[-1]["native_valid"] = True
        rows[-1]["queue"]["samples"] += 1
        with self.assertRaisesRegex(ValueError, "digest"):
            aggregate(data)

    @unittest.skipUnless(find_spec("matplotlib"), "paper figure requires Matplotlib")
    def test_plot_uses_one_scale_and_keeps_display_overflow_off_the_equal_diagonal(self):
        from matplotlib import pyplot as plt
        groups = {load: dict(cells=Counter({(2, 1): n, (1, 2): 999-n, (16, 16): 1}), both_nonempty=1000)
                  for load, n in (("low", 800), ("moderate", 600))}
        cap = display_cap(groups)
        self.assertEqual(cap, 3)
        grid = percent_grid(groups["low"], cap)
        self.assertAlmostEqual(grid.sum(), 100)
        self.assertAlmostEqual(grid[0, 1], 80)
        self.assertAlmostEqual(grid[-1, -1], .1)
        fig = heatmaps(groups)
        self.addCleanup(plt.close, fig)
        first, second = fig.axes[:2]
        self.assertIs(first.collections[0].norm, second.collections[0].norm)
        self.assertEqual(first.get_xlim(), second.get_xlim())
        self.assertEqual(first.get_ylim(), second.get_ylim())
        self.assertLess(max(first.lines[0].get_xdata()), cap)
        self.assertEqual(first.get_xticklabels()[-1].get_text(), "≥3")
