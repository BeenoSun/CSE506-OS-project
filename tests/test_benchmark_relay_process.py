"""Exercise the benchmark relay supervisor with synthetic descriptors and a local child."""
from contextlib import contextmanager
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

    def run_mode(self, mode):
        return relay.running_relay(mode, "astropy__astropy-7746", self.private / "checkout",
                                   self.private, self.tape, self.uid, self.cpu, 8, "feasibility", self.ledger)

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
                self.assertNotIn("--api-key-fd", cmd)
                self.assertNotIn("--api-budget-ledger-fd", cmd)
                self.assertEqual(start.call_args.kwargs["pass_fds"], ())
        self.assertEqual(handle.returncode, 1)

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
