"""Exercise the real process and pipe boundaries of the FU13 measurement variant."""
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import textwrap
import tomllib
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
VARIANT = ROOT / "experiments/followup13_isolated"
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(VARIANT))
import benchmark_e2e_policy
import benchmark_native_session
import client_overlay
import isolated_account
import restricted_hook as hooks
import scheduler_hook


class LifecycleGateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        root = Path(tmp.name)
        cls.gate = root / "isolated-hook-gate"
        subprocess.run(["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
                        str(VARIANT / "gate.c"), "-o", str(cls.gate)], check=True)
        cls.guard = root / "guard.py"
        cls.guard.write_text(textwrap.dedent("""
            import hashlib, json, os, sys, time
            from pathlib import Path
            _, flag, event, directory, profile = sys.argv
            assert flag == "--hook" and profile == "native-tools-v3"
            raw = sys.stdin.buffer.read()
            data = dict(pid=os.getpid(), parent=os.getppid(), end=time.monotonic_ns(),
                        stdout=os.readlink("/proc/self/fd/1"), stderr=os.readlink("/proc/self/fd/2"),
                        digest=hashlib.sha256(raw).hexdigest())
            Path(directory, "guard.json").write_text(json.dumps(data))
            print("private experiment output", file=sys.stderr)
            if event == "PreToolUse":
                print(json.dumps({"hookSpecificOutput": {"hookEventName": event,
                                 "permissionDecision": "deny"}}))
            elif event == "Stop":
                sys.exit(1)
        """))
        cls.scheduler = root / "scheduler.py"
        cls.scheduler.write_text(textwrap.dedent("""
            import fcntl, hashlib, json, os, sys, time
            from pathlib import Path
            _, event, directory, verdict = sys.argv
            run = Path(directory)
            guard = json.loads((run / "guard.json").read_bytes())
            try:
                os.waitpid(guard["pid"], os.WNOHANG)
            except ChildProcessError:
                reaped = True
            else:
                reaped = False
            with (run / "isolated-hook.lock").open() as independent:
                try:
                    fcntl.flock(independent, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    lock_held = True
                else:
                    lock_held = False
            birth = int(Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()[19])
            data = dict(pid=os.getpid(), parent=os.getppid(), birth=birth, event=event, verdict=verdict,
                        start=time.monotonic_ns(), stdout=os.readlink("/proc/self/fd/1"),
                        stderr=os.readlink("/proc/self/fd/2"), reaped=reaped, lock_held=lock_held,
                        digest=hashlib.sha256(sys.stdin.buffer.read()).hexdigest())
            (run / "scheduler.json").write_text(json.dumps(data))
            sys.exit(int(verdict == "failed"))
        """))

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.run_dir = Path(temp.name)

    def invoke(self, event, payload):
        command = shlex.join(map(str, [self.gate, event, self.run_dir, self.guard, self.scheduler]))
        with subprocess.Popen(["/bin/sh", "-c", "exec " + command], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            self.stdout_pipe = os.readlink(f"/proc/self/fd/{proc.stdout.fileno()}")
            self.stderr_pipe = os.readlink(f"/proc/self/fd/{proc.stderr.fileno()}")
            stdout, stderr = proc.communicate(payload, timeout=5)
        self.assertEqual(stderr, b"")
        return proc.pid, proc.returncode, stdout

    def test_native_output_pipes_and_pid_survive_until_scheduler_exit(self):
        payload = json.dumps({"tool_response": "z" * 75000}, indent=2).encode() + b"\n"
        pid, status, stdout = self.invoke("PostToolUse", payload)
        self.assertEqual((status, stdout), (0, b""))
        guard = json.loads((self.run_dir / "guard.json").read_bytes())
        scheduler = json.loads((self.run_dir / "scheduler.json").read_bytes())
        self.assertEqual((scheduler["pid"], scheduler["parent"]), (pid, os.getpid()))
        self.assertEqual((scheduler["stdout"], scheduler["stderr"]), (self.stdout_pipe, self.stderr_pipe))
        self.assertNotEqual(guard["stdout"], self.stdout_pipe)
        self.assertNotEqual(guard["stderr"], self.stderr_pipe)
        self.assertEqual(guard["parent"], pid)
        self.assertTrue(scheduler["lock_held"])
        self.assertTrue(scheduler["reaped"])
        self.assertEqual((scheduler["event"], scheduler["verdict"]), ("PostToolUse", "accepted"))
        self.assertEqual(guard["digest"], hashlib.sha256(payload).hexdigest())
        self.assertEqual(scheduler["digest"], guard["digest"])

        witness = self.run_dir / f"isolated-gate-{pid}.bin"
        version, main, parent, child, joined, executed, cpu_ns, birth = struct.unpack("<8Q", witness.read_bytes())
        self.assertEqual((version, main, parent, child, birth),
                         (1, pid, os.getpid(), guard["pid"], scheduler["birth"]))
        self.assertLessEqual(guard["end"], joined)
        self.assertLessEqual(joined, executed)
        self.assertLessEqual(executed, scheduler["start"])
        self.assertGreater(cpu_ns, 0)
        self.assertEqual(witness.stat().st_mode & 0o777, 0o600)
        with (self.run_dir / "isolated-hook.lock").open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_guard_denial_propagates_unchanged(self):
        _, status, stdout = self.invoke("PreToolUse", b"{}")
        self.assertEqual(status, 0)
        expected = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny"}}
        self.assertEqual(stdout, (json.dumps(expected) + "\n").encode())
        receipt = json.loads((self.run_dir / "scheduler.json").read_bytes())
        self.assertEqual(receipt["verdict"], "denied")

    def test_unsuccessful_guard_is_never_forwarded_as_an_accepted_boundary(self):
        _, status, stdout = self.invoke("Stop", b"{}")
        self.assertEqual((status, stdout), (1, b""))
        receipt = json.loads((self.run_dir / "scheduler.json").read_bytes())
        self.assertEqual(receipt["verdict"], "failed")

    def test_oversize_native_input_denies_pretool_before_either_stage(self):
        _, status, stdout = self.invoke("PreToolUse", b"x" * (2**20 + 1))
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(stdout)["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertTrue((self.run_dir / "measurement-error").is_file())
        self.assertFalse((self.run_dir / "guard.json").exists())
        self.assertFalse((self.run_dir / "scheduler.json").exists())


class SchedulerSemanticsTests(unittest.TestCase):
    def test_staged_native_registration_has_one_synchronous_command_per_event(self):
        with tempfile.TemporaryDirectory(prefix="fu13 client ") as tmp:
            tree = Path(tmp)
            scripts = tree / "scripts"
            scripts.mkdir()
            for name in ("benchmark_client.py", "benchmark_e2e_policy.py"):
                shutil.copyfile(ROOT / "scripts" / name, scripts / name)
            client_overlay.apply(tree)
            spec = importlib.util.spec_from_file_location("isolated_test_client", scripts / "benchmark_client.py")
            client = importlib.util.module_from_spec(spec)
            with patch.dict(sys.modules, {spec.name: client}), patch.object(sys, "path", sys.path.copy()):
                spec.loader.exec_module(client)
                command = client.command_for("codex", tree / "work", tree / "run", "http://127.0.0.1:2338/v1",
                                             profile=client.NATIVE_PROFILE, catalog_path="catalog", isolated_hook=True)
            config = tomllib.loads("\n".join(value for value in command if value.startswith("hooks.")))["hooks"]
            self.assertEqual(set(config), hooks.EVENTS)
            for event, (group,) in config.items():
                handler, = group["hooks"]
                self.assertEqual(handler, dict(type="command", timeout=5, command=handler["command"]))
                self.assertEqual(shlex.split(handler["command"]), [
                    "exec", str(tree / "build/isolated-hook-gate"), event, str(tree / "run"),
                    str(scripts / "benchmark_client.py"), str(scripts / "scheduler_hook.py"),
                ])

    def test_functional_hook_emits_same_policy_and_phase_messages_as_frozen_hook(self):
        # Stub only the transport/target. Run the production state machines and
        # wire-format builders with native-shaped payloads, including a missing post.
        events = [
            ("PreModelRequest", {}),
            ("PostModelRequest", {"status": "completed"}),
            ("PreToolUse", {"tool_use_id": "a", "tool_name": "Bash", "tool_input": {"command": "ls"}}),
            ("PostToolUse", {"tool_use_id": "a", "tool_name": "Bash", "tool_response": {}}),
            ("PreToolUse", {"tool_use_id": "b", "tool_name": "apply_patch"}),
            ("PreModelRequest", {}),
            ("PostModelRequest", {"status": "failed", "error": "test"}),
            ("PreToolUse", {"tool_use_id": "c", "tool_name": "invalid_tool"}),
            ("Stop", {}),
        ]

        def transcript(isolated, directory):
            state = dict(hooks.initial_state(), evaluation_runtime_socket="unused")
            markers = []
            policy_sequence = 0

            def send_marker(server, command, result):
                nonlocal policy_sequence
                self.assertEqual(server, "unused")
                action = result["action"]
                markers.append(command)
                if action == "POLICY":
                    policy_sequence += 1
                return dict(result, status="ok", window_id=policy_sequence if action == "POLICY" else len(markers),
                            send_ns=300, published_ns=301, committed_ns=302, ack_ns=303)

            with patch.object(hooks.probe, "send_marker", side_effect=send_marker), \
                    patch.object(hooks.probe, "bridge_target", return_value=40):
                for index, (event, fields) in enumerate(events):
                    payload = dict(session_id="session-1", turn_id="turn-1", hook_event_name=event, **fields)
                    raw = json.dumps(payload).encode()
                    if isolated:
                        row, parsed = scheduler_hook.process_record(raw, event)
                        row["entry_ns"] = 100 + index
                        verdict = "denied" if fields.get("tool_name") == "invalid_tool" else "accepted"
                        ok = scheduler_hook.observe(row, parsed, state, verdict)
                        self.assertEqual(ok, verdict == "accepted")
                    else:
                        row, parsed = hooks.collect(raw, 100 + index)
                        if event in ("PreToolUse", "PostToolUse"):
                            benchmark_native_session.tool_guard(row, parsed, state, directory)
                        else:
                            hooks.advance(row, parsed, state)
                            if event == "PreModelRequest":
                                state["native_intent"] = None
                        benchmark_e2e_policy.publish_hook(row, state, "unused")
            return markers

        with tempfile.TemporaryDirectory() as tmp:
            old = transcript(False, Path(tmp))
            new = transcript(True, Path(tmp))
        self.assertEqual(old, new)
        self.assertEqual([message.split()[-1] for message in new if message.startswith("POLICY")],
                         ["pre_model", "model_ok", "pre_tool", "tool_ok", "pre_tool", "pre_model",
                          "abandon", "abandon", "stop"])
        self.assertEqual([message.split()[-1] for message in new if message.startswith("BEGIN")],
                         ["model", "tool", "continuation", "tool", "model"])

    def test_request_wake_joins_authenticated_opener_pid_birth_and_commit(self):
        window = dict(phase=3, window_id=12, preference_epoch=12, target_pid=11, start_ticks=5,
                      opener_pid=25, opener_start_ticks=7, published_ns=110, committed_ns=130)
        learned = dict(stack_id=0, class_id=2, begin_ns=50, end_ns=60)
        wake = dict(candidate=2, window_id=12, target_pid=11, target_start_ticks=5, stack_id=0,
                    waker_pid=25, waker_start_ticks=7, waking_ns=135, activation_ns=136)
        isolated_account.validate_activation(wake, window, 200, learned)
        for change in (dict(waker_pid=24), dict(waker_start_ticks=6), dict(waking_ns=128),
                       dict(stack_id=1), dict(window_id=13), dict(waking_ns=201, activation_ns=202)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                isolated_account.validate_activation(dict(wake, **change), window, 200, learned)

    def test_guard_receipt_cannot_double_as_scheduler_publisher_or_finish_late(self):
        raw = struct.pack("<8Q", 1, 33, 22, 44, 120, 125, 500, 8)
        target = dict(pid=22, exe="codex", uid=1000, start_ticks=3)
        parent = dict(pid=33, ppid=22, uid=1000, start_ticks=8)
        guard = dict(pid=44, ppid=33, ancestors=[{"pid": 44}, parent, target], nearest_codex_ancestor=target,
                     uid=1000, euid=1000, policy=7, affinity=[2, 4], entry_ns=100, write_ns=119, valid_json=True,
                     guard=dict(violations=[], decision="observe", model_overlap=False, tool_overlap=False,
                                phase_overlap=False))
        self.assertEqual(isolated_account.decode_gate(raw, guard, 22, 1000, [2, 4]).pid, 33)
        for change in (dict(write_ns=121), dict(policy_bridge={"status": "ok"}), dict(ppid=34),
                       dict(affinity=[2]), dict(ancestors=[{}, dict(parent, start_ticks=7), target])):
            with self.subTest(change=change), self.assertRaises(ValueError):
                isolated_account.decode_gate(raw, dict(guard, **change), 22, 1000, [2, 4])
