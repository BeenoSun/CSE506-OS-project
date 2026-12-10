"""Observe cold coordinator boundaries in the original five-client B3 run."""
import ctypes
import os
from pathlib import Path
import select
import signal
import time
from types import FunctionType

import benchmark_e2e_native as native


class TrialPhases:
    def __init__(self, monitor, out):
        self.monitor = monitor
        self.out = out
        self.pids = {}
        self.interrupted = False
        self.verify_ns = self.cleanup_ns = 0
        self.first_collect_ns = None
        self.adopted_terminated = 0

    def __enter__(self):
        # Orphaned tool/hook children on interruption come back to this dedicated
        # controller, including a child which created its own session.
        prctl = ctypes.CDLL(None, use_errno=True).prctl
        if prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
            raise OSError(ctypes.get_errno(), "could not supervise the demo children")
        self.handlers = {sig: signal.signal(sig, self.interrupt) for sig in (signal.SIGINT, signal.SIGTERM)}
        return self

    def __exit__(self, *_):
        try:
            self.cleanup = self.confirm_cleanup()
        finally:
            for sig, handler in self.handlers.items():
                signal.signal(sig, handler)
            for _, fd in self.pids.values():
                os.close(fd)

    def track(self, role, pid):
        if pid not in self.pids:
            self.pids[pid] = (role, os.pidfd_open(pid))

    def interrupt(self, *_):
        self.interrupted = True
        # A ThreadPoolExecutor may otherwise await the complete offline replay
        # before the original ExitStacks run. Only stop the gated native sessions.
        for role, fd in tuple(self.pids.values()):
            if role == "agent" and not select.select([fd], [], [], 0)[0]:
                try:
                    signal.pidfd_send_signal(fd, signal.SIGTERM)
                except ProcessLookupError:
                    pass

    def check_running(self):
        if self.interrupted:
            self.interrupt()
            raise RuntimeError("demo interrupted")

    def confirm_cleanup(self):
        # Existing scheduler, workers, relay and native-process context managers
        # have already closed. Reap any adopted descendants of this run only.
        deadline = time.monotonic() + 4
        while True:
            try:
                while os.waitpid(-1, os.WNOHANG)[0]:
                    pass
            except ChildProcessError:
                break
            if time.monotonic() >= deadline:
                break
            for children in Path("/proc/self/task").glob("*/children"):
                try:
                    direct = children.read_text().split()
                except FileNotFoundError:
                    continue
                for value in direct:
                    try:
                        pid = int(value)
                        fd = os.pidfd_open(pid)
                        try:
                            fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
                            if fields[0] != "Z" and int(fields[1]) == os.getpid():
                                signal.pidfd_send_signal(fd, signal.SIGKILL)
                                self.adopted_terminated += 1
                        finally:
                            os.close(fd)
                    except (ProcessLookupError, FileNotFoundError):
                        pass
            time.sleep(.02)
        direct_empty = True
        for children in Path("/proc/self/task").glob("*/children"):
            try:
                if children.read_text().split():
                    direct_empty = False
            except FileNotFoundError:
                continue
        counts = {}
        exited = {}
        for role, fd in self.pids.values():
            counts[role] = counts.get(role, 0) + 1
            exited[role] = exited.get(role, 0) + bool(select.select([fd], [], [], 0)[0])
        return {"tracked": counts, "exited": exited, "remaining_children": not direct_empty,
                "adopted_terminated": self.adopted_terminated, "ok": counts == exited and direct_empty}

    def run_trial(self, *args, **kwargs):
        phases = self
        class Observer(native.TrialObserver):
            def add_worker(self, index, pid):
                super().add_worker(index, pid)
                phases.track("worker", pid)

        # The dedicated coordinator runs the original function body with four
        # local bindings. Native processes, hooks and the original module keep
        # their normal entry points and never call the display code.
        source = native.run_trial
        bindings = dict(source.__globals__, prepare_slot=self.prepare_slot, TrialObserver=Observer,
                        collect=self.collect, cleanup_workspace=self.cleanup_workspace)
        dispatch = FunctionType(source.__code__, bindings, source.__name__, source.__defaults__, source.__closure__)
        dispatch.__kwdefaults__ = source.__kwdefaults__
        return dispatch(*args, **kwargs)

    def prepare_slot(self, runner, slot, name, campaign_dir, resources, policy, cpus, arm, *args):
        self.track("loader", arm.process.pid)
        self.check_running()
        try:
            native.prepare_slot(runner, slot, name, campaign_dir, resources, policy, cpus, arm, *args)
        finally:
            if slot.relay:
                self.track("relay", slot.relay.pid)
            if slot.worker:
                self.track("measurement", slot.worker.pid)
            if slot.child and slot.child.proc:
                self.track("agent", slot.child.proc.pid)
        self.check_running()
        original_started = slot.child.started
        def started():
            original_started()
            self.monitor.launched(slot.paths.instance, slot.child.proc.pid, slot.child.started_ns)
        slot.child.started = started

    def collect(self, *args, **kwargs):
        begin = time.monotonic_ns()
        if self.first_collect_ns is None:
            self.first_collect_ns = begin
            self.out.say("Checking recorded trajectories and final patches.")
        try:
            return native.collect(*args, **kwargs)
        finally:
            self.verify_ns += time.monotonic_ns() - begin

    def cleanup_workspace(self, *args, **kwargs):
        begin = time.monotonic_ns()
        try:
            return native.cleanup_workspace(*args, **kwargs)
        finally:
            self.cleanup_ns += time.monotonic_ns() - begin
