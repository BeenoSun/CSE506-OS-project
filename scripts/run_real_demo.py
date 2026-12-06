#!/usr/bin/env python3
"""Run one or two bounded real Codex tasks under observer-only sched_ext.

The privileged process manages BPF and launches Codex as the selected non-root
UID. Model stdout and stderr are consumed in memory and reduced to allowlisted
metadata; no raw model responses or authentication messages are written to disk.
"""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import selectors
import shlex
import signal
import socket
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
SAFE_TAG = re.compile(r"[A-Za-z0-9_.:/ -]{1,80}\Z")
MAX_LINE = 1 << 20
PUBLIC_TASKS = (
    "For the Python function 'def add(a, b): return a - b', what single operator "
    "change makes add(2, 3) return 5? Answer one sentence; do not use tools.",
    "For Python, explain in one sentence why len([1, 2, 3]) equals 3. Do not use tools.",
)


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def state():
    result = {}
    for key in ("state", "enable_seq", "switch_all", "root/ops"):
        path = Path("/sys/kernel/sched_ext") / key
        result[key] = path.read_text().strip() if path.exists() else None
    return result


def safe_tag(value):
    return value if isinstance(value, str) and SAFE_TAG.fullmatch(value) else "other"


def emit(stream, record):
    stream.write(json.dumps(record, sort_keys=True) + "\n")
    stream.flush()


def stop_group(process, timeout=3):
    if process.poll() is None:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=3)
    # A helper may survive a clean main-process exit. Only this explicitly
    # created session/process group is eligible for cleanup.
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    time.sleep(0.05)
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def process_ids(pid):
    lines = Path(f"/proc/{pid}/status").read_text().splitlines()
    ids = next(line.split()[1:] for line in lines if line.startswith("Uid:"))
    return int(ids[0]), int(ids[1])


