"""The loopback profile supports one recorded fixture or a concurrent pair."""
import unittest

from test_restricted_verification import evidence, verifier


def local_trial(names):
    scheduler, workers, agents, run, result = evidence()
    agents = agents[:len(names)]
    if len(agents) == 1:
        scheduler = [r for r in scheduler if r.get("target_pid") != 6000 and r.get("pid") != 6000]
        paired = sum(r.get("kind") == "enqueue" for r in scheduler)
        verifier.only(scheduler, "stats")["stats"].update(runtime_wake=paired, runtime_running=paired)
    run.update(model_transport="local-responses-http", workloads=names)
    rows = [dict(task_id=i, workload=name, ok=True, task_completed=True, acceptance_ok=True)
            for i, name in enumerate(names, 1)]
    result.update(tasks=rows, task_count=len(rows))
    verifier.only(workers, "run_start")["tasks_requested"] = len(rows)
    verifier.only(workers, "run_result")["task_count"] = len(rows)
    return scheduler, workers, agents, run, result


class ReplayPopulationTests(unittest.TestCase):
    def test_one_and_two_agents_keep_all_worker_and_per_target_checks(self):
        for names in (["intervals"], ["intervals", "ledger"]):
            with self.subTest(names=names):
                report = verifier.verify_records(*local_trial(names))
                self.assertEqual(report["agent_count"], len(names))
                self.assertEqual(report["ordinary_workers"], 2)
                self.assertEqual([r["workload"] for r in report["agents"]], names)
                self.assertTrue(all(r["model_requests"] == r["completed_tools"] == 2
                                    for r in report["agents"]))

    def test_single_agent_requires_explicit_transport(self):
        records = local_trial(["intervals"])
        del records[3]["model_transport"]
        with self.assertRaisesRegex(verifier.EvidenceError, "concurrent independent agents"):
            verifier.verify_records(*records)

    def test_missing_agent_does_not_become_successful_single(self):
        records = local_trial(["intervals"])
        records[3]["workloads"].append("ledger")
        with self.assertRaisesRegex(verifier.EvidenceError, "each declared workload"):
            verifier.verify_records(*records)

    def test_result_and_fixture_agree_on_each_agent_workload(self):
        records = local_trial(["intervals", "ledger"])
        records[4]["tasks"][1]["workload"] = "intervals"
        with self.assertRaisesRegex(verifier.EvidenceError, "completed task"):
            verifier.verify_records(*records)

    def test_single_agent_still_requires_two_competing_workers(self):
        records = local_trial(["intervals"])
        workers = records[1]
        workers.remove(next(r for r in workers if r.get("type") == "background"))
        with self.assertRaisesRegex(verifier.EvidenceError, "ordinary worker population"):
            verifier.verify_records(*records)


if __name__ == "__main__":
    unittest.main()
