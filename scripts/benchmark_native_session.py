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
from benchmark_native_metrics import UnstableNativeTree, sample_tree, summarize_native, unavailable_cli_sample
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
OBSERVATION_SITES = frozenset({
    "cli_read", "cli_decode", "cli_event", "cli_action", "cli_sample", "cli_write",
    "hook_input", "hook_guard", "hook_policy", "hook_sample", "hook_write",
})
OBSERVATION_CAUSES = frozenset({
    "error_event", "turn_failed", "invalid_json", "permission_denied",
    "process_gone", "os_error", "invalid_evidence", "runtime_error",
})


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


def observation_failure(directory, site, cause, category="native_observation_failed"):
    """Keep the first fixed diagnostic, never provider text, command output or an exception string."""
    if site not in OBSERVATION_SITES or cause not in OBSERVATION_CAUSES:
        raise ValueError("invalid observation diagnostic")
    try:
        with (directory / "native-observation.json").open("x", encoding="ascii") as stream:
            json.dump({"site": site, "cause": cause}, stream)
    except FileExistsError:
        pass
    finally:
        stop_marker(directory, category)


def observation_cause(exc):
    if isinstance(exc, json.JSONDecodeError):
        return "invalid_json"
    if isinstance(exc, PermissionError):
        return "permission_denied"
    if isinstance(exc, (FileNotFoundError, ProcessLookupError)):
        return "process_gone"
    if isinstance(exc, OSError):
        return "os_error"
    return "runtime_error" if isinstance(exc, RuntimeError) else "invalid_evidence"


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
    site = "hook_input"
    try:
        row, payload = hooks.collect(sys.stdin.buffer.read(hooks.probe.MAX_INPUT + 1), entry)
        site = "hook_guard"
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
        profile = Path(state.get("evaluation_runtime_socket") or ".").parent.name.startswith("cse13-scx-")
        if "evaluation_runtime_socket" in state:
            if profile:
                notify_start = time.process_time_ns()
            from benchmark_e2e_policy import publish_hook
            site = "hook_policy"
            publish_hook(row, state, state["evaluation_runtime_socket"])
            if profile:
                row["notify_cpu_ns"] = time.process_time_ns() - notify_start
        failed = bool(state.get("failed") or guard["violations"] or guard["decision"] == "deny")
        state["failed"] = failed
        site = "hook_sample"
        row["policy"] = os.sched_getscheduler(0)
        row["affinity"] = sorted(os.sched_getaffinity(0))
        if profile:
            tree_start = time.process_time_ns()
        row["native_cpu"] = sample_tree(row["nearest_codex_ancestor"]["pid"])
        if profile:
            row["validation_tree_cpu_ns"] = time.process_time_ns() - tree_start
            row["hook_cpu_checkpoint_ns"] = time.process_time_ns()
        site = "hook_write"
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
    except (OSError, KeyError, TypeError, ValueError, RuntimeError) as exc:
        failed = True
        observation_failure(directory, site, observation_cause(exc))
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


def observe_output(stream, directory, workspace, pid, totals, *, evaluation=False, diagnose_shell_commands=()):
    from benchmark_native_actions import action_row

    site = "cli_read"
    try:
        while line := stream.readline(MAX_LINE + 1):
            received = time.monotonic_ns()
            site = "cli_decode"
            if len(line) > MAX_LINE or not line.endswith(b"\n"):
                raise ValueError("incomplete or oversized native CLI row")
            parsed = json.loads(line)
            if not isinstance(parsed, dict):
                raise ValueError("invalid native CLI envelope")
            event = parsed.get("type")
            if event in totals:
                totals[event] += 1
            if event in ("error", "turn.failed"):
                # A refused replay is a real native failure, even when the CLI
                # emits a valid error event before its final turn.failed event.
                cause = "error_event" if event == "error" else "turn_failed"
                observation_failure(directory, "cli_event", cause, "native_cli_failed")
                return
            site = "cli_action"
            action = action_row(parsed, workspace, received)
            if action is not None:
                site = "cli_sample"
                try:
                    action["native_cpu"] = sample_tree(pid)
                except UnstableNativeTree:
                    if not evaluation:
                        raise
                    # A CLI event is genuine even when its optional process-tree
                    # snapshot races with forks/exits. Required phase endpoints
                    # still need real counters in the independent verifier.
                    action["native_cpu"] = unavailable_cli_sample(pid)
                site = "cli_write"
                hooks.probe.append_record(directory / "native-tools.jsonl", action)
                if diagnose_shell_commands and evaluation:
                    from benchmark_e2e_cli_diagnostic import capture_shell
                    capture_shell(directory, workspace, diagnose_shell_commands, action, parsed["item"])
            site = "cli_read"
    except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        observation_failure(directory, site, observation_cause(exc))