def user_environment(account):
    env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL", "TERM") if key in os.environ}
    env.update(HOME=account.pw_dir, USER=account.pw_name, LOGNAME=account.pw_name,
               PATH=os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"))
    runtime = Path(f"/run/user/{account.pw_uid}")
    if runtime.is_dir():
        env["XDG_RUNTIME_DIR"] = str(runtime)
        if (runtime / "bus").exists():
            env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={runtime}/bus"
    return env


def snapshot(pid, task_id):
    threads = []
    directory = Path(f"/proc/{pid}/task")
    try:
        entries = sorted(directory.iterdir(), key=lambda p: int(p.name))
    except OSError:
        entries = []
    for path in entries[:128]:
        try:
            status = path.joinpath("status").read_text().splitlines()
            ids = next(line.split()[1:] for line in status if line.startswith("Uid:"))
            fields = path.joinpath("stat").read_text().rsplit(")", 1)[1].split()
            threads.append({"tid": int(path.name), "uid": int(ids[0]), "euid": int(ids[1]),
                            "policy": os.sched_getscheduler(int(path.name)),
                            "comm": safe_tag(path.joinpath("comm").read_text().strip()),
                            "start_ticks": int(fields[19])})
        except (OSError, ValueError, IndexError, StopIteration):
            continue
    return {"type": "process_snapshot", "task_id": task_id, "pid": pid,
            "ts_ns": time.monotonic_ns(), "threads": threads,
            "total_threads_observed": len(entries)}


def watch_target(server, pid, private_dir):
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as connection:
        reply_path = Path(private_dir) / "watch-reply.sock"
        connection.bind(str(reply_path))
        connection.settimeout(3)
        connection.connect(server)
        connection.send(f"WATCH {pid}".encode("ascii"))
        reply = connection.recv(256)
        reply_path.unlink(missing_ok=True)
        if reply != b"OK":
            raise RuntimeError("target_registration_failed")
        return time.monotonic_ns()


def codex_command(codex, project, hook_log, runtime_socket, task_index):
    hook = shlex.join([sys.executable, str(ROOT / "scripts/codex_hook_probe.py"),
                      "--output", str(hook_log), "--socket", runtime_socket])
    command = [str(codex), "--no-daemon", "-a", "never", "exec", "--ignore-user-config",
               "--ephemeral", "--skip-git-repo-check", "--sandbox", "read-only", "--json",
               "--dangerously-bypass-hook-trust", "--enable", "hooks", "-C", str(project)]
    for event in ("PreModelRequest", "PostModelRequest"):
        config = f"hooks.{event}=[{{hooks=[{{type=\"command\",command={json.dumps(hook)},timeout=3}}]}}]"
        command += ["-c", config]
    command.append(PUBLIC_TASKS[task_index])
    return command


def classify_stderr(chunk):
    text = chunk.decode("utf-8", "replace").lower()
    patterns = {
        "authentication": ("unauthorized", "authentication", "401"),
        "rate_limit": ("rate limit", "429"),
        "configuration": ("unexpected argument", "unrecognized", "invalid configuration", "unknown field"),
        "permission": ("permission denied", "operation not permitted"),
        "network": ("connection", "network", "tls", "timed out"),
        "hook": ("hook",),
    }
    matches = [name for name, needles in patterns.items() if any(n in text for n in needles)]
    return matches or ["other"]


def checked_task_start(row, *, pid, uid, task_id, cpu, api_client_tcp_port):
    allowed = ("task_id", "pid", "start_ticks", "uid", "euid", "policy", "cpu", "ts_ns")
    expected = {"pid": pid, "uid": uid, "euid": uid, "policy": 7, "task_id": task_id, "cpu": cpu}
    if api_client_tcp_port is not None:
        allowed += ("api_client_tcp_port",)
        expected["api_client_tcp_port"] = api_client_tcp_port
    if (any(type(row.get(key)) is not int for key in allowed) or
            any(row[key] != value for key, value in expected.items())):
        raise RuntimeError("invalid_unprivileged_launch_identity")
    return {"type": "task_start", **{key: row[key] for key in allowed}}


def run_task(args, account, environment, project, runtime_socket, private_dir,
             task_index, stream, overall_deadline, *, command_override=None,
             prompt_hash=None, max_requests=0, sample_descendants=False, sample_sockets=False,
             record_tool_status=False, api_client_tcp_port=None):
    task_id = task_index + 1
    command = command_override or codex_command(args.codex, project, args.output / "hooks.jsonl", runtime_socket, task_index)
    launch_read, launch_write = os.pipe()
    wrapper = [sys.executable, str(ROOT / "scripts/codex_exec_child.py"), "--cpu", str(args.cpu),
               "--start-fd", str(launch_read), "--task-id", str(task_id)]
    if api_client_tcp_port is not None:
        wrapper.extend(["--api-client-tcp-port", str(api_client_tcp_port)])
    wrapper.extend(["--", *command])
    started = time.monotonic_ns()
    process = subprocess.Popen(wrapper, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, cwd=project, env=environment,
                               user=account.pw_uid, group=account.pw_gid, extra_groups=[],
                               pass_fds=(launch_read,), start_new_session=True)
    os.close(launch_read)
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ, "stdout")
    selector.register(process.stderr, selectors.EVENT_READ, "stderr")
    counts, errors = Counter(), Counter()
    sizes = {"stdout": 0, "stderr": 0}
    buffer, discarding = b"", False
    valid_start, timed_out, budget_exhausted = False, False, False
    next_budget_check = time.monotonic()
    next_tree_snapshot, sampled_processes = time.monotonic(), {}
    next_socket_snapshot = time.monotonic()
    snapshots = iter((0.25, 1, 3, 10, 30, 50))
    next_snapshot = next(snapshots, None)
    deadline = min(time.monotonic() + args.task_timeout, overall_deadline)
    try:
        # The wrapper is a direct child already running with the non-root UID;
        # exec keeps its PID/start time after the observer's launch registration.
        ack = watch_target(runtime_socket, process.pid, private_dir)
        emit(stream, {"type": "watch", "task_id": task_id, "pid": process.pid,
                      "status": "OK", "ack_ns": ack})
        os.write(launch_write, b"x")
        os.close(launch_write)
        launch_write = -1
        while selector.get_map():
            now = time.monotonic()
            if sample_sockets and now >= next_socket_snapshot:
                from socket_inventory import snapshot_sockets
                emit(stream, snapshot_sockets(process.pid, task_id))
                next_socket_snapshot = now + 1
            if sample_descendants and now >= next_tree_snapshot:
                from restricted_processes import snapshot_tree
                tree = snapshot_tree(process.pid)
                tree["task_id"] = task_id
                emit(stream, tree)
                for child in tree["processes"]:
                    sampled_processes[(child["pid"], child["start_ticks"])] = child
                next_tree_snapshot = now + 1
            if max_requests and now >= next_budget_check:
                next_budget_check = now + 0.25
                hook_path = args.output / "hooks.jsonl"
                attempts = 0
                if hook_path.exists():
                    for line in hook_path.read_text().splitlines():
                        try:
                            attempts += json.loads(line).get("event") == "PreModelRequest"
                        except ValueError:
                            pass  # A writer may currently be appending its last line.
                if attempts > max_requests:
                    budget_exhausted = True
                    break
            if now >= deadline:
                timed_out = True
                break
            elapsed = (time.monotonic_ns() - started) / 1e9
            if next_snapshot is not None and elapsed >= next_snapshot:
                emit(stream, snapshot(process.pid, task_id))
                next_snapshot = next(snapshots, None)
            for key, _ in selector.select(min(0.1, max(0, deadline - now))):
                chunk = os.read(key.fd, 65536)
                kind = key.data
                if not chunk:
                    selector.unregister(key.fileobj)
                    continue
                sizes[kind] += len(chunk)
                if kind == "stderr":
                    errors.update(classify_stderr(chunk))
                    continue
                for piece in chunk.splitlines(keepends=True):
                    if discarding:
                        if piece.endswith(b"\n"):
                            discarding = False
                        continue
                    buffer += piece
                    if len(buffer) > MAX_LINE:
                        counts["oversized_line"] += 1
                        buffer = b""
                        discarding = not piece.endswith(b"\n")
                        continue
                    if not buffer.endswith(b"\n"):
                        continue
                    raw, buffer = buffer, b""
                    try:
                        row = json.loads(raw)
                    except (ValueError, UnicodeError):
                        counts["malformed_json"] += 1
                        continue
                    if not isinstance(row, dict):
                        counts["non_object_json"] += 1
                        continue
                    event_type = safe_tag(row.get("type"))
                    if event_type == "task_start":
                        emit(stream, checked_task_start(row, pid=process.pid, uid=account.pw_uid,
                             task_id=task_id, cpu=args.cpu, api_client_tcp_port=api_client_tcp_port))
                        valid_start = True
                        continue
                    counts[event_type] += 1
                    record = {"type": "codex_event", "task_id": task_id, "pid": process.pid,
                              "event_type": event_type, "received_ns": time.monotonic_ns()}
                    if isinstance(row.get("item"), dict):
                        item = row["item"]
                        record["item_type"] = safe_tag(item.get("type"))
                        if (record_tool_status and event_type == "item.completed" and
                                record["item_type"] in ("command_execution", "file_change")):
                            if type(item.get("exit_code")) is int:
                                record["item_exit_code"] = item["exit_code"]
                            if item.get("status") in ("completed", "failed", "in_progress", "declined"):
                                record["item_status"] = item["status"]
                    if event_type == "turn.completed" and isinstance(row.get("usage"), dict):
                        usage = row["usage"]
                        record["usage"] = {key: usage[key] for key in
                            ("input_tokens", "cached_input_tokens", "output_tokens")
                            if type(usage.get(key)) is int and usage[key] >= 0}
                    if isinstance(row.get("thread_id"), str):
                        record["thread_id_sha256"] = hashlib.sha256(row["thread_id"].encode()).hexdigest()
                    emit(stream, record)
        if buffer:
            counts["incomplete_json_line"] += 1
        if not timed_out:
            # EOF can precede process-exit notification by a small interval.
            # Allow its normal exit before cleanup sends any signal.
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                timed_out = True
    finally:
        if launch_write >= 0:
            os.close(launch_write)
        selector.close()
        stop_group(process)
        if sample_descendants:
            from restricted_processes import cleanup_sampled
            cleanup = cleanup_sampled(list(sampled_processes.values()), process.pid)
            cleanup["task_id"] = task_id
            emit(stream, cleanup)
        process.stdout.close()
        process.stderr.close()
    record = {"type": "task_result", "task_id": task_id, "pid": process.pid,
              "returncode": process.returncode, "timed_out": timed_out,
              "completed": valid_start and not timed_out and not budget_exhausted and process.returncode == 0 and
                           counts["turn.completed"] > 0 and counts["turn.failed"] == 0,
              "started_ns": started, "finished_ns": time.monotonic_ns(),
              "stdout_bytes": sizes["stdout"], "stderr_bytes": sizes["stderr"],
              "event_counts": dict(counts), "stderr_classes": dict(errors),
              "request_budget_exhausted": budget_exhausted,
              "prompt_sha256": prompt_hash or hashlib.sha256(PUBLIC_TASKS[task_index].encode()).hexdigest()}
    emit(stream, record)
    return record


