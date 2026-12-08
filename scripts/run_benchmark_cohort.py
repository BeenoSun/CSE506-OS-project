#!/usr/bin/python3
"""Run or resume isolated native benchmark recordings, independent grades, and private replays."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import threading

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
from benchmark_relay_process import running_relay
from benchmark_protocol import (CURRENT_PROFILE, LEGACY_PROFILE, NATIVE_PROFILE, PILOTS, PROFILES, STABLE_HOME_PROFILE,
                                STABLE_NATIVE_HOME_LAYOUT, candidates_in_order, previous_profile_attempts,
                                previous_profiles, protocol_layout, report_scopes)

EVIDENCE = SCRIPTS.parent / "docs/evidence"
SPOOL = Path("/var/lib/cse506-followup07")
MODEL = "gpt-6.2-sol"
METRICS = ("tool_cpu_ns", "wall_ns", "llm_to_tool", "tool_to_llm", "C", "F")
CODEX = Path("/opt/cse506-offline/bin/codex")
DOCKER = "docker/distribution/usr/bin"


class TrialError(RuntimeError):
    """Screened fixed stop category."""


def read(path):
    return json.loads(path.read_text())


def write(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as output:
        json.dump(value, output, indent=2, allow_nan=False)
        output.write("\n")
        output.flush()
        os.fsync(output.fileno())
    os.replace(output.name, path)
    directory_fd = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def validate_gate(path):
    row = read(path)["responses"]
    if (row.get("model"), row.get("response_model"), row.get("reasoning"), row.get("returned_reasoning_mode"),
        row.get("returned_reasoning_effort"), row.get("returned_service_tier"), row.get("http_status"),
        row.get("outcome")) != (MODEL, MODEL, {"effort": "medium", "mode": "standard"},
                                "standard", "medium", "default", 200, "inference_completed"):
        raise TrialError("model_settings_gate_failed")


def cpu_lanes():
    sched_state = Path("/sys/kernel/sched_ext/state")
    if ((sched_state.is_file() and sched_state.read_text().strip() != "disabled") or
            os.sched_getscheduler(0) != os.SCHED_OTHER or os.getpriority(os.PRIO_PROCESS, 0) != 0):
        raise TrialError("host_not_running_default_fair_scheduler")
    topology = {}
    for cpu in sorted(os.sched_getaffinity(0)):
        root = Path(f"/sys/devices/system/cpu/cpu{cpu}/topology")
        identity = ((root / "physical_package_id").read_text().strip(), (root / "core_id").read_text().strip())
        topology.setdefault(identity, cpu)
    cpus = list(topology.values())
    if len(cpus) < 2:
        raise TrialError("insufficient_separate_physical_cores")
    return list(zip(cpus[::2], cpus[1::2]))[:3]


def fair_epoch():
    sysfs = Path("/sys/kernel/sched_ext")
    if not sysfs.exists():
        return None
    if (sysfs / "state").read_text().strip() != "disabled":
        raise TrialError("scheduler_changed_during_session")
    return int((sysfs / "enable_seq").read_text())


def directory(path, uid, gid, mode):
    try:
        path.mkdir(mode=mode)
    except FileExistsError:
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or stat.S_IMODE(info.st_mode) != mode:
            raise TrialError("invalid_private_spool_directory")
    else:
        os.chown(path, uid, gid)
        path.chmod(mode)
    return path


def stage_relay(root):
    # The relay has a distinct UID and cannot traverse the login user's home.
    sources = sorted(SCRIPTS.glob("*.py"))
    digest = hashlib.sha256()
    for source in sources:
        digest.update(source.name.encode() + b"\0" + source.read_bytes())
    target = root / ("runtime-" + digest.hexdigest()[:24])
    if not target.exists():
        target.mkdir(mode=0o700)
        for source in sources:
            dest = target / source.name
            shutil.copyfile(source, dest)
            dest.chmod(0o444)
        target.chmod(0o755)
    return target


@dataclass(frozen=True)
class Paths:
    instance: str
    task: Path
    state: Path
    work: Path
    workspace: Path

    @property
    def tape(self):
        return self.task / "record-relay/tape.json"


class PhaseRunner:
    def __init__(self, args, account, root, *, stage_tools=True):
        self.args, self.account, self.spool = args, account, root
        self.profile = getattr(args, "profile", LEGACY_PROFILE)
        self.protocol = getattr(args, "protocol", self.profile)
        layout = protocol_layout(root, self.protocol)
        for path in layout.directories:
            directory(path, 0, 0, 0o711)
        self.root = layout.root
        self.relay = pwd.getpwnam("nobody")
        if self.relay.pw_uid == account.pw_uid or account.pw_uid == 0:
            raise TrialError("separate_nonroot_accounts_required")
        self.scripts = stage_relay(self.root) if stage_tools else None
        self.ledger = directory(root / "budget", 0, 0, 0o700) / "usage.jsonl"
        self.jobs, self.reports = layout.jobs, layout.reports
        self.publish_lock = threading.Lock()

    def publish(self):
        """Give the workstation user a screened atomic snapshot without exposing private evidence."""
        with self.publish_lock:
            report = protocol_report(self.spool, self.args.inventory, getattr(self, "protocol", self.profile))
            if (self.root / "selection.json").is_file():
                from select_benchmark_trajectories import rank_candidates
                from benchmark_concurrent_replay import matches_frozen_pool
                report["selection"] = rank_candidates(report["candidates"])
                proof = self.root / "concurrent-verification.json"
                if proof.is_file():
                    receipt = read(proof)
                    if matches_frozen_pool(receipt, report["selection"], report["candidates"]):
                        report["concurrent"] = receipt
            remediation = self.root / "remediation-evidence.json"
            if remediation.is_file():
                report["remediation_evidence"] = read(remediation)
            snapshot = self.reports / "status.json"
            write(snapshot, report)
            os.chown(snapshot, self.account.pw_uid, self.account.pw_gid)
            snapshot.chmod(0o400)
            if self.root != self.spool:
                common = self.spool / "reports/status.json"
                write(common, report)
                os.chown(common, self.account.pw_uid, self.account.pw_gid)
                common.chmod(0o400)

    def prepare(self, instance):
        task = directory(self.jobs / instance, 0, 0, 0o711)
        work = directory(task / "work", self.account.pw_uid, self.account.pw_gid, 0o700)
        external = Path(self.account.pw_dir) / ".cache/cse506-followup07/sources" / instance / "state"
        if self.args.prepare_state is not None:
            external = self.args.prepare_state
        state = external if external.is_dir() else work / "state"
        return Paths(instance, task, state, work, work / "workspace")

    def worker(self, paths, argv, *, grader=False, on_supervisor=None, start_gate_fd=None):
        account = self.account
        env = {"HOME": account.pw_dir, "USER": account.pw_name, "LOGNAME": account.pw_name,
               "PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8"}
        if grader:
            env.update(DOCKER_HOST=f"unix:///run/user/{account.pw_uid}/cse506-followup07/docker.sock",
                       PATH=f"{account.pw_dir}/.local/share/cse506-followup07/{DOCKER}:" + env["PATH"])
        extra = () if start_gate_fd is None else (start_gate_fd,)
        command = ["/usr/bin/python3", "-E", "-s", str(SCRIPTS / "benchmark_trial.py"), *map(str, argv)]
        stderr = paths.task / ("worker-" + str(time.time_ns()) + ".log")
        with stderr.open("xb") as log, subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log,
                              user=account.pw_uid, group=account.pw_gid, extra_groups=[], cwd=paths.work,
                              start_new_session=True, env=env, pass_fds=extra) as process:
            if on_supervisor is not None:
                on_supervisor(process.pid)
            while True:
                try:
                    output, _ = process.communicate(timeout=30)
                    break
                except subprocess.TimeoutExpired:
                    self.publish()
        try:
            result = json.loads(output)
            if not isinstance(result, dict) or type(result.get("ok")) is not bool:
                raise ValueError
        except (UnicodeDecodeError, ValueError):
            raise TrialError("worker_receipt_missing") from None
        return result

    def restore(self, paths):
        if paths.workspace.exists() or paths.workspace.is_symlink():
            paths.workspace.rename(paths.work / f"workspace-previous-{time.time_ns()}")
        if paths.state.is_dir():
            result = self.worker(paths, ["restore", "--state", paths.state, "--workspace", paths.workspace])
        else:
            result = self.worker(paths, ["prepare", "--instance", paths.instance, "--state", paths.state,
                                         "--workspace", paths.workspace])
        if not result["ok"]:
            raise TrialError("checkout_preparation_failed")
        # The worker restores the private base checkout before every measured interval.
        row, = read(paths.state / "dataset.json")
        if row["instance_id"] != paths.instance or row["base_commit"] != self.args.commits[paths.instance]:
            raise TrialError("benchmark_state_identity_mismatch")

    def session(self, paths, mode, cpu, phase, *, on_supervisor=None, start_gate_fd=None, trial_name=None):
        if mode == "record" and getattr(self.args, "revalidate_listings", False):
            raise TrialError("offline_validation_may_not_record")
        name = trial_name or mode
        if not name.replace("-", "").isalnum() or mode not in {"record", "replay"}:
            raise TrialError("invalid_session_name")
        client_dir = paths.work / "active-client"
        if client_dir.exists():
            raise TrialError("previous_client_needs_inspection")
        directory(client_dir, self.account.pw_uid, self.account.pw_gid, 0o700)
        relay_dir = paths.task / (name + "-relay")
        if relay_dir.exists():
            raise TrialError("session_already_attempted")
        directory(relay_dir, self.relay.pw_uid, self.relay.pw_gid, 0o700)
        scheduler = fair_epoch()
        relay_settings = {"workflow_profile": self.profile} if self.profile == NATIVE_PROFILE else {}
        if mode == "record" and self.profile == NATIVE_PROFILE and getattr(self.args, "retain_tool_results", False):
            relay_settings["retain_tool_results"] = True
        if (mode == "replay" and getattr(self, "protocol", self.profile) == STABLE_HOME_PROFILE
                and (paths.tape.parent / "tool-results.json").is_file()):
            relay_settings["compare_retained_directories"] = True
        if mode == "replay" and getattr(self, "protocol", self.profile) == STABLE_HOME_PROFILE and paths.instance == PILOTS[0]:
            for file_name in ("listing-proof-2.json", "listing-proof.json"):
                proof = paths.task / file_name
                if proof.is_file():
                    relay_settings["listing_proof"] = proof
                    break
        with running_relay(mode, paths.instance, paths.workspace, relay_dir, paths.tape,
                           self.relay.pw_uid, cpu[1], self.args.max_requests, phase,
                           self.ledger if mode == "record" else None, scripts_dir=self.scripts, **relay_settings) as relay:
            argv = ["measure", "--workspace", paths.workspace, "--prompt-file", paths.state / "prompt.txt",
                    "--endpoint", relay.endpoint, "--codex", CODEX, "--cpu", cpu[0], "--run-dir", client_dir,
                    "--timeout", self.args.timeout]
            if start_gate_fd is not None:
                argv += ["--start-gate-fd", start_gate_fd]
            if self.profile in (CURRENT_PROFILE, NATIVE_PROFILE):
                argv += ["--profile", self.profile]
            if getattr(self.args, "native_home_layout", None):
                argv += ["--native-home-layout", self.args.native_home_layout]
            result = self.worker(paths, argv, on_supervisor=on_supervisor, start_gate_fd=start_gate_fd)
        write(paths.task / (name + "-client.json"), result)
        client_dir.rename(paths.work / (name + "-client"))
        if scheduler != fair_epoch():
            raise TrialError("scheduler_changed_during_session")
        journal = relay_dir / "journal.jsonl"
        rows = [json.loads(line) for line in journal.read_text().splitlines()] if journal.is_file() else []
        summary = rows[-1] if rows and rows[-1].get("type") == "summary" else {}
        if relay.returncode != 0 or summary.get("ok") is not True:
            raise TrialError("recording_relay_failed" if mode == "record" else "replay_relay_failed")
        return result

    def grade(self, paths, name):
        folder = paths.work / (name + "-grade")
        if folder.exists():
            receipt = folder / "result.json"
            if receipt.is_file():
                try:
                    old = read(receipt)
                except (ValueError, UnicodeError):
                    old = None
                if (isinstance(old, dict) and old.get("instance_id") == paths.instance and
                        old.get("status") in {"accepted", "unresolved", "empty_patch"}):
                    return old
            folder.rename(paths.work / (name + "-grade-incomplete-" + str(time.time_ns())))
        result = self.worker(paths, ["grade", "--state", paths.state, "--workspace", paths.workspace,
                                     "--output", folder, "--grader-python", self.args.grader_python,
                                     "--harness-source", self.args.harness_source], grader=True)
        if result.get("status") == "grader_error":
            # Keep the complete failed grader attempt. A resume can rerun only this unpaid step.
            folder.rename(paths.work / (name + "-grade-failed-" + str(time.time_ns())))
            raise TrialError("grader_unavailable")
        if result.get("status") not in {"accepted", "unresolved", "empty_patch"}:
            raise TrialError("invalid_grader_receipt")
        return read(folder / "result.json")

    def verify(self, paths, replay=False, name="replay"):
        if self.profile == NATIVE_PROFILE:
            from benchmark_native_fidelity import verify_pair, verify_record
        else:
            from benchmark_trial_fidelity import verify_pair, verify_record
        args = {}
        for suffix in (["record", name] if replay else ["record"]):
            mode = "record" if suffix == "record" else "replay"
            args.update({mode + "_journal": paths.task / (suffix + "-relay/journal.jsonl"),
                         mode + "_client": read(paths.task / (suffix + "-client.json")),
                         mode + "_hooks": paths.work / (suffix + "-client/hooks.jsonl"),
                         mode + "_grade": read(paths.work / (suffix + "-grade/result.json"))})
        return (verify_pair if replay else verify_record)(paths.instance, paths.tape, **args)


def progress(runner, obj):
    write(runner.jobs / obj["instance_id"] / "status.json", obj)
    runner.publish()
    public = {key: value for key, value in obj.items() if key != "budget_before"}
    print(json.dumps(public, sort_keys=True), flush=True)


def recorded_usage(task):
    from benchmark_budget import supported_model
    journal = task / "record-relay/journal.jsonl"
    if not journal.exists():
        return {}
    totals = {key: 0 for key in ("input_tokens", "output_tokens", "lower_cost_nanousd", "upper_cost_nanousd")}
    settled = 0
    attempts = None
    completed = False
    models = set()
    with journal.open() as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except ValueError:
                break
            usage = row.get("api_usage")
            if isinstance(usage, dict) and all(type(usage.get(k)) is int and usage[k] >= 0 for k in totals):
                for key in totals:
                    totals[key] += usage[key]
                settled += 1
                if supported_model(usage.get("model")):
                    models.add(usage["model"])
            if row.get("type") == "summary":
                attempts = row.get("outbound_post_attempts")
                completed = (row.get("ok") is True and row.get("mode") == "record" and row.get("errors") == 0
                             and row.get("requests") == row.get("expected") == settled)
    return {"settled_receipts": settled, "outbound_post_attempts": attempts, "response_models": sorted(models),
            "complete_recording": bool(attempts and completed), **totals}


def collect_record(paths, status):
    client = paths.task / "record-client.json"
    if client.is_file():
        result = read(client)
        status.update({k: result[k] for k in (*METRICS, "model_requests", "tool_calls") if k in result})
        if result.get("workflow_profile") == NATIVE_PROFILE:
            for key in ("workflow_profile", "native_home_layout", "method", "accounting", "measured_actions", "shell_actions",
                        "patch_actions", "shell_cpu_ns", "patch_cpu_ns", "cpu_resolution_ns"):
                if key in result:
                    status[key] = result[key]
        if "started_ns" in result and "finished_ns" in result:
            status["execution_elapsed_ns"] = result["finished_ns"] - result["started_ns"]
    status["recorded_usage"] = recorded_usage(paths.task)


def check_response_models(rows):
    models = {model for row in rows for model in row.get("recorded_usage", {}).get("response_models", [])}
    if len(models) > 1:
        raise TrialError("provider_model_revision_changed")


def note_grade_timeout(status, grade, *, replay=False):
    if grade.get("grade_reason") == "official_test_timeout":
        seconds = grade.get("timeout_seconds")
        if grade.get("status") != "unresolved" or type(seconds) is not int or not 1 <= seconds <= 1200:
            raise TrialError("invalid_grader_receipt")
        prefix = "replay_grade_" if replay else "grade_"
        status[prefix + "reason"] = "official_test_timeout"
        status[prefix + "timeout_seconds"] = seconds


def local_guard_evidence(paths, status):
    from benchmark_diagnostics import relay_diagnostics
    from benchmark_tape import read_tape
    if (status.get("stage"), status.get("screening"), status.get("reason")) != (
            "stopped", "failed", "native_invalid_native_workflow"):
        return False
    diag = relay_diagnostics(paths.task / "record-relay/journal.jsonl")
    usage = recorded_usage(paths.task)
    count = usage.get("settled_receipts", 0)
    if (not count or usage.get("complete_recording") is not True
            or diag.get("journal_status") != "complete" or diag.get("divergence_count") != 0
            or diag.get("exchange_count") != count or diag.get("outbound_post_attempts") != count
            or usage.get("outbound_post_attempts") != count or len(usage.get("response_models", [])) != 1
            or len(read_tape(paths.tape, paths.instance)) != count):
        return False
    client = read(paths.task / "record-client.json")
    if (type(client.get("uid")) is not int or client["uid"] < 1 or
            type(client.get("pid")) is not int or client["pid"] < 2
            or client.get("reason") != "invalid_native_workflow" or client.get("returncode") != 0
            or client.get("timed_out") is not False or client.get("model_requests") != count):
        return False
    hooks = [json.loads(line) for line in (paths.work / "record-client/hooks.jsonl").read_text().splitlines()]
    if (not hooks or hooks[-1].get("event") != "Stop" or any(
            h.get("uid") != client.get("uid") or h.get("euid") != client.get("uid") or
            (h.get("nearest_codex_ancestor") or {}).get("pid") != client.get("pid") for h in hooks)):
        return False
    model_hooks = [h for h in hooks if h["event"] in {"PreModelRequest", "PostModelRequest"}]
    if len(model_hooks) != 2 * count:
        return False
    for opening, closing in zip(model_hooks[::2], model_hooks[1::2]):
        key = opening.get("request_key")
        if (opening["event"] != "PreModelRequest" or closing["event"] != "PostModelRequest"
                or not isinstance(key, str) or not key or key != closing.get("request_key")
                or closing.get("status") != "completed" or closing.get("error_present") is not False):
            return False
    attempted = [h for h in hooks if h["event"] == "PreToolUse"]
    if (not attempted and not any(h["event"] == "PostToolUse" for h in hooks)
            and not any(h.get("guard", {}).get("violations") for h in hooks)):
        return {"opened_tool_hooks": 0, "denied_tool_hooks": 0, "unclosed_allowed_tools": 0, "closed_tool_hooks": 0}
    denied = sum(h["guard"].get("decision") == "deny" for h in attempted)
    closed_tools = {h.get("tool_key") for h in hooks if h["event"] == "PostToolUse"}
    unclosed = sum(h["guard"].get("decision") == "allow" and h.get("tool_key") not in closed_tools
                   for h in attempted)
    if not denied and not (unclosed and "stop_with_active_work" in hooks[-1]["guard"].get("violations", [])):
        return False
    return {"opened_tool_hooks": len(attempted), "denied_tool_hooks": denied,
            "unclosed_allowed_tools": unclosed, "closed_tool_hooks": len(closed_tools)}


def classify_local_rejection(runner, paths, status):
    """Grade a paid session with confirmed local guard rejection before excluding its trajectory."""
    try:
        evidence = local_guard_evidence(paths, status)
    except (ValueError, OSError, TypeError, KeyError):
        return False
    if not evidence:
        return False
    grade = runner.grade(paths, "record")
    no_tools = evidence["opened_tool_hooks"] == 0
    status.update(stage="done", screening="rejected", replay="pending",
                  reason="no_observed_tools" if no_tools else "local_tool_guard_rejected",
                  metrics_status="no_observed_tool_execution" if no_tools else "incomplete_tool_lifecycle",
                  independent_grade=grade["status"],
                  local_workflow=evidence)
    if "tests" in grade:
        status["independent_tests"] = grade["tests"]
    if paths.instance == "astropy__astropy-7746":
        from inspect_benchmark_pilot_tool import inspect_pilot
        status["first_pilot_tool_diagnostic"] = inspect_pilot(paths.tape)
    progress(runner, status)
    return True


def status_report(root, inventory, *, ledger=None):
    from benchmark_budget import BenchmarkBudget
    jobs = root / "tasks"
    rows = []
    for candidate in inventory:
        instance = candidate["instance_id"]
        task = jobs / instance
        path = task / "status.json"
        row = read(path) if path.exists() else {"instance_id": instance, "screening": "pending", "replay": "pending"}
        client_path = task / "record-client.json"
        if row["screening"] == "failed" and client_path.is_file():
            from benchmark_trial import NATIVE_FAILURES, WORKFLOW_COUNTS
            client = read(client_path)
            if client.get("ok") is False and client.get("reason") in NATIVE_FAILURES:
                row["native_failure"] = client["reason"]
                counts = client.get("workflow_counts", {})
                if isinstance(counts, dict):
                    row["native_workflow_counts"] = {key: counts[key] for key in WORKFLOW_COUNTS
                                                      if type(counts.get(key)) is int and counts[key] >= 0}
        if (instance == "astropy__astropy-7746" and row.get("reason") == "local_tool_guard_rejected"
                and "first_pilot_tool_diagnostic" not in row):
            from inspect_benchmark_pilot_tool import inspect_pilot
            row["first_pilot_tool_diagnostic"] = inspect_pilot(task / "record-relay/tape.json")
        for mode in ("record", "replay"):
            receipt = task / (mode + "-verification.json")
            if receipt.exists():
                row[mode + "_verification"] = read(receipt)
        diagnostic = task / "diagnostic-compatibility.json"
        if diagnostic.is_file():
            trial = read(diagnostic)
            journals = list(task.glob("diagnostic-*-relay/journal.jsonl"))
            if len(journals) == 1:
                from benchmark_diagnostics import relay_diagnostics
                trial["replay_transport"] = relay_diagnostics(journals[0])
            row["excluded_replay_diagnostic"] = trial
        if row["replay"] == "passed":
            row["private_recording"] = "tasks/" + instance + "/record-relay/tape.json"
        elif row["screening"] in {"accepted", "rejected", "failed"} and (task / "record-relay/tape.json").is_file():
            row["diagnostic_recording"] = "tasks/" + instance + "/record-relay/tape.json"
        prior = []
        for old in sorted(task.glob("prior-*/status.json")):
            attempt = read(old)
            if (old.parent / "replay-relay").exists() and not (old.parent / "record-relay").exists():
                # This directory contains only a repeat playback of the original retained recording.
                # Its previous candidate status still referenced the paid record's usage and timing.
                attempt = {key: attempt[key] for key in ("instance_id", "phase", "stage", "screening", "replay",
                                                          "replay_reason", "relay_diagnostics") if key in attempt}
                attempt["attempt_scope"] = "offline_replay"
                from benchmark_diagnostics import relay_diagnostics
                attempt["replay_transport"] = relay_diagnostics(old.parent / "replay-relay/journal.jsonl")
                receipt = old.parent / "replay-client.json"
                if receipt.is_file():
                    native = read(receipt)
                    for key in ("tool_calls", "model_requests"):
                        if type(native.get(key)) is int:
                            attempt[key] = native[key]
                    if all(type(native.get(k)) is int for k in ("started_ns", "finished_ns")):
                        attempt["execution_elapsed_ns"] = native["finished_ns"] - native["started_ns"]
                grade = task / "work" / old.parent.name / "replay-grade/result.json"
                if grade.is_file():
                    from benchmark_trial import grade_summary
                    attempt["independent_replay_grade"] = grade_summary(read(grade))["status"]
                verified = row.get("record_verification", {})
                if verified.get("recording_sha256"):
                    attempt["recording_sha256"] = verified["recording_sha256"]
            prior.append(attempt)
        if prior:
            row["previous_attempts"] = prior
        rows.append(row)
    ledger = ledger or root / "budget/usage.jsonl"
    return {"candidates": rows, "budget": BenchmarkBudget(ledger).summary() if ledger.exists() else None}


def protocol_report(spool, inventory, profile):
    layout = protocol_layout(spool, profile)
    result = status_report(layout.root, inventory, ledger=layout.ledger)
    result.update(report_scopes(profile))
    admissions = [layout.reports / f"reserve-{count}" / "admission.json"
                  for count in (40, 50) if count <= len(inventory)]
    if admissions:
        result["reserve_admissions"] = [read(path) for path in admissions if path.is_file()]
    if profile != LEGACY_PROFILE:
        result["previous_profile_attempts"] = []
        for earlier in previous_profiles(profile):
            prior = protocol_layout(spool, earlier)
            historical = status_report(prior.root, inventory, ledger=layout.ledger)
            result["previous_profile_attempts"].extend(previous_profile_attempts(historical["candidates"], earlier))
            for row in historical["candidates"]:
                if "excluded_replay_diagnostic" in row:
                    result["excluded_replay_diagnostic"] = row["excluded_replay_diagnostic"]
        evidence = layout.root / "remediation-evidence.json"
        if evidence.is_file():
            result["remediation_evidence"] = read(evidence)
        if profile == STABLE_HOME_PROFILE and (layout.root / "recapture.json").is_file():
            result["recapture"] = read(layout.root / "recapture.json")
    return result


def archive_retry(paths, status):
    """Keep each paid attempt and reuse an accepted recording when only replay failed."""
    replay_only = status.get("screening") == "accepted"
    if status["stage"] in {"recorded", "unmeasured", "replayed"}:
        # Independent grading can be resumed directly with the current workspace.
        return
    if (status.get("reason") == "recording_fidelity_failed" and paths.tape.is_file()
            and (paths.task / "record-client.json").is_file()
            and read(paths.task / "record-client.json").get("ok") is True):
        # Re-audit the sealed original and its official grade after a verifier repair.
        write(paths.task / "status.json", dict(status, stage="recorded", screening="pending"))
        return
    if status["stage"] not in {"recording", "replaying", "stopped", "done"} or status.get("replay") == "passed":
        raise TrialError("no_failed_session_to_retry")
    if status["stage"] == "done" and not replay_only:
        raise TrialError("independently_rejected_recording")
    prefix = "replay" if replay_only else "record"
    journal = paths.task / (prefix + "-relay/journal.jsonl")
    if not replay_only and journal.exists():
        with journal.open() as source:
            for row in map(json.loads, source):
                if row.get("type") != "divergence":
                    continue
                detail = " ".join(str(row.get(key, "")).lower() for key in (
                    "api_error_class", "api_error_parameter", "budget_reason", "tape_error_category", "reason"))
                if (row.get("upstream_status") in {400, 401, 403, 404} or
                        any(term in detail for term in ("verification", "refusal", "denial", "safety", "moderation",
                                                        "settings_mismatch", "unsupported_model"))):
                    raise TrialError("upstream_gate_requires_review")
    stamp = str(time.time_ns())
    archive = directory(paths.task / ("prior-" + stamp), 0, 0, 0o700)
    work_archive = paths.work / ("prior-" + stamp)
    work_archive.mkdir(mode=0o700)
    os.chown(work_archive, paths.work.stat().st_uid, paths.work.stat().st_gid)
    for item in list(paths.task.iterdir()):
        if (item.name.startswith(prefix + "-") or item.name in {"diagnostic.json", "status.json"}):
            item.rename(archive / item.name)
    for item in list(paths.work.iterdir()):
        if item.name.startswith(prefix + "-") or item.name in {"workspace", "active-client"}:
            item.rename(work_archive / item.name)
    preserved = {k: status[k] for k in ("instance_id", "phase", "client_cpu", "relay_cpu")}
    if replay_only:
        preserved.update({k: v for k, v in status.items() if k not in {"reason", "replay_reason", "relay_diagnostics"}})
    preserved.update(attempt=status.get("attempt", 1) + 1, stage="graded" if replay_only else "new",
                     screening="accepted" if replay_only else "pending", replay="pending")
    write(paths.task / "status.json", preserved)


def process_candidate(runner, row, lane, args):
    instance = row["instance_id"]
    paths = runner.prepare(instance)
    state_file = paths.task / "status.json"
    status = read(state_file) if state_file.exists() else dict(
        instance_id=instance, screening="pending", replay="pending", stage="new",
        client_cpu=lane[0], relay_cpu=lane[1], phase=args.phase)
    lane = status["client_cpu"], status["relay_cpu"]
    v3 = getattr(args, "profile", None) == NATIVE_PROFILE
    try:
        if status["stage"] == "new":
            runner.restore(paths)
            if hashlib.sha256((paths.state / "prompt.txt").read_bytes()).hexdigest() != row["problem_statement_sha256"]:
                raise TrialError("issue_text_digest_mismatch")
            status["stage"] = "recording"
            progress(runner, status)
            if getattr(args, "offline_retry", False):
                raise TrialError("recovery_requires_existing_recording")
            result = runner.session(paths, "record", lane, args.phase)
            collect_record(paths, status)
            profile = getattr(args, "profile", LEGACY_PROFILE)
            if profile != LEGACY_PROFILE:
                status["workflow_profile"] = profile
                if result.get("workflow_profile") != profile:
                    raise TrialError("native_workflow_profile_mismatch")
            if result.get("native_home_layout") != getattr(args, "native_home_layout", None):
                raise TrialError("native_home_layout_mismatch")
            check_response_models([status, *(read(p) for p in runner.jobs.glob("*/status.json"))])
            if not result["ok"]:
                reason = result.get("reason", "unverified")
                local_invalid = {"invalid_native_workflow", "invalid_tool_cpu_accounting", "native_no_tool_progress",
                                 "native_observation_failed", "timeout", "native_exit"}
                if not v3 or reason not in local_invalid or not status["recorded_usage"].get("complete_recording"):
                    raise TrialError("native_" + reason)
                status.update(stage="unmeasured", reason=reason, metrics_status="unverified_native_measurement")
            else:
                status["stage"] = "recorded"
            progress(runner, status)
        if status["stage"] == "unmeasured" and not args.record_only:
            grade = runner.grade(paths, "record")
            note_grade_timeout(status, grade)
            status.update(stage="done", screening="rejected", independent_grade=grade["status"],
                          reason=status.pop("unmeasured_reason", status["reason"]))
            if "tests" in grade:
                status["independent_tests"] = grade["tests"]
            progress(runner, status)
        if status["stage"] == "recorded" and not args.record_only:
            grade = runner.grade(paths, "record")
            note_grade_timeout(status, grade)
            status.pop("reason", None)
            status["independent_grade"] = grade["status"]
            if "tests" in grade:
                status["independent_tests"] = grade["tests"]
            if grade["status"] != "accepted":
                status.update(screening="rejected", stage="done", reason=status.get("grade_reason", grade["status"]))
            else:
                try:
                    verified = runner.verify(paths)
                except (ValueError, KeyError, TypeError):
                    raise TrialError("recording_fidelity_failed") from None
                if not verified.get("ok"):
                    raise TrialError("recording_fidelity_failed")
                write(paths.task / "record-verification.json", verified)
                status.update(screening="accepted", stage="graded")
            progress(runner, status)
        if (status["stage"] == "graded" and not args.record_only and
                (args.phase in {"feasibility", "validate"})):
            runner.restore(paths)
            status["stage"] = "replaying"
            progress(runner, status)
            native = runner.session(paths, "replay", lane, status["phase"])
            if not native["ok"]:
                raise TrialError("native_replay_failed")
            status["stage"] = "replayed"
            progress(runner, status)
        if status["stage"] == "replayed" and not getattr(args, "defer_replay_grade", False):
            grade = runner.grade(paths, "replay")
            note_grade_timeout(status, grade, replay=True)
            status.pop("reason", None)
            if grade["status"] != "accepted":
                raise TrialError("independent_replay_rejected")
            try:
                checks = runner.verify(paths, replay=True)
            except (ValueError, KeyError, TypeError):
                raise TrialError("replay_fidelity_failed") from None
            if not checks.get("ok"):
                raise TrialError("replay_fidelity_failed")
            write(paths.task / "replay-verification.json", checks)
            status.update(replay="passed", stage="done")
            progress(runner, status)
        if status["stage"] in {"recording", "replaying"}:
            raise TrialError("interrupted_session_requires_inspection")
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as error:
        collect_record(paths, status)
        reason = str(error) if isinstance(error, TrialError) else "session_infrastructure_error"
        if reason == "grader_unavailable":
            if status["stage"] == "unmeasured":
                status.setdefault("unmeasured_reason", status["reason"])
            status["reason"] = reason
        elif status["screening"] == "accepted":
            status.update(stage="done", replay="failed", replay_reason=reason)
        else:
            status.update(stage="stopped", screening="failed", reason=reason)
        journal = paths.task / ("replay-relay" if status["screening"] == "accepted" else "record-relay") / "journal.jsonl"
        if journal.is_file():
            from benchmark_diagnostics import relay_diagnostics
            status["relay_diagnostics"] = relay_diagnostics(journal)
        if v3 and reason == "recording_relay_failed" and local_client_interrupted(paths, status):
            client = read(paths.task / "record-client.json")
            status.update(stage="unmeasured", screening="pending", reason=client["reason"],
                          metrics_status="incomplete_native_execution")
            progress(runner, status)
            return True if args.record_only else process_candidate(runner, row, lane, args)
        # Emergency/invalid-staging details stay in a root-only file.
        write(paths.task / "diagnostic.json", {"exception": type(error).__name__, "message": str(error)[:512]})
        progress(runner, status)
        if v3:
            # An accepted recording whose fresh replay diverges is a measured exclusion.
            # A missing verifier, provider control or failed credential handoff stops further paid work.
            replay_negative = {"native_replay_failed", "independent_replay_rejected", "replay_fidelity_failed"}
            if reason == "replay_relay_failed":
                categories = status.get("relay_diagnostics", {}).get("categories", {})
                divergence = set(categories.get("reason", {}))
                return bool(divergence) and divergence <= {"request_signature_mismatch", "unexpected_extra_request"}
            return status.get("replay") == "failed" and reason in replay_negative
        if not args.record_only and status.get("reason") == "native_invalid_native_workflow":
            return classify_local_rejection(runner, paths, status)
        return False
    return True


def local_client_interrupted(paths, status):
    """Distinguish the local deadline/idle stop from a provider or safety-control failure."""
    path = paths.task / "record-client.json"
    if not path.is_file():
        return False
    client = read(path)
    if client.get("workflow_profile") != NATIVE_PROFILE or client.get("reason") not in {"timeout", "native_no_tool_progress"}:
        return False
    diagnostics = status.get("relay_diagnostics", {})
    categories = diagnostics.get("categories", {})
    return (diagnostics.get("journal_status") == "complete" and status["recorded_usage"].get("settled_receipts", 0) > 0
            and set(categories) <= {"reason", "error_type", "upstream_media_family"}
            and set(categories.get("reason", {})) == {"stream_error"}
            and set(categories.get("error_type", {})) in ({"BrokenPipeError"}, {"ConnectionResetError"}))


def native_round(runner, inventory, args):
    ordered = candidates_in_order(inventory, NATIVE_PROFILE)
    if getattr(args, "revalidate_listings", False):
        from benchmark_listing_revalidation import ListingRevalidationError, revalidate
        try:
            return revalidate(runner, ordered, args, read=read, write=write, archive_retry=archive_retry,
                              process_candidate=process_candidate, finish_validation=finish_validation,
                              validate_batch=validate_batch)
        except ListingRevalidationError as error:
            raise TrialError(str(error)) from error
    if args.retry:
        if args.record_only or args.retry not in {row["instance_id"] for row in ordered}:
            raise TrialError("unknown_native_offline_recovery")
        paths = runner.prepare(args.retry)
        status_file = paths.task / "status.json"
        if not status_file.exists() or not paths.tape.is_file():
            raise TrialError("recovery_requires_existing_recording")
        prior = read(status_file)
        if not (prior.get("screening") == "accepted" or prior.get("stage") in {"recorded", "unmeasured", "replayed"}
                or prior.get("reason") == "recording_fidelity_failed"):
            raise TrialError("recovery_requires_existing_recording")
        diagnostics = prior.get("relay_diagnostics", {})
        failed_fields = diagnostics.get("categories", {}).get("signature_mismatch_fields")
        delivered = diagnostics.get("exchange_count")
        listing_cases = {4: {"input[12]": 1, "tool_results": 1},
                         5: {"input[12]": 1, "input[14]": 1, "tool_results": 1}}
        if (getattr(runner, "protocol", None) == STABLE_HOME_PROFILE and args.retry == PILOTS[0]
                and prior.get("replay_reason") == "replay_relay_failed"
                and delivered in listing_cases and failed_fields == listing_cases[delivered]):
            from benchmark_listing_proof import ensure_listing_proof
            try:
                ensure_listing_proof(paths, count=delivered - 3)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                raise TrialError("historical_listing_proof_unverified") from error
        retry = argparse.Namespace(**vars(args))
        retry.phase = "validate" if prior.get("screening") == "accepted" else prior["phase"]
        retry.offline_retry = True
        if phase_locked(retry, ordered, runner):
            return 1
        args = argparse.Namespace(**vars(args))
        args.retry = None
    if args.record_only:
        phase = argparse.Namespace(**vars(args))
        phase.phase, phase.count = "feasibility", 1
        return phase_locked(phase, ordered, runner)
    return complete_round(runner, ordered, args)


def run(args):
    validate_gate(args.gate)
    os.umask(0o077)
    root = directory(SPOOL, 0, 0, 0o711)
    inventory = read(EVIDENCE / "followup07-candidates.json")["candidates"]
    stable_receipt = protocol_layout(root, STABLE_HOME_PROFILE).root / "recapture.json"
    if args.phase == "status":
        profile = next((p for p in reversed(PROFILES) if protocol_layout(root, p).jobs.is_dir()
                        and (p != STABLE_HOME_PROFILE or stable_receipt.is_file())), LEGACY_PROFILE)
        reports = protocol_layout(root, profile).reports
        if any((reports / f"reserve-{n}").exists() for n in (40, 50)):
            from benchmark_reserve import active_draw
            inventory = active_draw(EVIDENCE, reports, profile)["candidates"]
        print(json.dumps(protocol_report(root, inventory, profile), sort_keys=True))
        return 0
    with (root / "batch.lock").open("a") as lock:
        wait = getattr(args, "wait_for_batch", False)
        deadline = time.monotonic() + args.timeout + 90 if wait else 0
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if not wait or time.monotonic() >= deadline:
                    raise TrialError("batch_already_running") from None
                time.sleep(1)
        args.inventory = inventory
        args.commits = {row["instance_id"]: row["base_commit"] for row in inventory}
        if args.phase == "native-round":
            args.profile = NATIVE_PROFILE
            if getattr(args, "recapture", None) or stable_receipt.is_file():
                args.protocol = STABLE_HOME_PROFILE
                args.native_home_layout = STABLE_NATIVE_HOME_LAYOUT
        runner = PhaseRunner(args, pwd.getpwuid(args.uid), root)
        if getattr(args, "protocol", None) == STABLE_HOME_PROFILE:
            from benchmark_recapture import RecaptureError, authorize_recapture
            control = read(EVIDENCE / "followup07-stable-native-home-control.json")
            try:
                authorize_recapture(runner, getattr(args, "recapture", None) or "matplotlib__matplotlib-23987", control)
            except RecaptureError as error:
                raise TrialError(str(error)) from None
            except (ValueError, OSError, KeyError) as error:
                raise TrialError("native_recapture_evidence_unverified") from error
        through = getattr(args, "reserve_through", None)
        if args.phase == "native-round" and (through or any((runner.reports / f"reserve-{n}").exists()
                                                              for n in (40, 50))):
            from benchmark_reserve import ReserveError, coordinator_inventory
            try:
                inventory = coordinator_inventory(runner, EVIDENCE, through,
                    lambda rows: protocol_report(root, rows, runner.protocol), cpu_lanes())
            except ReserveError as error:
                raise TrialError(str(error)) from None
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
                raise TrialError("reserve_admission_unverified") from error
            args.inventory = inventory
            args.commits = {row["instance_id"]: row["base_commit"] for row in inventory}
        runner.publish()
        if args.phase == "native-round":
            return native_round(runner, inventory, args)
        if args.phase == "diagnose-replay":
            print(json.dumps(diagnostic_replay(runner), sort_keys=True), flush=True)
            return 0
        if args.phase == "remediate":
            return remediate(runner, inventory, args)
        if args.phase == "round":
            return complete_round(runner, inventory, args)
        return phase_locked(args, inventory, runner)


def candidate_batches(rows, workers, fixed_lanes):
    batch, allocated = [], set()
    for row in rows:
        lane = fixed_lanes.get(row["instance_id"])
        if batch and (len(batch) == workers or (lane is not None and lane in allocated)):
            yield batch
            batch, allocated = [], set()
        batch.append(row)
        allocated.add(lane)
    if batch:
        yield batch


def finish_recorded_screening(runner, inventory, args):
    """Grade completed sibling recordings after a wave stops, without dispatching a new client."""
    if getattr(args, "profile", None) != NATIVE_PROFILE or args.record_only:
        return
    offline = argparse.Namespace(**vars(args))
    offline.phase, offline.offline_retry, offline.retry = "screening", True, None
    for candidate in inventory:
        file = runner.jobs / candidate["instance_id"] / "status.json"
        if file.is_file():
            row = read(file)
            if row.get("phase") == "screening" and row.get("stage") in {"recorded", "unmeasured"}:
                process_candidate(runner, candidate, (row["client_cpu"], row["relay_cpu"]), offline)


def validate_batch(runner, rows, args):
    """Replay on the recordings' original disjoint lanes, then grade after each native wave."""
    if not rows:
        return True
    lanes = cpu_lanes()
    workers = min(len(lanes), args.workers)
    fixed = {}
    for row in rows:
        saved = read(runner.jobs / row["instance_id"] / "status.json")
        lane = saved.get("client_cpu"), saved.get("relay_cpu")
        if (saved.get("screening") != "accepted" or saved.get("stage") not in {"graded", "replayed", "done"}
                or lane not in lanes):
            raise TrialError("offline_validation_requires_accepted_recording")
        fixed[row["instance_id"]] = lane
    offline = argparse.Namespace(**vars(args))
    offline.phase, offline.offline_retry, offline.record_only = "validate", True, False
    native = argparse.Namespace(**vars(offline))
    native.defer_replay_grade = True
    for batch in candidate_batches(rows, workers, fixed):
        with ThreadPoolExecutor(max_workers=workers) as pool:
            runs = [pool.submit(process_candidate, runner, row, fixed[row["instance_id"]], native) for row in batch]
            completed = all([run.result() for run in runs])
            grades = [pool.submit(process_candidate, runner, row, fixed[row["instance_id"]], offline)
                      for row in batch if read(runner.jobs / row["instance_id"] / "status.json")["stage"] == "replayed"]
            graded = all([grade.result() for grade in grades])
        if not completed or not graded:
            return False
    return True


