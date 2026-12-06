#!/usr/bin/env python3
"""Run the native Codex API pilot against a local three-response fixture on Linux.

From the repository root, run python3 tests/manual_api_control.py --codex /path/to/codex
as an ordinary user. The synthetic recorder and offline replay use separate, fresh
native clients. The production TCP-port restriction requires Landlock ABI 4.
"""
import argparse
from contextlib import contextmanager, ExitStack
from functools import partial
import json
import os
from pathlib import Path
import pwd
import shutil
import shlex
import signal
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent / "scripts"))
from replay_api_budget import DEFAULT_MODEL, MAX_REQUESTS
from replay_fidelity import compare_stream_clocks, stream_report
from replay_local_checks import _hook_sequence
from replay_tape import load_tape
from restricted_hook import EVENTS
from restricted_config import (config_arguments, hosted_tool_settings, public_client_environment,
                               restrict_client_tcp_port)
from restricted_workloads import API_INTERVALS_PROFILE, prepare, validate
from run_restricted_demo import model_endpoint, provider_arguments, workspace_source_hashes
from verify_api_usage import verify_usage
from verify_real_demo import read_jsonl


# Match the public API interval fixture in run_restricted_demo.launch_agent.
RESTRICTIONS = ("\nExperiment restrictions: do not create subagents. Use one foreground tool "
                "call at a time, waiting for its result before another. Poll an unfinished "
                "command until it exits before starting anything else. Do not start detached "
                "or background jobs, web searches, MCP tools, network requests, or nested "
                "Codex processes. Only inspect/edit this workspace and run local builds/tests. "
                "You may use parallel compilation within a single foreground build. "
                "First inspect the code and run the existing tests; then repair it, add "
                "regression coverage, and run the tests again. Keep the final response short.")


class ControlError(Exception):
    """Only fixed categories are safe to print from the private test."""


def require(condition, code):
    if not condition:
        raise ControlError(code)


def finish(process):
    if process.poll() is None:
        os.killpg(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=6)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=3)


@contextmanager
def relay(root, mode, project, environment):
    ready = root / (mode + "-ready.json")
    command = [sys.executable, "-B", str(TESTS / "manual_api_stub.py"), str(root / "canary"),
               str(root / "posts.json"), "--mode", mode, "--workload", "intervals", "--private-controls",
               "--ready", str(ready), "--journal", str(root / (mode + ".jsonl")),
               "--tape", str(root / "tapes/intervals.json"), "--workspace", str(project),
               "--cpu", str(max(os.sched_getaffinity(0))), "--max-requests", str(MAX_REQUESTS)]
    descriptors = []
    with ExitStack() as opened:
        if mode == "record":
            reader, writer = os.pipe()
            opened.callback(os.close, reader)
            with os.fdopen(writer, "wb") as stream:
                stream.write(b"sk-proj-" + b"LOCALCONTROLWITHOUTAUTHORITY" * 2 + b"\n")
            ledger = opened.enter_context((root / "ledger.jsonl").open("xb+"))
            descriptors = [reader, ledger.fileno()]
            command.extend(["--public-api", "--api-key-fd", str(reader), "--api-budget-ledger-fd",
                            str(ledger.fileno()), "--api-model", DEFAULT_MODEL])
        process = subprocess.Popen(command, env=environment, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   start_new_session=True, pass_fds=descriptors)
    try:
        deadline = time.monotonic() + 10
        while not ready.exists():
            require(process.poll() is None and time.monotonic() < deadline, mode + "_relay_start")
            time.sleep(.02)
        yield model_endpoint(json.loads(ready.read_bytes())["base_url"])
    finally:
        finish(process)
    require(process.returncode == 0, mode + "_relay_exit")


def native(codex, project, endpoint, prompt, environment, state_path, hook_log):
    command = [str(codex), "--no-daemon", "-a", "never", "exec", "--ignore-user-config", "--ephemeral",
               "--skip-git-repo-check", "--json", "--dangerously-bypass-hook-trust", "--enable", "hooks",
               "-C", str(project),
               *config_arguments(hosted_settings=hosted_tool_settings(codex, project)),
               *provider_arguments(endpoint, False, model=DEFAULT_MODEL)]
    for event in sorted(EVENTS):
        hook = shlex.join([sys.executable, "-B", str(TESTS / "manual_api_hook.py"), event, str(state_path), str(hook_log)])
        command.extend(["-c", f"hooks.{event}=[{{hooks=[{{type=\"command\",command={json.dumps(hook)},timeout=5}}]}}]"])
    command.append(prompt)
    started = time.monotonic_ns()
    # Same pre-exec TCP restriction as codex_exec_child, without sched_ext registration.
    process = subprocess.Popen(command, cwd=project, env=environment, start_new_session=True,
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               preexec_fn=partial(restrict_client_tcp_port, urlsplit(endpoint).port))
    try:
        output, _ = process.communicate(timeout=90)
    finally:
        finish(process)
    require(process.returncode == 0, "native_exit")
    completed = []
    for line in output.splitlines():
        if line.startswith(b"{"):
            row = json.loads(line)
            item = row.get("item", {})
            if row.get("type") == "item.completed" and item.get("type") == "command_execution":
                completed.append(item.get("exit_code"))
    require(completed == [1, 0], "unexpected_native_shell_exits")
    records = read_jsonl(hook_log)
    events, tools, _, _ = _hook_sequence(records, started, time.monotonic_ns())
    expected = (["PreModelRequest", "PostModelRequest", "PreToolUse", "PostToolUse"] * 2 +
                ["PreModelRequest", "PostModelRequest", "Stop"])
    require(events == expected and all(r["guard"]["decision"] == ("allow" if r["event"] == "PreToolUse" else "observe")
                                       for r in records), "unexpected_native_hook_guard")
    require(all((r.get("nearest_codex_ancestor") or {}).get("pid") == process.pid for r in records),
            "unexpected_native_hook_process")
    guard_state = json.loads(state_path.read_bytes())
    require(guard_state.get("manual_failed") is False and guard_state["model_starts"] == 3 and
            guard_state["tool_starts"] == 2 and guard_state["max_models"] == guard_state["max_tools"] == 1,
            "unverified_native_guard_state")
    require(len(tools) == len(completed) and all(tool["name"] == "Bash" for tool in tools),
            "unmatched_native_guarded_command")
    return completed


