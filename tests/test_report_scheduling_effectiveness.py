import gzip
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import report_scheduling_effectiveness as report


class SchedulingEffectivenessReportTests(unittest.TestCase):
    def test_early_starts_do_not_enter_post_response_time(self):
        sample = report.transition_samples({"events": [
            {"m1_ns": 10, "m2_signed_ns": -2, "m3_ns": None},
            {"m1_ns": 12, "m2_signed_ns": 0, "m3_ns": 4},
            {"m1_ns": 18, "m2_signed_ns": 7, "m3_ns": 8},
        ]})
        self.assertEqual(sample, {"M1": [10, 12, 18], "M2": [0, 7], "early_M2_lead": [2], "M3": [4, 8]})
        self.assertEqual(report.stats(sample["M2"]), {"n": 2, "median": 3.5, "p95": 7})
        self.assertEqual(report.stats(list(range(100)))["p95"], 94)

    def test_queue_histograms_weight_dispatches_and_keep_overflow(self):
        value = report.histogram_stats([[1, 0, 0], [0, 7, 2]])
        self.assertEqual(value, {"n": 10, "median_bin": 1, "p95_bin": 2, "overflow_bin": 2})
        self.assertIsNone(report.histogram_stats([[0, 0, 0]])["median_bin"])
        with self.assertRaises(ValueError):
            report.histogram_stats([[1, 3, 4], [2, 1]])

    def test_wake_result_includes_normal_and_unmatched_eligible(self):
        receipt = {"session_id": "one", "agents": [{"instance_id": "a"}]}
        traced = {"instance_id": "a", "phase": "RESPONSE_READY", "waking_ns": 10}
        archive = {"scheduler": {"wake_events": [
            dict(traced, running_ns=25, latency_ns=15, preferred=False),
            dict(traced, running_ns=45, latency_ns=35, preferred=True),
            dict(traced, running_ns=None, latency_ns=None, preferred=False)],
            "phase_counts": {"RESPONSE_READY": {"classified": 3, "preferred": 1, "matched": 2}}}}
        row = report.wake_summary([(receipt, archive)], passive=False)["phases"]["RESPONSE_READY"]
        self.assertEqual((row["n"], row["median"], row["p95"], row["counts"]["classified"]), (2, 25, 35, 3))
        archive["scheduler"]["wake_events"][0]["latency_ns"] = 14
        with self.assertRaises(ValueError):
            report.wake_summary([(receipt, archive)], passive=False)

    def test_passive_overwrites_and_missing_switches_are_distinct_from_transport_loss(self):
        receipt = {"session_id": "trace", "agents": [{"instance_id": "a"}]}
        trace = {"ok": True, "events": [], "coverage": {"all_without_switch": 9, "classified_without_switch": 1},
                 "observer": {"overwritten_wakes": 7, "lost": 0}}
        observed = report.wake_summary([(receipt, {"wake_trace": trace})], passive=True)["coverage"]
        self.assertEqual(observed, {"all_without_switch": 9, "classified_without_switch": 1,
                                    "overwritten_wakes": 7, "lost": 0})
        failed = {"ok": False, "reason": "passive_kernel_events_lost", "events": []}
        failed_result = report.wake_summary([(receipt, {"wake_trace": failed})], passive=True)
        self.assertEqual(failed_result["coverage"], {})
        self.assertEqual(failed_result["exclusions"], {"passive_kernel_events_lost": 1})

    def test_archive_hash_binds_source_and_native_trial(self):
        receipt = {"trial_id": "one", "session_id": "session", "policy": "B1", "composition": "mixed",
                   "ok": True, "agents": [{"instance_id": "a"}]}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "session.json.gz"
            body = dict(receipt, contention="moderate", source_snapshot_sha256="abcd")
            path.write_bytes(gzip.compress(json.dumps(body).encode()))
            _, digest = report.read(path)
            _, identity = report.event_evidence(path, receipt, "moderate", "archive", digest, "abcd")
            self.assertEqual(identity["sha256"], digest)
            for import_digest, source, contention in (("0000", "abcd", "moderate"), (digest, "dcba", "moderate"),
                                                       (digest, "abcd", "high")):
                with self.assertRaises(ValueError):
                    report.event_evidence(path, receipt, contention, "archive", import_digest, source)

    def test_local_proxy_only_when_no_authenticated_archive_exists(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            digest = report.HISTORICAL[0][1]
            agent = {"instance_id": "a", "pid": 8, "started_ns": 10, "finished_ns": 40, "ok": True}
            row = {"session_id": "session", "trial_id": "trial", "policy": "B1", "composition": "mixed",
                   "ok": True, "agents": [agent]}
            event = {"first_cli_item_start_ns": 20, "model_post_entry_ns": 21, "post_hook_to_first_cli_ns": -1}
            body = dict(row, source_snapshot_sha256=digest, contention="high", scope="unprivileged_cli_hook_proxies",
                        agents=[dict(agent, events=[event], bounds={"hooks": [], "native": []}, exclusions={})])
            archive = folder / "session.json.gz"
            archive.write_bytes(gzip.compress(json.dumps(body).encode()))
            _, stamp = report.read(archive)
            (folder / "manifest.json").write_text(json.dumps({"files": [{"file": archive.name, "sha256": stamp}],
                                                             "sources": dict(report.HISTORICAL)}))
            self.assertIsNone(report.owner_clock_proxies(folder, []))
            cell = report.owner_clock_proxies(folder, [(row, "high", digest)])["cells"][0]
            self.assertEqual(cell["post_hook_to_first_cli_ns"], {"n": 1, "median": -1, "p95": -1, "negative": 1})
            self.assertEqual(cell["cli_end_to_next_pre_hook_ns"]["n"], 0)
            self.assertNotIn("M2", cell)


if __name__ == "__main__":
    unittest.main()