def phase_locked(args, inventory, runner):
    root = runner.root
    lanes = cpu_lanes()
    status = {path.parent.name: read(path) for path in runner.jobs.glob("*/status.json")}
    check_response_models(status.values())
    if (getattr(args, "profile", None) != NATIVE_PROFILE and not args.retry and not args.record_only
            and args.phase in {"feasibility", "screening"}):
        for instance, item in status.items():
            if item.get("reason") == "native_invalid_native_workflow" and item.get("stage") == "stopped":
                classify_local_rejection(runner, runner.prepare(instance), item)
    manifest = [status.get(row["instance_id"], {"instance_id": row["instance_id"], "screening": "pending",
                                                 "replay": "pending"}) for row in inventory]
    if args.retry:
        if args.retry not in status or args.phase not in {"feasibility", "screening", "validate"}:
            raise TrialError("no_recorded_attempt_for_named_retry")
        if status[args.retry]["phase"] != args.phase and args.phase != "validate":
            raise TrialError("retry_requires_original_phase")
        archive_retry(runner.prepare(args.retry), status[args.retry])
        rows = [row for row in inventory if row["instance_id"] == args.retry]
    elif args.phase == "feasibility":
        rows = inventory[:3]
        if any(s["stage"] == "stopped" for s in status.values()):
            finish_recorded_screening(runner, inventory, args)
            raise TrialError("previous_stopped_session_requires_inspection")
    elif args.phase == "screening":
        if any(s.get("stage") == "stopped" for s in status.values()):
            finish_recorded_screening(runner, inventory, args)
            raise TrialError("previous_stopped_session_requires_inspection")
        pilots = [status.get(row["instance_id"], {}) for row in inventory[:3]]
        if not all(s.get("stage") == "done" for s in pilots) or not any(s.get("replay") == "passed" for s in pilots):
            raise TrialError("native_feasibility_gate_pending")
        rows = inventory[3:]
    else:
        from select_benchmark_trajectories import rank_candidates
        ranking = rank_candidates(manifest)
        if any(r["screening"] == "pending" for r in manifest):
            raise TrialError("screening_incomplete")
        if args.phase == "concurrent":
            from benchmark_concurrent_replay import (demonstrate, matches_frozen_pool, replace_concurrent_proof,
                                                     selected_recordings)
            candidates = status_report(root, inventory)["candidates"]
            bindings = selected_recordings(ranking, candidates)
            write(root / "selection.json", ranking)
            proof = demonstrate(runner, ranking)
            proof["selected_recordings"] = bindings
            if not matches_frozen_pool(proof, ranking, candidates):
                raise TrialError("concurrent_recordings_differ_from_frozen_pool")
            replace_concurrent_proof(root / "concurrent-verification.json", proof, write)
            runner.publish()
            print(json.dumps(proof, sort_keys=True))
            return 0 if proof.get("ok") is True else 1
        eligible = {k for k, s in status.items() if s["screening"] == "accepted" and s["replay"] == "pending"}
        selected = [item for category in ("tool_intensive", "transition_intensive")
                    for item in ranking[category]]
        write(root / "selection.json", ranking)
        rows = [row for row in inventory if row["instance_id"] in eligible.intersection(selected)]
    if not args.retry:
        rows = [row for row in rows if status.get(row["instance_id"], {}).get("stage") not in
                ({"done", "stopped", "graded"} if args.phase == "screening" else {"done", "stopped"})]
        if args.record_only and any(status.get(row["instance_id"], {}).get("stage") == "recorded" for row in rows):
            raise TrialError("recorded_pilot_awaits_grade_and_replay")
    rows = rows[:args.count]
    if args.prepare_state is not None and len(rows) != 1:
        raise TrialError("prepared_single_state_requires_one_candidate")
    if args.phase == "validate" and getattr(args, "profile", None) == NATIVE_PROFILE:
        return 0 if validate_batch(runner, rows, args) else 1
    workers = min(len(lanes), args.workers) if args.phase == "screening" else 1
    fixed_lanes = {}
    if getattr(args, "profile", None) == NATIVE_PROFILE:
        for index, row in enumerate(inventory):
            saved = status.get(row["instance_id"], {})
            fixed_lanes[row["instance_id"]] = ((saved["client_cpu"], saved["relay_cpu"])
                                               if "client_cpu" in saved else lanes[index % len(lanes)])
    for batch in candidate_batches(rows, workers, fixed_lanes):
        # No independent grader may consume CPU during a screened native execution.
        # Finish any preserved record from an earlier invocation before launching a fresh wave.
        if args.phase == "screening":
            fresh = [row for row in batch if status.get(row["instance_id"], {}).get("stage", "new") == "new"]
            resumed = [row for row in batch if row not in fresh]
            if not all([process_candidate(runner, row, lanes[0], args) for row in resumed]):
                return 1
            record_wave = argparse.Namespace(**vars(args))
            record_wave.record_only = True
            with ThreadPoolExecutor(max_workers=workers) as pool:
                pending = [pool.submit(process_candidate, runner, row, fixed_lanes.get(row["instance_id"], lane),
                                       record_wave) for row, lane in zip(fresh, lanes)]
                success = all([future.result() for future in pending])
            if not success:
                finish_recorded_screening(runner, fresh, args)
                return 1
            check_response_models(read(p) for p in runner.jobs.glob("*/status.json"))
            batch = fresh
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(process_candidate, runner, row, fixed_lanes.get(row["instance_id"], lanes[index]), args)
                       for index, row in enumerate(batch)]
            success = all([pending.result() for pending in futures])
            if not success and args.phase != "validate":
                return 1
        if args.record_only:
            # First native recording must be graded and replay validated before another paid dispatch.
            break
    return 0