def finish_background(process, stream):
    stop_group(process)
    stdout, stderr = process.communicate(timeout=3)
    del stderr
    try:
        row = json.loads(stdout)
    except (ValueError, UnicodeError):
        raise RuntimeError("background_output_invalid") from None
    fields = ("pid", "start_ticks", "uid", "euid", "policy", "cpu", "cpu_ns", "rounds",
              "measured_loop_start_ns", "measured_loop_end_ns", "ts_ns")
    if not isinstance(row, dict) or not all(type(row.get(k)) is int for k in fields):
        raise RuntimeError("background_metadata_invalid")
    if not 0 < row["measured_loop_start_ns"] < row["measured_loop_end_ns"] <= row["ts_ns"]:
        raise RuntimeError("background_interval_invalid")
    result = {"type": "background", **{k: row[k] for k in fields},
              "completed": row.get("completed") is True, "returncode": process.returncode}
    emit(stream, result)
    if process.returncode or not result["completed"] or result["uid"] == 0 or result["euid"] == 0:
        raise RuntimeError("background_failed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--uid", required=True, type=int)
    parser.add_argument("--codex", required=True, type=Path)
    parser.add_argument("--tasks", type=int, choices=(1, 2), default=1)
    parser.add_argument("--task-timeout", type=float, default=60)
    parser.add_argument("--cpu", type=int)
    args = parser.parse_args()
    if os.geteuid() != 0 or args.uid <= 0:
        parser.error("runner must be root and selected agent UID must be non-root")
    if not 5 <= args.task_timeout <= 60:
        parser.error("task timeout must be between 5 and 60 seconds")
    account = pwd.getpwuid(args.uid)
    args.output = args.output.resolve()
    args.codex = args.codex.resolve()
    allowed = os.sched_getaffinity(0)
    args.cpu = min(allowed) if args.cpu is None else args.cpu
    if args.cpu not in allowed:
        parser.error("selected CPU is outside allowed affinity")
    if state()["state"] != "disabled":
        parser.error("refusing to replace an active scheduler")
    if not args.codex.is_file() or not (ROOT / "build/scx_agent").is_file():
        parser.error("Codex or scheduler executable is missing")
    args.output.mkdir(parents=True, exist_ok=False)
    os.chmod(args.output, 0o755)
    hook_log = args.output / "hooks.jsonl"
    hook_log.touch(mode=0o600)
    os.chown(hook_log, account.pw_uid, account.pw_gid)
    environment = user_environment(account)
    overall_deadline = time.monotonic() + 100
    result = {"ok": False, "synthetic": False, "observer_only": True,
              "uid": args.uid, "task_count": 0, "background_count": 0}
    before = state()
    loader = None
    backgrounds = []
    task_results = []
    try:
        preflight = subprocess.run([sys.executable, str(ROOT / "scripts/preflight.py")],
                                   capture_output=True, text=True, check=True, timeout=10)
        (args.output / "environment.json").write_text(preflight.stdout)
        inputs = [ROOT / "Makefile", *ROOT.glob("src/*"), *ROOT.glob("scripts/*.py"), *ROOT.glob("tests/*.py")]
        hashes = {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in sorted(inputs) if p.is_file()}
        hashes["build/scx_agent"] = hashlib.sha256((ROOT / "build/scx_agent").read_bytes()).hexdigest()
        write_json(args.output / "source-sha256.json", hashes)
        with tempfile.TemporaryDirectory(prefix="cse506-real-") as temporary, \
             open(args.output / "tasks.jsonl", "w") as stream, \
             open(args.output / "scheduler.jsonl", "w") as log, \
             open(args.output / "scheduler.stderr", "w") as errors:
            directory = Path(temporary)
            os.chmod(directory, 0o711)
            project = directory / "project"
            project.mkdir(mode=0o700)
            os.chown(project, account.pw_uid, account.pw_gid)
            runtime_socket = str(directory / "runtime.sock")
            loader_command = [str(ROOT / "build/scx_agent"), "--socket", str(directory / "control.sock"),
                              "--runtime-socket", runtime_socket, "--runtime-uid", str(args.uid),
                              "--duration", "120", "--no-boost"]
            metadata = {"utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        "loader_command": loader_command, "before": before,
                        "tasks_requested": args.tasks, "task_timeout_seconds": args.task_timeout,
                        "overall_timeout_seconds": 100, "uid": args.uid, "cpu": args.cpu,
                        "codex": str(args.codex), "hook_trust": "one invocation; exact reviewed inline probe only",
                        "sandbox": "read-only", "user_config_ignored": True, "ephemeral": True}
            write_json(args.output / "run.json", metadata)
            loader = subprocess.Popen(loader_command, stdout=log, stderr=errors)
            try:
                ready = time.monotonic() + 10
                while not Path(runtime_socket).exists():
                    if loader.poll() is not None or time.monotonic() >= ready:
                        raise RuntimeError("scheduler_startup_failed")
                    time.sleep(0.05)
                metadata["active"] = state()
                if metadata["active"]["state"] != "enabled" or metadata["active"]["root/ops"] != "agent_demo":
                    raise RuntimeError("expected_scheduler_not_active")
                loader_uid, loader_euid = process_ids(loader.pid)
                emit(stream, {"type": "run_start", "synthetic": False, "observer_only": True,
                              "uid": args.uid, "cpu": args.cpu, "tasks_requested": args.tasks,
                              "runner_uid": os.getuid(), "runner_euid": os.geteuid(),
                              "loader_pid": loader.pid, "loader_uid": loader_uid,
                              "loader_euid": loader_euid, "ts_ns": time.monotonic_ns()})
                for _ in range(2):
                    command = [sys.executable, str(ROOT / "scripts/codex_exec_child.py"),
                               "--background", "--cpu", str(args.cpu), "--seconds", "90"]
                    backgrounds.append(subprocess.Popen(command, stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=project, env=environment,
                        user=account.pw_uid, group=account.pw_gid, extra_groups=[], start_new_session=True))
                for index in range(args.tasks):
                    record = run_task(args, account, environment, project, runtime_socket, directory,
                                      index, stream, overall_deadline)
                    task_results.append(record)
                    result["task_count"] = len(task_results)
                    if not record["completed"]:
                        raise RuntimeError("bounded_codex_task_failed")
                result["ok"] = True
            finally:
                for process in backgrounds:
                    try:
                        finish_background(process, stream)
                        result["background_count"] += 1
                    except Exception:
                        result["ok"] = False
                        result["cleanup_error"] = "background_cleanup_failed"
                if loader.poll() is None:
                    loader.send_signal(signal.SIGINT)
                try:
                    loader.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    loader.kill()
                    loader.wait(timeout=3)
                metadata["loader_returncode"] = loader.returncode
                metadata["after"] = state()
                write_json(args.output / "run.json", metadata)
                if loader.returncode or metadata["after"]["state"] != "disabled":
                    result["ok"] = False
                    result["cleanup_error"] = "scheduler_cleanup_failed"
                result["state_after"] = metadata["after"]["state"]
                emit(stream, {"type": "run_result", **result})
    except Exception as exc:
        result["ok"] = False
        # Values raised locally are fixed tags; unexpected exceptions get only
        # their class, never an API response, path-bearing error or credential.
        message = str(exc)
        result["error"] = message if re.fullmatch(r"[a-z_]{1,80}", message) else type(exc).__name__
    finally:
        write_json(args.output / "result.json", result)
        for path in [*args.output.rglob("*"), args.output]:
            os.chown(path, account.pw_uid, account.pw_gid)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
