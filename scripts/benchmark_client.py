#!/usr/bin/env python3
"""Run one unprivileged, pinned native Codex session in a restored benchmark workspace."""
import argparse
import hashlib
import json
import os
from pathlib import Path
from contextlib import nullcontext
from dataclasses import dataclass
import pwd
import re
import shlex
import socket
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

# The hook runs with isolated Python so a benchmark checkout cannot shadow its imports.
SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
import restricted_hook as hooks

MODEL = "gpt-6.2-sol"
METER = SCRIPTS / "benchmark_metrics.py"
SHELL_ENV = SCRIPTS / "benchmark_shell_env.sh"
RESTRICTIONS = (
    "Work only in this disposable public source tree. Repair the reported issue and run relevant "
    "local tests. Use only the foreground exec_command shell tool for reading, editing, and "
    "testing files. Run one shell command at a time and wait for its result. If the tool returns "
    "an unfinished session, poll it until completion before starting another command. Do not "
    "use apply_patch as a separate tool, subagents, web search, MCP, networking, package "
    "downloads, detached jobs, or nested Codex. Leave your changes in the workspace."
)


FOREGROUND_PROFILE = "foreground-shell-v2"
NATIVE_PROFILE = "native-tools-v3"
FOREGROUND_PROMPT = (
    "For this measured run, use a single synchronous exec_command with login=false and "
    "yield_time_ms=30000 for each shell action. Use ordinary Python file operations or sed for "
    "edits. The in-process apply_patch operation cannot be measured by this experiment. Do "
    "not invoke apply_patch or applypatch, either directly or through a shell. Keep commands "
    "in the foreground and choose focused local tests. Respect all native approval decisions "
    "and sandbox restrictions."
)
# The native exec handler intercepts bare patch text and a patch heredoc, optionally after cd.
PATCH_COMMAND = re.compile(r"^\s*(?:cd\s+[^\n;&|]+?\s*&&\s*)?(?:apply_patch|applypatch)(?=[\s<]|$)")


@dataclass(frozen=True)
class EvaluationPlacement:
    """An offline trial's native launch channel, workload CPUs and selected scheduler."""

    fd: int
    policy: str
    cpus: tuple[int, ...]
    runtime_socket: str | None = None

    def __post_init__(self):
        if (self.policy not in ("B1", "B2", "B3") or type(self.fd) is not int or self.fd < 3
                or not isinstance(self.cpus, tuple) or not self.cpus
                or any(type(cpu) is not int or cpu < 0 for cpu in self.cpus)
                or tuple(sorted(set(self.cpus))) != self.cpus):
            raise ValueError("invalid evaluation placement")
        if (self.policy == "B1") != (self.runtime_socket is None):
            raise ValueError("runtime socket required only for custom schedulers")
        if self.runtime_socket is not None:
            path = Path(self.runtime_socket)
            if not path.is_absolute() or path != path.resolve(strict=True) or not path.is_socket():
                raise ValueError("invalid evaluation runtime socket")
        if not stat.S_ISSOCK(os.fstat(self.fd).st_mode):
            raise ValueError("invalid evaluation launch channel")
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET, 0, fileno=os.dup(self.fd)) as channel:
            if (channel.getsockopt(socket.SOL_SOCKET, socket.SO_DOMAIN) != socket.AF_UNIX or
                    channel.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_SEQPACKET):
                raise ValueError("invalid evaluation launch channel")
            channel.getpeername()

    @property
    def scheduling_class(self):
        return os.SCHED_OTHER if self.policy == "B1" else 7


def mark_ineligible(directory, reason):
    try:
        with (directory / "measurement-error").open("x", encoding="ascii") as stream:
            stream.write(reason)
    except FileExistsError:
        pass


def benchmark_prompt(problem_statement):
    if not isinstance(problem_statement, str) or not problem_statement.strip() or len(problem_statement.encode()) > 120000:
        raise ValueError("expected a bounded public problem statement")
    return f"Resolve the following benchmark issue.\n\n{problem_statement.strip()}\n\n{RESTRICTIONS}"


