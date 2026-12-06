"""Exercise phase-marker parsing and publication with the real C controller."""
from contextlib import contextmanager
import ctypes
import os
from pathlib import Path
import select
import socket
import subprocess
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
KEY = "a" * 64
WINDOW_FD, GATE_FD, EPOCH_FD = 41, 42, 43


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
        cls.lib.runtime_receive_policy.argtypes = [ctypes.c_int] * 4 + [ctypes.c_uint]
        cls.lib.runtime_receive_policy.restype = None
        cls.lib.opener_matches.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint64]
        cls.lib.policy_generation.restype = ctypes.c_uint64
        cls.lib.trace_generation.restype = cls.lib.last_epoch.restype = ctypes.c_uint64
        cls.lib.epoch_published_ns.argtypes = [ctypes.c_uint64]
        cls.lib.epoch_published_ns.restype = ctypes.c_uint64
        cls.lib.cold_epoch_for.argtypes = [ctypes.c_uint64, ctypes.c_uint32, ctypes.c_uint64,
                                          ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint64]
        cls.lib.fail_next.argtypes = [ctypes.c_int, ctypes.c_int]
        cls.lib.fail_next.restype = None
        cls.lib.map_calls.restype = ctypes.c_char_p
        cls.lib.arm_for_reaping.argtypes = [ctypes.c_int]
        cls.lib.arm_for_reaping.restype = None
        cls.lib.runtime_policy_reap.argtypes = [ctypes.c_int, ctypes.c_int]
        cls.lib.runtime_policy_reap.restype = None

    @contextmanager
    def policy_peer(self, register=True):
        """One live descendant sends all markers and relays the real controller replies."""
        target = os.getpid()
        if register:
            self.lib.watch_for_test(target, start_ticks(target))
        parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        with parent, child, socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as receiver:
            try:
                receiver.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
                receiver.bind(b"")  # Linux assigns a fresh abstract address.
            except PermissionError:
                self.skipTest("sandbox prohibits credentialed Unix datagrams")
            address = receiver.getsockname()
            pid = os.fork()
            if pid == 0:
                try:
                    parent.close()
                    receiver.close()
                    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sender:
                        sender.bind(b"")
                        sender.settimeout(5)
                        child.settimeout(5)
                        while message := child.recv(256):
                            sender.sendto(message, address)
                            child.send(sender.recv(256))
                finally:
                    os._exit(0)
            child.close()
            parent.settimeout(4)

            def exchange(action, key, stamp, tag="", policy_fd=GATE_FD):
                marker = f"{action} {target} {key} {stamp}" + (f" {tag}" if tag else "")
                parent.send(marker.encode())
                self.assertTrue(select.select([receiver], [], [], 4)[0])
                epochs = EPOCH_FD if policy_fd >= 0 else -1
                self.lib.runtime_receive_policy(WINDOW_FD, policy_fd, epochs, receiver.fileno(), os.getuid())
                return parent.recv(256).decode()

            exchange.sender_pid = pid
            try:
                yield exchange
            finally:
                try:
                    parent.send(b"")
                finally:
                    os.waitpid(pid, 0)

    def test_marker_grammar(self):
        begin = f"BEGIN 12 {KEY} 123"
        end = f"END 12 {KEY} 456"
        markers = {"WATCH 12": 0, begin: 0, end: 0, begin + " model": 1,
                   begin + " tool": 2, begin + " continuation": 3}
        policy = f"POLICY 12 {KEY} 789"
        for index, tag in enumerate(("pre_model", "pre_tool", "model_ok", "tool_ok", "abandon", "stop"), 1):
            markers[f"{policy} {tag}"] = index
        malformed = ["WATCH 12 model", begin + " MODEL", begin + " unknown",
                     begin + " model extra", end + " tool", begin + "tool",
                     f"BEGIN 12 123 12 model", f"BEGIN 0 {KEY} 12 tool",
                     f"BEGIN -1 {KEY} 12 tool", f"BEGIN 12 {KEY} {2 ** 64} tool",
                     policy, policy + " model", policy + " stop extra", policy + " PRE_MODEL"]
        markers.update((marker, -1) for marker in malformed)
        for marker, expected in markers.items():
            with self.subTest(marker=marker):
                self.assertEqual(self.lib.marker_phase(ctypes.create_string_buffer(marker.encode())), expected)

    def test_pidfd_reaps_epoch_window_and_registration_only_after_exit(self):
        with subprocess.Popen(["cat"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL) as target:
            self.lib.watch_for_test(target.pid, start_ticks(target.pid))
            pidfd = os.pidfd_open(target.pid)
            self.lib.arm_for_reaping(pidfd)
            try:
                self.lib.runtime_policy_reap(WINDOW_FD, GATE_FD)
                self.assertEqual(self.lib.registered_pid(), target.pid)
                self.assertEqual(self.lib.policy_generation(), 1)
                self.assertEqual(ctypes.c_uint.in_dll(self.lib, "window_deletes").value, 0)
                target.stdin.close()
                self.assertEqual(target.wait(timeout=4), 0)
                self.lib.runtime_policy_reap(WINDOW_FD, GATE_FD)
                self.assertEqual(self.lib.registered_pid(), 0)
                self.assertEqual(self.lib.policy_generation(), 0)
                self.assertEqual(self.lib.last_epoch(), 1)
                self.assertEqual(self.lib.trace_generation(), 0)
                self.assertEqual(ctypes.c_uint.in_dll(self.lib, "window_deletes").value, 1)
                with self.assertRaises(OSError):
                    os.fstat(pidfd)
            finally:
                if target.poll() is None:
                    target.terminate()
                if self.lib.registered_pid() == target.pid:
                    os.close(pidfd)

    def test_policy_epochs_follow_authenticated_phase_handoffs(self):
        model_key, tool_key, phase_key = KEY, "b" * 64, "c" * 64
        with self.policy_peer() as exchange:
            def accepted(*fields):
                reply = exchange(*fields)
                self.assertTrue(reply.startswith("OK"), reply)
                return reply

            self.assertEqual(self.lib.policy_generation(), 0)
            pre_model = time.monotonic_ns()
            accepted("POLICY", model_key, pre_model, "pre_model")
            self.assertEqual(self.lib.policy_generation(), 0)
            begin = accepted("BEGIN", phase_key, pre_model, "model")
            first_generation, model_published = map(int, begin.split()[1:3])
            self.assertGreater(model_published, 0)
            self.assertEqual(self.lib.epoch_published_ns(first_generation), model_published)
            self.assertEqual(self.lib.map_calls(), b"EGW")
            self.assertEqual(self.lib.policy_generation(), first_generation)
            sender = exchange.sender_pid
            target = os.getpid()
            target_ticks, sender_ticks = start_ticks(target), start_ticks(sender)
            def cold(generation, candidate):
                return self.lib.cold_epoch_for(generation, target, target_ticks, candidate, sender, sender_ticks)
            self.assertTrue(cold(first_generation, 1))

            post_model = time.monotonic_ns()
            accepted("POLICY", model_key, post_model, "model_ok")
            accepted("END", phase_key, post_model)
            self.assertEqual(self.lib.policy_generation(), first_generation)
            self.assertEqual(ctypes.c_uint.in_dll(self.lib, "policy_updates").value, 1)

            pre_tool = time.monotonic_ns()
            accepted("POLICY", tool_key, pre_tool, "pre_tool")
            self.assertEqual(self.lib.policy_generation(), 0)
            accepted("BEGIN", phase_key, pre_tool, "tool")
            self.assertEqual(self.lib.policy_generation(), 0)

            post_tool = time.monotonic_ns()
            accepted("POLICY", tool_key, post_tool, "tool_ok")
            accepted("END", phase_key, post_tool)
            begin = accepted("BEGIN", phase_key, post_tool, "continuation")
            continuation, tool_published = map(int, begin.split()[1:3])
            self.assertGreater(tool_published, model_published)
            self.assertEqual(self.lib.epoch_published_ns(continuation), tool_published)
            self.assertGreater(continuation, first_generation)
            self.assertEqual(self.lib.policy_generation(), continuation)
            self.assertTrue(cold(continuation, 2))
            self.assertTrue(cold(first_generation, 1))

            next_pre = time.monotonic_ns()
            accepted("POLICY", model_key, next_pre, "pre_model")
            self.assertEqual(self.lib.policy_generation(), 0)
            accepted("END", phase_key, next_pre)
            begin = accepted("BEGIN", phase_key, next_pre, "model")
            self.assertEqual(self.lib.policy_generation(), int(begin.split()[1]))
            self.assertGreater(self.lib.policy_generation(), continuation)
            accepted("POLICY", model_key, time.monotonic_ns(), "stop")
            self.assertEqual(self.lib.policy_generation(), 0)
            self.assertTrue(cold(first_generation, 1))
            self.assertTrue(cold(continuation, 2))
            self.assertEqual(ctypes.c_uint.in_dll(self.lib, "invalid_epoch_edits").value, 0)
            self.assertEqual(self.lib.epoch_published_ns(first_generation), model_published)
            self.assertEqual(self.lib.epoch_published_ns(continuation), tool_published)

    def test_publication_faults_leave_only_unpublished_slots(self):
        for failed_map, expected_calls, slot_count in (
                (EPOCH_FD, b"E", 0), (GATE_FD, b"EG", 1), (WINDOW_FD, b"EGWg", 1)):
            with self.subTest(failed_map=failed_map), self.policy_peer() as exchange:
                stamp = time.monotonic_ns()
                self.assertTrue(exchange("POLICY", KEY, stamp, "pre_model").startswith("OK"))
                self.lib.fail_next(failed_map, -1)
                self.assertTrue(exchange("BEGIN", KEY, stamp, "model").startswith("ERR"))
                self.assertEqual(self.lib.map_calls(), expected_calls)
                self.assertEqual(self.lib.policy_generation(), 0)
                self.assertEqual(self.lib.trace_generation(), 0)
                self.assertEqual(ctypes.c_uint.in_dll(self.lib, "epoch_count").value, slot_count)
                orphan = self.lib.last_epoch()
                self.assertTrue(exchange("BEGIN", KEY, stamp, "model").startswith("OK"))
                self.assertGreater(self.lib.policy_generation(), orphan)
                self.assertEqual(ctypes.c_uint.in_dll(self.lib, "epoch_count").value, slot_count + 1)
                self.assertEqual(ctypes.c_uint.in_dll(self.lib, "invalid_epoch_edits").value, 0)

    def test_failed_gate_rollback_is_cold_and_recoverable(self):
        with self.policy_peer() as exchange:
            stamp = time.monotonic_ns()
            self.assertTrue(exchange("POLICY", KEY, stamp, "pre_model").startswith("OK"))
            self.lib.fail_next(WINDOW_FD, GATE_FD)
            self.assertTrue(exchange("BEGIN", KEY, stamp, "model").startswith("ERR"))
            self.assertEqual(self.lib.map_calls(), b"EGWg")
            self.assertEqual(self.lib.trace_generation(), 0)
            orphan = self.lib.last_epoch()
            self.assertGreater(orphan, 0)
            self.assertEqual(self.lib.policy_generation(), orphan)
            sender = exchange.sender_pid
            self.assertTrue(self.lib.cold_epoch_for(orphan, os.getpid(), start_ticks(os.getpid()),
                                                    1, sender, start_ticks(sender)))
            self.assertTrue(exchange("BEGIN", KEY, stamp, "model").startswith("OK"))
            replacement = self.lib.policy_generation()
            self.assertGreater(replacement, orphan)
            self.assertEqual(self.lib.trace_generation(), replacement)
            self.assertEqual(self.lib.map_calls(), b"EGWggEGW")
            self.assertTrue(exchange("POLICY", KEY, time.monotonic_ns(), "abandon").startswith("OK"))
            self.assertEqual(self.lib.policy_generation(), 0)
            self.assertEqual(self.lib.last_epoch(), replacement)
            self.assertEqual(ctypes.c_uint.in_dll(self.lib, "invalid_epoch_edits").value, 0)

    def test_policy_rejects_replays_and_clears_unmatched_outcomes(self):
        with self.policy_peer() as exchange:
            ticks = time.monotonic_ns()
            self.assertTrue(exchange("POLICY", KEY, ticks, "pre_model", policy_fd=-1).startswith("ERR"))
            self.assertTrue(exchange("POLICY", KEY, ticks, "pre_model").startswith("OK"))
            self.assertTrue(exchange("BEGIN", KEY, ticks, "model").startswith("OK"))
            generation = self.lib.policy_generation()
            self.assertGreater(generation, 0)
            for stale in (ticks, ticks - 1):
                self.assertTrue(exchange("POLICY", KEY, stale, "pre_tool").startswith("ERR"))
                self.assertEqual(self.lib.policy_generation(), generation)
            reply = exchange("POLICY", "d" * 64, time.monotonic_ns(), "model_ok")
            self.assertTrue(reply.startswith("ERR"), reply)
            self.assertEqual(self.lib.policy_generation(), 0)

    def test_policy_abandon_requires_a_fresh_matching_opener_to_rearm(self):
        with self.policy_peer() as first, self.policy_peer(register=False) as second:
            stamp = time.monotonic_ns()
            self.assertTrue(first("POLICY", KEY, stamp, "pre_model").startswith("OK"))
            # An authenticated sibling cannot install the first sender's pending generation.
            second("BEGIN", KEY, stamp, "model")
            self.assertEqual(self.lib.policy_generation(), 0)
            self.assertTrue(first("POLICY", KEY, time.monotonic_ns(), "abandon").startswith("OK"))
            self.assertEqual(self.lib.policy_generation(), 0)
        with self.policy_peer() as exchange:
            stamp = time.monotonic_ns()
            self.assertTrue(exchange("POLICY", KEY, stamp, "pre_model").startswith("OK"))
            self.assertTrue(exchange("BEGIN", KEY, stamp, "model").startswith("OK"))
            self.assertGreater(self.lib.policy_generation(), 0)
            self.assertTrue(exchange("POLICY", KEY, time.monotonic_ns(), "abandon").startswith("OK"))
            self.assertEqual(self.lib.policy_generation(), 0)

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
                self.lib.runtime_receive(WINDOW_FD, receiver.fileno(), os.getuid())
                self.assertTrue(self.lib.opener_matches(2, pid, ticks))

                # The same UID cannot open a window for a child it does not descend from.
                self.lib.watch_for_test(pid, ticks)
                sender.send(f"BEGIN {pid} {KEY} 1 tool".encode())
                self.lib.runtime_receive(WINDOW_FD, receiver.fileno(), os.getuid())
                self.assertEqual(ctypes.c_uint.in_dll(self.lib, "updates").value, 0)
            finally:
                receiver.send(b"x")
                os.waitpid(pid, 0)
