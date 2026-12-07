import calendar
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from diagnose_f08_heavy import checked_prefix, digest, public_comparison, reconstruction, summary


class HeavyDiagnosticTests(unittest.TestCase):
    def test_display_time_can_cross_day_and_persistent_rows_stay_exact(self):
        body = ("total 8\n"
                "drwxr-xr-x 2 nobody nogroup 20 Dec  6 23:58 .\n"
                "drwxr-xr-x 2 nobody nogroup 20 Dec  6 23:58 ..\n"
                "-rw-r--r-- 1 nobody nogroup 78 Aug  1 12:00 fixed\n")
        target = body.replace("Dec  6 23:58", "Dec  7 00:04")
        stamp = calendar.timegm((2026, 12, 7, 0, 4, 0)) * 10**9
        actual, reason = reconstruction(body, digest(target), stamp)
        self.assertEqual(actual, target)
        self.assertEqual(reason["changed_entry_types"], {"directory": 2})
        self.assertTrue(reason["changed_calendar_day"])
        self.assertEqual(reconstruction(body, digest(target.replace("fixed", "changed")), stamp), (None, None))

    def test_seconds_proof_requires_the_entire_body(self):
        body = "script complete in 0.91s\n"
        actual, reason = reconstruction(body, digest("script complete in 1.02s\n"), 0)
        self.assertEqual(actual, "script complete in 1.02s\n")
        self.assertEqual(reason["field"], "printed_elapsed_seconds")
        self.assertEqual(reconstruction(body, digest("script failed in 1.02s\n"), 0), (None, None))

    def test_summary_counts_unique_sessions_and_proof_levels(self):
        def row(stage, instance, signed):
            actions = []
            if signed is not None:
                actions = [{"verified_native_reconstruction": {
                    "field": "printed_elapsed_seconds", "original_receipt_verified": signed,
                    "failed_receipt_verified": signed}}]
            return {"stage": stage, "composition": "mixed", "policy": "B1", "session_id": stage,
                    "instance_id": instance, "signed_last_shell_actions": actions}
        rows = [row("calibration", "i", None), row("measured", "i", False), row("measured", "j", True)]
        figures = summary(rows, [{"composition": "mixed", "policy": "B1"}])
        self.assertEqual(figures["calibration"]["unresolved"], 1)
        self.assertEqual(figures["measured"]["failed_agent_sessions"], 2)
        self.assertEqual(figures["measured"]["native_and_signed"], {"printed_elapsed_seconds": 1})
        self.assertEqual(figures["measured"]["native_only"], {"printed_elapsed_seconds": 1})
        self.assertEqual(figures["measured_cells"], [{"composition": "mixed", "policy": "B1", **figures["measured"]}])
        with self.assertRaises(ValueError):
            summary(rows + [rows[0]], [])

    def test_only_identical_native_pair_can_reuse_checkpoint_proof(self):
        def native(stamp):
            return {"event": "item.completed", "kind": "command_execution", "command_sha256": "a" * 64,
                    "output_sha256": stamp, "status": "completed", "exit_code": 0}
        row = {"instance_id": "fixture", "delivered": 1, "session_id": "test"}
        prior = {"command_sha256": "a" * 64, "recorded_native_sha256": "b" * 64,
                 "observed_native_sha256": "c" * 64, "recorded_exit": 0, "observed_exit": 0,
                 "same_status": True, "same_native_output": False, "verified_native_reconstruction": {
                    "field": "printed_elapsed_seconds", "original_receipt_verified": True,
                    "failed_receipt_verified": True}}
        previous = [{**row, "session_id": "prefix", "signed_last_shell_actions": [prior]}]
        with patch("diagnose_f08_heavy.rows", side_effect=[[native("b" * 64)], [native("c" * 64)]]):
            result = public_comparison(row, previous)["signed_last_shell_actions"][0]["verified_native_reconstruction"]
        self.assertEqual(result["matching_checkpoint_session"], "prefix")
        self.assertFalse(result["failed_receipt_verified"])
        with patch("diagnose_f08_heavy.rows", side_effect=[[native("b" * 64)], [native("d" * 64)]]):
            result = public_comparison(row, previous)["signed_last_shell_actions"][0]
        self.assertNotIn("verified_native_reconstruction", result)
        self.assertEqual(result["fields_previously_verified_at_same_command"], ["printed_elapsed_seconds"])

    def test_changed_prefix_receipt_rejects_before_extending_diagnostics(self):
        state = {key: 0 for key in ("schema", "host", "design", "heavy", "freeze", "freeze_monotonic_ns", "freeze_unix_ns")}
        state.update(characterization=[], prior_attempts=[], trials=[{"measure": 1}])
        diagnostics = {"snapshot_sha256": "a" * 64, "rows": []}
        with self.assertRaises(ValueError):
            checked_prefix(state, {**state, "trials": [{"measure": 2}]}, diagnostics, "a" * 64)
