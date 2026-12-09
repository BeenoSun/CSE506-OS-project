"""Regression coverage for the event units and paper encodings of the wake panel."""
from importlib.util import find_spec
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from plot_wake_latency import DATA, LOADS, OUT, PHASES, POLICIES, draw, ms, wake_summary


class WakeLatencyTests(unittest.TestCase):
    def test_both_admission_outcomes_contribute_and_passive_events_are_excluded(self):
        def event(running, admitted):
            return dict(phase=PHASES[0], instance_id="fixture", waking_ns=1000, running_ns=running,
                        latency_ns=running-1000, preferred=admitted)
        receipt = dict(agents=[{"instance_id":"fixture"}], session_id="trial")
        events = [event(1001,False), event(1004,True)]
        export = dict(scheduler=dict(wake_events=events), wake_trace=dict(events=[event(9999,True)]))
        stats = wake_summary([(receipt, export)], passive=False)["phases"][PHASES[0]]
        self.assertEqual((stats["n"], stats["median"], stats["p95"]), (2, 2.5, 4))
        self.assertEqual(ms(2.5), "0.0000025")
        events[0]["running_ns"] = 1002
        with self.assertRaisesRegex(ValueError, "timestamps"):
            wake_summary([(receipt, export)], passive=False)

    @unittest.skipUnless(find_spec("matplotlib"), "wake latency plotting requires Matplotlib")
    def test_all_sixteen_markers_reproduce_the_exact_pooled_latencies(self):
        from matplotlib import pyplot as plt
        from plot_end_to_end_figure import COLORS

        data = json.loads((OUT/DATA).read_bytes())
        fig = draw(data)
        self.addCleanup(plt.close, fig)
        ax = fig.axes[0]
        self.assertEqual(ax.get_yscale(), "log")
        self.assertEqual(ax.get_ylim(), (.01, 10))
        self.assertEqual(list(ax.get_yticks()), [.01, .1, 1, 10])
        self.assertEqual(len(ax.lines), 16)
        self.assertFalse(ax.containers)
        i = 0
        for phase in PHASES:
            for load in LOADS:
                for policy in POLICIES:
                    row = data["loads"][load][policy]["phases"][phase]
                    for marker, field in (("o","median_ns"), ("D","p95_ns")):
                        line = ax.lines[i]
                        i += 1
                        self.assertEqual(line.get_marker(), marker)
                        self.assertEqual(line.get_markeredgecolor(), COLORS[policy][1])
                        self.assertEqual(line.get_ydata()[0], row[field]/1e6)
                        if marker == "o":
                            self.assertEqual(line.get_markerfacecolor(), "white")
        self.assertEqual([t.get_text() for t in fig.legends[0].texts], ["P50","P95"])