def guard_hook(expected, directory, profile="legacy"):
    from benchmark_metrics import finish_tool, prepare_tool

    fd = None
    failed = True
    entry = time.monotonic_ns()
    try:
        record, payload = hooks.collect(sys.stdin.buffer.read(hooks.probe.MAX_INPUT + 1), entry)
        fd, state = hooks.locked_state(directory / "guard-state.json")
        foreground = profile == FOREGROUND_PROFILE
        tool_input = payload.get("tool_input")
        cmd = tool_input.get("command") if isinstance(tool_input, dict) else None
        excluded = (foreground and expected == "PreToolUse" and record.get("tool_name") == "Bash" and
                    isinstance(cmd, str) and (PATCH_COMMAND.match(cmd) or cmd.lstrip().startswith("*** Begin Patch")))
        # Run all ordinary native guard checks before imposing the extra research restriction.
        # A denied edit never opens the real accounting slot.
        guard = hooks.advance(record, payload, state.copy() if excluded else state)
        if excluded and guard["decision"] == "allow":
            guard.update(decision="deny", reason="unmeasured_native_patch")
        if record["event"] != expected:
            guard["violations"].append("unexpected_event")
        if expected in ("PreToolUse", "PostToolUse") and record.get("tool_name") != "Bash":
            guard["violations"].append("non_shell_tool")
        failed = bool(state.get("failed") or guard["violations"] or guard["phase_overlap"] or guard["decision"] == "deny")
        try:
            if expected == "PreToolUse" and not failed:
                prepare_tool(directory / "tool-usage", record["tool_key"], payload["tool_input"]["command"])
            if expected == "PostToolUse" and not failed:
                finish_tool(directory / "tool-usage", record["tool_key"])
        except (ValueError, OSError):
            if not foreground:
                raise
            guard["violations"].append("tool_cpu_receipt_failure")
            failed = True
        state["failed"] = failed
        data = json.dumps(state, sort_keys=True).encode()
        os.lseek(fd, 0, os.SEEK_SET)
        if os.write(fd, data) != len(data):
            raise OSError("short guard state write")
        os.ftruncate(fd, len(data))
        record["policy"] = os.sched_getscheduler(0)
        record["affinity"] = sorted(os.sched_getaffinity(0))
        record["write_ns"] = time.monotonic_ns()
        hooks.probe.append_record(directory / "hooks.jsonl", record)
        if foreground and failed:
            mark_ineligible(directory, "foreground_measurement_invalid")
        elif (foreground and expected == "PreModelRequest" and state["model_starts"] >= 6
              and state["tool_starts"] == 0):
            # The preceding five exchanges had a full opportunity to submit a measurable tool.
            mark_ineligible(directory, "foreground_no_tool_progress")
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
        failed = True
        if profile == FOREGROUND_PROFILE:
            mark_ineligible(directory, "foreground_measurement_invalid")
    finally:
        if fd is not None:
            os.close(fd)
    if expected == "PreToolUse" and failed:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": expected, "permissionDecision": "deny",
                         "permissionDecisionReason": "The experiment requires a single measured foreground shell command."}}))
        return 0
    if expected == "Stop" and not failed:
        print("{}")
    return int(failed)


