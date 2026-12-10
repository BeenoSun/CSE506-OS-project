"""Exercise the terminal demo's live stream boundaries and counter attribution."""
import copy
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
VIDEO = ROOT / "experiments/followup14_video"
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(VIDEO))

from benchmark_e2e_policy import FROZEN, LOADER_DIGESTS
from monitor import JsonlTail, LiveMonitor, ROSTER, SERVICE_CPUS, workflow_event
from output import ScreenedOutput
from run import durations, screen_agents, validate_trial
from scheduler_feed import SchedulerFeed


class RehearsalEvidenceTests(unittest.TestCase):
    def test_terminal_received_live_kernel_counts_before_the_final_native_exit(self):
        folder = ROOT / "docs/evidence/followup14"
        evidence = json.loads((folder / "terminal-timing.json").read_bytes())
        summary = (folder / "summary.json").read_bytes()
        transcript = (folder / "terminal.txt").read_bytes()
        self.assertEqual(evidence["summary_sha256"], sha256(summary).hexdigest())
        self.assertEqual(evidence["transcript_sha256"], sha256(transcript).hexdigest())
        run = json.loads(summary)
        self.assertEqual(evidence["session_id"], run["session_id"])
        self.assertTrue(run["ok"] and run["scheduler_detached"] and run["process_cleanup"]["ok"])
        lines = transcript.decode("ascii").splitlines()
        arrivals = evidence["arrival_offsets_ns"]
        self.assertEqual(len(arrivals), len(lines))
        self.assertEqual(arrivals, sorted(arrivals))
        progress = [(line, at) for line, at in zip(lines, arrivals, strict=True) if "] active " in line]
        last_exit = max(a["finished_ns"] for a in run["agents"])
        first_start = min(a["started_ns"] for a in run["agents"])
        entry = first_start - round(run["timings"]["initialization_s"] * 1e9)
        command_start = entry - evidence["controller_entry_after_command_ns"]
        for (line, at), sample in zip(progress, run["monitor"]["progress_samples"], strict=True):
            self.assertLessEqual(sample["monotonic_ns"], command_start + at)
            self.assertLess(command_start + at, last_exit)
            self.assertIn(f"RESPONSE_READY {sample['response_ready']}  REQUEST_READY {sample['request_ready']}"
                          f"  normal {sample['normal_admissions']}  preferred {sample['preferred_admissions']}", line)
        self.assertGreater(len(progress), 2)
        self.assertEqual(len(progress), evidence["progress_lines"])
        counters = run["monitor"]["counters"]
        self.assertEqual(counters["enqueues"], counters["normal_admissions"] + counters["preferred_admissions"])
        self.assertEqual(counters["activations"] + counters["response_refreshes"],
                         counters["response_ready"] + counters["request_ready"])
        self.assertEqual(evidence["exit_status"], 0)


