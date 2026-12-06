#!/usr/bin/env python3
"""Observe natural Linux sched_waking events of two benchmark clients under EEVDF.

Start as root with both unprivileged, still-blocked native supervisor PIDs. Release
the clients after ready.json appears. SIGTERM this observer after both clients
finish. Consume wakes.jsonl only after status.json reports ok and the observer
exits successfully. All three files belong in a fresh private output directory.
"""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import pwd
import re
import selectors
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time


MAX_EVENTS = 100_000
MAX_BYTES = 64 * 1024 * 1024
MAX_LINE = 32 * 1024
FRAME = re.compile(r"([A-Za-z_][A-Za-z0-9_.$]{0,254})(?:\+(?:0x[\da-fA-F]+|\d+))?(?: \[[\w.-]+\])?")
SCX = Path("/sys/kernel/sched_ext")


def supervisor(pid):
    """Match the supervisor's lifetime as well as its numeric PID in BPF."""
    if pid <= 1:
        raise ValueError("invalid_supervisor")
    proc = Path("/proc") / str(pid)
    if proc.stat().st_uid == 0:
        raise ValueError("privileged_supervisor")
    ticks = int((proc / "stat").read_text().rsplit(")", 1)[1].split()[19])
    return pid, ticks


def program(supervisors, hz, duration=1200):
    if len(supervisors) != 2 or len({p for p, _ in supervisors}) != 2 or hz <= 0 or 1_000_000_000 % hz:
        raise ValueError("invalid_supervisors_or_tick_rate")
    if type(duration) is not int or not 1 <= duration <= 3600:
        raise ValueError("invalid_duration")
    tick_ns = 1_000_000_000 // hz
    if any(type(p) is not int or type(t) is not int or p <= 1 or t <= 0 for p, t in supervisors):
        raise ValueError("invalid_supervisor_lifetime")
    allowed = " || ".join(f"($parent->tgid == {p} && $parent->start_boottime / {tick_ns} == {t})"
                          for p, t in supervisors)
    # The first interval record reaches userspace only after the probe attachment loop.
    # Fold the kernel count only at END, after regular probes are detached.
    return f"""
interval:ms:250 / !@announced / {{ @announced = 1; printf("READY\\n"); }}
interval:s:{duration + 12} {{ exit(); }}
rawtracepoint:sched_waking {{
  $target = args.p->group_leader;
  $parent = $target->real_parent->group_leader;
  if ({allowed}) {{
    $waker = ((struct task_struct *)curtask)->group_leader;
    @wake_total = count();
    printf("W %llu %u %llu %u %llu %s\\n", nsecs(monotonic), $target->tgid,
           $target->start_boottime / {tick_ns}, $waker->tgid,
           $waker->start_boottime / {tick_ns}, kstack(bpftrace, 48));
  }}
}}
END {{ printf("END %llu\\n", (uint64)@wake_total); clear(@wake_total); clear(@announced); }}
"""


def parse_output(line):
    """Project bpftrace's NDJSON to counters and symbols, discarding raw addresses."""
    item = json.loads(line)
    kind, data = item["type"], item.get("data")
    if kind in ("attached_probes", "map"):
        return None, None
    if kind == "lost_events":
        raise ValueError("tracer_reported_loss")
    if kind != "printf" or not isinstance(data, str):
        raise ValueError("unexpected_trace_output")
    if data.strip() == "READY":
        return "ready", None
    if re.fullmatch(r"END [0-9]+\s*", data):
        return "end", int(data.split()[1])
    parts = data.strip().split(None, 6)
    if len(parts) not in (6, 7) or parts[0] != "W" or not all(p.isascii() and p.isdecimal() for p in parts[1:6]):
        raise ValueError("invalid_wake_record")
    ns, target, target_ticks, waker, waker_ticks = map(int, parts[1:6])
    if not min(ns, target, target_ticks) > 0:
        raise ValueError("invalid_target_identity")
    frames = []
    for name in (parts[6].splitlines() if len(parts) == 7 else []):
        if name.strip():
            match = FRAME.fullmatch(name.strip())
            frames.append(match[1] if match else None)
    if len(frames) > 48:
        raise ValueError("invalid_stack_depth")
    return "wake", {"waking_ns": ns, "target_pid": target, "target_start_ticks": target_ticks,
                    "waker_pid": waker, "waker_start_ticks": waker_ticks, "frames": frames}


def atomic_receipt(directory, name, obj):
    temporary = "." + name
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
    with os.fdopen(fd, "w") as out:
        json.dump(obj, out, sort_keys=True)
        out.write("\n")
    os.rename(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)


def scx_generation():
    if (SCX / "state").read_text().strip() != "disabled":
        raise ValueError("sched_ext_active")
    return int((SCX / "enable_seq").read_text())


