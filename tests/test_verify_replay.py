import json
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from verify_replay import RUNS, bind_manifest, bind_requests, bind_tcp_windows, check_acquisition, check_batch_rows, check_origins, overlap_ns, verify_batch
from verify_real_demo import EvidenceError


class ReplayVerificationTests(unittest.TestCase):
    def test_binds_responses_to_each_actual_hook_interval(self):
        hooks, requests = [], []
        for index, start in enumerate((1000, 20000)):
            hooks.extend([
                {"event": "PreModelRequest", "request_key": index, "entry_ns": start},
                {"event": "PostModelRequest", "request_key": index, "entry_ns": start + 40,
                 "status": "completed", "error_present": False},
            ])
            requests.append({"index": index, "request_ns": start + 10, "first_frame_ns": start + 20,
                             "last_frame_ns": start + 30})
        associations = bind_requests(hooks, {"requests": requests})
        self.assertEqual([a["last_flush_to_post_hook_ns"] for a in associations], [10, 10])
        with self.assertRaises(EvidenceError):
            bind_requests(hooks, {"requests": requests[::-1]})
        with self.assertRaises(EvidenceError):
            bind_requests(hooks, {"requests": requests[:1]})

    def test_duplicate_batch_run_is_rejected(self):
        rows = [{"name": name, "mode": mode, "ok": True, "workloads": list(workloads)}
                for name, mode, workloads in RUNS]
        check_batch_rows({"ok": True, "runs": rows}, RUNS)
        rows[-1] = rows[-2]
        with self.assertRaises(EvidenceError):
            check_batch_rows({"ok": True, "runs": rows}, RUNS)

    def test_endpoint_identity_is_bound_to_passive_acquisition(self):
        digests = {"intervals": "a" * 64}
        server = {"workload": "intervals", "returncode": 0, "port": 12345, "pid": 550,
                  "start_ticks": 42, "uid": 1000, "euid": 1000, "cpu_affinity": [3]}
        manifest = {"uid": 1000, "cpu": 1, "server_cpu": 3, "real_policy": "refined",
                    "loader_sha256": "a" * 64, "runs": [{"name": "record-intervals", "servers": [server]}],
                    "tapes": digests}
        stream = {"server_uid": 1000, "server_pid": 550, "server_start_ticks": 42, "cpu_affinity": [3]}
        run = {"name": "record-intervals", "cpu": 1, "loader_sha256": "a" * 64,
               "workloads": {"intervals": {"stream": stream, "endpoint_port": 12345}}}
        bind_manifest(manifest, run, digests)
        for key, value in (("pid", 551), ("start_ticks", 41), ("uid", 0),
                           ("cpu_affinity", [1, 3]), ("port", 54321)):
            changed = deepcopy(manifest)
            changed["runs"][0]["servers"][0][key] = value
            with self.subTest(key=key), self.assertRaises(EvidenceError):
                bind_manifest(changed, run, digests)

    def test_independent_agents_must_overlap(self):
        self.assertEqual(overlap_ns([(100, 200), (160, 250)]), 40)
        self.assertEqual(overlap_ns([(100, 200), (201, 250)]), 0)

    def test_scripted_batch_cannot_be_claimed_as_a_live_capture(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "batch.json").write_text(json.dumps({"scripted_local_control": True}))
            with self.assertRaisesRegex(EvidenceError, "cannot supply a live recording"):
                verify_batch(directory)
            with self.assertRaisesRegex(EvidenceError, "explicitly labelled"):
                verify_batch(directory, scripted_control=True)

    def test_tcp_window_checks_recorded_offsets_and_sender_lifetime(self):
        hooks = [{"event": "PreModelRequest", "bridges": [{"action": "BEGIN", "phase": "model", "window_id": 4}]}]
        stream = {"server_pid": 1001, "server_start_ticks": 56,
                  "requests": [{"request_ns": 50, "last_frame_ns": 99, "index": 0}]}
        base = {"type": "runtime_trace", "kind": "enqueue", "wake_candidate": 1,
                "window_id": 4, "waker_pid": 1001, "waker_start_ticks": 56, "waking_ns": 70}
        traces = [base, {**base, "waker_start_ticks": 55}, {**base, "waking_ns": 115},
                  {**base, "kind": "running"}, {**base, "window_id": 5}]
        result = bind_tcp_windows(hooks, stream, traces)
        self.assertEqual(result["classified"], 3)
        self.assertEqual(result["between_request_and_last_flush"], 2)
        self.assertEqual(result["endpoint_lifetime_between_request_and_last_flush"], 1)
        self.assertEqual(result["requests_with_a_wake_during_exchange"], 1)

    def test_reused_stage_binds_to_actual_sources_and_matching_provenance(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stage = root / "record-intervals"
            stage.mkdir()
            (stage / "source-sha256.json").write_text(json.dumps({"scripts/collector.py": "old"}))
            manifest = {"acquisition_sha256": {"scripts/collector.py": "new"},
                        "prefix_origins": {"record-intervals": {"acquisition_sha256": {"scripts/collector.py": "old"}}},
                        "runs": [{"name": "record-intervals"}]}
            self.assertEqual(check_acquisition(root, stage.name, manifest), "verified_prior_run")
            with self.assertRaisesRegex(EvidenceError, "matching provenance"):
                check_origins(root, manifest)
            manifest["prefix_origins"] = {}
            with self.assertRaisesRegex(EvidenceError, "source hashes"):
                check_acquisition(root, stage.name, manifest)