class OriginalB3CounterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # This released trace exercises the exact original refined ABI, including
        # refreshes of an existing response epoch and multiple admissions per epoch.
        path = ROOT / "docs/evidence/followup03/trial-3-refined/scheduler.jsonl"
        with path.open() as stream:
            cls.rows = [json.loads(line) for line in stream]
        by_type = {r["type"]: r for r in cls.rows}
        cls.arm = dict(source_commit=FROZEN, loader_sha256=next(iter(LOADER_DIGESTS)),
                       attached=by_type["attached"], detached=by_type["detached"],
                       final_stats=by_type["stats"]["stats"], policy_accounting=by_type["policy_accounting"],
                       cleanup_ok=True)

    def test_live_counts_from_original_trace_match_frozen_terminal_counters(self):
        feed = SchedulerFeed()
        self.assertIsNone(feed.snapshot()["normal_admissions"])
        self.assertIsNone(feed.snapshot()["preferred_admissions"])
        cases = set()
        for row in self.rows:
            event = feed.consume(row)
            if event is not None:
                self.assertEqual(set(event), {"kind", "readiness", "pid", "start_ticks", "window_id"})
                cases.add((event["kind"], event["readiness"]))
                self.assertEqual((event["pid"], event["start_ticks"], event["window_id"]),
                                 (row["pid"], row["start_ticks"], row["window_id"]))
        self.assertIn(("activate", "RESPONSE_READY"), cases)
        self.assertIn(("activate", "REQUEST_READY"), cases)
        observed = feed.finish(self.arm)
        self.assertIs(observed["reconciled"], True)
        self.assertEqual((observed["activations"], observed["response_refreshes"]), (20, 219))
        self.assertEqual((observed["response_ready"], observed["request_ready"]), (230, 9))
        self.assertEqual((observed["normal_admissions"], observed["preferred_admissions"]), (18664, 1011))
        self.assertEqual((observed["response_admissions"], observed["request_admissions"]), (762, 249))

    def test_missing_admission_row_fails_even_when_the_kernel_counters_reconcile(self):
        feed = SchedulerFeed()
        dropped = False
        for row in self.rows:
            if row.get("kind") == "admit" and not dropped:
                dropped = True
                continue
            feed.consume(row)
        self.assertTrue(dropped)
        with self.assertRaises(ValueError):
            feed.finish(self.arm)

    def test_live_snapshot_uses_admissions_even_when_dispatch_counts_differ(self):
        feed = SchedulerFeed()
        for row in self.rows:
            if row["type"] == "stats":
                observed = copy.deepcopy(row)
                observed["stats"].update(normal_enqueue=7, policy_admissions=11,
                                         normal_dispatch=9999, boost_dispatch=8500, enqueue=19)
                feed.consume(observed)
                break
            feed.consume(row)
        current = feed.snapshot()
        self.assertEqual((current["normal_admissions"], current["preferred_admissions"]), (7, 11))

    def test_close_timestamps_do_not_associate_an_activation_with_a_different_process(self):
        for field in ("start_ticks", "window_id"):
            with self.subTest(field=field):
                feed = SchedulerFeed()
                for row in self.rows:
                    if row.get("kind") == "activate":
                        wrong = dict(row, **{field: row[field] + 1_000_000})
                        try:
                            evidence = feed.consume(wrong)
                        except ValueError:
                            break
                        self.assertIsNone(evidence)
                        break
                    feed.consume(row)
                else:
                    self.fail("fixture lacks an activation")

    def test_mismatched_final_receipt_cannot_pass(self):
        feed = SchedulerFeed()
        for row in self.rows:
            feed.consume(row)
        for section, key in (("policy_accounting", "traced_admissions"), ("final_stats", "normal_enqueue")):
            with self.subTest(section=section, key=key):
                wrong = copy.deepcopy(self.arm)
                wrong[section][key] += 1
                with self.assertRaises(ValueError):
                    feed.finish(wrong)


class IncrementalJournalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.path = self.directory / "events.jsonl"

    def open_tail(self, **options):
        tail = JsonlTail(self.path, os.geteuid(), **options)
        self.addCleanup(tail.close)
        return tail

    def append(self, data):
        with self.path.open("ab") as stream:
            stream.write(data)

    def test_waits_for_newline_and_emits_each_complete_row_once(self):
        tail = self.open_tail()
        self.assertEqual(list(tail.read()), [])
        self.path.touch(mode=0o600)
        self.append(b'{"n":1}\n{"n"')
        self.assertEqual(list(tail.read()), [{"n": 1}])
        self.assertEqual(list(tail.read()), [])
        self.append(b':2}\n{"n":3}\n')
        self.assertEqual(list(tail.read()), [{"n": 2}, {"n": 3}])
        self.assertEqual(list(tail.read()), [])
        tail.finish()

    def test_incomplete_final_record_and_oversized_record_fail(self):
        self.path.touch(mode=0o600)
        tail = self.open_tail(max_line=100)
        self.append(b'{"n":')
        self.assertEqual(list(tail.read()), [])
        with self.assertRaises(ValueError):
            tail.finish()
        self.append(b'"' + b'x' * 160 + b'"}\n')
        with self.assertRaises(ValueError):
            list(tail.read())

    def test_malformed_data_fails_without_copying_the_private_contents(self):
        self.path.touch(mode=0o600)
        secret = "PRIVATE_MODEL_RESPONSE"
        self.append(('{notjson' + secret + '}\n').encode())
        tail = self.open_tail()
        with self.assertRaises(ValueError) as caught:
            list(tail.read())
        self.assertNotIn(secret, str(caught.exception))

    def test_renamed_private_journal_keeps_its_original_inode(self):
        self.path.touch(mode=0o600)
        self.append(b'{"n":1}\n{"n":')
        tail = self.open_tail()
        self.assertEqual(list(tail.read()), [{"n": 1}])
        retained = self.path.rename(self.directory / "graded-journal")
        with retained.open("ab") as stream:
            stream.write(b'2}\n')
        self.path.write_bytes(b'{"n":100}\n')
        self.assertEqual(list(tail.read()), [{"n": 2}])
        tail.finish()

    def test_symlink_cannot_redirect_a_privileged_reader(self):
        target = self.directory / "other"
        target.touch(mode=0o600)
        target.write_bytes(b'{"private":"not a trial log"}\n')
        self.path.symlink_to(target)
        with self.assertRaises((ValueError, OSError)):
            tail = self.open_tail()
            list(tail.read())


