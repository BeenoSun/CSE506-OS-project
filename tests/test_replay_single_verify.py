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


class ReplayLeaseTests(unittest.TestCase):
    def markers(self):
        pid = 15
        identity = {"type": "runtime_marker", "result": "OK", "boosted": False, "target_pid": pid,
                    "start_ticks": 8, "sender_pid": 52}
        root = {**identity, "action": "WATCH", "sender_uid": 0}
        history = {**identity, "sender_uid": 1000, "request_key": "b" * 64, "window_id": 1}
        opened = {**history, "action": "BEGIN", "phase": 1, "hook_entry_ns": 9,
                  "published_ns": 15, "committed_ns": 19}
        deadline = opened["published_ns"] + verifier.LEASE_NS
        closed = {**history, "action": "END", "hook_entry_ns": deadline + 50,
                  "published_ns": deadline + 56, "committed_ns": deadline + 61}
        return [root, opened, closed], {pid: {"start_ticks": 8}}, deadline

    def test_late_model_close_reports_hook_and_kernel_coverage_separately(self):
        markers, targets, deadline = self.markers()
        verifier.verify_markers(markers, targets, 1000, replay_model_leases=True)
        report = verifier.lease_coverage(markers)
        self.assertFalse(report["complete"])
        self.assertEqual(report["observed_ns"], verifier.LEASE_NS)
        self.assertEqual(report["unobserved_ns"], 61)
        window, = report["windows"]
        self.assertEqual((window["deadline_ns"], window["unobserved_before_closing_hook_ns"],
                          window["unobserved_before_end_publication_ns"]), (deadline, 50, 56))
        self.assertEqual(window["hook_interval_ns"], verifier.LEASE_NS + 56)
        with self.assertRaisesRegex(verifier.EvidenceError, "outlived"):
            verifier.verify_markers(markers, targets, 1000)
        for phase in (2, 3, 4):
            markers[1]["phase"] = phase
            with self.assertRaisesRegex(verifier.EvidenceError, "outlived"):
                verifier.verify_markers(markers, targets, 1000, replay_model_leases=True)

    def test_enqueue_and_wake_must_precede_deadline_while_running_can_follow(self):
        markers, targets, deadline = self.markers()
        windows = verifier.verify_markers(markers, targets, 1000, replay_model_leases=True)
        record = {"type": "runtime_trace", "window_id": 1, "seq": 1, "pid": 15, "tid": 16,
                  "waking_ns": deadline - 2, "waker_pid": 42, "waker_tid": 42, "boosted": False, "enq_flags": 1}
        enq = {**record, "kind": "enqueue", "ts_ns": deadline - 1}
        run = {**record, "kind": "running", "ts_ns": deadline + 3}
        stats = {"runtime_wake": 1, "runtime_running": 1}
        pairs, _ = verifier.verify_pairs([enq, run], windows, stats, replay_model_leases=True)
        self.assertEqual(len(pairs[1]), 1)
        enq["ts_ns"] = deadline
        with self.assertRaisesRegex(verifier.EvidenceError, "lease"):
            verifier.verify_pairs([enq, run], windows, stats, replay_model_leases=True)
        run["waking_ns"] = enq["waking_ns"] = deadline
        with self.assertRaisesRegex(verifier.EvidenceError, "ordering"):
            verifier.verify_pairs([enq, run], windows, stats, replay_model_leases=True)


if __name__ == "__main__":
    unittest.main()