def command_for(codex, workspace, run_dir, endpoint, *, runtime=None, runtime_overrides=(), profile="legacy", catalog_path=None):
    from restricted_config import config_arguments
    from run_restricted_demo import provider_arguments

    grants = {":minimal": "read", str(codex): "read", str(workspace): "write"}
    shell_settings = []
    if profile != NATIVE_PROFILE:
        grants.update({str(METER): "read", str(SHELL_ENV): "read", str(run_dir / "tool-usage"): "write"})
        # This host's Bash skips BASH_ENV when launched from an empty environment at SHLVL 0.
        shell_settings = ["-c", 'shell_environment_policy.set.SHLVL="1"',
                          "-c", f'shell_environment_policy.set.BASH_ENV={json.dumps(str(SHELL_ENV))}',
                          "-c", f'shell_environment_policy.set.CSE506_BENCHMARK_USAGE={json.dumps(str(run_dir / "tool-usage"))}']
    elif catalog_path is None:
        raise ValueError("native tools require pinned model capability metadata")
    else:
        shell_settings = ["-c", f"model_catalog_json={json.dumps(str(catalog_path))}"]
    if runtime is not None:
        grants[str(runtime)] = "read"
    table = ", ".join(f"{json.dumps(path)}={json.dumps(access)}" for path, access in grants.items())
    settings = ('default_permissions="fixture"', "permissions.fixture.filesystem={ " + table + " }",
                "permissions.fixture.network.enabled=false")
    command = [str(codex), "--no-daemon", "-a", "never", "exec", "--ignore-user-config", "--ephemeral",
               "--skip-git-repo-check", "--json", "--dangerously-bypass-hook-trust", "--enable", "hooks",
               "-C", str(workspace), *config_arguments(hosted_settings=settings),
               *shell_settings,
               *provider_arguments(endpoint, False, model=MODEL), "-c", 'model_reasoning_effort="medium"']
    for setting in runtime_overrides:
        command.extend(["-c", setting])
    for event in sorted(hooks.EVENTS):
        handler = shlex.join([sys.executable, "-IB", str(SCRIPTS / "benchmark_client.py"),
                              "--hook", event, str(run_dir), *([profile] if profile != "legacy" else [])])
        command += ["-c", f"hooks.{event}=[{{hooks=[{{type=\"command\",command={json.dumps(handler)},timeout=5}}]}}]"]
    # stdin avoids exposing benchmark prompts in the process table.
    return [*command, "-"]


def check_workspace(workspace, run_dir):
    from replay_private_controls import private_tape_location

    if (workspace != workspace.resolve(strict=True) or not workspace.is_dir() or
            workspace.stat().st_uid != os.geteuid() or stat.S_IMODE(workspace.stat().st_mode) != 0o700):
        raise ValueError("expected private restored workspace owned by the client")
    if (not private_tape_location(run_dir / "hooks.jsonl", reading=False) or any(run_dir.iterdir())
            or workspace == run_dir or workspace.is_relative_to(run_dir) or run_dir.is_relative_to(workspace)):
        raise ValueError("expected a fresh private run directory disjoint from the workspace")
    # Codex reads repository-scoped configuration separately from the user's config.
    for path in (workspace, *workspace.parents):
        if any((path / sub).exists() for sub in (".codex/config.toml", ".codex/hooks.json", ".agents/skills")):
            raise ValueError("workload path includes local client configuration")


def read_outcomes(stream):
    stream.seek(0)
    outcomes, turns = [], 0
    for line in stream:
        item = json.loads(line)
        if item.get("type") == "turn.failed":
            raise ValueError("native turn failed")
        if item.get("type") == "turn.completed":
            turns += 1
        if item.get("type") != "item.completed":
            continue
        action = item["item"]
        if action.get("type") in ("file_change", "mcp_tool_call", "web_search", "collab_tool_call"):
            raise ValueError("unexpected native tool")
        if action.get("type") == "command_execution":
            code, output = action.get("exit_code"), action.get("aggregated_output")
            if type(code) is not int or not isinstance(output, str):
                raise ValueError("incomplete native command")
            outcomes.append({"exit_code": code, "output_sha256": hashlib.sha256(output.encode()).hexdigest()})
    if turns != 1 or not outcomes:
        raise ValueError("missing native turn or command")
    return outcomes


