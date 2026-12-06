"""Exercise the benchmark relay supervisor with synthetic descriptors and a local child."""
from contextlib import contextmanager, nullcontext
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_relay_process as relay
import benchmark_relay_fds as benchmark_fds


class RelayProcessTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.private = Path(tmp.name)
        self.tape = self.private / "tape.json"
        self.ledger = self.private / "followup07-budget.jsonl"
        self.cpu = min(os.sched_getaffinity(0))
        self.uid = os.getuid() or 1000
        if self.uid != os.getuid():
            os.chown(self.private, self.uid, -1)

    def run_mode(self, mode, **options):
        return relay.running_relay(mode, "astropy__astropy-7746", self.private / "checkout",
                                   self.private, self.tape, self.uid, self.cpu, 8, "feasibility", self.ledger, **options)

    def test_benchmark_descriptors_use_separate_ledger_and_close_after_handoff(self):
        key, old = self.private / "fake-key", self.private / "historical-ledger"
        key.write_bytes(b"fixture")
        key.chmod(0o600)
        old.write_bytes(b"preserve")
        stat_fd = os.fstat

        def owned(descriptor):
            info = stat_fd(descriptor)
            return SimpleNamespace(st_uid=0, st_mode=info.st_mode, st_nlink=info.st_nlink, st_size=info.st_size)

        with patch.object(benchmark_fds, "KEY_PATH", key), patch.object(benchmark_fds, "LEDGER_PATH", old), \
                patch.object(os, "fstat", side_effect=owned):
            for forbidden in (old, key):
                with self.assertRaisesRegex(benchmark_fds.ApiCredentialError, "invalid_benchmark_ledger"), \
                        benchmark_fds.relay_fds(ledger_path=forbidden):
                    self.fail("opened a protected file as the benchmark ledger")
            with benchmark_fds.relay_fds(ledger_path=self.ledger) as (reader, writer):
                self.assertEqual(os.read(reader, 32), b"fixture")
                self.assertEqual(os.read(reader, 1), b"")
                os.write(writer, b"new round\n")
                self.assertFalse(os.get_inheritable(reader))
                self.assertFalse(os.get_inheritable(writer))
            for fd in (reader, writer):
                with self.assertRaises(OSError):
                    stat_fd(fd)
        self.assertEqual(self.ledger.read_bytes(), b"new round\n")
        self.assertEqual(old.read_bytes(), b"preserve")

    def test_record_handoff_closes_parent_fds_before_client_and_exposes_no_key_in_argv(self):
        opened = []

        @contextmanager
        def fake_fds(*, ledger_path):
            self.assertEqual(ledger_path, self.ledger)
            reader, writer = os.pipe()
            with os.fdopen(writer, "wb") as f:
                f.write(b"synthetic-key")
            ledger = os.open(self.ledger, os.O_RDWR | os.O_CREAT, 0o600)
            opened.extend([reader, ledger])
            try:
                yield reader, ledger
            finally:
                for fd in opened:
                    os.close(fd)

        def popen(command, **kw):
            self.assertNotIn("--workflow-profile", command)
            self.assertEqual(kw["pass_fds"], tuple(opened))
            self.assertEqual(os.read(opened[0], 16), b"synthetic-key")
            self.assertTrue(kw["close_fds"])
            self.assertEqual(kw["extra_groups"], [])
            self.assertEqual(kw["user"], self.uid)
            self.assertEqual(command[-4:], ["--api-key-fd", str(opened[0]),
                                            "--api-budget-ledger-fd", str(opened[1])])
            self.assertNotIn(str(self.ledger), command)
            self.assertNotIn("synthetic-key", repr((kw, command)))
            self.assertEqual(set(kw["env"]), {"HOME", "PATH", "LANG"})
            return Mock(pid=123)

        with patch.object(relay, "relay_fds", fake_fds), patch.object(relay.subprocess, "Popen", popen), \
                patch.object(relay, "_ready", return_value="loopback"), patch.object(relay, "_stop", return_value=0):
            with self.run_mode("record") as handle:
                self.assertEqual(handle.endpoint, "loopback")
                for fd in opened:
                    with self.assertRaises(OSError):
                        os.fstat(fd)
            self.assertEqual(handle.returncode, 0)
        self.assertEqual((self.private / "relay.log").stat().st_mode & 0o777, 0o600)

    def test_replay_passes_no_descriptor_and_keeps_nonzero_relay_exit(self):
        self.tape.touch(mode=0o600)
        if self.uid != os.getuid():
            os.chown(self.tape, self.uid, -1)
        with patch.object(relay, "relay_fds") as key, patch.object(relay.subprocess, "Popen") as start, \
                patch.object(relay, "_ready", return_value="loopback"), patch.object(relay, "_stop", return_value=1):
            with self.run_mode("replay") as handle:
                key.assert_not_called()
                cmd = start.call_args.args[0]
                self.assertNotIn("--workflow-profile", cmd)
                self.assertNotIn("--api-key-fd", cmd)
                self.assertNotIn("--api-budget-ledger-fd", cmd)
                self.assertEqual(start.call_args.kwargs["pass_fds"], ())
        self.assertEqual(handle.returncode, 1)

    def test_qualifying_native_replay_passes_only_the_read_only_sealed_listing_fd(self):
        record, replay = self.private / "record-relay", self.private / "replay-relay"
        for path in (record, replay):
            path.mkdir(mode=0o700)
            if self.uid != os.getuid():
                os.chown(path, self.uid, -1)
        tape = record / "tape.json"
        tape.touch(mode=0o600)
        if self.uid != os.getuid():
            os.chown(tape, self.uid, -1)
        proof = self.private / "listing-proof.json"
        proof.write_bytes(b"private test fixture")
        proof.chmod(0o400)
        original_stat = os.fstat
        def root_owned(fd):
            original = original_stat(fd)
            return SimpleNamespace(st_uid=0, st_mode=original.st_mode, st_nlink=original.st_nlink, st_size=original.st_size)
        seen = []
        def launch(argv, **kwargs):
            fd, = kwargs["pass_fds"]
            self.assertEqual(str(fd), argv[argv.index("--listing-proof-fd") + 1])
            self.assertNotIn(str(proof), argv)
            self.assertNotIn("--api-key-fd", argv)
            self.assertNotIn("--api-budget-ledger-fd", argv)
            self.assertEqual(fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE, os.O_RDONLY)
            self.assertEqual(os.pread(fd, 64, 0), b"private test fixture")
            seen.append(fd)
            return Mock(pid=1)
        with patch.object(os, "fstat", side_effect=root_owned), patch.object(relay, "relay_fds") as credentials, \
                patch.object(relay.subprocess, "Popen", side_effect=launch), patch.object(relay, "_ready"), \
                patch.object(relay, "_stop"), relay.running_relay(
                    "replay", relay.PILOTS[0], self.private / "workspace", replay, tape, self.uid,
                    self.cpu, 8, "screening", None, workflow_profile=relay.NATIVE_PROFILE, listing_proof=proof):
            with self.assertRaises(OSError):
                original_stat(seen[0])
        credentials.assert_not_called()

    def test_listing_proof_is_rejected_on_record_or_wrong_instance(self):
        with patch.object(relay, "relay_fds") as credentials, patch.object(relay.subprocess, "Popen") as start:
            for mode, instance in (("record", relay.PILOTS[0]), ("replay", relay.PILOTS[1])):
                with self.subTest(mode=mode), self.assertRaisesRegex(relay.RelayProcessError, "invalid_replay_listing_proof"), \
                        relay.running_relay(mode, instance, self.private / "workspace", self.private, self.tape,
                                            self.uid, self.cpu, 8, "screening", self.ledger,
                                            workflow_profile=relay.NATIVE_PROFILE,
                                            listing_proof=self.private.parent / "listing-proof.json"):
                    self.fail("unexpected listing proof handoff")
        credentials.assert_not_called()
        start.assert_not_called()

    def test_native_directory_comparison_brokers_only_two_read_only_original_files(self):
        record, replay = self.private / "record-relay", self.private / "replay-relay"
        for folder in (record, replay):
            folder.mkdir(mode=0o700)
            if self.uid != os.getuid():
                os.chown(folder, self.uid, -1)
        for name in ("tape.json", "tool-results.json", "journal.jsonl"):
            path = record / name
            path.write_bytes(name.encode())
            path.chmod(0o600)
            if self.uid != os.getuid():
                os.chown(path, self.uid, -1)
        seen = []
        def spawn(command, **options):
            seen.extend(options["pass_fds"])
            self.assertEqual(len(seen), 2)
            self.assertIn("--compare-retained-directories", command)
            self.assertNotIn("--api-key-fd", command)
            self.assertNotIn("--api-budget-ledger-fd", command)
            for name, flag, fd in zip(("tool-results.json", "journal.jsonl"), ("--tool-results-fd", "--record-journal-fd"), seen):
                self.assertEqual(command[command.index(flag) + 1], str(fd))
                self.assertEqual(fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE, os.O_RDONLY)
                self.assertEqual(os.pread(fd, 32, 0), name.encode())
            return Mock(pid=1)
        with patch.object(relay, "relay_fds") as credentials, patch.object(relay.subprocess, "Popen", side_effect=spawn), \
                patch.object(relay, "_ready"), patch.object(relay, "_stop"), relay.running_relay(
                    "replay", relay.PILOTS[1], self.private / "workspace", replay, record / "tape.json",
                    self.uid, self.cpu, 8, "screening", None, workflow_profile=relay.NATIVE_PROFILE,
                    compare_retained_directories=True):
            for fd in seen:
                with self.assertRaises(OSError):
                    os.fstat(fd)
        credentials.assert_not_called()
        for mode, profile in (("record", relay.NATIVE_PROFILE), ("replay", None)):
            with self.assertRaisesRegex(relay.RelayProcessError, "invalid_replay_directory_evidence"), \
                    self.run_mode(mode, workflow_profile=profile, compare_retained_directories=True):
                self.fail("unexpected retained output handoff")

    def test_native_profile_adds_one_identical_cli_setting_in_record_and_replay(self):
        for mode in ("record", "replay"):
            with self.subTest(mode=mode):
                if mode == "replay":
                    self.tape.touch(mode=0o600)
                    if self.uid != os.getuid():
                        os.chown(self.tape, self.uid, -1)
                with patch.object(relay, "relay_fds", return_value=nullcontext((81, 82))), \
                        patch.object(relay.subprocess, "Popen") as start, patch.object(relay, "_ready"), \
                        patch.object(relay, "_stop"), self.run_mode(mode, workflow_profile="native-tools-v3"):
                    cmd = start.call_args.args[0]
                    self.assertEqual(cmd.count("--workflow-profile"), 1)
                    self.assertEqual(cmd[cmd.index("--workflow-profile") + 1], "native-tools-v3")
                (self.private / "relay.log").unlink()

    def test_unsupported_relay_profile_is_rejected_before_credential_handoff(self):
        with patch.object(relay, "relay_fds") as key, patch.object(relay.subprocess, "Popen") as start:
            for name in ("foreground-shell-v1", "foreground-shell-v2", "unreviewed"):
                with self.subTest(profile=name), self.assertRaisesRegex(relay.RelayProcessError, "invalid_relay_configuration"):
                    with self.run_mode("record", workflow_profile=name):
                        self.fail("unexpected relay launch")
            key.assert_not_called()
            start.assert_not_called()
        self.assertFalse((self.private / "relay.log").exists())

    def test_ready_authenticates_live_pid_affinity_uid_and_rejects_foreign_identity(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(relay._stop, child)
        os.sched_setaffinity(child.pid, {self.cpu})
        ready = self.private / "ready.json"
        ready.touch(mode=0o600)
        receipt = {"base_url": "http://127.0.0.1:8472/" + "b" * 32 + "/v1", "pid": child.pid,
                   "uid": os.getuid(), "cpu_affinity": [self.cpu],
                   "start_ticks": int(Path(f"/proc/{child.pid}/stat").read_text().rsplit(")", 1)[1].split()[19])}
        ready.write_text(json.dumps(receipt))
        directory = os.open(self.private, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, directory)
        self.assertEqual(relay._ready(directory, child, os.getuid(), self.cpu), receipt["base_url"])
        ready.write_text(json.dumps({**receipt, "start_ticks": 0}))
        with self.assertRaisesRegex(relay.RelayProcessError, "invalid_relay_identity"):
            relay._ready(directory, child, os.getuid(), self.cpu)