class ScreenedWorkflowTests(unittest.TestCase):
    def test_only_a_fixed_model_label_is_projected_from_an_authenticated_hook(self):
        path = ROOT / "docs/evidence/followup03/trial-3-refined/agents/1/hooks.jsonl"
        with path.open() as stream:
            row = next(r for r in map(json.loads, stream) if r["event"] == "PreModelRequest")
        target = row["nearest_codex_ancestor"]
        row["tool_input"] = {"command": "PRIVATE_SHELL_COMMAND\n\x1b[31m"}
        label = workflow_event("hooks", row, target["pid"], row["uid"], birth=target["start_ticks"])
        self.assertEqual(label, "model request initiated")
        with self.assertRaises(ValueError):
            workflow_event("hooks", row, target["pid"], row["uid"], birth=target["start_ticks"] + 1)

    def test_native_start_and_completion_come_from_cli_items(self):
        for kind, name in (("command_execution", "shell"), ("file_change", "patch")):
            for event, label in (("item.started", "started"), ("item.completed", "completed")):
                row = {"event": event, "kind": kind, "ts_ns": 70, "item_id": "item_1",
                       "native_cpu": {"root_pid": 42, "root_start_ticks": 23, "sample_ns": 71},
                       "command": "PRIVATE_COMMAND", "output": "PRIVATE_OUTPUT"}
                if event == "item.completed":
                    row.update(status="completed", exit_code=0)
                with self.subTest(kind=kind, event=event):
                    self.assertEqual(workflow_event("tools", row, 42, 1000, birth=23),
                                     "local " + name + " " + label)
                    with self.assertRaises(ValueError):
                        workflow_event("tools", row, 42, 1000, birth=22)

    def test_full_terminal_pipe_does_not_block_the_transcript(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "transcript"
            reader, writer = os.pipe()
            try:
                os.set_blocking(writer, False)
                with self.assertRaises(BlockingIOError):
                    while True:
                        os.write(writer, b"x" * 4096)
                os.set_blocking(writer, True)
                with ScreenedOutput(path, terminal_fd=writer) as output:
                    with self.assertRaises(ValueError):
                        output.say("unexpected native text\n\x1b[31m")
                    output.say("native process exited")
                    # Closing must be able to finish while the terminal remains
                    # unread. Release the pipe in finally even on regression.
                    closer = threading.Thread(target=output.close)
                    closer.start()
                    closer.join(timeout=3)
                    self.assertFalse(closer.is_alive())
                    self.assertIn("native process exited", path.read_text())
                    self.assertNotIn("unexpected native text", path.read_text())
            finally:
                os.close(reader)
                os.close(writer)

    def test_native_pidfd_exit_is_pending_and_frequent_events_are_rate_limited(self):
        roster = sorted(ROSTER)
        task = roster[0]
        lines = []
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            active = {name: base / name for name in roster}
            active[task].mkdir(mode=0o700)
            start_ns = time.monotonic_ns()
            demo = LiveMonitor(base, roster, active, os.getuid(), SERVICE_CPUS, lines.append, start_ns=start_ns)
            for family in demo.tools.values():
                for tail in family.values():
                    self.addCleanup(tail.close)
            with subprocess.Popen(["/bin/cat"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL) as proc:
                try:
                    birth = int(Path(f"/proc/{proc.pid}/stat").read_bytes().rsplit(b")", 1)[1].split()[19])
                    demo.launched(task, proc.pid, start_ns)
                    demo._register()
                    demo._announce_launches()
                    self.assertEqual(lines, [])
                    demo.feed.consume(dict(type="runtime_marker", action="WATCH", result="OK",
                                           target_pid=proc.pid, sender_uid=0, start_ticks=birth))
                    demo._announce_launches()
                    self.assertIn(f"{task}  PID {proc.pid}", lines[-1])
                    record = {"event": "item.completed", "kind": "command_execution", "status": "completed",
                              "native_cpu": {"root_pid": proc.pid, "root_start_ticks": birth}}
                    path = active[task] / "native-tools.jsonl"
                    path.touch(mode=0o600)
                    path.write_text((json.dumps(record) + "\n") * 30)
                    demo._workflow()
                    demo._workflow()
                    self.assertEqual(demo.participants[task]["tool_completions"], 30)
                    self.assertEqual(sum("local shell completed" in line for line in lines), 1)
                    with patch("monitor.time.monotonic_ns", return_value=start_ns + 5_000_000_000):
                        demo._progress()
                        demo._progress()
                    self.assertEqual(len(demo.samples), 1)
                    self.assertEqual((demo.samples[0]["active"], demo.samples[0]["native_exited"]), (1, 0))
                    demo._exits()
                    self.assertFalse(any("native process exited" in line for line in lines))
                    proc.stdin.close()
                    proc.wait(timeout=5)
                    demo._exits()
                    self.assertEqual(sum("native process exited" in line for line in lines), 1)
                    self.assertIn("checks pending", lines[-1])
                finally:
                    if proc.poll() is None:
                        proc.terminate()
                    for fd in demo.pidfds:
                        os.close(fd)

    def test_interrupt_stops_registered_session_and_checks_kernel_exit(self):
        # Exercise the subreaper in a dedicated process like the real launcher.
        # The stand-in has its own session and blocks waiting on an ordinary pipe.
        source = """
import os, signal, subprocess, sys
sys.path[:0] = sys.argv[1:]
from phases import TrialPhases
initial = signal.getsignal(signal.SIGINT)
with TrialPhases(None, None) as phases:
    child = subprocess.Popen(["/bin/cat"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                             start_new_session=True)
    try:
        phases.track("agent", child.pid)
        os.kill(os.getpid(), signal.SIGINT)
        assert phases.interrupted
        assert child.wait(timeout=3) == -signal.SIGTERM
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
        child.stdin.close()
assert signal.getsignal(signal.SIGINT) == initial
assert phases.cleanup["ok"] and not phases.cleanup["remaining_children"]
assert phases.cleanup["tracked"] == phases.cleanup["exited"] == {"agent": 1}
"""
        result = subprocess.run([sys.executable, "-I", "-B", "-c", source, str(VIDEO), str(ROOT / "scripts")],
                                capture_output=True, text=True, timeout=8)
        self.assertEqual(result.returncode, 0, result.stderr)


class NativeResultTests(unittest.TestCase):
    def test_exit_and_missing_grade_do_not_establish_replay_acceptance(self):
        roster = sorted(ROSTER)
        agent = dict(instance_id=roster[0], pid=24, returncode=0, started_ns=1, finished_ns=1_500_000_001,
                     output="PRIVATE_TOOL_OUTPUT")
        failed = {"instance_id": "PRIVATE_EXTERNAL_TASK\n", "reason": "PRIVATE_FAILURE"}
        raw = dict(agents=[agent, failed])
        rows = screen_agents(raw, roster)
        self.assertEqual((rows[0]["duration_s"], rows[0]["pid"]), (1.5, 24))
        self.assertFalse(rows[0]["replay_verified"])
        self.assertIsNone(rows[0]["outbound_requests"])
        self.assertEqual(rows[0]["patch"], "unavailable")
        self.assertIsNone(rows[1]["duration_s"])
        self.assertNotIn("PRIVATE_", json.dumps(rows))

        agent.update(ok=True, replay_ok=True, fixed_trajectory=True, grade="accepted", grade_ok=True,
                     matching_patch=True, model_requests=6, matching_exit_codes=4, matching_patch_actions=1,
                     replay_outbound_requests=0,
                     relay=dict(journal_status="complete", divergence_count=0, outbound_post_attempts=0))
        ok = screen_agents(raw, roster)[0]
        self.assertEqual((ok["replay_verified"], ok["patch"], ok["outbound_requests"]), (True, "accepted", 0))
        agent["relay"]["outbound_post_attempts"] = 1
        self.assertIsNone(screen_agents(raw, roster)[0]["outbound_requests"])
        agent["relay"]["journal_status"] = "incomplete"
        self.assertFalse(screen_agents(raw, roster)[0]["replay_verified"])

    def test_original_trial_evidence_alone_cannot_certify_a_fixed_trajectory_rehearsal(self):
        from followup09 import campaign

        revised, heavy = campaign.load_sources()
        base = campaign.new_campaign(revised, heavy, "ab" * 32)
        base["fixed_trajectory"] = True
        original = next(row for row in revised["trials"] if row["ok"] and row["policy"] == "B3"
                        and row["composition"] == "mixed" and row["contention"] == "high")
        # The moderate 10/40 duty cycle was called high in the original study.
        trial = dict(original, contention="moderate")
        digest = original["policy_evidence"]["loader_sha256"]
        self.assertFalse(validate_trial(trial, base, digest))
        self.assertFalse(validate_trial(trial, base, "0" * 64))

    def test_wall_time_decomposition_uses_overlapping_native_lifetimes_once(self):
        second = 1_000_000_000
        spans = [(3, 8), (4, 9), (5, 8), (4, 7), (5, 7)]
        rows = [dict(started_ns=s * second, finished_ns=e * second, duration_s=e-s) for s, e in spans]
        phases = SimpleNamespace(first_collect_ns=11 * second, verify_ns=second, cleanup_ns=second // 2)
        times = durations(rows, phases, 16 * second, second // 2, second // 2, second)
        self.assertEqual(times, dict(initialization_s=2, workload_s=6, verification_s=1.5, cleanup_s=3,
                                     other_controller_s=2.5, total_s=15))
        self.assertEqual(durations([], phases, 16 * second, 0, 0, second), {"total_s": 15})
