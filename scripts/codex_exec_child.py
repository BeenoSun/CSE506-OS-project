#!/usr/bin/env python3
"""Unprivileged SCHED_EXT launcher and bounded ordinary CPU worker.

The launch pipe is used only before exec so the privileged observer can register
the future Codex PID. It never gates model requests or response processing.
"""
import argparse
import json
import os
from pathlib import Path
import signal
import sys
import time

MAX_LOCAL_BACKGROUND_SECONDS = 540
stop = False


def on_stop(signum, frame):
    del signum, frame
    global stop
    stop = True


def start_ticks():
    fields = Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()
    return int(fields[19])


def identity(cpu):
    return {"pid": os.getpid(), "start_ticks": start_ticks(),
            "uid": os.getuid(), "euid": os.geteuid(),
            "policy": os.sched_getscheduler(0), "cpu": cpu}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cpu", type=int, required=True)
    parser.add_argument("--start-fd", type=int)
    parser.add_argument("--task-id", type=int)
    parser.add_argument("--api-client-tcp-port", type=int, help="limit the public API client to its relay TCP port")
    parser.add_argument("--background", action="store_true")
    parser.add_argument("--seconds", type=float, default=90)
    parser.add_argument("--local-replay-worker", action="store_true",
                        help="permit the bounded duration of a local-inference recording or replay")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if os.getuid() == 0 or os.geteuid() == 0:
        parser.error("real agent and contention workers must be unprivileged")
    os.sched_setaffinity(0, {args.cpu})
    os.sched_setscheduler(0, 7, os.sched_param(0))
    if args.background:
        maximum = MAX_LOCAL_BACKGROUND_SECONDS if args.local_replay_worker else 300
        if not 0 < args.seconds <= maximum:
            parser.error(f"background duration must be at most {maximum} seconds")
        signal.signal(signal.SIGTERM, on_stop)
        signal.signal(signal.SIGINT, on_stop)
        measured_loop_start_ns = time.monotonic_ns()
        before = time.process_time_ns()
        deadline = time.monotonic() + args.seconds
        rounds, value = 0, 1
        while not stop and time.monotonic() < deadline:
            target = time.process_time_ns() + 10_000_000
            while not stop and time.process_time_ns() < target:
                for _ in range(256):
                    value = (value * 1664525 + 1013904223) & 0xFFFFFFFF
            rounds += 1
        cpu_ns = time.process_time_ns() - before
        measured_loop_end_ns = time.monotonic_ns()
        record = {"type": "background", **identity(args.cpu), "cpu_ns": cpu_ns,
                  "measured_loop_start_ns": measured_loop_start_ns,
                  "measured_loop_end_ns": measured_loop_end_ns,
                  "rounds": rounds, "completed": rounds > 0 and cpu_ns > 0,
                  "ts_ns": time.monotonic_ns()}
        print(json.dumps(record, sort_keys=True), flush=True)
        return 0 if record["completed"] else 1
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command or args.start_fd is None or args.task_id is None:
        parser.error("agent launch requires --start-fd, --task-id and a command")
    start = {"type": "task_start", "task_id": args.task_id, **identity(args.cpu)}
    if args.api_client_tcp_port is not None:
        from restricted_config import restrict_client_tcp_port

        restrict_client_tcp_port(args.api_client_tcp_port)
        start["api_client_tcp_port"] = args.api_client_tcp_port
    start["ts_ns"] = time.monotonic_ns()
    print(json.dumps(start, sort_keys=True), flush=True)
    if os.read(args.start_fd, 1) != b"x":
        raise RuntimeError("observer did not release startup")
    os.close(args.start_fd)
    os.environ["CSE506_EXPECTED_TGID"] = str(os.getpid())
    os.execvpe(command[0], command, os.environ)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        # Fixed diagnostics only; never dump command arguments or environment.
        print(json.dumps({"type": "child_error", "error_class": type(exc).__name__,
                          "pid": os.getpid(), "uid": os.getuid(), "euid": os.geteuid()}), flush=True)
        sys.exit(1)
