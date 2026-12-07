from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_e2e_window as window
from benchmark_budget import encode_request


class FixedPressureWindowTests(unittest.TestCase):
    def setUp(self):
        self.begin = 50_000_000_000
        self.end = self.begin + window.DURATION_NS
        self.bounds = self.begin, self.end
        instance = "public-fixture"
        self.slot = SimpleNamespace(child=SimpleNamespace(started_ns=self.begin - 10, finished_ns=self.end + 100),
                                    stamp="tape-id", service_cpu=0, head="a" * 40,
                                    paths=SimpleNamespace(instance=instance, tape=Path("/private/tape"),
                                                          task=Path("/private"), workspace=Path("/workspace")))
        identity = {"mode": "replay", "uid": 100, "pid": 20, "start_ticks": 5,
                    "cpu_affinity": [0], "scheduler_policy": 0}
        ex = {"request": {"model": "fixture"}, "request_components": {}, "headers_ns": 5,
              "frames": [{"offset_ns": 6, "data": "data: fixture\n\n"}]}
        self.tape = [ex, ex]
        receipt = {"type": "exchange", "mode": "replay", "index": 0, "serving_tid": 20, "cpu_affinity": [0],
                   "request_sha256": sha256(encode_request(ex["request"])).hexdigest(), "request_components": {},
                   "request_ns": self.begin + 1, "headers_ns": 5, "complete_ns": self.begin + 8,
                   "frames": [{"target_ns": 6, "actual_ns": 7, "sha256": sha256(b"data: fixture\n\n").hexdigest()}]}
        self.rows = [{"type": "server_start", "source": "tape", "monotonic_ns": self.begin - 50,
                      "instance": instance, "workflow_profile": window.NATIVE_PROFILE, "model": "gpt-6.2-sol",
                      "effort": "medium", "reasoning_mode": "standard", **identity}, receipt,
                     {"type": "divergence", "mode": "replay", "index": 1, "rejected_ns": self.end + 1},
                     {"type": "summary", "ok": False, "requests": 1, "errors": 1, "expected": 2,
                      "outbound_post_attempts": 0, "monotonic_ns": self.end + 200, **identity}]

    def verify(self, rows=None):
        return window.session_window(self.slot, self.bounds, self.rows if rows is None else rows, self.tape)

    def test_late_failed_session_can_authenticate_a_separate_early_window(self):
        self.assertEqual(self.verify(), {"instance_id": "public-fixture", "admitted_before_end": 1,
                         "verified_initial_exchange": True, "verified_initial_git": False, "zero_outbound": True,
                         "native_covered_window": True})
        self.assertIs(self.rows[-1]["ok"], False)

    def test_admission_is_actual_headers_sent_by_boundary(self):
        self.rows[1].update(request_ns=self.end - 3, complete_ns=self.end + 20)
        self.rows[2]["rejected_ns"] = self.end + 21
        with self.assertRaisesRegex(window.WindowError, "no_validated"):
            self.verify()
        self.rows[1]["request_ns"] = self.end - 5
        self.assertEqual(self.verify()["admitted_before_end"], 1)

    def test_early_or_undated_rejection_is_ineligible(self):
        for timestamp in (self.begin + 50, self.end, None):
            rows = deepcopy(self.rows)
            rows[2]["rejected_ns"] = timestamp
            with self.subTest(timestamp=timestamp), self.assertRaises(window.WindowError):
                self.verify(rows)

    def test_prefix_rejects_nonzero_outbound_billing_tampering_and_unknown_projections(self):
        for index, key, value in ((-1, "outbound_post_attempts", 1), (0, "source", "openai_responses_api"),
                                  (1, "api_usage", {}), (1, "request_sha256", "x"), (1, "request_components", None),
                                  (1, "new_normalizer", True), (1, "frames", []), (1, "headers_ns", 0),
                                  (1, "http_safety_treatment_sha256", "unexpected")):
            rows = deepcopy(self.rows)
            rows[index][key] = value
            with self.subTest(key=key), self.assertRaises(window.WindowError):
                self.verify(rows)
        self.rows[1]["frames"][0]["sha256"] = "0" * 64
        with self.assertRaises(window.WindowError):
            self.verify()

    def test_initial_git_proof_is_independently_verified(self):
        self.rows[1][window.GIT_PROOF] = {"untrusted": True}
        with self.assertRaises((ValueError, KeyError)):
            self.verify()

    def test_actual_child_lifetime_required(self):
        self.slot.child.finished_ns = self.end - 1
        with self.assertRaisesRegex(window.WindowError, "native_lifetime"):
            self.verify()

    def test_sampling_counts_do_not_change_full_trial_or_accept_invalid_workers(self):
        state = {"state": "disabled", "enable_seq": "6", "ops": None, "switch_all": None}
        base = {"ns": self.begin, "ticks": {2: (1000, 100)}, "sched": {2: (10, 10, 50)}, "schedstat_version": 17}
        final = {"ns": self.end, "ticks": {2: (2200, 700)}, "sched": {2: (100, 100, 60)}, "schedstat_version": 17}
        capture = (base, final, state, state)
        observer = SimpleNamespace(samples=[(self.begin + 1, 2)], interval=0.1)
        report = {"ok": False, "background": [], "cleanup": {self.slot.paths.instance: True},
                  "observer": {"ok": True, "policy": "B1", "enrollment": {"ok": True}},
                  "policy_evidence": {"policy": "B1", "design_hooks_enabled": False, "cleanup_ok": True,
                                      "before": state, "active": state, "after": state}}
        with patch.object(window, "read_jsonl", return_value=self.rows), \
                patch.object(window, "read_tape_with_digest", return_value=(self.tape, self.slot.stamp)):
            def result(workers=0):
                return window.window_receipt(capture, observer, report, [self.slot], "sample", workers)
            actual = result()
            self.assertIs(actual["eligible"], True)
            self.assertEqual(actual["pressure"]["busy_fraction"], 0.5)
            self.assertIs(report["ok"], False)
            self.assertIs(result(workers=1)["eligible"], False)
            report["cleanup"][self.slot.paths.instance] = False
            self.assertIs(result()["eligible"], False)
            report["cleanup"][self.slot.paths.instance] = True
            final["ns"] += window.CLOCK_TOLERANCE_NS + 1
            self.assertIs(result()["eligible"], False)


if __name__ == "__main__":
    unittest.main()
