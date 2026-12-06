"""Exercise the hosted pilot's scope and failure paths without credentials or a scheduler."""
from io import StringIO
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_hosted_replay as hosted
import run_replay_trials as batch
import replay_server


class HostedRunnerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.output = self.root / "capture"
        self.uid = os.getuid() or 1000
        self.loader = self.root / "build" / "scx_agent"
        self.loader.parent.mkdir()
        self.loader.write_bytes(b"fixture loader")
        self.codex = self.root / "codex"
        self.codex.touch()
        self.calls = []
        self.source_hashes = {"scripts/replay_record.py": "f" * 64}
        self.stage_action = None

    def run_focused(self, *, verify_error=None, audit_ok=True, **options):
        def run_trial(name, mode, workloads, output, account, codex, cpu, server_cpu, scratch, **transport):
            self.calls.append((name, mode, workloads, transport))
            tape = output / "tapes" / "intervals.json"
            if mode == "record":
                tape.write_bytes(b"fixture tape")
            self.assertEqual(tape.read_bytes(), b"fixture tape")
            if self.stage_action:
                self.stage_action(name)
            return {"servers": []}

        account = SimpleNamespace(pw_uid=self.uid, pw_gid=os.getgid())
        with patch.object(batch, "ROOT", self.root), \
             patch.object(batch.pwd, "getpwuid", return_value=account), \
             patch.object(batch, "script_hashes", side_effect=lambda *files: {
                 **self.source_hashes, **{"scripts/" + file: "e" * 64 for file in files}}), \
             patch.object(batch, "state", return_value={"state": "disabled"}), \
             patch.object(batch, "run_trial", side_effect=run_trial), \
             patch.object(hosted, "ensure_private_staging") as staging_check, \
             patch.object(hosted, "audit_archive", return_value={"ok": audit_ok}) as audit, \
             patch.object(hosted, "verify_hosted", return_value={"ok": True}, side_effect=verify_error) as verify:
            self.verify = verify
            self.audit = audit
            self.staging_check = staging_check
            return hosted.run_focused(self.output, self.uid, self.codex, 0, 10, **options)

    def test_default_runs_one_authenticated_recording_and_one_replay(self):
        self.assertTrue(self.run_focused())
        report = json.loads((self.output / "batch.json").read_text())
        self.assertEqual(report["response_source"], "authenticated_model")
        self.assertEqual(report["max_model_attempts_per_agent"], 15)
        self.assertFalse(report["imported_tapes"])
        self.assertEqual(set(report["tapes"]), {"intervals"})
        self.assertEqual([(name, mode, tuple(workloads)) for name, mode, workloads, _ in self.calls], [
            ("record-intervals", "record", ("intervals",)),
            ("replay-intervals-1", "replay", ("intervals",)),
        ])
        self.assertTrue(all(transport.get("model", "").startswith("gpt-") and "local_upstream" not in transport
                            for _, _, _, transport in self.calls))
        self.assertEqual([row[3]["max_requests"] for row in self.calls], [15, 15])

    def test_invalid_request_budget_stops_before_hosted_recording(self):
        for count in (1, 16, 17):
            with self.subTest(count=count), self.assertRaises(ValueError):
                self.run_focused(max_requests=count)
        self.assertFalse(self.output.exists())
        self.assertEqual(self.calls, [])

    def test_excess_post_rejected_before_read_or_upstream(self):
        journal = StringIO()
        tape = self.root / "intervals.json"
        session = replay_server.Session(SimpleNamespace(mode="record", max_requests=2,
                                        tape=tape, workload="intervals", workspace=self.root), journal)
        session.count = 2
        endpoint = "/fixture/v1/responses"
        handler = replay_server.Handler.__new__(replay_server.Handler)
        handler.path = endpoint
        handler.server = SimpleNamespace(endpoint=endpoint, session=session)
        handler.rfile = Mock()
        handler.rfile.read.side_effect = AssertionError("excess body was read")
        handler.reply = Mock()
        with patch.object(replay_server, "upstream_response", side_effect=AssertionError("upstream called")) as upstream:
            handler.do_POST()
            handler.reply.assert_called_once_with(429)
            handler.rfile.read.assert_not_called()
            upstream.assert_not_called()
        self.assertEqual(session.count, 2)
        rejection = json.loads(journal.getvalue())
        self.assertEqual((rejection["reason"], rejection["index"]), ("request_limit_reached", 2))
        self.assertFalse(session.finish())
        self.assertFalse(tape.exists())

    def test_private_parent_is_required_before_capture(self):
        self.root.chmod(0o755)
        with self.assertRaises(ValueError):
            hosted.ensure_private_staging(self.output, self.uid)

    def test_local_model_is_rejected_before_any_stage(self):
        with self.assertRaises(ValueError):
            self.run_focused(model="qwen3.5-4b-local")
        self.assertFalse(self.output.exists())
        self.assertEqual(self.calls, [])

    def test_changed_tape_cannot_be_certified(self):
        def tamper(name):
            if name == "replay-intervals-1":
                (self.output / "tapes/intervals.json").write_text("changed")

        self.stage_action = tamper
        self.assertFalse(self.run_focused())
        self.assertFalse(json.loads((self.output / "batch.json").read_text())["ok"])

    def test_source_change_aborts_before_replay(self):
        self.stage_action = lambda _: self.source_hashes.update({"scripts/replay_record.py": "e" * 64})
        self.assertFalse(self.run_focused())
        self.assertEqual([row[1] for row in self.calls], ["record"])
        self.assertFalse(json.loads((self.output / "batch.json").read_text())["ok"])

    def test_imported_reference_only_replays_and_binds_original_manifest(self):
        self.assertTrue(self.run_focused(max_requests=7))
        self.assertEqual([row[3]["max_requests"] for row in self.calls], [7, 7])
        reference = self.output
        original = batch.sha256(reference / "batch.json")
        self.output = self.root / "offline"
        self.calls.clear()
        self.assertTrue(self.run_focused(reference=reference))
        self.assertEqual([row[1] for row in self.calls], ["replay"])
        report = json.loads((self.output / "batch.json").read_text())
        self.assertTrue(report["imported_tapes"])
        self.assertEqual(report["max_model_attempts_per_agent"], 7)
        self.assertEqual(self.calls[0][3]["max_requests"], 7)
        self.assertEqual(report["reference_manifest_sha256"], original)
        self.assertEqual(original, batch.sha256(reference / "batch.json"))

    def test_reference_without_budget_inherits_original_sixteen(self):
        self.assertTrue(self.run_focused())
        reference = self.output
        original = reference / "batch.json"
        manifest = json.loads(original.read_text())
        del manifest["max_model_attempts_per_agent"]
        original.write_text(json.dumps(manifest))
        self.output = self.root / "legacy-replay"
        self.calls.clear()
        self.assertTrue(self.run_focused(reference=reference))
        self.assertEqual([(row[1], row[3]["max_requests"]) for row in self.calls], [("replay", 16)])
        report = json.loads((self.output / "batch.json").read_text())
        self.assertEqual(report["max_model_attempts_per_agent"], 16)

    def test_rejected_reference_stops_before_any_command(self):
        self.assertTrue(self.run_focused())
        reference = self.output
        self.output = self.root / "offline"
        self.calls.clear()
        with self.assertRaisesRegex(ValueError, "original verification"):
            self.run_focused(reference=reference, verify_error=ValueError("original verification"))
        self.assertEqual(self.calls, [])
        self.assertFalse(self.output.exists())

    def test_replaced_reference_tape_stops_before_any_command(self):
        self.assertTrue(self.run_focused())
        reference = self.output
        self.output = self.root / "offline"
        self.calls.clear()
        (reference / "tapes/intervals.json").write_text("swapped fixture")
        self.assertFalse(self.run_focused(reference=reference))
        self.assertEqual(self.calls, [])
        self.assertFalse(json.loads((self.output / "batch.json").read_text())["ok"])

    def test_failed_archive_review_prevents_success(self):
        self.assertFalse(self.run_focused(audit_ok=False))
        report = json.loads((self.output / "batch.json").read_text())
        self.assertFalse(report["ok"])
        self.assertEqual(report["error"], "hosted_verification_or_privacy_audit_failed")

    def test_private_controls_run_withholds_archive_and_verifies_replay(self):
        self.assertTrue(self.run_focused(private_controls=True, audit_ok=False))
        self.staging_check.assert_called_once_with(self.output, self.uid)
        self.verify.assert_called_once_with(self.output, reference=None, private_controls=True)
        self.audit.assert_not_called()
        report = json.loads((self.output / "batch.json").read_text())
        self.assertIs(report["private_controls"], True)
        self.assertEqual(report["publication_status"], "withheld")
        self.assertEqual([row[1] for row in self.calls], ["record", "replay"])
        self.assertTrue(all(row[3]["private_controls"] is True for row in self.calls))
        self.assertTrue({"scripts/replay_private_controls.py", "scripts/replay_private_screen.py",
                         "scripts/replay_http_treatment.py"} <= report["acquisition_sha256"].keys())
        self.assertEqual(self.output.stat().st_mode & 0o777, 0o700)

    def test_failed_private_verification_is_not_publishable(self):
        self.assertFalse(self.run_focused(private_controls=True, verify_error=ValueError("private trace detail")))
        saved = (self.output / "batch.json").read_text()
        report = json.loads(saved)
        self.assertFalse(report["ok"])
        self.assertEqual(report["publication_status"], "withheld")
        self.assertNotIn("private trace detail", saved)

    def test_private_parent_owner_and_repository_boundary(self):
        owner = os.stat(self.root).st_uid
        hosted.ensure_private_staging(self.output, owner)
        with self.assertRaises(ValueError):
            hosted.ensure_private_staging(self.output, owner + 1)
        with patch.object(hosted, "ROOT", self.root), self.assertRaises(ValueError):
            hosted.ensure_private_staging(self.output, owner)

    def test_private_reference_requires_explicit_private_mode(self):
        self.assertTrue(self.run_focused(private_controls=True))
        reference = self.output
        self.output = self.root / "offline"
        self.calls.clear()
        with self.assertRaises(ValueError):
            self.run_focused(reference=reference)
        self.assertFalse(self.output.exists())
        self.assertEqual(self.calls, [])
        with patch.object(hosted, "private_parent") as private_parent:
            self.assertTrue(self.run_focused(reference=reference, private_controls=True, audit_ok=False))
        private_parent.assert_called_once_with(reference, self.uid)
        self.assertEqual([row[1] for row in self.calls], ["replay"])
        self.assertEqual(json.loads((self.output / "batch.json").read_text())["publication_status"], "withheld")
        self.verify.assert_any_call(reference, private_controls=True)
        self.verify.assert_any_call(self.output, reference=reference, private_controls=True)


if __name__ == "__main__":
    unittest.main()