def diagnostic_replay(runner, *, instance="matplotlib__matplotlib-23987"):
    """Repeat one excluded but officially resolved trajectory without calling the provider."""
    from benchmark_diagnostics import relay_diagnostics
    from benchmark_rejected_fidelity import verify_rejected_pair
    paths = runner.prepare(instance)
    outcome = read(paths.task / "status.json")
    if (instance != "matplotlib__matplotlib-23987" or outcome.get("phase") != "feasibility"
            or outcome.get("screening") != "rejected" or outcome.get("reason") != "local_tool_guard_rejected"
            or outcome.get("independent_grade") != "accepted" or outcome.get("replay") != "pending"):
        raise TrialError("no_matching_excluded_recording")
    receipt_path = paths.task / "diagnostic-compatibility.json"
    if receipt_path.exists():
        return read(receipt_path)
    trial = "diagnostic-" + str(time.time_ns())
    original = paths.work / (trial + "-original")
    paths.workspace.rename(original)
    receipt = {"instance_id": instance, "eligible_for_ranking": False,
               "original_workflow_valid": False, "data_fidelity": False}
    try:
        runner.restore(paths)
        try:
            runner.session(paths, "replay", (outcome["client_cpu"], outcome["relay_cpu"]), "feasibility", trial_name=trial)
        except TrialError as error:
            receipt["replay_issue"] = str(error)
        journal = paths.task / (trial + "-relay/journal.jsonl")
        receipt["replay_transport"] = relay_diagnostics(journal)
        grade = runner.grade(paths, trial)
        receipt["independent_replay_grade"] = grade["status"]
        receipt["independent_replay_tests"] = grade.get("tests", {})
        if "replay_issue" not in receipt:
            kwargs = {}
            for stage, label in (("record", "record"), ("replay", trial)):
                kwargs.update({stage + "_journal": paths.task / (label + "-relay/journal.jsonl"),
                               stage + "_client": read(paths.task / (label + "-client.json")),
                               stage + "_hooks": paths.work / (label + "-client/hooks.jsonl"),
                               stage + "_grade": read(paths.work / (label + "-grade/result.json"))})
            try:
                verified = verify_rejected_pair(instance, paths.tape, **kwargs)
                receipt["verification"] = verified
                receipt["data_fidelity"] = verified.get("ok") is True
            except (OSError, KeyError, ValueError, TypeError):
                receipt["replay_issue"] = "diagnostic_fidelity_mismatch"
        write(receipt_path, receipt)
    finally:
        if paths.workspace.exists():
            paths.workspace.rename(paths.work / (trial + "-workspace"))
        original.rename(paths.workspace)
    runner.publish()
    return receipt