def workflow_counts(rows, output):
    """Describe a failed native lifecycle without retaining commands or provider output."""
    starts = [row for row in rows if row.get("event") == "PreToolUse"]
    counts = {
        "denied_shell_attempts": sum(row.get("tool_name") == "Bash" and
                                     row["guard"]["decision"] == "deny" for row in starts),
        "opened_shells": sum(row.get("tool_name") == "Bash" and
                             row["guard"]["decision"] == "allow" for row in starts),
        "completed_shell_hooks": sum(row.get("event") == "PostToolUse" and
                                     row.get("tool_name") == "Bash" for row in rows),
        "phase_overlaps": sum(row["guard"].get("phase_overlap") is True for row in rows),
        "unfinished_at_stop": sum(row.get("event") == "Stop" and "stop_with_active_work" in
                                  row["guard"]["violations"] for row in rows),
        "shell_cli_completions": 0, "file_change_cli_completions": 0,
    }
    output.seek(0)
    for line in output:
        try:
            row = json.loads(line)
        except (UnicodeError, ValueError):
            continue
        if isinstance(row, dict) and row.get("type") == "item.completed" and isinstance(row.get("item"), dict):
            kind = row["item"].get("type")
            counts["shell_cli_completions"] += kind == "command_execution"
            counts["file_change_cli_completions"] += kind == "file_change"
    return counts


