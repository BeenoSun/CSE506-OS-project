"""Check archived application boundaries and the paper figure's latency encodings."""
from importlib.util import find_spec
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from plot_scheduling_panels import DATA, OUT, draw_transitions
from plot_wake_latency import CENTERS
from report_transition_latency import LOADS, METRICS, POLICIES, transition_samples, verify_boundaries


class TransitionLatencyTests(unittest.TestCase):
    def test_start_before_terminal_and_missing_next_request_keep_distinct_eligibility(self):
        event = dict(exchange_index=0, request_ns=100, first_event_ns=105, completed_event_ns=120,
                     first_tool_start_ns=110, last_tool_end_ns=180, next_request_ns=None,
                     m1_ns=5, m2_signed_ns=-10, m3_ns=None)
        agent = dict(boundaries={
            "relay": [dict(index=0, type="exchange", request_ns=100, frame_flush_offsets_ns=[5, 20])],
            "native": [dict(event="item.started", ts_ns=110), dict(event="item.completed", ts_ns=180)]},
            measurements={"events": [event]})
        verify_boundaries(agent)
        self.assertEqual(transition_samples(agent["measurements"]),
                         {"M1": [5], "M2": [], "early_M2_lead": [10], "M3": []})
        event["next_request_ns"] = 195
        event["m3_ns"] = 15
        with self.assertRaisesRegex(ValueError, "adjacent"):
            verify_boundaries(agent)
        agent["boundaries"]["relay"].append(dict(index=1, type="exchange", request_ns=195))
        verify_boundaries(agent)
        event["completed_event_ns"] = 119
        event["m2_signed_ns"] = -9
        with self.assertRaisesRegex(ValueError, "relay and tool"):
            verify_boundaries(agent)

    @unittest.skipUnless(find_spec("matplotlib"), "paper figure requires Matplotlib")
    def test_all_transition_points_use_the_published_values_and_policy_offsets(self):
        from plot_end_to_end_figure import COLORS, plt
        data = json.loads((OUT/DATA).read_bytes())
        fig, ax = plt.subplots()
        self.addCleanup(plt.close, fig)
        draw_transitions(ax, data)
        self.assertEqual((ax.get_yscale(), ax.get_title(), len(ax.lines)), ("linear", "", 24))
        self.assertFalse(ax.containers)
        lines = iter(ax.lines)
        for i, metric in enumerate(METRICS):
            for j, load in enumerate(LOADS):
                for p, dx in zip(POLICIES, (-.22, 0, .22), strict=True):
                    row = data["loads"][load][p]["metrics"][metric]
                    for stat, mark in (("median_ns", "o"), ("p95_ns", "D")):
                        line = next(lines)
                        y = row[stat] / 1e6
                        self.assertLess(ax.get_ylim()[0], y)
                        self.assertLess(y, ax.get_ylim()[1])
                        self.assertEqual((line.get_xdata()[0], line.get_ydata()[0], line.get_marker()),
                                         (CENTERS[2*i+j]+dx, y, mark))
                        self.assertEqual(line.get_markeredgecolor(), COLORS[p][1])
                        self.assertEqual(line.get_markerfacecolor(), "white" if mark == "o" else COLORS[p][0])
