"""Regression cases for disjoint helper accounting and the isolated overhead release."""
from copy import deepcopy
from hashlib import sha256
from importlib.util import find_spec
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "experiments/followup13_isolated"))
import report_isolated as report


def synthetic_receipt(rep):
    names = (*report.PROGRAM_GROUPS, "agent_init", "agent_exit")
    entries = {n: dict(id=rep * 100 + i, type=27, count=0, ns=0, inner_count=0, inner_ns=0)
               for i, n in enumerate(names)}
    first = dict(sequence=1, monotonic_ns=1, loader_ns=0, state_ns=0, learn_ns=0, diagnostic_state_ns=0,
                 diagnostic_other_ns=0, user_us=0, system_us=0, stats_enabled=True, inner_enabled=False,
                 programs=entries, response_admits=0, request_admits=0)
    last = deepcopy(first)
    last.update(sequence=2, monotonic_ns=100, loader_ns=10_000_000, state_ns=3_000_000, learn_ns=1_000_000,
                diagnostic_state_ns=1_000_000, diagnostic_other_ns=2_000_000, user_us=9_000, system_us=1_000,
                response_admits=3, request_admits=2)
    for name in report.PROGRAM_GROUPS:
        last["programs"][name].update(count=42, ns=1_000_000)
    tree = dict(usage_usec=300_000 * rep, user_usec=120_000 * rep, system_usec=180_000 * rep)
    hooks = dict(n=8, method="taskstats_exit", scheduler_user_us=45_000, scheduler_system_us=25_000,
                 guard_user_us=25_000, guard_system_us=15_000, full_parent_cpu_ns=70_000_000,
                 scheduler_cpu_ns=72_000_000, guard_cpu_ns=40_000_000, gate_cpu_ns=6_000_000,
                 scheduler_descendants=2, scheduler_descendants_user_us=5_000, scheduler_descendants_system_us=3_000,
                 scheduler_descendants_cpu_ns=8_000_000, guard_descendants=1, guard_descendants_user_us=1_000,
                 guard_descendants_system_us=800, guard_descendants_cpu_ns=1_800_000)
    agents = [dict(instance_id=str(i), grade="accepted", matching_patch=True, affinity=[2, 4],
                   replay_outbound_requests=0, policy=7) for i in range(5)]
    measurement = dict(enrolled=5, empty_at_end=True, excluded_services=True, hooks=hooks,
                       validation=dict(n_targets=5, authenticated_window_markers=4, authenticated_policy_markers=8,
                                       guard_reaped_before_policy=8, request_opener_exit_matches=2,
                                       request_activations=2, response_activations=3, request_revocations=1,
                                       response_revocations=2, request_after_observed_publication=2,
                                       response_after_observed_publication=2, tcp_stacks=1, exit_pipe_stacks=1,
                                       request_admits=2, response_admits=3), snapshots=[first, last], cgroup_delta_us=tree,
                       cgroup_before=dict.fromkeys(tree, 0), cgroup_after=tree,
                       wait4_us=[{"user": 24_000 * rep, "system": 36_000 * rep} for _ in range(5)])
    workers = [dict(load_mode="periodic", busy_ms=10, period_ms=40, cpu_ns=8) for _ in range(4)]
    return dict(session_id=f"{report.TAG}{rep}-a1", variant=report.VARIANT, agents=agents,
                workload_cpus=[2, 4], workers=workers, pressure={"sampled_excess_runnable_per_cpu": .5},
                start_ns=2, end_ns=99, makespan_ns=97,
                native_valid=True, clean_detach=True, host_stats_restored=True, enrollment=True,
                loader_sha256="a" * 64, protocol_sha256="b" * 64, measurement=measurement,
                classifier=dict(tcp_stacks=1, exit_pipe_stacks=1, tcp_candidates=3, exit_pipe_candidates=2,
                                lookup_failures=0, update_failures=0), accounting=dict(complete=True, policy_admissions=5,
                                admission_evidence="phase_counters", learning_ring_drops=0, learning_samples=8,
                                activation_witnesses=5, counted_activations=5))


