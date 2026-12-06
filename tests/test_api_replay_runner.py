"""OpenAI API pilot orchestration with fixture data and no network or account access."""
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_api_replay as api
import run_replay_trials as batch
import api_replay_fds as fds


class RelayDescriptorTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.private = Path(temporary.name)
        self.key = self.private / "key"
        self.key.write_bytes(b"synthetic-test-bytes")
        self.key.chmod(0o600)
        self.ledger = self.private / "budget" / "ledger"
        self.enterContext(patch.object(fds, "KEY_PATH", self.key))
        self.enterContext(patch.object(fds, "LEDGER_PATH", self.ledger))
        self.stat_fd = os.fstat

    def owned_metadata(self, descriptor):
        info = self.stat_fd(descriptor)
        return SimpleNamespace(st_uid=0, st_mode=info.st_mode, st_nlink=info.st_nlink, st_size=info.st_size)

    def test_descriptor_handoff_uses_private_root_owned_regular_files_and_closes_fds(self):
        with patch.object(fds.os, "fstat", side_effect=self.owned_metadata), fds.relay_fds() as (reader, ledger):
            self.assertEqual(os.read(reader, 256), b"synthetic-test-bytes")
            self.assertEqual(os.read(reader, 1), b"")
            os.write(ledger, b"fixture reservation\n")
            self.assertFalse(os.get_inheritable(reader))
            self.assertFalse(os.get_inheritable(ledger))
        self.assertEqual(self.ledger.read_bytes(), b"fixture reservation\n")
        for descriptor in (reader, ledger):
            with self.assertRaises(OSError):
                self.stat_fd(descriptor)

    def test_credential_rejects_directory_exposure_multiple_links_and_symlinks(self):
        with patch.object(fds.os, "fstat", side_effect=self.owned_metadata):
            self.private.chmod(0o755)
            with self.assertRaises(ValueError), fds.relay_fds():
                self.fail("accepted shared credential parent")
            self.private.chmod(0o700)
            self.key.chmod(0o640)
            with self.assertRaises(ValueError), fds.relay_fds():
                self.fail("accepted group-readable credential")
            self.key.chmod(0o600)
            target = self.private / "second"
            os.link(self.key, target)
            with self.assertRaises(ValueError), fds.relay_fds():
                self.fail("accepted multiply linked credential")
            self.key.unlink()
            self.key.symlink_to(target)
            with self.assertRaises(fds.ApiCredentialError), fds.relay_fds():
                self.fail("followed credential symlink")
        self.assertFalse(self.ledger.exists())

    def test_user_owned_key_or_shared_ledger_cannot_enter_relay(self):
        def ordinary_owner(descriptor):
            info = self.owned_metadata(descriptor)
            if self.stat_fd(descriptor).st_ino == self.key.stat().st_ino:
                info.st_uid = 12345
            return info

        with patch.object(fds.os, "fstat", side_effect=ordinary_owner), self.assertRaises(ValueError), fds.relay_fds():
            self.fail("accepted untrusted credential owner")
        self.ledger.parent.mkdir(mode=0o700)
        self.ledger.write_bytes(b"original")
        self.ledger.chmod(0o644)
        with patch.object(fds.os, "fstat", side_effect=self.owned_metadata), self.assertRaises(ValueError), fds.relay_fds():
            self.fail("accepted shared budget ledger")
        self.assertEqual(self.ledger.read_bytes(), b"original")


class ApiPilotTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.output = self.root / "capture"
        self.uid = os.getuid() or 1000
        self.codex = self.root / "codex"
        self.codex.touch()
        self.loader = self.root / "build/scx_agent"
        self.loader.parent.mkdir()
        self.loader.write_bytes(b"mock scheduler")
        self.stages = []

    def mock_stages(self, *, recording_check=None, **options):
        def trial(name, mode, workloads, output, account, codex, cpu, server_cpu, scratch, **kwargs):
            self.stages.append((name, mode, tuple(workloads), kwargs))
            tape = output / "tapes/intervals.json"
            if mode == "record":
                tape.write_bytes(b"fixture response")
            self.assertEqual(tape.read_bytes(), b"fixture response")
            return {"servers": []}

        account = SimpleNamespace(pw_uid=self.uid, pw_gid=os.getgid())
        with patch.object(batch, "ROOT", self.root), \
             patch.object(batch.pwd, "getpwuid", return_value=account), \
             patch.object(batch, "script_hashes", return_value={"scripts/replay_server.py": "1" * 64,
                          "scripts/run_api_replay.py": "2" * 64}), \
             patch.object(batch, "state", return_value={"state": "disabled"}), \
             patch.object(batch, "run_trial", side_effect=trial), \
             patch.object(api, "ensure_private_staging"), \
             patch.object(api, "private_parent"), \
             patch.object(api, "verify_api_recording", side_effect=recording_check), \
             patch.object(api, "verify_api", return_value={"ok": True}):
            return api.run_api_pilot(self.output, self.uid, self.codex, 0, 10, **options)

    def test_capture_uses_fixed_model_and_both_private_intervals_stages(self):
        self.assertTrue(self.mock_stages())
        self.assertEqual([(name, mode, workloads) for name, mode, workloads, _ in self.stages], [
            ("record-intervals", "record", ("intervals",)), ("replay-intervals-1", "replay", ("intervals",))])
        for _, _, _, options in self.stages:
            self.assertEqual(options["model"], "gpt-5.4-mini")
            self.assertEqual(options["max_requests"], 12)
            self.assertTrue(options["hosted_tool_scope"])
        manifest = json.loads((self.output / "batch.json").read_text())
        self.assertEqual(manifest["model"], "gpt-5.4-mini")
        self.assertEqual(manifest["max_model_attempts_per_agent"], 12)
        self.assertEqual(manifest["publication_status"], "withheld")

    def test_excess_cap_fails_before_any_new_trial(self):
        for cap in (1, 13):
            with self.subTest(cap=cap), self.assertRaises(ValueError):
                self.mock_stages(max_requests=cap)
        self.assertFalse(self.output.exists())
        self.assertEqual(self.stages, [])

    def test_reference_replay_opens_only_one_tape(self):
        self.assertTrue(self.mock_stages(max_requests=4))
        reference = self.output
        self.output = self.root / "replayed"
        self.stages.clear()
        self.assertTrue(self.mock_stages(reference=reference))
        self.assertEqual([r[1] for r in self.stages], ["replay"])
        self.assertEqual(self.stages[0][3]["max_requests"], 4)
        report = json.loads((self.output / "batch.json").read_text())
        self.assertTrue(report["imported_tapes"])
        self.assertEqual(report["reference_manifest_sha256"], batch.sha256(reference / "batch.json"))

    def test_reference_cannot_substitute_a_chatgpt_recording(self):
        self.assertTrue(self.mock_stages())
        reference = self.output
        saved = reference / "batch.json"
        manifest = json.loads(saved.read_text())
        manifest["response_source"] = "authenticated_model"
        saved.write_text(json.dumps(manifest))
        self.stages.clear()
        self.output = self.root / "rejected"
        with self.assertRaises(ValueError):
            self.mock_stages(reference=reference)
        self.assertFalse(self.output.exists())
        self.assertEqual(self.stages, [])

    def test_one_verified_recording_supports_two_offline_replays(self):
        verified = []
        original = self.output
        self.assertTrue(self.mock_stages(record_only=True, max_requests=7, recording_check=verified.append))
        manifest = json.loads((original / "batch.json").read_text())
        self.assertIs(manifest["record_only"], True)
        self.assertEqual([row["mode"] for row in manifest["runs"]], ["record"])
        self.assertEqual(verified, [original])
        for count in (1, 2):
            self.output = self.root / f"offline-{count}"
            self.assertTrue(self.mock_stages(reference=original, recording_check=verified.append))
            replay = json.loads((self.output / "batch.json").read_text())
            self.assertEqual(replay["tapes"], manifest["tapes"])
            self.assertEqual(replay["reference_manifest_sha256"], batch.sha256(original / "batch.json"))
            self.assertTrue(replay["imported_tapes"])
        self.assertEqual(verified, [original] * 3)
        self.assertEqual([mode for _, mode, _, _ in self.stages], ["record", "replay", "replay"])

    def test_unverified_recording_cannot_start_an_offline_run(self):
        original = self.output
        self.assertTrue(self.mock_stages(record_only=True, max_requests=7))
        self.output = self.root / "rejected"
        self.stages.clear()
        with self.assertRaises(ValueError):
            self.mock_stages(reference=original, recording_check=ValueError("incomplete original"))
        for options in ({"record_only": True}, {"max_requests": 8}):
            with self.assertRaises(ValueError):
                self.mock_stages(reference=original, **options)
        self.assertFalse(self.output.exists())
        self.assertEqual(self.stages, [])

    def test_extension_is_one_recording_and_replay_inherits_only_the_fixture(self):
        original = self.output
        self.assertTrue(self.mock_stages(record_only=True, authorized_extension=True))
        manifest = json.loads((original / "batch.json").read_text())
        self.assertIs(manifest["authorized_extension"], True)
        self.assertEqual(manifest["fixture_profile"], api.API_INTERVALS_PROFILE)
        self.assertEqual(manifest["max_model_attempts_per_agent"], 8)
        self.assertTrue(self.stages[0][3]["authorized_extension"])
        self.output = self.root / "offline"
        self.assertTrue(self.mock_stages(reference=original))
        replay = json.loads((self.output / "batch.json").read_text())
        self.assertEqual(replay["fixture_profile"], manifest["fixture_profile"])
        self.assertNotIn("authorized_extension", replay)
        self.assertTrue(self.stages[-1][3]["clarified_intervals"])
        self.assertNotIn("authorized_extension", self.stages[-1][3])

    def test_extension_rejects_implicit_recording_excess_and_replay_before_launch(self):
        for options in ({}, {"record_only": True, "max_requests": 9}, {"reference": self.root}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.mock_stages(authorized_extension=True, **options)
        self.assertFalse(self.stages)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
