import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from select_benchmark_trajectories import rank_candidates


def instance(number):
    return f"demo__pkg-{number:03d}"


def recording(number, **changes):
    return {
        "instance_id": instance(number),
        "screening": "accepted",
        "replay": "passed",
        "wall_ns": 60_000_000_000,
        "tool_cpu_ns": number * 1_000_000_000,
        "llm_to_tool": number,
        "tool_to_llm": number,
        **changes,
    }


class TrajectorySelectionTests(unittest.TestCase):
    def test_strict_median_and_both_transition_directions(self):
        rows = [recording(number) for number in range(1, 12)]
        rows[0].update(llm_to_tool=60, tool_to_llm=60, wall_ns=120_000_000_000)
        rows[1].update(llm_to_tool=32, tool_to_llm=32)
        rows[2].update(llm_to_tool=33, tool_to_llm=32)
        rows[3].update(llm_to_tool=33, tool_to_llm=33)
        rows[5].update(llm_to_tool=100, tool_to_llm=100)
        result = rank_candidates(rows)
        self.assertEqual(result["median_C"], "1/10")
        self.assertEqual(result["tool_intensive"], [instance(i) for i in [11, 10, 9, 8, 7]])
        self.assertEqual(result["transition_intensive"], [instance(i) for i in [4, 3, 2, 1, 5]])
        first = result["candidates"][0]
        self.assertEqual((first["C"], first["F"]), ("1/120", "60"))
        self.assertEqual(result["distributions"]["C"],
                         {"min": "1/120", "median": "1/10", "max": "11/60"})
        self.assertEqual(result["status"], "frozen")

    def test_ties_and_input_order(self):
        rows = [
            recording(i, tool_cpu_ns=(10 if i > 5 else 1) * 1_000_000_000,
                      llm_to_tool=3, tool_to_llm=3)
            for i in range(1, 12)
        ]
        forward = rank_candidates(rows)
        self.assertEqual(forward, rank_candidates(rows[::-1]))
        self.assertEqual(forward["tool_intensive"], [instance(i) for i in range(6, 11)])
        self.assertEqual(forward["transition_intensive"], [instance(i) for i in range(1, 6)])

    def test_replay_replacement_and_fixed_cutoff(self):
        rows = [recording(i) for i in range(1, 13)]
        for failed in [4, 11, 12]:
            rows[failed - 1]["replay"] = "failed"
        rows.append({"instance_id": instance(13), "screening": "rejected"})
        result = rank_candidates(rows)
        self.assertEqual(result["median_C"], "13/120")
        self.assertEqual(result["tool_intensive"], [instance(i) for i in [10, 9, 8, 7, 6]])
        self.assertEqual(result["transition_intensive"], [instance(i) for i in [5, 3, 2, 1]])
        self.assertEqual(result["shortfall"], {"tool_intensive": 0, "transition_intensive": 1})
        reasons = {row["instance_id"]: row["decision"] for row in result["candidates"]}
        self.assertEqual(reasons[instance(4)], "replay_failed")
        self.assertEqual(reasons[instance(13)], "screening_rejected")

    def test_pending_winner_retains_priority(self):
        rows = [recording(i) for i in range(1, 13)]
        del rows[-1]["replay"]
        pending = rank_candidates(rows)
        self.assertEqual(pending["status"], "provisional")
        self.assertEqual(pending["tool_intensive"][0], instance(12))
        rows[-1]["replay"] = "passed"
        rows[0]["replay"] = "pending"  # Outside both selected groups.
        self.assertEqual(rank_candidates(rows)["status"], "frozen")
        rows.append({"instance_id": instance(13), "screening": "pending"})
        self.assertEqual(rank_candidates(rows)["status"], "provisional")

    def test_no_accepted_recordings(self):
        rows = [{"instance_id": instance(1), "screening": "skipped"}]
        result = rank_candidates(rows)
        self.assertEqual(result["status"], "empty")
        self.assertEqual(result["distributions"], {"C": None, "F": None})
        self.assertEqual(result["shortfall"], {"tool_intensive": 5, "transition_intensive": 5})

    def test_ratios_beyond_float_precision(self):
        baseline = 2**55
        rows = [recording(i, tool_cpu_ns=baseline + i, wall_ns=2 * baseline)
                for i in range(1, 13)]
        result = rank_candidates(rows)
        self.assertEqual(result["tool_intensive"], [instance(i) for i in [12, 11, 10, 9, 8]])

    def test_invalid_measurements_and_duplicate_ids(self):
        bad_rows = [
            [recording(1), recording(1)],
            [recording(1, wall_ns=0)],
            [recording(1, tool_cpu_ns=-1)],
            [recording(1, llm_to_tool=True)],
            [{key: value for key, value in recording(1).items() if key != "tool_to_llm"}],
        ]
        for rows in bad_rows:
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                rank_candidates(rows)


if __name__ == "__main__":
    unittest.main()
