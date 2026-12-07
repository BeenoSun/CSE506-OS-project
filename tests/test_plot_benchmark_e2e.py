from importlib.util import find_spec
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from plot_benchmark_e2e import COMPOSITIONS, POLICIES, make_figure, observations


def analysis():
    base = {"composition": "mixed", "contention": "high", "policy": "B2"}
    return {"compositions": list(COMPOSITIONS), "contention_levels": ["low", "high"], "policies": list(POLICIES),
            "individuals": [dict(base, normalized=n) for n in [1.03, None, 1.12]],
            "makespans": [dict(base, normalized=0.98)]}


class FigureDataTests(unittest.TestCase):
    def test_observation_types_and_policy_cells_remain_separate(self):
        data = analysis()
        levels, cells = observations(data)
        self.assertEqual(levels, ["low", "high"])
        self.assertEqual(len(cells), 18)
        self.assertEqual(cells["mixed", "high", "B2"], {"individuals": [1.03, 1.12], "makespans": [0.98]})
        self.assertEqual(cells["mixed", "low", "B2"], {"individuals": [], "makespans": []})

    def test_three_levels_keep_each_panel_policy_and_load_distinct(self):
        data = analysis()
        data.update(contention_levels=["low", "moderate", "high"], individuals=[], makespans=[])
        expected = {}
        for composition in COMPOSITIONS:
            for level in data["contention_levels"]:
                for policy in POLICIES:
                    value = 0.8 + len(expected) / 100
                    key = (composition, level, policy)
                    row = dict(composition=composition, contention=level, policy=policy)
                    data["individuals"].append(dict(row, normalized=value))
                    span = None if key == ("mixed", "high", "B3") else value + 0.1
                    data["makespans"].append(dict(row, normalized=span))
                    expected[key] = {"individuals": [value], "makespans": [] if span is None else [span]}
        levels, cells = observations(data)
        self.assertEqual(levels, ["low", "moderate", "high"])
        self.assertEqual(cells, expected)

    @unittest.skipUnless(find_spec("matplotlib"), "rendering requires Matplotlib")
    def test_annotates_only_groups_without_either_normalized_metric(self):
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        data = analysis()
        data["contention_levels"] = ["low", "moderate", "high"]
        data["individuals"] = [dict(composition="mixed", contention="low", policy="B3", normalized=1.1)]
        data["makespans"] = [dict(composition="mixed", contention="moderate", policy="B2", normalized=1.0),
                             dict(composition="mixed", contention="high", policy="B3", normalized=None)]
        figure = make_figure(data)
        self.addCleanup(plt.close, figure)
        for ax, wanted in zip(figure.axes, (["Low", "Moderate", "High"], ["Low", "Moderate", "High"], ["High"])):
            empty = {t.get_position()[0] for t in ax.texts if t.get_text() == "No normalized\ntimings"}
            self.assertEqual([t.get_text() for t in ax.texts if t.get_text() in ("Low", "Moderate", "High")
                              and t.get_position()[0] in empty], wanted)

    def test_refuses_no_reference_nonpositive_and_nonfinite(self):
        data = analysis()
        base = data["individuals"][0]
        for value in (None, -1, 0, float("inf"), float("nan"), True, "1.0"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                observations({**data, "individuals": [dict(base, normalized=value)], "makespans": []})

    def test_unplanned_settings_do_not_create_extra_distributions(self):
        data = analysis()
        for field, value in (("policy", "other"), ("contention", "new"), ("composition", "unknown")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                observations({**data, "individuals": [{**data["individuals"][0], field: value}]})


if __name__ == "__main__":
    unittest.main()