def remediate(legacy, inventory, args):
    """Rehearse the excluded recording offline, then test one prospectively fixed client profile."""
    from benchmark_remediation_evidence import remediation_evidence
    if getattr(args, "retry", None) or getattr(args, "prepare_state", None) or getattr(args, "record_only", False):
        raise TrialError("remediation_requires_fixed_prospective_inventory")
    for row in inventory[:3]:
        paths = legacy.prepare(row["instance_id"])
        path = paths.task / "status.json"
        previous = read(path) if path.exists() else {}
        if previous.get("stage") == "stopped":
            classify_local_rejection(legacy, paths, previous)
        if (previous.get("stage") != "done" or previous.get("screening") != "rejected"
                or previous.get("reason") not in {"local_tool_guard_rejected", "no_observed_tools", "unresolved", "empty_patch"}
                or previous.get("replay") != "pending"):
            raise TrialError("original_feasibility_requires_review")
    diagnostic = diagnostic_replay(legacy)
    outbound = diagnostic.get("replay_transport", {}).get("outbound_post_attempts")
    if (diagnostic.get("instance_id") != "matplotlib__matplotlib-23987" or
            diagnostic.get("eligible_for_ranking") is not False or type(outbound) is not int or outbound != 0):
        raise TrialError("diagnostic_offline_receipt_missing")
    applicability = remediation_evidence(legacy.root)
    write(legacy.root / "remediation-evidence.json", applicability)
    legacy.publish()
    if applicability.get("applicable") is not True:
        print(json.dumps(applicability, sort_keys=True), flush=True)
        raise TrialError("corrected_profile_applicability_unproven")
    control = read(EVIDENCE / "followup07-foreground-control.json")
    if control.get("ok") is not True or control.get("workflow_profile") != CURRENT_PROFILE:
        raise TrialError("corrected_profile_native_control_missing")
    revised = argparse.Namespace(**vars(args))
    revised.profile = CURRENT_PROFILE
    revised.phase = "feasibility"
    revised.count = 1
    runner = PhaseRunner(revised, legacy.account, legacy.spool)
    write(runner.root / "remediation-evidence.json", applicability)
    runner.publish()
    order = candidates_in_order(inventory, CURRENT_PROFILE)
    first = runner.prepare(order[0]["instance_id"]).task / "status.json"
    if not first.is_file() or read(first)["stage"] != "done":
        if phase_locked(revised, order, runner):
            raise TrialError("corrected_profile_first_pilot_failed")
    result = read(first)
    if ((result.get("instance_id"), result.get("stage"), result.get("screening"), result.get("replay"),
         result.get("workflow_profile")) != (order[0]["instance_id"], "done", "accepted", "passed", CURRENT_PROFILE)):
        raise TrialError("corrected_profile_first_pilot_unvalidated")
    return complete_round(runner, order, revised)