def phase(root, mode, codex, *, profile=None):
    home, project = root / "home", root / "project"
    (home / ".codex").mkdir(mode=0o700, parents=True)
    project.mkdir(mode=0o700)
    environment = public_client_environment(pwd.getpwuid(os.geteuid()))
    environment.update(HOME=str(home), CODEX_HOME=str(home / ".codex"))
    fixture = prepare("intervals", project, profile=profile)
    require(workspace_source_hashes(project) == fixture["source_sha256"], "initial_fixture_mismatch")
    with relay(root, mode, project, environment) as endpoint:
        guard_state, hook_log = root / "guard-state.json", root / "guarded-hooks.jsonl"
        exits = native(codex, project, endpoint, fixture["prompt"] + RESTRICTIONS, environment, guard_state, hook_log)
        hook_log.rename(root / (mode + "-hooks.jsonl"))
        guard_state.unlink()
    require((project / "probe-ok").is_file(), "native_fixture_isolation_probe")
    acceptance = validate("intervals", project)
    require(acceptance["ok"], "held_out_acceptance_failed")
    hashes = workspace_source_hashes(project)
    require("test_regression.py" in hashes and hashes["intervals.py"] != fixture["source_sha256"]["intervals.py"],
            "missing_repair_or_regression")
    shutil.rmtree(home)
    shutil.rmtree(project)
    return exits, len(acceptance["checks"]), hashes


def run(codex, root, *, profile=None):
    require(sys.platform == "linux" and os.getuid() != 0 and os.geteuid() == os.getuid(),
            "ordinary_linux_user_required")
    (root / "tapes").mkdir(mode=0o700)
    (root / "canary").write_text("owner-only synthetic probe\n")
    tape = root / "tapes/intervals.json"
    streams, journals, outcomes = [], [], []
    for mode in ("record", "replay"):
        outcomes.append(phase(root, mode, codex, profile=profile))
        streams.append(stream_report(tape, root / (mode + ".jsonl"), mode=mode, private_controls=True))
        journals.append(read_jsonl(root / (mode + ".jsonl")))
        require(len(json.loads((root / "posts.json").read_bytes())) == 3, mode + "_mock_post_count")
    compare_stream_clocks(*streams)
    require(outcomes[0] == outcomes[1], "replay_changed_native_work")
    usage = verify_usage(load_tape(tape, private_controls=True), *journals, model=DEFAULT_MODEL,
                         max_requests=MAX_REQUESTS)
    require(usage["recorded_api_requests"] == 3 and usage["replay_api_requests"] == 0 and
            usage["total_tokens"] == 360 and usage["recorded_cost_nanousd"] == 495000, "synthetic_usage_mismatch")
    return {"ok": True, "kind": "synthetic_native_control", "external_api_requests": 0,
            **({"fixture_profile": profile} if profile else {}),
            "mock_posts": 3, "replay_mock_posts": 0, "billed_usd": 0,
            "native_shell_exit_codes_per_run": outcomes[0][0],
            "native_guarded_pre_tool_hooks_per_run": 2, "native_guarded_post_tool_hooks_per_run": 2,
            "native_guard_violations": 0, "held_out_checks_per_run": outcomes[0][1], "same_final_source_hashes": True,
            "stream_frames_per_run": streams[0]["frame_count"], "synthetic_total_tokens": usage["total_tokens"],
            "synthetic_cost_nanousd": usage["recorded_cost_nanousd"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", required=True, type=Path, help="installed native Codex executable")
    parser.add_argument("--fixture-profile", choices=(API_INTERVALS_PROFILE,), help="intervals fixture shared by both clients")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        codex = args.codex.resolve(strict=True)
        with tempfile.TemporaryDirectory(prefix="cse506-native-control-") as directory:
            result = run(codex, Path(directory), profile=args.fixture_profile)
    except (ControlError, OSError, ValueError, TypeError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
        print(json.dumps({"ok": False, "error": str(exc) if isinstance(exc, ControlError) else type(exc).__name__}))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
