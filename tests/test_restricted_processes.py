"""Process sampling stays inside its tree and cleanup checks sampled lifetimes."""
import importlib.util
import os
from pathlib import Path
import signal
import subprocess
import sys
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/restricted_processes.py"
spec = importlib.util.spec_from_file_location("restricted_processes", SCRIPT)
processes = importlib.util.module_from_spec(spec)
spec.loader.exec_module(processes)

ALLOWED = {"pid", "ppid", "start_ticks", "uid", "euid", "pgrp", "session", "policy", "exe"}


class RestrictedProcessTests(unittest.TestCase):
    def test_metadata_contains_only_identity_and_scheduling_fields(self):
        row = processes.process_metadata(os.getpid())
        self.assertEqual(set(row), ALLOWED)
        self.assertEqual(row["pid"], os.getpid())
        self.assertEqual(row["uid"], os.getuid())
        self.assertEqual(row["euid"], os.geteuid())
        self.assertNotIn("/", row["exe"])
        self.assertGreater(row["start_ticks"], 0)

    def test_invalid_and_missing_root_report_cleanly(self):
        for pid in (0, 1, -1, "5"):
            with self.subTest(pid=pid), self.assertRaises(ValueError):
                processes.snapshot_tree(pid)
        for bound in (0, 257, "4"):
            with self.subTest(bound=bound), self.assertRaises(ValueError):
                processes.snapshot_tree(os.getpid(), bound)
        with patch.object(processes, "process_metadata", side_effect=FileNotFoundError("private text")):
            row = processes.snapshot_tree(99999)
        self.assertFalse(row["complete"])
        self.assertEqual(row["processes"], [])
        self.assertEqual(row["errors"], [{"pid": 99999, "stage": "metadata", "error_class": "FileNotFoundError"}])

    def test_cleanup_rejects_reused_pid_and_excludes_root_by_default(self):
        sample = [{"pid": 100, "start_ticks": 10, "uid": 1000, "euid": 1000},
                  {"pid": 101, "start_ticks": 11, "uid": 1000, "euid": 1000}]
        with patch.object(processes.os, "pidfd_open", return_value=77) as opened, \
             patch.object(processes, "_stat", return_value={"start_ticks": 12}), \
             patch.object(processes, "_uids", return_value=(1000, 1000)), \
             patch.object(processes.signal, "pidfd_send_signal") as sent, \
             patch.object(processes.os, "close") as closed:
            row = processes.cleanup_sampled(sample, 100)
        opened.assert_called_once_with(101)
        sent.assert_not_called()
        closed.assert_called_once_with(77)
        self.assertEqual(row["identity_mismatch"], [{"pid": 101, "start_ticks": 11}])
        self.assertEqual(row["killed"], [])

    def test_cleanup_explicit_root_and_same_identity_use_pidfd(self):
        sample = {"root_pid": 100, "processes": [
            {"pid": 100, "start_ticks": 10, "uid": 1000, "euid": 1000}]}
        with patch.object(processes.os, "pidfd_open", return_value=77), \
             patch.object(processes, "_stat", return_value={"start_ticks": 10}), \
             patch.object(processes, "_uids", return_value=(1000, 1000)), \
             patch.object(processes.signal, "pidfd_send_signal") as sent, \
             patch.object(processes.os, "close"):
            row = processes.cleanup_sampled(sample, 100, include_root=True)
        sent.assert_called_once_with(77, signal.SIGKILL)
        self.assertEqual(row["killed"], [{"pid": 100, "start_ticks": 10}])
        with self.assertRaises(ValueError):
            processes.cleanup_sampled(sample, 200)

    def test_thread_children_are_found_bound_is_reported_and_cleanup_spares_root(self):
        # The grandchild belongs to a nonleader thread's children file, which a
        # /proc/PID/task/PID-only traversal would miss.
        program = (
            "import subprocess,sys,threading,time\n"
            "def child():\n"
            " p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)'])\n"
            " print(p.pid,flush=True)\n"
            " p.wait()\n"
            "threading.Thread(target=child).start()\n"
            "time.sleep(30)\n"
        )
        root = subprocess.Popen([sys.executable, "-c", program], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True, start_new_session=True)
        try:
            child_pid = int(root.stdout.readline().strip())
            row = processes.snapshot_tree(root.pid)
            self.assertTrue(row["complete"], row)
            self.assertEqual({item["pid"] for item in row["processes"]}, {root.pid, child_pid})
            self.assertTrue(all(set(item) == ALLOWED for item in row["processes"]))
            limited = processes.snapshot_tree(root.pid, max_processes=1)
            self.assertEqual(len(limited["processes"]), 1)
            self.assertTrue(limited["truncated"])
            self.assertFalse(limited["complete"])
            cleanup = processes.cleanup_sampled(row, root.pid)
            self.assertEqual([p["pid"] for p in cleanup["killed"]], [child_pid])
            self.assertIsNone(root.poll())
        finally:
            try:
                os.killpg(root.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            root.wait(timeout=3)
            root.stdout.close()


if __name__ == "__main__":
    unittest.main()
