"""Exercise phase-marker parsing and publication with the real C controller."""
import ctypes
import os
from pathlib import Path
import select
import socket
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
KEY = "a" * 64


def start_ticks(pid):
    return int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19])


class RuntimeProtocolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        output = Path(directory.name) / "protocol.so"
        subprocess.run(["cc", "-Wall", "-Wextra", "-Werror", "-fPIC", "-shared",
                        str(ROOT / "tests/runtime_control_fixture.c"), "-o", str(output)], check=True)
        cls.lib = ctypes.CDLL(str(output))
        cls.lib.marker_phase.argtypes = [ctypes.c_char_p]
        cls.lib.watch_for_test.argtypes = [ctypes.c_uint32, ctypes.c_uint64]
        cls.lib.watch_for_test.restype = None
        cls.lib.runtime_receive.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint]
        cls.lib.runtime_receive.restype = None
        cls.lib.opener_matches.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint64]

    def test_marker_grammar(self):
        begin = f"BEGIN 12 {KEY} 123"
        end = f"END 12 {KEY} 456"
        markers = {"WATCH 12": 0, begin: 0, end: 0, begin + " model": 1,
                   begin + " tool": 2, begin + " continuation": 3}
        malformed = ["WATCH 12 model", begin + " MODEL", begin + " unknown",
                     begin + " model extra", end + " tool", begin + "tool",
                     f"BEGIN 12 123 12 model", f"BEGIN 0 {KEY} 12 tool",
                     f"BEGIN -1 {KEY} 12 tool", f"BEGIN 12 {KEY} {2 ** 64} tool"]
        markers.update((marker, -1) for marker in malformed)
        for marker, expected in markers.items():
            with self.subTest(marker=marker):
                self.assertEqual(self.lib.marker_phase(ctypes.create_string_buffer(marker.encode())), expected)

    def test_phase_opener_uses_kernel_sender_and_process_lifetime(self):
        receiver, sender = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        with receiver, sender:
            try:
                receiver.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
            except PermissionError:
                self.skipTest("sandbox prohibits SO_PASSCRED")
            target = os.getpid()
            target_ticks = start_ticks(target)
            self.lib.watch_for_test(target, target_ticks)
            pid = os.fork()
            if not pid:
                try:
                    receiver.close()
                    sender.send(f"BEGIN {target} {KEY} 1 tool".encode())
                    sender.settimeout(5)
                    sender.recv(1)  # Stay alive while the controller verifies /proc.
                finally:
                    os._exit(0)
            try:
                self.assertTrue(select.select([receiver], [], [], 4)[0])
                ticks = start_ticks(pid)
                self.lib.runtime_receive(-1, receiver.fileno(), os.getuid())
                self.assertTrue(self.lib.opener_matches(2, pid, ticks))

                # The same UID cannot open a window for a child it does not descend from.
                self.lib.watch_for_test(pid, ticks)
                sender.send(f"BEGIN {pid} {KEY} 1 tool".encode())
                self.lib.runtime_receive(-1, receiver.fileno(), os.getuid())
                self.assertEqual(ctypes.c_uint.in_dll(self.lib, "updates").value, 0)
            finally:
                receiver.send(b"x")
                os.waitpid(pid, 0)