def observe(directory, supervisors, duration):
    status = {"ok": False, "supervisor_count": len(supervisors), "wake_events": 0, "lost_events": None}
    process = None
    stopping = False

    def on_stop(_signal, _frame):
        nonlocal stopping
        stopping = True

    previous = {s: signal.signal(s, on_stop) for s in (signal.SIGTERM, signal.SIGINT)}
    try:
        generation = scx_generation()
        src = program([supervisor(pid) for pid in supervisors], os.sysconf("SC_CLK_TCK"), duration)
        process = subprocess.Popen(["/usr/bin/bpftrace", "-B", "line", "-f", "json", "-e", src],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   env={"PATH": "/usr/sbin:/usr/bin", "LC_ALL": "C",
                                        "BPFTRACE_COLOR": "never"}, cwd="/", start_new_session=True)
        deadline = time.monotonic() + duration
        drain_deadline = None
        ready, kernel_count, written = False, None, 0
        fd = os.open("wakes.jsonl", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
        with os.fdopen(fd, "wb") as wakes, selectors.DefaultSelector() as mux:
            mux.register(process.stdout, selectors.EVENT_READ)
            mux.register(process.stderr, selectors.EVENT_READ)
            pending = bytearray()
            while mux.get_map():
                now = time.monotonic()
                if now >= deadline and drain_deadline is None:
                    raise ValueError("observation_timeout")
                if stopping and drain_deadline is None:
                    process.send_signal(signal.SIGINT)
                    drain_deadline = now + 10
                if drain_deadline and now >= drain_deadline:
                    raise ValueError("drain_timeout")
                for key, _ in mux.select(0.25):
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        mux.unregister(key.fileobj)
                        continue
                    if key.fileobj is process.stderr:
                        # Include a private startup diagnostic for scoped operator debugging.
                        atomic_receipt(directory, "tracer-diagnostic.json",
                                       {"message": chunk[:4096].decode("utf-8", "replace")})
                        raise ValueError("tracer_diagnostic")
                    pending.extend(chunk)
                    while b"\n" in pending:
                        raw, _, tail = pending.partition(b"\n")
                        pending = bytearray(tail)
                        if len(raw) > MAX_LINE:
                            raise ValueError("trace_line_limit")
                        if not raw.strip():
                            continue
                        kind, value = parse_output(raw)
                        if kind == "ready":
                            if ready:
                                raise ValueError("duplicate_ready")
                            atomic_receipt(directory, "ready.json", {"ready": True})
                            ready = True
                        elif kind == "end":
                            if kernel_count is not None:
                                raise ValueError("duplicate_end")
                            kernel_count = value
                        elif kind == "wake":
                            data = (json.dumps(value, separators=(",", ":")) + "\n").encode()
                            written += len(data)
                            status["wake_events"] += 1
                            if written > MAX_BYTES or status["wake_events"] > MAX_EVENTS:
                                raise ValueError("trace_capacity")
                            wakes.write(data)
                    if len(pending) > MAX_LINE:
                        raise ValueError("trace_line_limit")
        if pending.strip() or process.wait(timeout=2) or not (ready and stopping) or kernel_count is None:
            raise ValueError("incomplete_capture")
        status["kernel_wake_events"] = kernel_count
        if kernel_count != status["wake_events"]:
            if kernel_count > status["wake_events"]:
                status["lost_events"] = kernel_count - status["wake_events"]
            raise ValueError("event_count_mismatch")
        if scx_generation() != generation:
            raise ValueError("sched_ext_generation_changed")
        status.update(ok=True, lost_events=0)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        msg = str(exc)
        status["error"] = msg if re.fullmatch(r"[a-z_]{1,50}", msg) else type(exc).__name__
    finally:
        if process is not None:
            if process.poll() is None:
                process.kill()
            process.wait()
            process.stdout.close()
            process.stderr.close()
        atomic_receipt(directory, "status.json", status)
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    return status


def smoke_supervisor():
    """Generate eight TCP and eight exit-pipe wakes in one unprivileged target."""
    if os.getuid() == 0 or os.read(0, 1) != b"G":
        return 1
    target = os.fork()
    if target:
        return os.waitstatus_to_exitcode(os.waitpid(target, 0)[1])
    helpers = []
    with socket.create_server(("127.0.0.1", 0)) as listener, \
            socket.create_connection(listener.getsockname(), timeout=2) as client, \
            listener.accept()[0] as server, selectors.EpollSelector() as events:
        server.settimeout(2)
        def send():
            for _ in range(8):
                time.sleep(0.02)
                server.sendall(b"x")
                if server.recv(1) != b"y":
                    return
        events.register(client, selectors.EVENT_READ)
        writer = threading.Thread(target=send)
        writer.start()
        for _ in range(8):
            if not events.select(2) or client.recv(1) != b"x":
                raise ValueError("smoke_tcp_timeout")
            client.sendall(b"y")
        writer.join()
    for _ in range(8):
        read_end, write_end = os.pipe()
        with selectors.EpollSelector() as events:
            events.register(read_end, selectors.EVENT_READ)
            helper = os.fork()
            if not helper:
                os.close(read_end)
                time.sleep(0.02)
                os._exit(0)  # do_exit closes the final writer of the watched pipe.
            os.close(write_end)
            helpers.append(supervisor(helper))
            if not events.select(2) or os.read(read_end, 1):
                raise ValueError("smoke_pipe_timeout")
            os.close(read_end)
            os.waitpid(helper, 0)
    pid, ticks = supervisor(os.getpid())
    print(json.dumps({"pid": pid, "start_ticks": ticks, "helpers": helpers,
                      "tcp_cycles": 8, "pipe_cycles": 8}), flush=True)
    os._exit(0)


def local_smoke():
    """Compile and observe two disposable dummy clients. Return screened totals."""
    report = {"scope": "synthetic_observer_smoke", "benchmark_runs": 0, "hosted_requests": 0,
              "compile_passed": False, "ok": False}
    with tempfile.TemporaryDirectory(prefix="cse506-wake-") as tmp, ExitStack() as resources:
        directory = Path(tmp)
        def cleanup(child):
            if child.poll() is None:
                os.killpg(child.pid, signal.SIGKILL)
            child.wait()
        try:
            if os.geteuid() != 0:
                raise ValueError("kernel_observation_requires_root")
            scx_generation()
            smoke_src = program([(12345, 123), (12346, 456)], os.sysconf("SC_CLK_TCK"), 20)
            build = subprocess.run(["/usr/bin/bpftrace", "--mode", "codegen", "-e", smoke_src],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                   cwd="/", env={"PATH": "/usr/sbin:/usr/bin", "LC_ALL": "C"}, timeout=15)
            if build.returncode:
                report["compile_error"] = build.stderr[:1800].decode("utf-8", "replace")
                raise ValueError("compile_failed")
            report["compile_passed"] = True
            account = pwd.getpwnam("nobody")
            src = resources.enter_context(open(__file__, "rb"))
            children = []
            for _ in range(2):
                child = subprocess.Popen([sys.executable, "-I", f"/proc/self/fd/{src.fileno()}", "--smoke-supervisor"],
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                         cwd="/", pass_fds=(src.fileno(),), user=account.pw_uid,
                                         group=account.pw_gid, extra_groups=(), start_new_session=True)
                resources.callback(cleanup, child)
                children.append(child)
            command = [sys.executable, "-I", __file__, "--output-dir", tmp, "--duration", "25"]
            for child in children:
                command += ["--supervisor-pid", str(child.pid)]
            tracer = subprocess.Popen(command, start_new_session=True)
            resources.callback(cleanup, tracer)
            deadline = time.monotonic() + 15
            while not (directory / "ready.json").exists():
                if tracer.poll() is not None or time.monotonic() >= deadline:
                    raise ValueError("observer_start_failed")
                time.sleep(0.025)
            for child in children:
                child.stdin.write(b"G")
                child.stdin.flush()
            targets = []
            for child in children:
                stdout, _ = child.communicate(timeout=5)
                if child.returncode:
                    raise ValueError("fixture_failed")
                targets.append(json.loads(stdout))
            tracer.terminate()
            if tracer.wait(timeout=12):
                raise ValueError("observer_stop_failed")
            # Reuse the exact kernel-signature classifier used in the benchmark join.
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            from analyze_signal_timing import publication_class
            report["observer"] = json.loads((directory / "status.json").read_text())
            report["sessions"] = []
            wakes = [json.loads(line) for line in (directory / "wakes.jsonl").read_text().splitlines()]
            for row in targets:
                helpers = {tuple(identity) for identity in row["helpers"]}
                tcp, pipe = 0, 0
                for wake in wakes:
                    if (wake["target_pid"], wake["target_start_ticks"]) != (row["pid"], row["start_ticks"]):
                        continue
                    signature = publication_class(wake["frames"])
                    tcp += signature == 1
                    pipe += signature == 2 and (wake["waker_pid"], wake["waker_start_ticks"]) in helpers
                report["sessions"].append({"tcp_signatures": tcp, "helper_exit_signatures": pipe})
            report["ok"] = report["observer"]["ok"] and all(all(row.values()) for row in report["sessions"])
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            report["error"] = str(exc) if re.fullmatch(r"[a-z_]{1,64}", str(exc)) else type(exc).__name__
            for key, filename in (("observer", "status.json"), ("tracer_error", "tracer-diagnostic.json")):
                if (directory / filename).exists():
                    report[key] = json.loads((directory / filename).read_text())
    return report


def main():
    if sys.argv[1:] == ["--smoke-supervisor"]:
        return smoke_supervisor()
    if sys.argv[1:] == ["--local-smoke"]:
        report = local_smoke()
        print(json.dumps(report, sort_keys=True), flush=True)
        return int(not report["ok"])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--supervisor-pid", type=int, action="append", required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--duration", default=1200, type=int)
    args = parser.parse_args()
    if os.geteuid() != 0 or len(args.supervisor_pid) != 2 or not 1 <= args.duration <= 3600:
        parser.error("requires root, two supervisors and a duration of 1..3600 seconds")
    fd = os.open(args.output_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o700 or os.listdir(fd):
            parser.error("expected an empty root-owned mode-0700 directory")
        return int(not observe(fd, args.supervisor_pid, args.duration)["ok"])
    finally:
        os.close(fd)


if __name__ == "__main__":
    raise SystemExit(main())
