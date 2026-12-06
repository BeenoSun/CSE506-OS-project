"""Prove that the single Matplotlib receipt is isolated, durable, and bound to the observed failure."""
import copy
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import benchmark_recapture as recapture
import run_benchmark_cohort as cohort
from benchmark_protocol import NATIVE_PROFILE, STABLE_HOME_PROFILE, protocol_layout


class RecaptureTests(unittest.TestCase):
    def setUp(self):
        self.spool = Path(self.enterContext(tempfile.TemporaryDirectory()))
        layout = protocol_layout(self.spool, STABLE_HOME_PROFILE)
        def create_private_path(path, uid, gid, mode):
            path.mkdir(parents=True, exist_ok=True)
            return path
        with patch.object(cohort, "directory", side_effect=create_private_path), patch.object(cohort, "stage_relay"):
            self.runner = cohort.PhaseRunner(SimpleNamespace(protocol=STABLE_HOME_PROFILE, profile=NATIVE_PROFILE),
                                             SimpleNamespace(pw_uid=1000), self.spool)
        self.old = protocol_layout(self.spool, NATIVE_PROFILE).jobs / recapture.INSTANCE
        self.grade = self.old / "work/record-grade/result.json"
        self.grade.parent.mkdir(parents=True)
        evidence = SCRIPTS.parent / "docs/evidence"
        self.control = json.loads((evidence / "followup07-stable-native-home-control.json").read_bytes())
        historical = json.loads((evidence / "followup07-native-tools-results.json").read_bytes())
        self.status = next(r for r in historical["candidates"] if r["instance_id"] == recapture.INSTANCE)
        self.verified = self.status["record_verification"]
        for name, value in (("status.json", self.status), ("record-verification.json", self.verified)):
            (self.old / name).write_text(json.dumps(value))
        self.grade.write_text(json.dumps({"instance_id": recapture.INSTANCE, "status": "accepted",
                                         "tests": self.status["independent_tests"]}))
        self.result = {**dict.fromkeys(recapture.HELPER_CHECKS, True), "retained_original_helper_recoverable": False}
        self.helper = self.enterContext(patch("inspect_benchmark_permission_drift.recapture_evidence", return_value=self.result))
        self.tape = self.enterContext(patch.object(recapture, "read_tape_with_digest", return_value=([{}] * 13, recapture.ORIGINAL_SHA256)))
        self.replay = self.enterContext(patch.object(recapture, "relay_diagnostics", return_value=self.status["relay_diagnostics"]))
        self.seal = layout.root / "recapture.json"

    def authorize(self):
        return recapture.authorize_recapture(self.runner, recapture.INSTANCE, self.control)

    def test_seal_is_created_once_and_resume_preserves_original_active_state_and_ledger(self):
        files = list(self.old.rglob("*.json"))
        before = [f.read_bytes() for f in files]
        ledger = self.spool / "budget/usage.jsonl"
        ledger.parent.mkdir(exist_ok=True)
        ledger.write_bytes(b"previous charges\n")
        first = self.authorize()
        self.assertEqual(first["maximum_new_recordings_of_this_instance"], 1)
        self.assertEqual(self.seal.stat().st_mode & 0o777, 0o400)
        saved_inode = self.seal.stat().st_ino
        active = self.runner.jobs / recapture.INSTANCE / "status.json"
        active.parent.mkdir()
        active.write_text('{"stage":"recording"}')
        self.control["measurements"] = []
        self.assertEqual(self.authorize(), first)
        self.assertEqual(self.seal.stat().st_ino, saved_inode)
        self.tape.assert_called_once()
        self.helper.assert_called_once_with(self.old)
        self.assertEqual(active.read_text(), '{"stage":"recording"}')
        self.assertEqual(ledger.read_bytes(), b"previous charges\n")
        self.assertEqual([f.read_bytes() for f in files], before)

    def test_resume_after_crash_immediately_after_sealing(self):
        with patch.object(recapture, "_seal", side_effect=OSError("simulated pre-publication failure")):
            with self.assertRaises(OSError):
                self.authorize()
        self.assertFalse(self.seal.exists())
        first = self.authorize()
        self.assertEqual(self.authorize(), first)
        self.assertEqual(list(self.runner.jobs.iterdir()), [])

    def test_unsealed_attempt_or_different_instance_never_gets_an_authorization(self):
        with self.assertRaisesRegex(recapture.RecaptureError, "unsupported_stable_home_recapture"):
            recapture.authorize_recapture(self.runner, "astropy__astropy-7746", self.control)
        old_start = self.runner.jobs / recapture.INSTANCE / "record-relay"
        old_start.mkdir(parents=True)
        with self.assertRaisesRegex(recapture.RecaptureError, "stable_home_attempt_precedes_authorization"):
            self.authorize()
        self.assertFalse(self.seal.exists())
        self.tape.assert_not_called()

    def test_replay_helper_recovery_or_nonisolated_replay_prevents_a_new_record(self):
        for key in recapture.HELPER_CHECKS:
            with self.subTest(key=key), self.assertRaises(recapture.RecaptureError):
                self.helper.return_value = {**self.result, key: False}
                self.authorize()
        self.helper.return_value = {**self.result, "retained_original_helper_recoverable": True}
        with self.assertRaisesRegex(recapture.RecaptureError, "original_recorded_helper_recovery_not_excluded"):
            self.authorize()
        for bad in ({"outbound_post_attempts": 1}, {"exchange_count": 1}, {"categories": {"upstream_status": {"403": 1}}}):
            self.replay.return_value = {**self.status["relay_diagnostics"], **bad}
            with self.subTest(fields=bad), self.assertRaisesRegex(recapture.RecaptureError, "original_replay_mismatch_not_isolated"):
                self.authorize()
        self.assertFalse(self.seal.exists())

    def test_tape_fingerprint_official_grade_and_native_sandbox_control_are_required(self):
        self.tape.return_value = ([{}] * 13, "1" * 64)
        with self.assertRaisesRegex(recapture.RecaptureError, "original_tape_digest_or_count_mismatch"):
            self.authorize()
        self.tape.return_value = ([{}] * 13, recapture.ORIGINAL_SHA256)
        self.grade.write_text(json.dumps({"instance_id": recapture.INSTANCE, "status": "unresolved", "tests": {}}))
        with self.assertRaisesRegex(recapture.RecaptureError, "original_independent_grade_mismatch"):
            self.authorize()
        for replacement in ({"shell_loopback_denied": False}, {"shell_private_read_denied": False},
                            {"identical_initial_permission_layers": {}}, {"external_api_requests": False}):
            with self.subTest(replacement=replacement), self.assertRaisesRegex(recapture.RecaptureError, "stable_home_native_control_unproven"):
                recapture.authorize_recapture(self.runner, recapture.INSTANCE, {**self.control, **replacement})
        self.assertFalse(self.seal.exists())

    def test_existing_receipt_never_changes_when_proof_changes(self):
        self.authorize()
        data = self.seal.read_bytes()
        changed = copy.deepcopy(self.control)
        changed["identical_initial_permission_layers"]["environment_xml_sha256"] = "f" * 64
        with self.assertRaisesRegex(recapture.RecaptureError, "conflicting_stable_home_authorization"):
            recapture.authorize_recapture(self.runner, recapture.INSTANCE, changed)
        self.assertEqual(self.seal.read_bytes(), data)
