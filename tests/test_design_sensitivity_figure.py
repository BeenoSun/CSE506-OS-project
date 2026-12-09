"""Protect the sensitivity figure's trial selection, admission denominator and marks."""
from importlib.util import find_spec
import json
from pathlib import Path
from statistics import mean, median, quantiles
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from report_design_figure import (BUDGETS, EVIDENCE, NS, OUT, SLICES, admission_counts, cell_key,
                                  pool_admissions, terminal_admissions)


class DesignSensitivityFigureTests(unittest.TestCase):
    def test_pool_uses_all_custom_enqueues(self):
        small = admission_counts(10, 5, 3, 2)
        large = admission_counts(90, 81, 7, 2)
        pooled = pool_admissions([small, large])
        self.assertEqual(pooled, dict(total=100, normal=86, preferred=14, response=10, request=4, percent=14))
        self.assertNotEqual(pooled["percent"], mean([small["percent"], large["percent"]]))
        for args in ((0, 0, 0, 0), (10, 11, 0, 0), (10, 8, 1, 0), (10, 8, 3, -1)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                admission_counts(*args)

    def test_terminal_receipt_must_reconcile_with_both_phase_debits(self):
        stats = dict(init=1, exit=1, enqueue=60, normal_enqueue=48, boost_response_ready=0,
                     boost_request_ready=0, policy_admissions=12)
        accounting = dict(enqueues=60, accounted_enqueues=60, traced_admissions=12, policy_admissions=12, complete=True)
        receipt = dict(cleanup=True, stats=stats, accounting=accounting)
        debits = dict(admissions={"RESPONSE_READY": 9, "REQUEST_READY": 3})
        self.assertEqual(terminal_admissions(receipt, debits)["percent"], 20)
        for obj, field, value in ((stats, "init", 2), (stats, "normal_enqueue", 49), (stats, "boost_response_ready", 1),
                                  (accounting, "complete", False), (accounting, "traced_admissions", 11),
                                  (debits["admissions"], "REQUEST_READY", 0)):
            with self.subTest(field=field):
                original = obj[field]
                obj[field] = value
                with self.assertRaises(ValueError):
                    terminal_admissions(receipt, debits)
                obj[field] = original

    def test_public_observations_reproduce_fu11_and_tukey_statistics(self):
        data = json.loads((OUT / "data.json").read_bytes())
        reference = json.loads(EVIDENCE.read_bytes())["cells"]
        expected = {cell_key("moderate", "both", b, 2) for b in BUDGETS}
        expected |= {cell_key("high", pref, 4, ms) for pref in ("both", "neither") for ms in SLICES}
        self.assertEqual(set(data["cells"]), expected)
        orders = set()
        for key, cell in data["cells"].items():
            with self.subTest(key=key):
                elapsed, spans = [], []
                for trial, ref in zip(cell["trials"], reference[key]["trials"], strict=True):
                    orders.add(trial["order"])
                    self.assertEqual(trial["repetition"], ref["repetition"])
                    self.assertEqual(trial["event_archive_sha256"], ref["event_archive_sha256"])
                    self.assertEqual(set(trial["individual_ns"]), set(data["roster"]))
                    elapsed.extend(n / NS for n in trial["individual_ns"].values())
                    spans.append(trial["makespan_ns"] / NS)
                    self.assertEqual(spans[-1], ref["observed_makespan_s"])
                    admitted = trial["admissions"]
                    self.assertEqual(admitted["preferred"], admitted["total"] - admitted["normal"])
                    self.assertEqual(admitted["preferred"], sum(ref["debits"]["admissions"].values()))
                self.assertEqual((len(elapsed), len(spans)), (15, 3))
                q1, med, q3 = quantiles(elapsed, n=4, method="inclusive")
                inside = [t for t in elapsed if q1 - 1.5 * (q3-q1) <= t <= q3 + 1.5 * (q3-q1)]
                box = cell["individual_s"]
                for field, value in (("q1", q1), ("med", med), ("q3", q3)):
                    self.assertAlmostEqual(box[field], value, places=12)
                self.assertEqual((box["whislo"], box["whishi"], box["fliers"]),
                                 (min(inside), max(inside), sorted(t for t in elapsed if t not in inside)))
                self.assertEqual(cell["median_makespan_s"], median(spans))
        self.assertEqual(len(orders), 27)
        budget_cells = [data["cells"][cell_key("moderate", "both", b, 2)] for b in BUDGETS]
        self.assertEqual([(c["pooled_admissions"]["preferred"], c["pooled_admissions"]["total"]) for c in budget_cells],
                         [(37345, 320178), (67732, 307195), (89921, 318275)])

    @unittest.skipUnless(find_spec("matplotlib"), "paper figure requires Matplotlib")
    def test_paper_marks_use_the_specified_trials_and_axes(self):
        from plot_design_sensitivity import COLORS, PANEL_H, WIDTHS, draw_panel, plt
        cells = json.loads((OUT / "data.json").read_bytes())["cells"]
        for panel, width in WIDTHS.items():
            fig = plt.figure(figsize=(width, PANEL_H))
            self.addCleanup(plt.close, fig)
            ax = draw_panel(fig, panel, cells)
            if panel == "response-budget":
                self.assertEqual(len(fig.axes), 2)
                expected = [("B3", cell_key("moderate", "both", b, 2)) for b in BUDGETS]
                right = fig.axes[1]
                line, = right.lines
                self.assertEqual((line.get_marker(), line.get_linestyle()), ("s", "--"))
                self.assertEqual(list(line.get_ydata()), [cells[k]["pooled_admissions"]["percent"] for _, k in expected])
                self.assertTrue(all("%" in t.get_text() for t in right.get_yticklabels()))
            else:
                self.assertEqual(len(fig.axes), 1)
                expected = [(p, cell_key("high", pref, 4, ms)) for ms in SLICES
                            for p, pref in (("B2", "neither"), ("B3", "both"))]
            self.assertEqual(ax.get_title(), "")
            self.assertFalse(ax.containers)  # no error bars on the diamonds
            self.assertEqual(len(ax.patches), len(expected))
            diamonds = [line for line in ax.lines if line.get_marker() == "D"]
            fliers = [line for line in ax.lines if line.get_marker() == "o"]
            for (policy, key), diamond, outliers in zip(expected, diamonds, fliers, strict=True):
                cell = cells[key]
                self.assertEqual(diamond.get_linestyle(), "None")
                self.assertEqual(diamond.get_markerfacecolor(), COLORS[policy][0])
                self.assertEqual(list(diamond.get_ydata()), [cell["median_makespan_s"]])
                self.assertEqual(list(outliers.get_ydata()), cell["individual_s"]["fliers"])
                self.assertGreater(diamond.get_xdata()[0], outliers.get_xdata()[0])
                for y in [cell["individual_s"]["whislo"], cell["individual_s"]["whishi"],
                          *outliers.get_ydata(), *diamond.get_ydata()]:
                    self.assertLess(ax.get_ylim()[0], y)
                    self.assertGreater(ax.get_ylim()[1], y)
