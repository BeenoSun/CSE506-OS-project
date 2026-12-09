"""Guard the paper figure's two different baselines, native timing eligibility and box statistics."""
from collections import Counter
from pathlib import Path
import sys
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