def finish_validation(runner, inventory, args):
    from benchmark_concurrent_replay import matches_frozen_pool
    from select_benchmark_trajectories import rank_candidates
    if args.retry or args.prepare_state:
        raise TrialError("round_requires_default_prepared_inventory")
    def execute(name):
        stage = argparse.Namespace(**vars(args))
        stage.phase, stage.count = name, len(inventory)
        return phase_locked(stage, inventory, runner)

    for _ in range(len(inventory) + 1):
        candidates = status_report(runner.root, inventory)["candidates"]
        ranking = rank_candidates(candidates)
        write(runner.root / "selection.json", ranking)
        runner.publish()
        if ranking["status"] == "empty":
            return 0
        if ranking["status"] == "frozen":
            if len(ranking["tool_intensive"]) + len(ranking["transition_intensive"]) < 2:
                return 0
            path = runner.root / "concurrent-verification.json"
            proof = read(path) if path.is_file() else {}
            if not matches_frozen_pool(proof, ranking, candidates) or proof.get("ok") is not True:
                if execute("concurrent"):
                    return 1
            runner.publish()
            return 0
        if execute("validate"):
            return 1
        if candidates == status_report(runner.root, inventory)["candidates"]:
            raise TrialError("validation_requires_recovery")
    raise TrialError("validation_did_not_converge")


