#!/usr/bin/env python3
"""Record two public fixtures, then replay real agents with the Follow-up 03 scheduler."""
import argparse
from contextlib import ExitStack
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

from replay_record import UpstreamError, validate_local_upstream
from run_real_demo import ROOT, process_ids, state, user_environment, write_json
from run_restricted_demo import REPLAY_MODEL


TRIALS = (
    ("record-intervals", "record", ("intervals",)),
    ("replay-intervals-1", "replay", ("intervals",)),
    ("replay-intervals-2", "replay", ("intervals",)),
    ("record-ledger", "record", ("ledger",)),
    ("replay-pair-1", "replay", ("intervals", "ledger")),
    ("replay-pair-2", "replay", ("intervals", "ledger")),
)
ACQUISITION = ("run_replay_trials.py", "run_restricted_demo.py", "run_real_demo.py",
               "codex_exec_child.py", "codex_hook_probe.py", "preflight.py", "replay_record.py",
               "replay_server.py", "replay_tape.py", "replay_tool_diagnostics.py", "replay_model_instructions.md",
               "restricted_config.py", "restricted_hook.py",
               "restricted_processes.py", "restricted_workloads.py", "socket_inventory.py")


class BatchFailure(Exception):
    """A public error code emitted by this harness, independent of endpoint responses."""


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def script_hashes(*additional_sources):
    return {"scripts/" + name: sha256(ROOT / "scripts" / name) for name in (*ACQUISITION, *additional_sources)}


def server_cpu_for(cpu, requested, allowed):
    if cpu not in allowed:
        raise ValueError("workload CPU outside the allowed set")
    siblings = Path(f"/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list")
    occupied = {cpu}
    for part in siblings.read_text().strip().split(","):
        first, _, last = part.partition("-")
        occupied.update(range(int(first), int(last or first) + 1))
    eligible = sorted(set(allowed) - occupied)
    if not eligible or (requested is not None and requested not in eligible):
        raise ValueError("server CPU must be allowed and on a different physical core")
    return eligible[-1] if requested is None else requested