class IsolatedReportTests(unittest.TestCase):
    def setUp(self):
        self.receipts = [synthetic_receipt(rep) for rep in range(1, 4)]
        receipt = self.receipts[0]
        self.design = dict(campaign=report.VARIANT, variant=report.VARIANT, repetitions=3, policy="B3",
                           response_budget=4, slice_ms=2, loader_sha256=receipt["loader_sha256"],
                           protocol_sha256=receipt["protocol_sha256"], roster=[str(i) for i in range(5)],
                           freeze=dict(workload_cpus=[2, 4], workers=4, worker_profile={"period_ms": 40, "busy_ms": 10}))
        self.hashes = {r["session_id"]: sha256(report.encoded(r)).hexdigest() for r in self.receipts}

    def test_distinct_lifetimes_and_nested_loader_clocks(self):
        trial = report.reduce_trial(self.receipts[0])
        self.assertEqual(trial["reference_ns"], 182_000_000)
        self.assertEqual(trial["costs_ns"]["hooks"], 72_000_000)
        self.assertEqual(trial["accounting_percent"]["guard_ns"], 100 * 40 / 182)
        self.assertEqual([trial["costs_ns"][k] for k in ("state", "stack", "user_other")],
                         [2_000_000, 1_000_000, 4_000_000])
        self.assertEqual(trial["costs_ns"]["userspace"], 79_000_000)
        self.assertEqual(trial["loader_diagnostic_state_ns"] + trial["loader_diagnostic_other_ns"], 3_000_000)
        self.receipts[0]["measurement"]["snapshots"][1]["diagnostic_state_ns"] = 4_000_000
        with self.assertRaisesRegex(ValueError, "scopes overlap"):
            report.reduce_trial(self.receipts[0])

    def test_pooled_ratios_and_screened_evidence_are_reproducible(self):
        data = report.summarize(self.design, self.receipts, self.hashes, [])
        total = data["pooled"]
        self.assertEqual(total["percent"]["userspace"], 100 * 237_000_000 / 1_446_000_000)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "data.json"
            path.write_bytes(report.encoded(data))
            self.assertEqual(report.verify_release(path), data)
            data["pooled"]["costs_ns"]["hooks"] += 1
            path.write_bytes(report.encoded(data))
            with self.assertRaisesRegex(ValueError, "reductions disagree"):
                report.verify_release(path)

    def test_unmatched_helper_exit_cannot_enter_the_figure(self):
        self.receipts[0]["measurement"]["validation"]["request_opener_exit_matches"] = 1
        with self.assertRaisesRegex(ValueError, "authenticated request opener"):
            report.reduce_trial(self.receipts[0])

    def test_terminal_counter_mismatches_are_rejected(self):
        for key, value in (("activation_witnesses", 3), ("learning_ring_drops", 1), ("policy_admissions", 8)):
            with self.subTest(key=key):
                row = deepcopy(self.receipts[0])
                row["accounting"][key] = value
                with self.assertRaisesRegex(ValueError, "terminal counters"):
                    report.reduce_trial(row)

    def test_mixed_builds_and_changed_receipts_are_rejected(self):
        self.design["loader_sha256"] = "f" * 64
        with self.assertRaisesRegex(ValueError, "another loader"):
            report.summarize(self.design, self.receipts, self.hashes, [])
        self.receipts[0]["measurement"]["hooks"]["n"] += 1
        with self.assertRaisesRegex(ValueError, "receipt hash"):
            report.summarize(self.design, self.receipts, self.hashes, [])

    @unittest.skipUnless(find_spec("matplotlib"), "paper figure requires Matplotlib")
    def test_render_separate_vector_and_preview(self):
        sys.path.insert(0, str(report.OUT))
        from plot_isolated_overhead import render
        data = report.summarize(self.design, self.receipts, self.hashes, [])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "data.json"
            path.write_bytes(report.encoded(data))
            render(path, Path(tmp))
            self.assertTrue((Path(tmp) / "overhead.pdf").read_bytes().startswith(b"%PDF-"))
            self.assertTrue((Path(tmp) / "preview.png").read_bytes().startswith(b"\x89PNG"))


if __name__ == "__main__":
    unittest.main()