def execute(*, command, workspace, prompt, run_dir, env, restrict, timeout, environment, evaluation_fd=None, diagnose_shell_commands=()):
    from benchmark_native_actions import validate_actions

    totals = {"turn.completed": 0, "turn.failed": 0}
    with tempfile.TemporaryFile(dir=run_dir) as input_stream:
        input_stream.write(prompt.encode())
        input_stream.seek(0)
        if evaluation_fd is None:
            started = time.monotonic_ns()
            proc = subprocess.Popen(command, stdin=input_stream, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    cwd=workspace, env=env, close_fds=True, start_new_session=True, preexec_fn=restrict)
        else:
            # The root coordinator gates and watches the already unprivileged
            # Codex child. This separate workload-UID process reads its real output.
            from benchmark_e2e_launch import remote_launch
            proc = remote_launch(evaluation_fd, command, env, input_stream)
            started = proc.started_ns
        observer_options = {"evaluation": evaluation_fd is not None}
        if diagnose_shell_commands:
            observer_options["diagnose_shell_commands"] = diagnose_shell_commands
        reader = threading.Thread(target=observe_output, args=(proc.stdout, run_dir, workspace, proc.pid, totals),
                                  kwargs=observer_options)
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
            if evaluation_fd is not None:
                finished = proc.finished_ns
                if not (type(started) is int and type(finished) is int and
                        0 < started < finished <= time.monotonic_ns()):
                    raise ValueError("invalid native child lifetime")
    rows = read_rows(run_dir / "hooks.jsonl")
    items = read_rows(run_dir / "native-tools.jsonl")
    result = dict(environment, ok=False, started_ns=started, finished_ns=finished, timed_out=timeout_hit,
                  returncode=proc.returncode, pid=proc.pid, workflow_profile=PROFILE,
                  turn_completed=totals == {"turn.completed": 1, "turn.failed": 0},
                  model_requests=sum(row["event"] == "PreModelRequest" for row in rows),
                  tool_calls=sum(row["event"] == "item.completed" for row in items),
                  events=[row["event"] for row in rows], actions=[])
    if marker.exists():
        reason = marker.read_text()
        info = run_dir / "native-observation.json"
        if info.is_file():
            diagnostic = json.loads(info.read_bytes())
            if (diagnostic.get("site") in OBSERVATION_SITES and diagnostic.get("cause") in OBSERVATION_CAUSES):
                result["observation_diagnostic"] = {key: diagnostic[key] for key in ("site", "cause")}
        if reason == "native_cli_failed" and any(
                row.get("event") == "PostModelRequest" and row.get("status") == "failed" for row in rows):
            reason = "native_model_request_failed"
        allowed = ("native_cli_failed", "native_model_request_failed", "native_observation_failed", "native_no_tool_progress")
        return dict(result, error=reason if reason in allowed else "invalid_native_workflow")
    if timeout_hit or proc.returncode or reader.is_alive():
        return dict(result, error="timeout" if timeout_hit else "native_exit")
    if totals != {"turn.completed": 1, "turn.failed": 0}:
        return dict(result, error="invalid_native_workflow")
    try:
        affinity = environment.get("affinity", [environment["cpu"]])
        if not all(row.get("uid") == row.get("euid") == os.getuid() and
                   (row.get("nearest_codex_ancestor") or {}).get("pid") == proc.pid and
                   row.get("affinity") == affinity and row.get("policy") == environment["policy"] for row in rows):
            raise ValueError("invalid native hook identity")
        actions = validate_actions(items, rows, started, finished)
    except (ValueError, KeyError, OSError, TypeError):
        return dict(result, error="invalid_native_workflow")
    try:
        metrics = summarize_native(run_dir, started, finished,
                                   evaluation_cpus=tuple(affinity) if evaluation_fd is not None else None)
    except (ValueError, KeyError, OSError, TypeError, RuntimeError):
        return dict(result, error="invalid_tool_cpu_accounting")
    return dict(result, ok=True, actions=actions, metrics=metrics)
