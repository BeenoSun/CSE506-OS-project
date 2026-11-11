#!/usr/bin/env python3
"""Synthetic producer-side readiness signals published before target pipe wakeups.

The parent models a result/response producer. Each independent agent is confirmed
blocked in read() on its own empty gate pipe before a readiness event is published.
Only the producer uses the controller socket; target agents never wait for its ACK.
This is controlled synthetic instrumentation, not a live LLM API integration.
"""
import argparse
import json
import os
from pathlib import Path
import platform
import selectors
import socket
import subprocess
import sys
import tempfile
import time

SCHED_EXT = 7
PHASES = ("REQUEST_READY", "RESPONSE_READY")


def emit(record):
    print(json.dumps(record, sort_keys=True), flush=True)


def burn_cpu(nanoseconds):
    target = time.process_time_ns() + nanoseconds
    value = 1
    while time.process_time_ns() < target:
        for _ in range(256):
            value = (value * 1664525 + 1013904223) & 0xFFFFFFFF
    return value


class SignalClient:
    def __init__(self, server):
        self.directory = tempfile.TemporaryDirectory(prefix="scx-producer-")
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            self.socket.bind(str(Path(self.directory.name) / "reply.sock"))
            self.socket.settimeout(3)
            self.socket.connect(server)
        except BaseException:
            self.close()
            raise

    def send(self, phase, pid):
        self.socket.send(f"{phase} {pid}".encode("ascii"))
        return self.socket.recv(256).decode("ascii").strip()

    def close(self):
        self.socket.close()
        self.directory.cleanup()


def blocked_in_gate(pid, fd):
    """Fail closed unless procfs reports sleeping in read() on this exact FD.

    The synthetic target has one thread and no expected external wakeups. Its pipe
    has exactly one writer, the parent, which has not released any byte yet.
    """
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        call = Path(f"/proc/{pid}/syscall").read_text().split()
        stat = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        if len(call) >= 2 and call[0] == "0" and int(call[1], 0) == fd and stat[0] == "S":
            return time.monotonic_ns()
        time.sleep(0.001)
    raise RuntimeError(f"agent {pid} did not block in read on gate fd {fd}")


def run_worker(args):
    os.sched_setaffinity(0, {args.cpu})
    os.sched_setscheduler(0, SCHED_EXT, os.sched_param(0))
    if os.sched_getscheduler(0) != SCHED_EXT:
        raise RuntimeError("worker did not enter SCHED_EXT")
    pid = os.getpid()
    started_cpu = time.process_time_ns()
    rounds = 0
    events = dict.fromkeys(PHASES, 0)

    def gate(stage):
        emit({"type": "stage", "pid": pid, "stage": stage,
              "round": rounds, "ts_ns": time.monotonic_ns(), "synthetic": True})
        if os.read(args.gate_fd, 1) != b"x":
            raise RuntimeError("producer closed the gate without a release")

    if args.kind == "agent":
        gate("ordinary")
    delay = args.start_ns / 1e9 - time.monotonic()
    if delay > 0:
        time.sleep(delay)
    deadline_ns = args.start_ns + int(args.seconds * 1e9)
    while time.monotonic_ns() < deadline_ns:
        if args.kind == "agent":
            # Generic local execution itself receives no readiness signal.
            burn_cpu(10_000_000)
            # In this fixed synthetic workflow all required results are now
            # available; request construction follows the producer's release.
            gate("tool_results_ready")
            events["REQUEST_READY"] += 1
            burn_cpu(5_000_000)
            gate("request_submitted")
            events["RESPONSE_READY"] += 1
            burn_cpu(5_000_000)
            time.sleep(0.12)  # Explicit synthetic inter-round idle.
        else:
            burn_cpu(10_000_000)
        rounds += 1
    if args.kind == "agent":
        gate("finished")  # Remain alive while the producer unregisters us.
    cpu_ns = time.process_time_ns() - started_cpu
    if rounds <= 0 or cpu_ns <= 0:
        raise RuntimeError("worker made no progress")
    emit({"type": "worker", "kind": args.kind, "pid": pid,
          "cpu": args.cpu, "policy": os.sched_getscheduler(0),
          "rounds": rounds, "cpu_ns": cpu_ns, "events": events,
          "controller_socket": False, "completed": True, "synthetic": True})