def complete_round(runner, inventory, args):
    if args.retry or args.prepare_state:
        raise TrialError("round_requires_default_prepared_inventory")
    for name in ("feasibility", "screening"):
        phase = argparse.Namespace(**vars(args))
        phase.phase, phase.count = name, len(inventory)
        if phase_locked(phase, inventory, runner):
            return 1
    return finish_validation(runner, inventory, args)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", choices=("native-round", "round", "remediate", "diagnose-replay", "feasibility", "screening",
                                           "validate", "concurrent", "status"), required=True)
    parser.add_argument("--retry", metavar="INSTANCE", help="preserve and retry this repaired failed local session")
    parser.add_argument("--recapture", choices=("matplotlib__matplotlib-23987",),
                        help="authorize one new native recording after proving unrecoverable helper-path drift")
    parser.add_argument("--reserve-through", type=int, choices=(40, 50),
                        help="admit a fixed prepared prefix after a completed native cohort has a shortfall")
    parser.add_argument("--count", type=int, default=1)
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--timeout", type=int, default=1200)
    parser.add_argument("--max-requests", type=int, default=64)
    parser.add_argument("--uid", type=int, default=1000)
    parser.add_argument("--gate", type=Path, default=EVIDENCE / "followup07-api-preflight.json")
    parser.add_argument("--grader-python", type=Path)
    parser.add_argument("--harness-source", type=Path)
    parser.add_argument("--prepare-state", type=Path)
    parser.add_argument("--record-only", action="store_true")
    parser.add_argument("--retain-tool-results", action="store_true",
                        help="save a bounded private tool-result sidecar for new native-round recordings")
    parser.add_argument("--revalidate-listings", action="store_true",
                        help="retry eligible directory-listing divergences from sealed recordings without new acquisition")
    parser.add_argument("--wait-for-batch", action="store_true",
                        help="let a full round wait up to one task timeout plus 90s for an active pilot")
    args = parser.parse_args(argv)
    if args.revalidate_listings and (args.phase != "native-round" or args.retry or args.recapture
            or args.prepare_state or args.record_only or args.reserve_through):
        parser.error("offline listing revalidation requires a native round with the existing cohort and recordings")
    if args.reserve_through and (args.phase != "native-round" or args.retry or args.recapture
                                 or args.record_only or args.prepare_state):
        parser.error("reserve admission requires a full native round without a named retry or recording")
    if args.retain_tool_results and args.phase != "native-round":
        parser.error("tool-result retention requires --phase native-round")
    if (os.geteuid() or not 1 <= args.workers <= 3 or not 1 <= args.count <= 50 or
            not 1 <= args.timeout <= 1200 or not 1 <= args.max_requests <= 128):
        parser.error("requires privileged handoff and bounded run parameters")
    if args.record_only and (args.phase not in {"feasibility", "native-round"} or args.count != 1):
        parser.error("record-only is available for one feasibility case")
    if args.recapture and (args.phase != "native-round" or args.retry or args.record_only or args.prepare_state):
        parser.error("recapture requires a full native round using the fixed inventory")
    if args.wait_for_batch and args.phase not in {"native-round", "round", "remediate", "diagnose-replay"}:
        parser.error("only a full round can wait for the previous pilot")
    if (args.phase != "status" and not args.record_only and
            (not args.grader_python or not args.harness_source)):
        parser.error("supply --grader-python and --harness-source for independent acceptance")
    try:
        return run(args)
    except TrialError as error:
        print(json.dumps({"ok": False, "reason": str(error)}), flush=True)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