def copy_artifact(source, destination, uid, *, private=False):
    # Recorders run without privilege. Never follow a recorder-supplied link or
    # use the privileged batch to read a file inaccessible to the selected UID.
    with os.fdopen(os.open(source, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as incoming:
        info = os.fstat(incoming.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_size > 128 * 1024 * 1024 or
                (info.st_uid != uid and not info.st_mode & stat.S_IROTH)):
            raise BatchFailure("unexpected_artifact")
        mode = 0o600 if private else 0o666
        with os.fdopen(os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode), "wb") as outgoing:
            shutil.copyfileobj(incoming, outgoing)


def retain_rejected_recording(output, stage, private, journal, account, model, max_requests, *, authorized_extension=False):
    """Keep a screened diagnostic for a completed client whose independent intervals test failed."""
    from audit_replay_artifacts import inspect_tape
    from replay_tape import PUBLIC_API_SIGNATURE, load_tape
    from verify_api_usage import verify_record_usage
    from verify_real_demo import read_jsonl

    result = json.loads((output / stage / "result.json").read_text())
    tasks = result.get("tasks", [])
    if (result.get("ok") is not False or result.get("state_after") != "disabled" or len(tasks) != 1
            or tasks[0].get("workload") != "intervals" or tasks[0].get("task_completed") is not True
            or tasks[0].get("acceptance_ok") is not False):
        return False
    acceptance = json.loads((output / stage / "agents/1/acceptance.json").read_text())
    if (acceptance.get("ok") is not False or acceptance.get("uid") != account.pw_uid
            or acceptance.get("euid") != account.pw_uid or not any(
                check.get("kind") == "acceptance" and check.get("returncode") == 1
                for check in acceptance.get("checks", []))):
        return False
    # Evaluate the exact immutable copy. A hostile replacement under the relay
    # directory must never turn a privileged read into an unrelated file copy.
    with tempfile.TemporaryDirectory(dir=output) as temporary:
        stable = Path(temporary) / "intervals.json"
        copy_artifact(private / "tape.json", stable, account.pw_uid, private=True)
        tape = load_tape(stable, private_controls=True)
        rows = read_jsonl(journal)
        if (not rows or rows[-1].get("ok") is not True or rows[-1].get("errors") != 0
                or rows[-1].get("requests") != len(tape["exchanges"]) or rows[-1].get("expected") != len(tape["exchanges"])
                or any(e["request"].get("normalization") != PUBLIC_API_SIGNATURE for e in tape["exchanges"])):
            return False
        verify_record_usage(tape, rows, model=model, max_requests=max_requests, authorized_extension=authorized_extension)
        findings = set()
        inspect_tape(stable, findings, Counter(), private_controls=True)
        if findings:
            return False
        # This wrapper deliberately cannot be loaded as a tape. Expose it only
        # after the completed file has the intended ownership and permissions.
        with tempfile.NamedTemporaryFile(dir=temporary, mode="w") as wrapped:
            json.dump({"disposition": "independent_acceptance_failed", "recording": tape}, wrapped)
            wrapped.flush()
            os.fchown(wrapped.fileno(), account.pw_uid, account.pw_gid)
            os.link(wrapped.name, output / "rejected-intervals.json")
        return True


def stop_server(process):
    if process.poll() is None:
        process.send_signal(signal.SIGTERM)
    try:
        return process.wait(timeout=8)
    except subprocess.TimeoutExpired:
        process.kill()
        return process.wait(timeout=3)


def ready_info(path, process, account, cpu):
    deadline = time.monotonic() + 8
    while not path.exists():
        if process.poll() is not None or time.monotonic() >= deadline:
            raise BatchFailure("endpoint_startup_failed")
        time.sleep(.03)
    ready = json.loads(path.read_text())
    url = urlsplit(ready["base_url"])
    uid, euid = process_ids(process.pid)
    actual = sorted(os.sched_getaffinity(process.pid))
    ticks = int(Path(f"/proc/{process.pid}/stat").read_text().rsplit(")", 1)[1].split()[19])
    if (url.scheme != "http" or url.hostname != "127.0.0.1" or url.username or url.password or
            url.query or url.fragment or not url.port or not re.fullmatch(r"/[0-9a-f]{32}/v1", url.path)
            or uid != euid or uid != account.pw_uid or ready["pid"] != process.pid or
            ready["uid"] != uid or ready["start_ticks"] != ticks or actual != [cpu] or
            ready["cpu_affinity"] != actual):
        raise BatchFailure("unexpected_endpoint_identity")
    identity = {"pid": process.pid, "uid": uid, "euid": euid, "start_ticks": ticks,
                "cpu_affinity": actual, "policy": os.sched_getscheduler(process.pid), "port": url.port}
    return ready["base_url"], identity


def run_trial(name, mode, workloads, output, account, codex, cpu, server_cpu, scratch, *,
              local_upstream=None, model=None, task_timeout=None, hosted_tool_scope=False, max_requests=None,
              private_controls=False, public_api=False, retain_failed_candidate=False,
              authorized_extension=False, clarified_intervals=False):
    from run_restricted_demo import replay_project_path

    if authorized_extension and (mode != "record" or not public_api or not clarified_intervals):
        raise ValueError("the authorized extension requires a clarified public API recording")
    journals = output / "streams" / name
    journals.mkdir(parents=True)
    endpoints, servers = [], []
    with ExitStack() as cleanup:
        for workload in workloads:
            tape = output / "tapes" / (workload + ".json")
            private = scratch / (name + "-" + workload)
            private.mkdir(mode=0o700)
            os.chown(private, account.pw_uid, account.pw_gid)
            local_tape = private / "tape.json" if mode == "record" else tape
            command = [sys.executable, str(ROOT / "scripts/replay_server.py"), "--mode", mode,
                       "--tape", str(local_tape), "--ready", str(private / "ready.json"),
                       "--journal", str(private / "journal.jsonl"), "--workload", workload,
                       "--workspace", str(replay_project_path(account.pw_uid, workload)), "--cpu", str(server_cpu)]
            if local_upstream is not None and mode == "record":
                command.extend(["--local-upstream", local_upstream])
            if max_requests is not None:
                command.extend(["--max-requests", str(max_requests)])
            if private_controls:
                command.append("--private-controls")
            with ExitStack() as handoff:
                env = user_environment(account)
                launch = {}
                if public_api:
                    # Both endpoints have an empty HOME, no user site and a fixed system PATH.
                    env = {"HOME": str(private), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
                    command[1:1] = ["-E", "-s"]
                    launch["cwd"] = private
                    if mode == "record":
                        from api_replay_fds import ApiCredentialError, relay_fds
                        try:
                            key_fd, ledger_fd = handoff.enter_context(relay_fds())
                        except ApiCredentialError as exc:
                            raise BatchFailure(str(exc)) from None
                        command.extend(["--public-api", "--api-model", model, "--api-key-fd", str(key_fd),
                                        "--api-budget-ledger-fd", str(ledger_fd)])
                        if authorized_extension:
                            command.append("--authorized-extension")
                        launch["pass_fds"] = (key_fd, ledger_fd)
                process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, user=account.pw_uid, group=account.pw_gid, extra_groups=[],
                    env=env, start_new_session=True, **launch)
            cleanup.callback(stop_server, process)
            url, identity = ready_info(private / "ready.json", process, account, server_cpu)
            endpoints.append(url)
            servers.append((workload, private, process, {"workload": workload, **identity}))
        command = [sys.executable, str(ROOT / "scripts/run_restricted_demo.py"), "--output", str(output / name),
                   "--uid", str(account.pw_uid), "--codex", str(codex), "--cpu", str(cpu),
                   "--real-policy", "refined", "--workloads", *workloads, "--model-endpoints", *endpoints]
        if model is not None:
            command.extend(["--endpoint-model", model])
        if task_timeout is not None:
            command.extend(["--task-timeout", str(task_timeout)])
        if max_requests is not None:
            command.extend(["--max-requests", str(max_requests)])
        if hosted_tool_scope:
            command.append("--hosted-tool-scope")
        if private_controls:
            command.append("--private-controls")
        # The account-backed provider is used only for explicit remote recording.
        if public_api:
            command.append("--public-api")
            if clarified_intervals:
                command.append("--clarified-intervals")
        elif mode == "record" and local_upstream is None:
            command.append("--record-model")
        # The existing runner bounds lifetimes of agents, their children, ordinary
        # workers and the scheduler attachment. Do not terminate its cleanup early.
        environment = {"env": {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8"}} if public_api else {}
        completed = subprocess.run(command, stdin=subprocess.DEVNULL, **environment)
    for workload, private, process, identity in servers:
        identity["returncode"] = process.returncode
        journal = journals / (workload + ".jsonl")
        copy_artifact(private / "journal.jsonl", journal, account.pw_uid, private=public_api)
        os.chown(journal, account.pw_uid, account.pw_gid)
    for directory in (journals, journals.parent):
        os.chown(directory, account.pw_uid, account.pw_gid)
    if completed.returncode:
        if (retain_failed_candidate and public_api and private_controls and mode == "record"
                and tuple(workloads) == ("intervals",) and servers[0][2].returncode == 0):
            if retain_rejected_recording(output, name, servers[0][1], journals / "intervals.jsonl",
                                         account, model, max_requests, authorized_extension=authorized_extension):
                raise BatchFailure("independent_acceptance_failed_private_candidate_retained")
        raise BatchFailure("restricted_workload_failed")
    if any(process.returncode for _, _, process, _ in servers):
        raise BatchFailure("endpoint_rejected_or_incomplete")
    result = json.loads((output / name / "result.json").read_text())
    if (result.get("ok") is not True or result.get("state_after") != "disabled" or
            result.get("task_count") != len(workloads) or result.get("background_count") != 2 or
            [t.get("workload") for t in result["tasks"]] != list(workloads) or
            not all(t.get("acceptance_ok") and t.get("task_completed") for t in result["tasks"])):
        raise BatchFailure("workload_evidence_mismatch")
    for workload, private, _, _ in servers:
        if mode == "record":
            copy_artifact(private / "tape.json", output / "tapes" / (workload + ".json"), account.pw_uid,
                          private=private_controls)
    return {"servers": [s[3] for s in servers]}


def local_model_identity(pid, port, uid, cpu, server_cpu):
    """Bind optional model-side measurements to the real loopback listener."""
    base = Path("/proc") / str(pid)
    ticks = int((base / "stat").read_text().rsplit(")", 1)[1].split()[19])
    uid_real, uid_effective = process_ids(pid)
    affinity = sorted(os.sched_getaffinity(pid))
    address = f"0100007F:{port:04X}"
    listeners = {row[9] for line in (base / "net/tcp").read_text().splitlines()[1:]
                 if (row := line.split())[1] == address and row[3] == "0A"}
    fds = set()
    for fd in (base / "fd").iterdir():
        try:
            fds.add(os.readlink(fd))
        except FileNotFoundError:
            pass
    if (uid_real != uid or uid_effective != uid or cpu in affinity or server_cpu in affinity
            or not any(f"socket:[{inode}]" in fds for inode in listeners)):
        raise BatchFailure("unexpected_local_model_listener")
    if int((base / "stat").read_text().rsplit(")", 1)[1].split()[19]) != ticks:
        raise BatchFailure("local_model_lifetime_changed")
    return {"pid": pid, "uid": uid, "start_ticks": ticks, "cpu_affinity": affinity,
            "policy": os.sched_getscheduler(pid), "loopback_port": port}


def run_batch(output, uid, codex, cpu, server_cpu, tapes_from=None, *, local_upstream=None,
              model=None, local_model_pid=None, task_timeout=None, trials=TRIALS, expected_tapes=None,
              hosted_tool_scope=False, max_requests=None, private_controls=False, public_api=False,
              authorized_extension=False, clarified_intervals=False):
    if local_upstream is not None and tapes_from is not None:
        raise ValueError("offline tape replay does not accept an upstream")
    if local_model_pid is not None and (local_upstream is None or local_model_pid <= 0):
        raise ValueError("local model PID requires a local recording endpoint")
    if private_controls and (not hosted_tool_scope or local_upstream is not None):
        raise ValueError("private provider controls require the isolated hosted trial")
    if public_api and (not private_controls or not model or max_requests is None
                       or any(workloads != ("intervals",) for _, _, workloads in trials)):
        raise ValueError("public API pilot requires isolated intervals trials, a model, and a request ceiling")
    port = validate_local_upstream(local_upstream) if local_upstream is not None else None
    if clarified_intervals and not public_api:
        raise ValueError("the clarified fixture requires the public API pilot")
    if authorized_extension:
        from replay_api_budget import EXTENSION_REQUESTS
        if (not clarified_intervals or tapes_from is not None or len(trials) != 1
                or trials[0][1] != "record" or type(max_requests) is not int
                or not 2 <= max_requests <= EXTENSION_REQUESTS):
            raise ValueError("the authorized extension requires one bounded live intervals recording")
    if tapes_from is not None and (tapes_from.parent / "batch.json").is_file():
        reference = json.loads((tapes_from.parent / "batch.json").read_text())
        if model is None:
            model = reference.get("model")
        if task_timeout is None:
            task_timeout = reference.get("task_timeout_seconds")
    limit = 480 if local_upstream is not None or tapes_from is not None else 180
    if task_timeout is not None and (type(task_timeout) is not int or not 30 <= task_timeout <= limit):
        raise ValueError(f"task timeout outside 30..{limit} seconds")
    if model is not None and (not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,95}", model)):
        raise ValueError("invalid model alias")
    account = pwd.getpwuid(uid)
    output.mkdir(parents=True, exist_ok=False)
    # Codex and the servers traverse these directories under the target UID.
    if private_controls:
        os.chown(output, -1, account.pw_gid)
    output.chmod(0o710 if private_controls else 0o755)
    tapes = output / "tapes"
    tapes.mkdir()
    if private_controls:
        os.chown(tapes, uid, account.pw_gid)
    tapes.chmod(0o700 if private_controls else 0o755)
    extra_sources = (("replay_http_treatment.py",) if hosted_tool_scope else ()) + (
        ("replay_private_controls.py", "replay_private_screen.py") if private_controls else ())
    if public_api:
        extra_sources += ("api_replay_fds.py", "replay_api_annotations.py", "replay_api_budget.py", "run_api_replay.py")
    report = {"schema": 1, "ok": False, "cpu": cpu, "server_cpu": server_cpu, "uid": uid,
              "real_policy": "refined", "imported_tapes": tapes_from is not None, "runs": [], "tapes": {},
              "state_before": state(), "loader_sha256": sha256(ROOT / "build/scx_agent"),
              "acquisition_sha256": script_hashes(*extra_sources)}
    report["model"] = model or REPLAY_MODEL
    if public_api:
        report.update(public_api=True, api_origin="https://api.openai.com/v1/responses")
    if clarified_intervals:
        from restricted_workloads import API_INTERVALS_PROFILE
        report["fixture_profile"] = API_INTERVALS_PROFILE
    if authorized_extension:
        report["authorized_extension"] = True
    if private_controls:
        report.update(private_controls=True, publication_status="withheld")
    report["task_timeout_seconds"] = task_timeout or 180
    if max_requests is not None:
        report["max_model_attempts_per_agent"] = max_requests
    report["response_source"] = ("imported_tapes" if tapes_from is not None else
                                 "openai_responses_api" if public_api else
                                 "local_model" if local_upstream is not None else "authenticated_model")
    if port is not None:
        report["local_upstream_port"] = port
    manifest = output / "batch.json"
    try:
        if local_model_pid is not None:
            report["local_model_process"] = local_model_identity(local_model_pid, port, uid, cpu, server_cpu)
        if report["state_before"]["state"] != "disabled":
            raise BatchFailure("scheduler_active_before_batch")
        if tapes_from is not None:
            for fixture in dict.fromkeys(w for _, _, workloads in trials for w in workloads):
                tape = tapes / (fixture + ".json")
                copy_artifact(tapes_from / tape.name, tape, uid, private=private_controls)
                report["tapes"][fixture] = sha256(tape)
                os.chown(tape, uid, account.pw_gid)
            if expected_tapes is not None and report["tapes"] != expected_tapes:
                raise BatchFailure("reference_tape_changed")
        with tempfile.TemporaryDirectory(prefix="cse506-streams-") as temp:
            scratch = Path(temp)
            # The parent owns the directory; unprivileged servers can reach only
            # their private children. Private ready documents never enter evidence.
            scratch.chmod(0o711)
            for name, mode, workloads in trials:
                if tapes_from is not None and mode == "record":
                    continue
                if state()["state"] != "disabled":
                    raise BatchFailure("scheduler_active_before_trial")
                run = {"name": name, "mode": mode, "workloads": list(workloads), "ok": False}
                report["runs"].append(run)
                write_json(manifest, report)
                print(f"Running {name}", flush=True)
                transport = {}
                if model is not None:
                    transport["model"] = model
                if task_timeout is not None:
                    transport["task_timeout"] = task_timeout
                if max_requests is not None:
                    transport["max_requests"] = max_requests
                if hosted_tool_scope:
                    transport["hosted_tool_scope"] = True
                if private_controls:
                    transport["private_controls"] = True
                if public_api:
                    transport["public_api"] = True
                if authorized_extension:
                    transport["authorized_extension"] = True
                if clarified_intervals:
                    transport["clarified_intervals"] = True
                if public_api and len(trials) == 1 and mode == "record":
                    transport["retain_failed_candidate"] = True
                # Replays have no upstream even when their tape came from a local model.
                if local_upstream is not None and mode == "record":
                    transport["local_upstream"] = local_upstream
                    if local_model_pid is not None and local_model_identity(local_model_pid, port, uid, cpu, server_cpu) != report["local_model_process"]:
                        raise BatchFailure("local_model_lifetime_changed")
                details = run_trial(name, mode, workloads, output, account, codex, cpu, server_cpu, scratch, **transport)
                if state()["state"] != "disabled":
                    raise BatchFailure("scheduler_active_after_trial")
                if script_hashes(*extra_sources) != report["acquisition_sha256"] or sha256(ROOT / "build/scx_agent") != report["loader_sha256"]:
                    raise BatchFailure("acquisition_changed")
                for fixture, digest in report["tapes"].items():
                    if sha256(tapes / (fixture + ".json")) != digest:
                        raise BatchFailure("tape_changed")
                if mode == "record":
                    for fixture in workloads:
                        tape = tapes / (fixture + ".json")
                        report["tapes"][fixture] = sha256(tape)
                        os.chown(tape, uid, account.pw_gid)
                run.update(details, ok=True)
                write_json(manifest, report)
        report["ok"] = True
    except BatchFailure as exc:
        report["error"] = str(exc)
    except (OSError, KeyError, ValueError, RuntimeError) as exc:
        # URLs, subprocess command lines, remote data and tracebacks never enter this file.
        report["error"] = type(exc).__name__
    finally:
        report["state_after"] = state()
        write_json(manifest, report)
        for path in (output, manifest, tapes):
            os.chown(path, uid, account.pw_gid)
        if private_controls:
            output.chmod(0o700)
    return report["ok"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="fresh evidence directory")
    parser.add_argument("--uid", type=int, required=True, help="non-root Codex and server UID")
    parser.add_argument("--codex", type=Path, required=True)
    parser.add_argument("--cpu", type=int, default=min(os.sched_getaffinity(0)))
    parser.add_argument("--server-cpu", type=int, help="CPU on a different physical core from --cpu")
    parser.add_argument("--tapes-from", type=Path, help="replay saved intervals.json and ledger.json without live inference")
    parser.add_argument("--local-upstream", help="record an anonymous local model at http://127.0.0.1:PORT/v1/responses")
    parser.add_argument("--model", help="Codex model alias; defaults to the original batch model for imported tapes")
    parser.add_argument("--task-timeout", type=int, help="per-agent seconds (30..180 or up to 480 for local inference/replay)")
    parser.add_argument("--local-model-pid", type=int, help="verify the local inference listener identity and affinity")
    args = parser.parse_args()
    if os.geteuid() != 0 or args.uid <= 0:
        parser.error("root batch runner and non-root agent UID required")
    if not args.codex.is_file() or not (ROOT / "build/scx_agent").is_file():
        parser.error("missing Codex executable or scheduler")
    try:
        server_cpu = server_cpu_for(args.cpu, args.server_cpu, os.sched_getaffinity(0))
        ok = run_batch(args.output.resolve(), args.uid, args.codex.resolve(), args.cpu, server_cpu,
                       args.tapes_from, local_upstream=args.local_upstream, model=args.model,
                       local_model_pid=args.local_model_pid, task_timeout=args.task_timeout)
    except (ValueError, UpstreamError, OSError) as exc:
        parser.error(str(exc))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
