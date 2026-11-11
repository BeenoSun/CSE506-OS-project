#!/usr/bin/env python3
"""Small, explicitly synthetic agent workload; requires a live agent_demo scheduler.

Two independent processes model LOCAL -> WAIT -> RETURN events. No LLM API is
called, and a timer is not evidence of a real API boundary. CPU-bound background
processes receive no agent signals. All workers opt into SCHED_EXT and share one
allowed CPU so that partial switching still gives a meaningful contention test.
"""

import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

SCHED_EXT = 7
PHASES = ("LOCAL", "WAIT", "RETURN", "CLEAR")


def emit(record):
    print(json.dumps(record, sort_keys=True), flush=True)


def burn_cpu(nanoseconds):
    """Consume approximately this much *process CPU time*, not wall time."""
    target = time.process_time_ns() + nanoseconds
    value = 1
    while time.process_time_ns() < target:
        for _ in range(256):
            value = (value * 1664525 + 1013904223) & 0xFFFFFFFF
    return value


class SignalClient:
    def __init__(self, server):
        self.directory = tempfile.TemporaryDirectory(prefix="scx-client-")
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            self.socket.bind(str(Path(self.directory.name) / "reply.sock"))
            self.socket.settimeout(3)
            self.socket.connect(server)
        except BaseException:
            self.close()
            raise

    def send(self, phase):
        self.socket.send(phase.encode("ascii"))
        reply = self.socket.recv(256).decode("ascii").strip()
        if reply not in ("OK", "THROTTLED"):
            raise RuntimeError(f"controller rejected {phase}: {reply!r}")
        return reply

    def close(self):
        self.socket.close()
        self.directory.cleanup()


def run_worker(args):
    os.sched_setaffinity(0, {args.cpu})
    os.sched_setscheduler(0, SCHED_EXT, os.sched_param(0))
    if os.sched_getscheduler(0) != SCHED_EXT:
        raise RuntimeError("worker did not enter SCHED_EXT")
    delay = args.start_ns / 1e9 - time.monotonic()
    if delay > 0:
        time.sleep(delay)
    deadline_ns = args.start_ns + int(args.seconds * 1e9)
    started_cpu = time.process_time_ns()
    rounds = 0
    events = {phase: 0 for phase in PHASES}
    throttled = 0
    client = SignalClient(args.socket) if args.kind == "agent" else None

    def signal(phase):
        nonlocal throttled
        reply = client.send(phase)
        events[phase] += 1
        throttled += reply == "THROTTLED"

    try:
        while time.monotonic_ns() < deadline_ns:
            if client:
                signal("LOCAL")
                burn_cpu(10_000_000)
                signal("WAIT")
                # Synthetic remote wait; deliberately longer than the 100ms
                # controller cooldown so both boundary types can be admitted.
                time.sleep(0.12)
                signal("RETURN")
                burn_cpu(10_000_000)
                # Explicit synthetic inter-round idle, not remote inference.
                time.sleep(0.12)
            else:
                burn_cpu(10_000_000)
            rounds += 1
    finally:
        if client:
            try:
                signal("CLEAR")
            finally:
                client.close()

    cpu_ns = time.process_time_ns() - started_cpu
    if rounds == 0 or cpu_ns <= 0:
        raise RuntimeError("worker made no progress")
    emit({"type": "worker", "kind": args.kind, "pid": os.getpid(),
          "cpu": args.cpu, "policy": os.sched_getscheduler(0),
          "rounds": rounds, "cpu_ns": cpu_ns, "events": events,
          "throttled": throttled, "completed": True, "synthetic": True})


def run_parent(args):
    state = Path("/sys/kernel/sched_ext/state").read_text().strip()
    ops_path = Path("/sys/kernel/sched_ext/root/ops")
    ops = ops_path.read_text().strip() if ops_path.exists() else ""
    if state != "enabled" or ops != "agent_demo":
        raise RuntimeError(f"expected live agent_demo, got state={state!r}, ops={ops!r}")
    allowed = os.sched_getaffinity(0)
    cpu = min(allowed) if args.cpu is None else args.cpu
    if cpu not in allowed:
        raise ValueError(f"CPU {cpu} is outside allowed affinity {sorted(allowed)}")
    if args.agents < 1 or args.workers < 1 or not 1 <= args.seconds <= 60:
        raise ValueError("need >=1 agent, >=1 background worker, and 1..60 seconds")
    start_ns = time.monotonic_ns() + 500_000_000
    emit({"type": "start", "synthetic": True, "cpu": cpu,
          "agents": args.agents, "workers": args.workers, "seconds": args.seconds,
          "scheduler": ops, "start_monotonic_ns": start_ns})
    processes = []
    results = []
    try:
        for kind, count in (("background", args.workers), ("agent", args.agents)):
            for _ in range(count):
                command = [sys.executable, str(Path(__file__).resolve()),
                           "--kind", kind, "--socket", args.socket,
                           "--cpu", str(cpu), "--seconds", str(args.seconds),
                           "--start-ns", str(start_ns)]
                processes.append(subprocess.Popen(command, stdout=subprocess.PIPE,
                                                   stderr=subprocess.PIPE, text=True))
        timeout_at = start_ns / 1e9 + args.seconds + 8
        for process in processes:
            out, err = process.communicate(timeout=max(0.1, timeout_at - time.monotonic()))
            if process.returncode:
                raise RuntimeError(f"worker {process.pid} failed ({process.returncode}): {err.strip()}")
            result = json.loads(out)
            if not result.get("completed") or result.get("rounds", 0) <= 0:
                raise RuntimeError(f"worker {process.pid} failed to make progress")
            results.append(result)
            emit(result)
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
            process.wait()
    emit({"type": "summary", "ok": True, "synthetic": True, "cpu": cpu,
          "agents": args.agents, "workers": args.workers,
          "completed_workers": len(results)})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", required=True)
    parser.add_argument("--seconds", type=float, default=6)
    parser.add_argument("--cpu", type=int)
    parser.add_argument("--agents", type=int, default=2)
    parser.add_argument("--workers", type=int, default=2,
                        help="unrelated CPU-bound SCHED_EXT workers")
    parser.add_argument("--kind", choices=("agent", "background"), help=argparse.SUPPRESS)
    parser.add_argument("--start-ns", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        if args.kind:
            if args.cpu is None or args.start_ns is None:
                raise ValueError("worker needs --cpu and --start-ns")
            run_worker(args)
        else:
            run_parent(args)
    except Exception as exc:
        emit({"type": "error", "message": str(exc), "synthetic": True})
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
