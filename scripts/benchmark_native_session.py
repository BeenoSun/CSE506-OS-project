"""Observe serialized native Codex model, Bash and patch operations under ordinary tool permissions."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

import restricted_hook as hooks
from benchmark_native_metrics import sample_tree, summarize_native
from run_real_demo import stop_group


PROFILE = "native-tools-v3"
RESTRICTIONS = (
    "Work only in the disposable public source checkout. Repair the reported issue and run relevant "
    "focused local tests. Use the ordinary native shell and apply_patch tools. Perform one foreground "
    "tool action at a time and wait for its result. Use login=false and yield_time_ms=30000 for shell "
    "commands. Honor all native sandbox, safety and approval decisions. Do not start subagents, detached "
    "jobs, nested Codex, package downloads, network calls, web search or MCP tools. Leave your edits "
    "in the checkout."
)
MAX_LINE = 32 * 1024 * 1024


def read_rows(path):
    if not path.exists():
        return []
    with path.open("rb") as stream:
        return [json.loads(line) for line in stream]


def stop_marker(directory, category):
    try:
        with (directory / "measurement-error").open("x", encoding="ascii") as out:
            out.write(category)
    except FileExistsError:
        pass


def tool_guard(record, payload, state, directory):
    """A PreToolUse intent is not evidence that the native operation actually ran."""
    event = record["event"]
    guard = {"decision": "observe", "reason": "ok", "violations": [], "tool_overlap": False,
             "model_overlap": False, "phase_overlap": False}
    if not record.get("valid_json") or not record.get("request_key") or not record.get("tool_key"):
        guard["violations"].append("invalid_hook_identity")
    name = record.get("tool_name")
    if name not in ("Bash", "apply_patch"):
        guard["violations"].append("unsupported_tool")
    if event == "PreToolUse":
        reason = hooks.command_guard(payload, name) if name in ("Bash", "apply_patch") else "unsupported_tool"
        if state["models"]:
            guard["phase_overlap"] = True
            reason = "overlapping_model_and_tool"
        items = read_rows(directory / "native-tools.jsonl")
        pending = state.get("native_intent")
        if items and items[-1]["event"] == "item.started":
            guard["tool_overlap"] = True
            reason = "overlapping_tools"
        elif pending:
            # Intercepted shell patches have no PostToolUse. A real completed native
            # item closes that attempt before another local action may be admitted.
            completed = any(row["event"] == "item.completed" and row["ts_ns"] >= pending["entry_ns"]
                            for row in items)
            if not completed:
                guard["tool_overlap"] = True
                reason = "overlapping_tools"
        guard.update(decision="deny" if reason or guard["violations"] else "allow", reason=reason or "ok")
        if guard["decision"] == "allow":
            state["native_intent"] = {"key": record["tool_key"], "entry_ns": record["entry_ns"]}
            state["tool_starts"] += 1
    elif (state.get("native_intent") or {}).get("key") == record.get("tool_key"):
        state["native_intent"] = None
    record["guard"] = guard
    return guard


def native_hook(expected, directory):
    entry = time.monotonic_ns()
    fd = None
    failed = True
    try:
        row, payload = hooks.collect(sys.stdin.buffer.read(hooks.probe.MAX_INPUT + 1), entry)
        fd, state = hooks.locked_state(directory / "guard-state.json")
        event = row["event"]
        if event in ("PreToolUse", "PostToolUse"):
            guard = tool_guard(row, payload, state, directory)
        else:
            guard = hooks.advance(row, payload, state)
            if event == "PreModelRequest":
                # An intent alone might have been rejected by the native client. Whole-run
                # verification compares actual CLI tool intervals with model boundaries.
                state["native_intent"] = None
        if event != expected:
            guard["violations"].append("hook_event_mismatch")
        failed = bool(state.get("failed") or guard["violations"] or guard["decision"] == "deny")
        state["failed"] = failed
        row["policy"] = os.sched_getscheduler(0)
        row["affinity"] = sorted(os.sched_getaffinity(0))
        row["native_cpu"] = sample_tree(row["nearest_codex_ancestor"]["pid"])
        data = json.dumps(state, sort_keys=True).encode()
        os.lseek(fd, 0, os.SEEK_SET)
        if os.write(fd, data) != len(data):
            raise OSError("short native hook state write")
        os.ftruncate(fd, len(data))
        row["write_ns"] = time.monotonic_ns()
        hooks.probe.append_record(directory / "hooks.jsonl", row)
        if failed:
            stop_marker(directory, "native_workflow_invalid")
        elif event == "PreModelRequest" and state["model_starts"] >= 6:
            if not (directory / "native-tools.jsonl").exists():
                stop_marker(directory, "native_no_tool_progress")
    except (OSError, KeyError, TypeError, ValueError, RuntimeError):
        failed = True
        stop_marker(directory, "native_observation_failed")
    finally:
        if fd is not None:
            os.close(fd)
    if expected == "PreToolUse" and failed:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": expected, "permissionDecision": "deny",
                         "permissionDecisionReason": "Only serialized local Bash and native patch actions are available."}}))
        return 0
    if expected == "Stop" and not failed:
        print("{}")
    return int(failed)


def observe_output(stream, directory, workspace, pid, totals):
    from benchmark_native_actions import action_row

    try:
        while line := stream.readline(MAX_LINE + 1):
            received = time.monotonic_ns()
            if len(line) > MAX_LINE or not line.endswith(b"\n"):
                raise ValueError("incomplete or oversized native CLI row")
            parsed = json.loads(line)
            if parsed.get("type") in totals:
                totals[parsed["type"]] += 1
            action = action_row(parsed, workspace, received)
            if action is not None:
                action["native_cpu"] = sample_tree(pid)
                hooks.probe.append_record(directory / "native-tools.jsonl", action)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        stop_marker(directory, "native_observation_failed")


def execute(*, command, workspace, prompt, run_dir, env, restrict, timeout, environment):
    from benchmark_native_actions import validate_actions

    totals = {"turn.completed": 0, "turn.failed": 0}
    with tempfile.TemporaryFile(dir=run_dir) as input_stream:
        input_stream.write(prompt.encode())
        input_stream.seek(0)
        started = time.monotonic_ns()
        proc = subprocess.Popen(command, stdin=input_stream, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                cwd=workspace, env=env, close_fds=True, start_new_session=True, preexec_fn=restrict)
        reader = threading.Thread(target=observe_output, args=(proc.stdout, run_dir, workspace, proc.pid, totals))
        reader.start()
        timeout_hit = False
        deadline = time.monotonic() + timeout
        marker = run_dir / "measurement-error"
        try:
            while proc.poll() is None and not marker.exists():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timeout_hit = True
                    break
                try:
                    proc.wait(timeout=min(remaining, 0.1))
                except subprocess.TimeoutExpired:
                    pass
        finally:
            finished = time.monotonic_ns()
            stop_group(proc)
            reader.join(timeout=5)
            proc.stdout.close()
    rows = read_rows(run_dir / "hooks.jsonl")
    items = read_rows(run_dir / "native-tools.jsonl")
    result = dict(environment, ok=False, started_ns=started, finished_ns=finished, timed_out=timeout_hit,
                  returncode=proc.returncode, pid=proc.pid, workflow_profile=PROFILE,
                  model_requests=sum(row["event"] == "PreModelRequest" for row in rows),
                  tool_calls=sum(row["event"] == "item.completed" for row in items),
                  events=[row["event"] for row in rows], actions=[])
    if marker.exists():
        reason = marker.read_text()
        return dict(result, error=reason if reason in ("native_observation_failed", "native_no_tool_progress")
                    else "invalid_native_workflow")
    if timeout_hit or proc.returncode or reader.is_alive():
        return dict(result, error="timeout" if timeout_hit else "native_exit")
    if totals != {"turn.completed": 1, "turn.failed": 0}:
        return dict(result, error="invalid_native_workflow")
    try:
        if not all(row.get("uid") == row.get("euid") == os.getuid() and
                   (row.get("nearest_codex_ancestor") or {}).get("pid") == proc.pid and
                   row.get("affinity") == [environment["cpu"]] and row.get("policy") == os.SCHED_OTHER for row in rows):
            raise ValueError("invalid native hook identity")
        actions = validate_actions(items, rows, started, finished)
    except (ValueError, KeyError, OSError, TypeError):
        return dict(result, error="invalid_native_workflow")
    try:
        metrics = summarize_native(run_dir, started, finished)
    except (ValueError, KeyError, OSError, TypeError, RuntimeError):
        return dict(result, error="invalid_tool_cpu_accounting")
    return dict(result, ok=True, actions=actions, metrics=metrics)
