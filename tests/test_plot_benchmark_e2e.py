import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from plot_benchmark_e2e import COMPOSITIONS, POLICIES, observations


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
