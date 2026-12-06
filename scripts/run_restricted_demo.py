#!/usr/bin/env python3
"""Run a bounded concurrent pair of real coding agents under sched_ext.

Only the runner/loader are privileged. Public disposable fixtures, per-agent
guard state and sanitized evidence keep this separate from private user work.
Run several fresh trials with different workload pairs; verify each separately.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

from restricted_config import config_arguments, restrictions_manifest
from restricted_workloads import WORKLOAD_NAMES, prepare
from run_real_demo import (ROOT, emit, finish_background, process_ids, run_task,
                           state, stop_group, user_environment, write_json)
from restricted_processes import cleanup_sampled, snapshot_tree


def command_for(codex, project, log, guard_state, runtime_socket, prompt, *,
                classify_wakes=False, process_policy=False):
    hook_args = [sys.executable, str(ROOT / "scripts/restricted_hook.py"),
                 "--output", str(log), "--state", str(guard_state), "--socket", runtime_socket]
    if classify_wakes:
        hook_args.append("--classify-wakes")
    if process_policy:
        hook_args.append("--process-policy")
    hook = shlex.join(hook_args)
    command = [str(codex), "--no-daemon", "-a", "never", "exec", "--ignore-user-config",
               "--ephemeral", "--skip-git-repo-check", "--sandbox", "workspace-write",
               "--json", "--dangerously-bypass-hook-trust", "--enable", "hooks",
               "-C", str(project), *config_arguments()]
    for event in ("PreModelRequest", "PostModelRequest", "PreToolUse", "PostToolUse",
                  "Stop", "SubagentStart"):
        command += ["-c", f"hooks.{event}=[{{hooks=[{{type=\"command\",command={json.dumps(hook)},timeout=5}}]}}]"]
    command.append(prompt)
    return command


def own_tree(path, account):
    for item in [*path.rglob("*"), path]:
        if not item.is_symlink():
            os.chown(item, account.pw_uid, account.pw_gid)


def run_acceptance(command, project, env, account):
    process = subprocess.Popen(command, cwd=project, env=env,
        user=account.pw_uid, group=account.pw_gid, extra_groups=[],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        start_new_session=True)
    samples, output, timed_out = {}, b"", False
    deadline = time.monotonic() + 45
    try:
        while True:
            sample = snapshot_tree(process.pid)
            for child in sample["processes"]:
                samples[(child["pid"], child["start_ticks"])] = child
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break
            try:
                output, _ = process.communicate(timeout=min(2, remaining))
                break
            except subprocess.TimeoutExpired:
                continue
    finally:
        stop_group(process)
        cleanup = cleanup_sampled(list(samples.values()), process.pid)
        process.stdout.close()
        process.stderr.close()
    if timed_out:
        result = {"ok": False, "error": "acceptance_timeout"}
    else:
        try:
            result = json.loads(output)
            if not isinstance(result, dict):
                raise ValueError
        except (ValueError, UnicodeError):
            result = {"ok": False, "error": "acceptance_metadata_invalid"}
    result["validation_cleanup"] = cleanup
    if cleanup["errors"] or cleanup["skipped"] or process.returncode:
        result["ok"] = False
    return result


def launch_agent(index, name, args, account, env, directory, runtime_socket, deadline):
    evidence = args.output / "agents" / str(index + 1)
    evidence.mkdir(parents=True)
    project = directory / f"project-{index + 1}"
    project.mkdir(mode=0o700)
    fixture = prepare(name, project)
    prompt = fixture.pop("prompt")
    prompt += ("\nExperiment restrictions: do not create subagents. Use one foreground tool "
               "call at a time, waiting for its result before another. Poll an unfinished "
               "command until it exits before starting anything else. Do not start detached "
               "or background jobs, web searches, MCP tools, network requests, or nested "
               "Codex processes. Only inspect/edit this workspace and run local builds/tests. "
               "You may use parallel compilation within a single foreground build. "
               "First inspect the code and run the existing tests; then repair it, add "
               "regression coverage, and run the tests again. Keep the final response short.")
    fixture["prompt_sha256"] = hashlib.sha256(prompt.encode()).hexdigest()
    write_json(evidence / "fixture.json", fixture)
    own_tree(project, account)
    hook_log = evidence / "hooks.jsonl"
    hook_log.touch(mode=0o600)
    os.chown(hook_log, account.pw_uid, account.pw_gid)
    private = directory / f"guard-{index + 1}"
    private.mkdir(mode=0o700)
    os.chown(private, account.pw_uid, account.pw_gid)
    command = command_for(args.codex, project, hook_log, private / "state.json",
                          runtime_socket, prompt, classify_wakes=args.classify_wakes,
                          process_policy=args.real_policy is not None)
    child_args = SimpleNamespace(codex=args.codex, cpu=args.cpu, output=evidence,
                                 task_timeout=args.task_timeout)
    with open(evidence / "tasks.jsonl", "w") as log:
        result = run_task(child_args, account, env, project, runtime_socket, private,
                          index, log, deadline, command_override=command,
                          prompt_hash=fixture["prompt_sha256"], max_requests=args.max_requests,
                          sample_descendants=True, sample_sockets=args.wake_paths)
    # Acceptance executes model-edited code only as the selected non-root user.
    # Its own process groups/timeouts bound generated code, and only fixed
    # public implementation filenames are copied into its independent test dir.
    acceptance_command = [sys.executable, str(ROOT / "scripts/restricted_workloads.py"),
                          "validate", name, str(project)]
    acceptance = run_acceptance(acceptance_command, project, env, account)
    write_json(evidence / "acceptance.json", acceptance)
    final_dir = evidence / "implementation"
    final_dir.mkdir()
    for filename in fixture["implementation_files"]:
        source = project / filename
        if source.is_file() and not source.is_symlink() and source.stat().st_size <= 100_000:
            (final_dir / filename).write_bytes(source.read_bytes())
    return {"task_id": index + 1, "workload": name, "task_completed": result["completed"],
            "acceptance_ok": acceptance.get("ok") is True,
            "ok": result["completed"] and acceptance.get("ok") is True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--uid", required=True, type=int)
    parser.add_argument("--codex", required=True, type=Path)
    parser.add_argument("--workloads", nargs=2, choices=WORKLOAD_NAMES, required=True)
    parser.add_argument("--task-timeout", type=float, default=180)
    parser.add_argument("--max-requests", type=int, default=16)
    parser.add_argument("--cpu", type=int)
    parser.add_argument("--wake-paths", action="store_true",
                        help="record kernel stack IDs at target wakeups and their symbol names")
    parser.add_argument("--classify-wakes", action="store_true",
                        help="classify wake candidates before enqueue with phase binding (implies --wake-paths)")
    parser.add_argument("--real-policy", choices=("off", "single", "process", "refined"),
                        help="evaluate real-agent preference with the same classifier and lifecycle hooks in every mode")
    parser.add_argument("--queue-depths", action="store_true",
                        help="sample preferred and ordinary queue depths for an explicit real policy")
    args = parser.parse_args()
    if args.queue_depths and args.real_policy is None:
        parser.error("--queue-depths requires --real-policy")
    args.classify_wakes = args.classify_wakes or args.real_policy is not None
    args.wake_paths = args.wake_paths or args.classify_wakes
    if os.geteuid() != 0 or args.uid <= 0:
        parser.error("root runner and non-root target UID required")
    if not 30 <= args.task_timeout <= 180 or not 2 <= args.max_requests <= 16:
        parser.error("task timeout 30..180 seconds and model attempt limit 2..16 required")
    if state()["state"] != "disabled":
        parser.error("refusing to replace an active scheduler")
    account = pwd.getpwuid(args.uid)
    args.output, args.codex = args.output.resolve(), args.codex.resolve()
    if not args.codex.is_file() or not (ROOT / "build/scx_agent").is_file():
        parser.error("missing Codex or built scheduler")
    allowed = os.sched_getaffinity(0)
    args.cpu = min(allowed) if args.cpu is None else args.cpu
    if args.cpu not in allowed:
        parser.error("CPU outside allowed affinity")
    env = user_environment(account)
    version_probe = subprocess.run([str(args.codex), "--version"], capture_output=True,
        text=True, timeout=10, stdin=subprocess.DEVNULL, env=env,
        user=account.pw_uid, group=account.pw_gid, extra_groups=[])
    version = re.fullmatch(r"codex-cli ([0-9]+\.[0-9]+\.[0-9]+(?:[-+][\w.+-]+)?)", version_probe.stdout.strip())
    if version_probe.returncode or not version:
        parser.error("could not identify the installed Codex version")
    args.output.mkdir(parents=True, exist_ok=False)
    policy_info = {"observer_only": args.real_policy in (None, "off")}
    if args.real_policy is not None:
        policy_info["real_policy"] = args.real_policy
    if args.queue_depths:
        policy_info["queue_depths"] = True
    result = {"ok": False, "synthetic": False, **policy_info, "uid": args.uid,
              "task_count": 0, "background_count": 0, "tasks": []}
    metadata = {"utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "before": state(), "cpu": args.cpu, "uid": args.uid,
                "workloads": args.workloads, "task_timeout_seconds": args.task_timeout,
                "max_model_attempts_per_agent": args.max_requests,
                "model_budget_enforcement": "poll hook metadata every 250ms; an extra attempt may start before termination",
                "codex_version": version.group(1), "wake_paths": args.wake_paths,
                "classify_wakes": args.classify_wakes,
                "restrictions": restrictions_manifest(version.group(1)), "config_arguments": config_arguments(),
                "sandbox": "workspace-write; command network disabled",
                "hook_trust": "reviewed inline commands for this invocation only"}
    if args.real_policy is not None:
        metadata.update(policy_info)
    inputs = [ROOT / "Makefile", *ROOT.glob("src/*"), *ROOT.glob("scripts/*.py"),
              *ROOT.glob("tests/*.py"), *ROOT.glob("tests/*.c"), ROOT / "build/scx_agent"]
    write_json(args.output / "source-sha256.json", {
        str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(inputs) if p.is_file()})
    write_json(args.output / "run.json", metadata)
    try:
        preflight = subprocess.run([sys.executable, str(ROOT / "scripts/preflight.py")],
                                   capture_output=True, text=True, check=True, timeout=10)
        (args.output / "environment.json").write_text(preflight.stdout)
        with tempfile.TemporaryDirectory(prefix="cse506-restricted-") as temporary, \
             open(args.output / "scheduler.jsonl", "w") as scheduler_log, \
             open(args.output / "scheduler.stderr", "w") as scheduler_err, \
             open(args.output / "workers.jsonl", "w") as worker_log:
            directory = Path(temporary)
            os.chmod(directory, 0o711)
            runtime_socket = str(directory / "runtime.sock")
            command = [str(ROOT / "build/scx_agent"), "--socket", str(directory / "control.sock"),
                       "--runtime-socket", runtime_socket, "--runtime-uid", str(args.uid),
                       "--duration", "240", "--no-boost"]
            if args.wake_paths:
                command.append("--wake-paths")
            if args.classify_wakes:
                command.append("--classify-wakes")
            if args.real_policy is not None:
                command.extend(["--real-policy", args.real_policy])
            if args.queue_depths:
                command.append("--queue-depths")
            metadata["loader_command"] = command
            loader = subprocess.Popen(command, stdout=scheduler_log, stderr=scheduler_err)
            backgrounds = []
            try:
                ready = time.monotonic() + 10
                while not Path(runtime_socket).exists():
                    if loader.poll() is not None or time.monotonic() >= ready:
                        raise RuntimeError("scheduler_startup_failed")
                    time.sleep(0.05)
                metadata["active"] = state()
                if metadata["active"]["state"] != "enabled" or metadata["active"]["root/ops"] != "agent_demo":
                    raise RuntimeError("unexpected_scheduler")
                loader_uid, loader_euid = process_ids(loader.pid)
                emit(worker_log, {"type": "run_start", "synthetic": False, **policy_info,
                    "uid": args.uid, "cpu": args.cpu, "tasks_requested": 2,
                    "runner_uid": os.getuid(), "runner_euid": os.geteuid(),
                    "loader_pid": loader.pid, "loader_uid": loader_uid, "loader_euid": loader_euid,
                    "ts_ns": time.monotonic_ns()})
                for _ in range(2):
                    background = [sys.executable, str(ROOT / "scripts/codex_exec_child.py"),
                                  "--background", "--cpu", str(args.cpu), "--seconds", "220"]
                    backgrounds.append(subprocess.Popen(background, stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=directory, env=env,
                        user=account.pw_uid, group=account.pw_gid, extra_groups=[], start_new_session=True))
                deadline = time.monotonic() + 220
                with ThreadPoolExecutor(max_workers=2) as pool:
                    futures = [pool.submit(launch_agent, i, name, args, account, env, directory,
                                           runtime_socket, deadline) for i, name in enumerate(args.workloads)]
                    failures = []
                    for future in futures:
                        try:
                            result["tasks"].append(future.result())
                        except Exception as exc:
                            failures.append(type(exc).__name__)
                    result["task_count"] = len(result["tasks"])
                    result["ok"] = not failures and all(task["ok"] for task in result["tasks"])
                    if failures:
                        result["task_errors"] = failures
            finally:
                for process in backgrounds:
                    try:
                        finish_background(process, worker_log)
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
                metadata["loader_returncode"], metadata["after"] = loader.returncode, state()
                result["state_after"] = metadata["after"]["state"]
                if loader.returncode or result["state_after"] != "disabled":
                    result["ok"] = False
                    result["cleanup_error"] = "scheduler_cleanup_failed"
                emit(worker_log, {"type": "run_result", **result})
    except Exception as exc:
        result["ok"] = False
        result["error_class"] = type(exc).__name__
    finally:
        write_json(args.output / "run.json", metadata)
        write_json(args.output / "result.json", result)
        own_tree(args.output, account)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