def run_client(*, workspace, prompt, endpoint, codex, cpu, run_dir, timeout=1200, runtime=None, instance=None,
               profile="legacy", native_home_layout=None, evaluation=None, diagnose_shell_commands=()):
    """Launch a single restored trial. An external controller owns the relay and independent grading."""
    from benchmark_metrics import summarize
    from replay_local_checks import _hook_sequence
    from restricted_config import public_client_environment, restrict_client_tcp_port
    from run_real_demo import stop_group
    from run_restricted_demo import model_endpoint

    if diagnose_shell_commands != ():
        from benchmark_e2e_cli_diagnostic import command_digests
        command_digests(diagnose_shell_commands)
        if (profile != NATIVE_PROFILE or not isinstance(evaluation, EvaluationPlacement)
                or evaluation.policy != "B1"):
            raise ValueError("diagnostic shell capture requires native B1 evaluation")
    workspace, run_dir = Path(workspace).absolute(), Path(run_dir).absolute()
    check_workspace(workspace, run_dir)
    from benchmark_protocol import STABLE_NATIVE_HOME_LAYOUT
    if native_home_layout is not None and (native_home_layout != STABLE_NATIVE_HOME_LAYOUT or profile != NATIVE_PROFILE):
        raise ValueError("unsupported native home layout")
    if profile not in ("legacy", FOREGROUND_PROFILE, NATIVE_PROFILE):
        raise ValueError("unknown native workflow profile")
    if profile == FOREGROUND_PROFILE:
        prompt += "\n\n" + FOREGROUND_PROMPT
    if profile == NATIVE_PROFILE:
        from benchmark_native_session import RESTRICTIONS as native_restrictions
        # The stable prompt builder serves old recordings. Replace its shell-only suffix for this profile.
        prompt = prompt.removesuffix(RESTRICTIONS).rstrip() + "\n\n" + native_restrictions
    if evaluation is not None and (not isinstance(evaluation, EvaluationPlacement) or
            profile != NATIVE_PROFILE or native_home_layout != STABLE_NATIVE_HOME_LAYOUT or
            cpu != evaluation.cpus[0]):
        raise ValueError("evaluation requires frozen native workflow and matching representative CPU")
    if (os.geteuid() == 0 or os.getuid() != os.geteuid() or
            (evaluation is None and cpu not in os.sched_getaffinity(0))):
        raise ValueError("expected an unprivileged Linux user and an available CPU")
    if type(timeout) is not int or not 1 <= timeout <= 3600:
        raise ValueError("invalid native timeout")
    ext_state = Path("/sys/kernel/sched_ext/state")
    if evaluation is not None:
        from benchmark_e2e_observe import scheduler_matches, scheduler_state
        actual = scheduler_state()
        if not scheduler_matches(actual, actual, evaluation.policy):
            raise ValueError("unexpected evaluation scheduler")
    elif ext_state.exists() and ext_state.read_text().strip() != "disabled":
        raise ValueError("EEVDF measurement requires sched_ext disabled")
    endpoint = model_endpoint(endpoint)
    port = urlsplit(endpoint).port
    codex = Path(codex).resolve(strict=True)
    if (runtime is None) != (instance is None):
        raise ValueError("runtime and instance must be supplied together")
    runtime_overrides, runtime_image = (), None
    if runtime is not None:
        from benchmark_python import runtime_settings

        runtime = Path(runtime)
        if any(runtime.is_relative_to(path) or path.is_relative_to(runtime) for path in (workspace, run_dir)):
            raise ValueError("runtime must be separate from workspace and run directory")
        runtime_overrides, runtime_image = runtime_settings(runtime, workspace, instance)
    env = public_client_environment(pwd.getpwuid(os.getuid()))
    home = run_dir / "home"
    home.mkdir(mode=0o700)
    if native_home_layout is None:
        (home / ".codex").mkdir(mode=0o700)
    catalog_path, catalog_sha256 = None, None
    if profile == NATIVE_PROFILE:
        from benchmark_native_catalog import prepare_catalog
        catalog_path, catalog_sha256 = prepare_catalog(run_dir, codex)
    else:
        (run_dir / "tool-usage").mkdir(mode=0o700)
    env.update(HOME=str(home), CODEX_HOME=str(home / ".codex"))
    command = command_for(codex, workspace, run_dir, endpoint, runtime=runtime, runtime_overrides=runtime_overrides, profile=profile, catalog_path=catalog_path)

    def restrict():
        os.sched_setaffinity(0, {cpu})
        os.sched_setscheduler(0, os.SCHED_OTHER, os.sched_param(0))
        restrict_client_tcp_port(port)

    with codex.open("rb") as binary:
        executable_digest = hashlib.file_digest(binary, "sha256").hexdigest()
    environment = {"codex_sha256": executable_digest, "model": MODEL, "effort": "medium", "mode": "standard", "uid": os.getuid(),
                   "cpu": cpu, "policy": os.SCHED_OTHER}
    if evaluation is not None:
        environment.update(affinity=list(evaluation.cpus), policy=evaluation.scheduling_class)
        if evaluation.runtime_socket is not None:
            # The trusted hooks already read this private guard state. Its contents
            # are outside the model's filesystem grants and native command line.
            state = hooks.initial_state()
            state["evaluation_runtime_socket"] = evaluation.runtime_socket
            with (run_dir / "guard-state.json").open("x", encoding="utf-8") as guard:
                os.fchmod(guard.fileno(), 0o600)
                json.dump(state, guard)
    if profile == FOREGROUND_PROFILE:
        environment["workflow_profile"] = profile
    if runtime_image is not None:
        environment["runtime_image"] = runtime_image
    if profile == NATIVE_PROFILE:
        from benchmark_native_session import execute
        from benchmark_native_home import stable_native_home
        environment["catalog_sha256"] = catalog_sha256
        if native_home_layout is not None:
            environment["native_home_layout"] = native_home_layout
        with (stable_native_home(workspace) if native_home_layout else nullcontext(home / ".codex")) as codex_home:
            env["CODEX_HOME"] = str(codex_home)
            launch = {"evaluation_fd": evaluation.fd} if evaluation is not None else {}
            if diagnose_shell_commands:
                launch["diagnose_shell_commands"] = diagnose_shell_commands
            return execute(command=command, workspace=workspace, prompt=prompt, run_dir=run_dir, env=env,
                           restrict=restrict, timeout=timeout, environment=environment, **launch)
    with tempfile.TemporaryFile(dir=run_dir) as output:
        started = time.monotonic_ns()
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=output, stderr=subprocess.DEVNULL,
                                   cwd=workspace, env=env, close_fds=True, start_new_session=True, preexec_fn=restrict)
        expired, local_failure = False, None
        try:
            if profile == "legacy":
                process.communicate(prompt.encode(), timeout=timeout)
            else:
                # Only the trusted native hook can write outside the workload/receipt mounts.
                # A network request could already be in flight at this polling boundary.
                failure = run_dir / "measurement-error"
                data = prompt.encode()
                deadline = time.monotonic() + timeout
                while True:
                    if failure.exists():
                        reason = failure.read_text()
                        local_failure = (reason if reason == "foreground_no_tool_progress"
                                         else "foreground_measurement_invalid")
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        expired = True
                        break
                    try:
                        process.communicate(data, timeout=min(remaining, 0.1))
                        break
                    except subprocess.TimeoutExpired:
                        data = None
            finished = time.monotonic_ns()
        except subprocess.TimeoutExpired:
            expired = True
            finished = time.monotonic_ns()
        finally:
            stop_group(process)
        result = {**environment, "ok": False, "pid": process.pid, "timed_out": expired,
                  "returncode": process.returncode, "started_ns": started, "finished_ns": finished,
                  "model_requests": 0, "tool_calls": 0, "outcomes": [], "events": []}
        journal = run_dir / "hooks.jsonl"
        rows = [json.loads(line) for line in journal.read_text().splitlines()] if journal.exists() else []
        result["model_requests"] = sum(row["event"] == "PreModelRequest" for row in rows)
        result["tool_calls"] = sum(row["event"] == "PostToolUse" for row in rows)
        if local_failure:
            return dict(result, error=local_failure, workflow_counts=workflow_counts(rows, output))
        if expired or process.returncode != 0:
            result["error"] = "timeout" if expired else "native_exit"
            return result
        try:
            events, tools, _, _ = _hook_sequence(rows, started, finished)
            if not all(row.get("uid") == row.get("euid") == os.getuid() and
                       (row.get("nearest_codex_ancestor") or {}).get("pid") == process.pid and
                       row.get("affinity") == [cpu] and row.get("policy") == os.SCHED_OTHER for row in rows):
                raise ValueError("native hook identity")
            if json.loads((run_dir / "guard-state.json").read_text())["failed"]:
                raise ValueError("guard failed")
            outcomes = read_outcomes(output)
            if len(tools) != len(outcomes):
                raise ValueError("missing command")
        except (ValueError, TypeError, KeyError, OSError):
            return dict(result, error="invalid_native_workflow", workflow_counts=workflow_counts(rows, output))
        try:
            metrics = summarize(run_dir, started, finished)
        except (ValueError, TypeError, KeyError, OSError):
            return dict(result, error="invalid_tool_cpu_accounting")
        return dict(result, ok=True, metrics=metrics, outcomes=outcomes, events=events,
                    command_sha256=[t["command_sha256"] for t in tools])