def run_parent(args):
    if platform.machine() != "x86_64":
        raise RuntimeError("proc-syscall read-number check currently supports x86_64 only")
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
    emit({"type": "start", "synthetic": True, "cpu": cpu, "producer_pid": os.getpid(),
          "agents": args.agents, "workers": args.workers, "seconds": args.seconds,
          "scheduler": ops, "start_monotonic_ns": start_ns,
          "signal_origin": "separate synthetic producer before pipe release"})
    processes, states, results, pending = [], {}, [], {}
    selector = selectors.DefaultSelector()
    client = SignalClient(args.socket)

    def release(info, phase, evidence_ns):
        pid = info["process"].pid
        blocked_ns = blocked_in_gate(pid, info["read_fd"])
        published = committed = expires = event_id = 0
        if phase in PHASES:
            reply = client.send(phase, pid).split()
            if len(reply) != 5 or reply[0] != "OK":
                raise RuntimeError(f"readiness grant failed: {phase} {pid}: {reply}")
            event_id, published, committed, expires = map(int, reply[1:])
        before = time.monotonic_ns()
        if os.write(info["write_fd"], b"x") != 1:
            raise RuntimeError("short gate write")
        after = time.monotonic_ns()
        emit({"type": "release", "synthetic": True, "pid": pid,
              "phase": phase, "event_id": event_id, "fd": info["read_fd"],
              "evidence_ns": evidence_ns, "blocked_observed_ns": blocked_ns,
              "published_ns": published, "committed_ns": committed,
              "deadline_ns": expires, "wake_before_ns": before, "wake_after_ns": after})

    def record(info, row):
        pid = info["process"].pid
        if row.get("pid") != pid:
            raise RuntimeError("worker emitted inconsistent PID")
        if row.get("type") == "worker":
            results.append(row)
            emit(row)
            return
        if row.get("type") != "stage" or info["kind"] != "agent":
            raise RuntimeError(f"unexpected worker record: {row}")
        emit(row)
        stage = row["stage"]
        if stage == "ordinary":
            blocked_in_gate(pid, info["read_fd"])
            if client.send("REGISTER", pid) != "OK":
                raise RuntimeError(f"registration failed for {pid}")
            for coarse in ("LOCAL", "RETURN"):
                reply = client.send(coarse, pid)
                if reply != "ERR unsupported event":
                    raise RuntimeError(f"coarse signal was not rejected: {reply}")
                emit({"type": "rejected", "pid": pid, "phase": coarse,
                      "result": reply, "ts_ns": time.monotonic_ns(), "synthetic": True})
            release(info, "ORDINARY", row["ts_ns"])
        elif stage == "tool_results_ready":
            release(info, "REQUEST_READY", row["ts_ns"])
        elif stage == "request_submitted":
            pending[pid] = (time.monotonic_ns() + 120_000_000, info)
        elif stage == "finished":
            blocked_in_gate(pid, info["read_fd"])
            if client.send("CLEAR", pid) != "OK":
                raise RuntimeError(f"clear failed for live agent {pid}")
            release(info, "TEARDOWN", row["ts_ns"])
        else:
            raise RuntimeError(f"unknown stage: {stage}")

    try:
        for kind, count in (("background", args.workers), ("agent", args.agents)):
            for _ in range(count):
                read_fd, write_fd = os.pipe() if kind == "agent" else (-1, -1)
                command = [sys.executable, str(Path(__file__).resolve()), "--kind", kind,
                           "--cpu", str(cpu), "--seconds", str(args.seconds),
                           "--start-ns", str(start_ns)]
                if kind == "agent":
                    command += ["--gate-fd", str(read_fd)]
                process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                           pass_fds=(read_fd,) if kind == "agent" else ())
                if read_fd >= 0:
                    os.close(read_fd)
                info = {"process": process, "kind": kind, "read_fd": read_fd,
                        "write_fd": write_fd, "buffer": b""}
                processes.append(process)
                states[process.pid] = info
                selector.register(process.stdout, selectors.EVENT_READ, info)
        timeout = start_ns / 1e9 + args.seconds + 8
        while selector.get_map():
            if time.monotonic() >= timeout:
                raise TimeoutError("workers failed to finish the bounded experiment")
            for pid, (due, info) in list(pending.items()):
                if time.monotonic_ns() >= due:
                    del pending[pid]
                    release(info, "RESPONSE_READY", time.monotonic_ns())
            for key, _ in selector.select(0.01):
                info = key.data
                data = os.read(key.fd, 65536)
                if not data:
                    selector.unregister(key.fileobj)
                    if info["buffer"]:
                        raise RuntimeError("incomplete worker JSON line")
                    continue
                info["buffer"] += data
                while b"\n" in info["buffer"]:
                    line, info["buffer"] = info["buffer"].split(b"\n", 1)
                    record(info, json.loads(line))
        for process in processes:
            process.wait(timeout=1)
            if process.returncode:
                raise RuntimeError(f"worker {process.pid} failed: {process.stderr.read().decode().strip()}")
        if len(results) != args.agents + args.workers or pending:
            raise RuntimeError("missing worker results or unconsumed producer events")
    finally:
        client.close()
        selector.close()
        for process in processes:
            if process.poll() is None:
                process.kill()
            process.wait()
        for info in states.values():
            if info["write_fd"] >= 0:
                os.close(info["write_fd"])
    emit({"type": "summary", "ok": True, "synthetic": True, "cpu": cpu,
          "agents": args.agents, "workers": args.workers, "completed_workers": len(results)})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket")
    parser.add_argument("--seconds", type=float, default=6)
    parser.add_argument("--cpu", type=int)
    parser.add_argument("--agents", type=int, default=2)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--kind", choices=("agent", "background"), help=argparse.SUPPRESS)
    parser.add_argument("--start-ns", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--gate-fd", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        if args.kind:
            if args.cpu is None or args.start_ns is None or (args.kind == "agent" and args.gate_fd is None):
                raise ValueError("worker needs CPU/start time and agent needs gate fd")
            run_worker(args)
        else:
            if not args.socket:
                raise ValueError("parent needs --socket")
            run_parent(args)
    except Exception as exc:
        emit({"type": "error", "message": str(exc), "synthetic": True})
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
