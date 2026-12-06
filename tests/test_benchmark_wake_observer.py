import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_wake_observer as observer


class WakeObserverTests(unittest.TestCase):
    @unittest.skipIf(os.geteuid() == 0, "smoke supervisor runs as an ordinary user")
    def test_local_smoke_supervisor(self):
        try:
            with socket.create_server(("127.0.0.1", 0)):
                pass
        except PermissionError:
            self.skipTest("loopback socket unavailable in this sandbox")
        command = [sys.executable, "-I", observer.__file__, "--smoke-supervisor"]
        result = subprocess.run(command, input=b"G", capture_output=True, check=True, timeout=15)
        row = json.loads(result.stdout)
        self.assertEqual((row["tcp_cycles"], row["pipe_cycles"]), (8, 8))
        self.assertGreater(row["pid"], 1)
        self.assertGreater(row["start_ticks"], 0)
        helpers = row["helpers"]
        self.assertEqual(len(helpers), 8)
        self.assertEqual(len({tuple(identity) for identity in helpers}), len(helpers))
        for pid, ticks in helpers:
            self.assertGreater(pid, 1)
            self.assertNotEqual(pid, row["pid"])
            self.assertGreaterEqual(ticks, row["start_ticks"])

    def test_local_smoke_supervisor_requires_start_gate(self):
        result = subprocess.run([sys.executable, "-I", observer.__file__, "--smoke-supervisor"],
                                input=b"X", capture_output=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")

    def test_project_symbols_and_lifetimes(self):
        line = {"type": "printf", "data":
                "W 55 20 123 19 120 \n    ep_poll_callback+42\n    0xffff001122334455\n"
                "    tcp_data_ready.isra.1+0x20 [mod]\n"}
        kind, row = observer.parse_output(json.dumps(line))
        self.assertEqual(kind, "wake")
        self.assertEqual(row, {"waking_ns": 55, "target_pid": 20, "target_start_ticks": 123,
                               "waker_pid": 19, "waker_start_ticks": 120,
                               "frames": ["ep_poll_callback", None, "tcp_data_ready.isra.1"]})

    def test_control_and_loss_messages(self):
        for data, expected in (("READY\n", ("ready", None)), ("END 12\n", ("end", 12))):
            self.assertEqual(observer.parse_output(json.dumps({"type": "printf", "data": data})), expected)
        for entry in ({"type": "lost_events", "data": {"events": 3}},
                      {"type": "printf", "data": "W 2 0 0 1 1"},
                      {"type": "printf", "data": "unrecognized"}):
            with self.assertRaises(ValueError):
                observer.parse_output(json.dumps(entry))

    def test_supervisor_filter_matches_both_process_lifetimes(self):
        src = observer.program([(30, 67), (40, 68)], 100)
        for pid, ticks in ((30, 67), (40, 68)):
            self.assertIn(f"$parent->tgid == {pid} && $parent->start_boottime / 10000000 == {ticks}", src)
        for bad in ([(30, 67), (30, 68)], [(30, 0), (1, 9)], [(30, 67)]):
            with self.assertRaises(ValueError):
                observer.program(bad, 100)
        self.assertIn("nsecs(monotonic)", src)
        self.assertNotIn("override(", src)

    def test_readiness_requires_disabled_sched_ext(self):
        with patch.object(Path, "read_text", return_value="enabled"):
            with self.assertRaisesRegex(ValueError, "sched_ext_active"):
                observer.scx_generation()

    def test_drain_and_kernel_count_reconciliation(self):
        # Exercise the real pipes, selector, child shutdown and atomic receipts.
        # This subprocess emits a synthetic bpftrace stream without kernel access.
        child = textwrap.dedent("""
            import json, signal
            def send(data):
                print(json.dumps({"type": "printf", "data": data}), flush=True)
            def done(*_):
                send("W 44 20 30 4 5 ep_poll_callback+1")
                send("END " + str(COUNT))
                raise SystemExit(0)
            signal.signal(signal.SIGINT, done)
            send("READY")
            while True:
                signal.pause()
        """)
        spawn, publish = subprocess.Popen, observer.atomic_receipt
        for count in (1, 3):
            with self.subTest(count=count), tempfile.TemporaryDirectory() as tmp:
                def fake_tracer(_args, **kwargs):
                    return spawn([sys.executable, "-c", child.replace("COUNT", str(count))], **kwargs)

                def release_and_stop(directory, name, obj):
                    publish(directory, name, obj)
                    if name == "ready.json":
                        signal.raise_signal(signal.SIGTERM)

                fd = os.open(tmp, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    with patch.object(observer.subprocess, "Popen", fake_tracer), \
                            patch.object(observer, "atomic_receipt", release_and_stop), \
                            patch.object(observer, "supervisor", side_effect=lambda p: (p, 9)), \
                            patch.object(observer, "scx_generation", return_value=1):
                        report = observer.observe(fd, [3, 7], 5)
                finally:
                    os.close(fd)
                self.assertEqual(report["ok"], count == 1)
                self.assertEqual(report["lost_events"], count - 1)
                self.assertEqual(report, json.loads((Path(tmp) / "status.json").read_text()))
                self.assertEqual(json.loads((Path(tmp) / "wakes.jsonl").read_text())["target_pid"], 20)


if __name__ == "__main__":
    unittest.main()