def main():
    if len(sys.argv) == 5 and sys.argv[1] == "--hook" and sys.argv[2] in hooks.EVENTS and sys.argv[4] == NATIVE_PROFILE:
        from benchmark_native_session import native_hook
        return native_hook(sys.argv[2], Path(sys.argv[3]))
    if (len(sys.argv) in (4, 5) and sys.argv[1] == "--hook" and sys.argv[2] in hooks.EVENTS
            and (len(sys.argv) == 4 or sys.argv[4] == FOREGROUND_PROFILE)):
        return guard_hook(sys.argv[2], Path(sys.argv[3]), *sys.argv[4:])
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("workspace", "prompt-file", "codex", "run-dir"):
        parser.add_argument("--" + flag, required=True, type=Path)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--runtime", type=Path, help="optional read-only instance Python runtime")
    parser.add_argument("--instance", help="SWE-bench ID for the runtime")
    from benchmark_protocol import STABLE_NATIVE_HOME_LAYOUT
    parser.add_argument("--native-home-layout", choices=(STABLE_NATIVE_HOME_LAYOUT,))
    parser.add_argument("--profile", choices=("legacy", FOREGROUND_PROFILE, NATIVE_PROFILE), default="legacy")
    parser.add_argument("--cpu", required=True, type=int)
    parser.add_argument("--timeout", default=1200, type=int)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        result = run_client(workspace=args.workspace, prompt=benchmark_prompt(args.prompt_file.read_text()),
                            endpoint=args.endpoint, codex=args.codex, cpu=args.cpu, run_dir=args.run_dir,
                            timeout=args.timeout, runtime=args.runtime, instance=args.instance, profile=args.profile,
                            native_home_layout=args.native_home_layout)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        result = {"ok": False, "error": type(exc).__name__}
    print(json.dumps(result, sort_keys=True))
    return int(not result["ok"])


if __name__ == "__main__":
    sys.exit(main())
