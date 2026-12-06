#!/usr/bin/env python3
"""Run a bounded concurrent pair of real coding agents under sched_ext.

Only the runner/loader are privileged. Public disposable fixtures, per-agent
guard state and sanitized evidence keep this separate from private user work.
Run several fresh trials with different workload pairs; verify each separately.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import pwd
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

from restricted_config import (config_arguments, hosted_tool_settings, public_client_environment,
                               restrictions_manifest)
from restricted_workloads import API_INTERVALS_PROFILE, REPLAY_FIXTURE_PROFILES, WORKLOAD_NAMES, prepare
from run_real_demo import (ROOT, emit, finish_background, process_ids, run_task,
                           state, stop_group, user_environment, write_json)
from restricted_processes import cleanup_sampled, snapshot_tree


REPLAY_MODEL = "gpt-6.2-sol"
LOCAL_QWEN_MODELS = {"qwen3-4b-local", "qwen3.5-4b-local"}
LOCAL_MODEL_INSTRUCTIONS = ROOT / "scripts" / "replay_model_instructions.md"


def model_endpoint(value):
    """Accept an explicit private loopback HTTP endpoint, without URL credentials."""
    parsed = urlsplit(value)
    if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or
            parsed.username is not None or parsed.password is not None or
            not parsed.port or parsed.netloc != f"127.0.0.1:{parsed.port}" or
            parsed.query or parsed.fragment or
            not re.fullmatch(r"(?:/[A-Za-z0-9_-]+)*/?", parsed.path)):
        raise ValueError("model endpoint must be an explicit loopback HTTP base URL")
    return value.rstrip("/")


def trial_durations(task_timeout, anonymous_endpoint):
    """Keep the original bounds, extending only anonymous local endpoint trials."""
    maximum = 480 if anonymous_endpoint else 180
    if not 30 <= task_timeout <= maximum:
        raise ValueError(f"task timeout must be between 30 and {maximum} seconds")
    # Extended trials retain workers through setup and the 45-second independent
    # acceptance deadline; the loader outlives those workers for clean detach.
    workers = 220 if task_timeout <= 180 else math.ceil(task_timeout) + 60
    return workers, workers + 20


def replay_project_path(uid, name, occurrence=1):
    if type(uid) is not int or uid <= 0 or name not in WORKLOAD_NAMES or occurrence not in (1, 2):
        raise ValueError("invalid fixture identity")
    suffix = "" if occurrence == 1 else "-2"
    return Path("/tmp") / f"cse506-model-workload-{uid}-{name}{suffix}" / "project"


@contextmanager
def replay_workspace(project, account, environment, record):
    # mkdir is exclusive even for dangling symlinks. The root-owned parent
    # cannot be renamed/replaced by an unprivileged user under sticky /tmp.
    parent = project.parent
    parent.mkdir(mode=0o700)
    try:
        home = parent / "home"
        codex_home = home / ".codex"
        codex_home.mkdir(mode=0o700, parents=True)
        if record:
            # Native Codex manages the login. Only live recording has this link.
            login = Path(account.pw_dir) / ".codex" / "auth.json"
            if not login.is_file():
                raise ValueError("native Codex login required for recording")
            (codex_home / "auth.json").symlink_to(login)
        for directory in (home, codex_home):
            directory.chmod(0o700)
            os.chown(directory, account.pw_uid, account.pw_gid)
        parent.chmod(0o711)
        yield dict(environment, HOME=str(home), CODEX_HOME=str(codex_home))
    finally:
        shutil.rmtree(parent)


def workspace_source_hashes(project):
    """Fingerprint fixture code and added top-level source/tests without archiving their contents."""
    result = {}
    for path in sorted(project.iterdir()):
        if path.name != "Makefile" and path.suffix not in {".py", ".c", ".h", ".md"}:
            continue
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", path.name):
            raise ValueError("unexpected fixture filename")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > 1 << 20:
                raise ValueError("invalid fixture file")
            result[path.name] = hashlib.sha256(stream.read((1 << 20) + 1)).hexdigest()
    return result


def endpoint_model(value):
    if (len(value) > 96 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*(/[A-Za-z0-9][A-Za-z0-9_.-]*)?", value)):
        raise ValueError("expected a model slug or publisher/model")
    return value


def provider_arguments(endpoint, record, model=REPLAY_MODEL):
    base = model_endpoint(endpoint)
    arguments = ["--model", endpoint_model(model), "-c", 'model_provider="local_record_replay"',
            "-c", 'model_providers.local_record_replay.name="Restricted model transport"',
            "-c", f"model_providers.local_record_replay.base_url={json.dumps(base)}",
            "-c", 'model_providers.local_record_replay.wire_api="responses"',
            "-c", "model_providers.local_record_replay.supports_websockets=false",
            "-c", f"model_providers.local_record_replay.requires_openai_auth={str(record).lower()}",
            "-c", "model_providers.local_record_replay.request_max_retries=0",
            "-c", "model_providers.local_record_replay.stream_max_retries=0",
            "-c", "features.enable_request_compression=false"]
    if model in LOCAL_QWEN_MODELS and not record:
        arguments.extend(["-c", f"model_instructions_file={json.dumps(str(LOCAL_MODEL_INSTRUCTIONS))}"])
    return arguments


def command_for(codex, project, log, guard_state, runtime_socket, prompt, *,
                classify_wakes=False, process_policy=False, endpoint=None, record=False, model=REPLAY_MODEL,
                hosted_tool_scope=False):
    hook_args = [sys.executable, str(ROOT / "scripts/restricted_hook.py"),
                 "--output", str(log), "--state", str(guard_state), "--socket", runtime_socket]
    if classify_wakes:
        hook_args.append("--classify-wakes")
    if process_policy:
        hook_args.append("--process-policy")
    hook = shlex.join(hook_args)
    scoped = hosted_tool_settings(Path(codex).resolve(strict=True), project.resolve(strict=True)) if hosted_tool_scope else ()
    sandbox = [] if scoped else ["--sandbox", "workspace-write"]
    command = [str(codex), "--no-daemon", "-a", "never", "exec", "--ignore-user-config",
               "--ephemeral", "--skip-git-repo-check", *sandbox,
               "--json", "--dangerously-bypass-hook-trust", "--enable", "hooks",
               "-C", str(project), *config_arguments(hosted_settings=scoped)]
    if endpoint is not None:
        command.extend(provider_arguments(endpoint, record, model))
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


def launch_agent(index, name, args, account, env, directory, runtime_socket, deadline, project=None):
    evidence = args.output / "agents" / str(index + 1)
    evidence.mkdir(parents=True)
    project = project or directory / f"project-{index + 1}"
    project.mkdir(mode=0o700)
    local_qwen = args.endpoint_model in LOCAL_QWEN_MODELS and args.model_endpoints and not args.record_model
    profile = REPLAY_FIXTURE_PROFILES.get(name) if local_qwen else None
    if getattr(args, "clarified_intervals", False):
        profile = API_INTERVALS_PROFILE
    fixture = prepare(name, project, profile=profile)
    if args.model_endpoints:
        observed = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in project.iterdir()}
        # A foreground listing of the pristine fixture should see the same
        # filesystem timestamps even when recording and replay run on different days.
        for path in (*project.iterdir(), project, project.parent):
            os.utime(path, ns=(1704067200000000000, 1704067200000000000))
        if observed != fixture["source_sha256"]:
            raise RuntimeError("initial_fixture_hash_mismatch")
        fixture["observed_initial_sha256"] = observed
    prompt = fixture.pop("prompt")
    prompt += ("\nExperiment restrictions: do not create subagents. Use one foreground tool "
               "call at a time, waiting for its result before another. Poll an unfinished "
               "command until it exits before starting anything else. Do not start detached "
               "or background jobs, web searches, MCP tools, network requests, or nested "
               "Codex processes. Only inspect/edit this workspace and run local builds/tests. "
               "You may use parallel compilation within a single foreground build. "
               "First inspect the code and run the existing tests; then repair it, add "
               "regression coverage, and run the tests again. Keep the final response short.")
    if local_qwen:
        names = shlex.join(sorted(fixture["source_sha256"]))
        test = fixture["public_test_command"]
        prompt += (
            "\nFor every exec_command call, supply exactly one argument called `cmd` containing the shell command. "
            "Omit all optional arguments. The workspace, shell and permissions are already configured.\n"
            f"1. Use exec_command once to run `cat {names} && {test}`. This reads the full fixture "
            "and runs its baseline tests. Use that output to choose the repair.\n"
            "2. Make the next command write the implementation change and a new, independent regression test to disk. "
            "Use a quoted shell heredoc or a Python editing script on stdin.\n"
            f"3. Check each documented README property, then run the whole public suite with `{test}`. "
            "Keep the supplied tests intact. If a test fails, correct the code and rerun the whole suite. "
            "Finish when the tests pass."
        )
        if name == "ledger":
            prompt += (" The CLI must print a JSON object whose keys are in ascending order. "
                       "A JSON array of key/value pairs fails the public contract.")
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
                          process_policy=args.real_policy is not None,
                          endpoint=args.model_endpoints[index] if args.model_endpoints else None,
                          record=args.record_model, model=args.endpoint_model or REPLAY_MODEL,
                          hosted_tool_scope=getattr(args, "hosted_tool_scope", False))
    child_args = SimpleNamespace(codex=args.codex, cpu=args.cpu, output=evidence,
                                 task_timeout=args.task_timeout)
    with open(evidence / "tasks.jsonl", "w") as log:
        result = run_task(child_args, account, env, project, runtime_socket, private,
                          index, log, deadline, command_override=command,
                          prompt_hash=fixture["prompt_sha256"], max_requests=args.max_requests,
                          sample_descendants=True, sample_sockets=args.wake_paths,
                          record_tool_status=bool(args.model_endpoints),
                          api_client_tcp_port=urlsplit(args.model_endpoints[index]).port
                          if getattr(args, "public_api", False) else None)
    # Acceptance executes model-edited code only as the selected non-root user.
    # Its own process groups/timeouts bound generated code, and only fixed
    # public implementation filenames are copied into its independent test dir.
    acceptance_command = [sys.executable, str(ROOT / "scripts/restricted_workloads.py"),
                          "validate", name, str(project)]
    if getattr(args, "hosted_tool_scope", False):
        # The independent tests import the generated implementation. Keep it
        # inside the same native boundary after the model session ends.
        scratch = directory / f"validation-{index + 1}"
        scratch.mkdir(mode=0o700)
        os.chown(scratch, account.pw_uid, account.pw_gid)
        validator = ROOT / "scripts/restricted_workloads.py"
        settings = hosted_tool_settings(Path(args.codex).resolve(strict=True), project.resolve(strict=True),
                                        validation_script=validator, scratch=scratch)
        arguments = [part for setting in settings for part in ("-c", setting)]
        acceptance_command = [str(args.codex), "sandbox", "-P", "fixture", "-C", str(project),
                              *arguments, "--", *acceptance_command]
        env = dict(env, TMPDIR=str(scratch))
    acceptance = run_acceptance(acceptance_command, project, env, account)
    write_json(evidence / "acceptance.json", acceptance)
    if args.model_endpoints:
        write_json(evidence / "workspace.json", {"final_source_sha256": workspace_source_hashes(project)})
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
    parser.add_argument("--workloads", nargs="+", choices=WORKLOAD_NAMES, required=True)
    parser.add_argument("--model-endpoints", nargs="+", type=model_endpoint,
                        help="one loopback Responses API base URL per workload")
    parser.add_argument("--endpoint-model", type=endpoint_model,
                        help=f"model slug requested from the local endpoint (default {REPLAY_MODEL})")
    parser.add_argument("--public-api", action="store_true",
                        help="use an anonymous native client for the credential-isolated public API pilot")
    parser.add_argument("--clarified-intervals", action="store_true",
                        help="use the public API fixture that illustrates disjoint closed intervals")
    parser.add_argument("--record-model", action="store_true",
                        help="use native Codex login with the local live-recording transport")
    parser.add_argument("--hosted-tool-scope", action="store_true",
                        help="use a fixture-scoped native tool filesystem for hosted record and replay")
    parser.add_argument("--private-controls", action="store_true",
                        help="require the native Codex version validated for private control replay")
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
    if args.clarified_intervals and not args.public_api:
        parser.error("--clarified-intervals requires the public API intervals client")
    if args.public_api:
        from replay_api_budget import DEFAULT_MODEL

        if (args.record_model or not args.hosted_tool_scope or not args.private_controls
                or args.workloads != ["intervals"] or not args.model_endpoints or len(args.model_endpoints) != 1
                or args.endpoint_model != DEFAULT_MODEL or urlsplit(args.model_endpoints[0]).port < 1024):
            parser.error("public API requires an anonymous restricted intervals client, pinned model and loopback relay")
    if args.private_controls and not args.hosted_tool_scope:
        parser.error("private control replay requires hosted tool scope")
    if args.hosted_tool_scope and (not args.model_endpoints or len(args.workloads) != 1):
        parser.error("hosted tool scope requires one fixture and its explicit model endpoint")
    if args.model_endpoints:
        if (len(args.workloads) not in (1, 2) or len(args.model_endpoints) != len(args.workloads)
                or len(set(args.model_endpoints)) != len(args.model_endpoints)):
            parser.error("one distinct model endpoint is required for each of one or two workloads")
    elif args.record_model or args.endpoint_model or len(args.workloads) != 2:
        parser.error("live runs require two workloads; endpoint options require --model-endpoints")
    if args.queue_depths and args.real_policy is None:
        parser.error("--queue-depths requires --real-policy")
    args.classify_wakes = args.classify_wakes or args.real_policy is not None
    args.wake_paths = args.wake_paths or args.classify_wakes
    if os.geteuid() != 0 or args.uid <= 0:
        parser.error("root runner and non-root target UID required")
    try:
        worker_seconds, loader_seconds = trial_durations(
            args.task_timeout, bool(args.model_endpoints and not args.record_model))
    except ValueError as error:
        parser.error(str(error))
    if not 2 <= args.max_requests <= 16:
        parser.error("model attempt limit 2..16 required")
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
    env = public_client_environment(account) if args.public_api else user_environment(account)
    version_probe = subprocess.run([str(args.codex), "--version"], capture_output=True,
        text=True, timeout=10, stdin=subprocess.DEVNULL, env=env,
        user=account.pw_uid, group=account.pw_gid, extra_groups=[])
    version = re.fullmatch(r"codex-cli ([0-9]+\.[0-9]+\.[0-9]+(?:[-+][\w.+-]+)?)", version_probe.stdout.strip())
    if version_probe.returncode or not version:
        parser.error("could not identify the installed Codex version")
    if args.private_controls and version.group(1) != "0.169.0":
        parser.error("private control replay requires Codex CLI 0.169.0")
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
    if args.hosted_tool_scope:
        metadata["hosted_tool_scope"] = "native-fixture-v1"
        metadata["sandbox"] = "native named fixture profile; command network disabled"
        # These flags describe the effective profile without putting host or
        # private endpoint paths into the evidence. launch_agent uses the actual paths.
        metadata["config_arguments"] = config_arguments(
            hosted_settings=hosted_tool_settings("<codex-executable>", "<fixture>"))
    if args.public_api:
        with args.codex.open("rb") as binary:
            client_digest = hashlib.file_digest(binary, "sha256").hexdigest()
        metadata.update(public_api=True, codex_executable_sha256=client_digest,
                        api_client_tcp_port=urlsplit(args.model_endpoints[0]).port)
        if args.clarified_intervals:
            metadata["fixture_profiles"] = {"intervals": API_INTERVALS_PROFILE}
    if args.model_endpoints:
        # Endpoint paths are per-server capabilities; keep them out of evidence.
        metadata.update(model_transport="local-responses-http", record_model=args.record_model,
                        model=args.endpoint_model or REPLAY_MODEL, model_server_ports=[urlsplit(e).port for e in args.model_endpoints])
        if args.endpoint_model in LOCAL_QWEN_MODELS and not args.record_model:
            metadata["fixture_profiles"] = {name: REPLAY_FIXTURE_PROFILES[name] for name in args.workloads
                                            if name in REPLAY_FIXTURE_PROFILES}
            metadata["model_instructions_sha256"] = hashlib.sha256(LOCAL_MODEL_INSTRUCTIONS.read_bytes()).hexdigest()
    if args.real_policy is not None:
        metadata.update(policy_info)
    inputs = [ROOT / "Makefile", *ROOT.glob("src/*"), *ROOT.glob("scripts/*.py"),
              *ROOT.glob("tests/*.py"), *ROOT.glob("tests/*.c"), ROOT / "build/scx_agent"]
    if args.model_endpoints:
        inputs.append(LOCAL_MODEL_INSTRUCTIONS)
    write_json(args.output / "source-sha256.json", {
        str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(inputs) if p.is_file()})
    write_json(args.output / "run.json", metadata)
    try:
        preflight = subprocess.run([sys.executable, str(ROOT / "scripts/preflight.py")],
                                   capture_output=True, text=True, check=True, timeout=10)
        (args.output / "environment.json").write_text(preflight.stdout)
        with tempfile.TemporaryDirectory(prefix="cse506-restricted-") as temporary, ExitStack() as workspaces, \
             open(args.output / "scheduler.jsonl", "w") as scheduler_log, \
             open(args.output / "scheduler.stderr", "w") as scheduler_err, \
             open(args.output / "workers.jsonl", "w") as worker_log:
            directory = Path(temporary)
            os.chmod(directory, 0o711)
            projects = [None] * len(args.workloads)
            environments = [env] * len(args.workloads)
            if args.model_endpoints:
                for i, name in enumerate(args.workloads):
                    projects[i] = replay_project_path(args.uid, name, args.workloads[:i + 1].count(name))
                    environments[i] = workspaces.enter_context(
                        replay_workspace(projects[i], account, env, args.record_model))
            runtime_socket = str(directory / "runtime.sock")
            command = [str(ROOT / "build/scx_agent"), "--socket", str(directory / "control.sock"),
                       "--runtime-socket", runtime_socket, "--runtime-uid", str(args.uid),
                       "--duration", str(loader_seconds), "--no-boost"]
            if args.wake_paths:
                command.append("--wake-paths")
            if args.classify_wakes:
                command.append("--classify-wakes")
            if args.real_policy is not None:
                command.extend(["--real-policy", args.real_policy])
            if args.queue_depths:
                command.append("--queue-depths")
            if (args.real_policy == "refined" and args.endpoint_model in LOCAL_QWEN_MODELS
                    and args.model_endpoints and not args.record_model):
                command.append("--replay-trace")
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
                    "uid": args.uid, "cpu": args.cpu, "tasks_requested": len(args.workloads),
                    "runner_uid": os.getuid(), "runner_euid": os.geteuid(),
                    "loader_pid": loader.pid, "loader_uid": loader_uid, "loader_euid": loader_euid,
                    "ts_ns": time.monotonic_ns()})
                for _ in range(2):
                    background = [sys.executable, str(ROOT / "scripts/codex_exec_child.py"),
                                  "--background", "--cpu", str(args.cpu), "--seconds", str(worker_seconds)]
                    if worker_seconds > 300:
                        background.append("--local-replay-worker")
                    backgrounds.append(subprocess.Popen(background, stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=directory, env=env,
                        user=account.pw_uid, group=account.pw_gid, extra_groups=[], start_new_session=True))
                deadline = time.monotonic() + worker_seconds
                with ThreadPoolExecutor(max_workers=len(args.workloads)) as pool:
                    futures = [pool.submit(launch_agent, i, name, args, account, environments[i], directory,
                                           runtime_socket, deadline, projects[i]) for i, name in enumerate(args.workloads)]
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
