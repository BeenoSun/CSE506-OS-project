"""Launch a shared-CPU trial of independently restored, offline native benchmark replays."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import traceback
from urllib.parse import urlsplit

from benchmark_diagnostics import relay_diagnostics
from benchmark_e2e_grade import evaluate_patch, frozen_reference
from benchmark_e2e_launch import NativeChild, PYTHON, pair
from benchmark_e2e_observe import TrialObserver
from benchmark_e2e_shell_witness import open_shell_witness
from benchmark_e2e_witness import SESSION as QUALIFICATION_SESSION, open_frozen_witness
from benchmark_e2e_policy import BackgroundWorkers, SchedulerArm, scheduling_class, validate_worker_profile
from benchmark_native_fidelity import verify_pair
from benchmark_protocol import NATIVE_PROFILE, PILOTS, STABLE_HOME_PROFILE, STABLE_NATIVE_HOME_LAYOUT
from benchmark_relay_process import running_relay
from benchmark_trial import NATIVE_FAILURES
from run_benchmark_cohort import CODEX, SCRIPTS, PhaseRunner, TrialError, directory as owned_directory, read, write


class EvaluationRunner(PhaseRunner):
    def publish(self):
        # Only the Follow-up 08 controller publishes its trials.
        pass

    def restore(self, paths):
        if not (paths.state / "base.git").is_dir() or not paths.tape.is_file():
            raise TrialError("missing_frozen_replay_source")
        super().restore(paths)


def clean_checkout(workspace, expected):
    """Attest the exact native Git context before any workload starts, as the ordinary checkout owner."""
    if os.getuid() == 0 or os.getuid() != os.geteuid() or not re.fullmatch(r"[0-9a-f]{40}", expected):
        raise ValueError("invalid checkout attestation identity")
    workspace = Path(workspace)
    if not workspace.is_absolute() or workspace.resolve(strict=True) != workspace:
        raise ValueError("expected a canonical native checkout")
    env = {"HOME": "/nonexistent", "PATH": "/usr/bin:/bin", "LANG": "C",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_OPTIONAL_LOCKS": "0"}
    def git(*args):
        return subprocess.check_output(["/usr/bin/git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
                                        "-C", str(workspace), *args], env=env, cwd="/",
                                       stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45)
    if (git("rev-parse", "--show-toplevel").rstrip(b"\n") != os.fsencode(workspace)
            or git("rev-parse", "--verify", "HEAD") != (expected + "\n").encode("ascii")
            or git("remote") or git("status", "--porcelain=v1", "--untracked-files=all", "--ignored")):
        raise ValueError("unexpected initial native Git state")


def attest_checkout(paths, account, expected):
    check = subprocess.run([PYTHON, "-E", "-s", "-B", str(Path(__file__).resolve()), "check-source",
                            str(paths.workspace), expected], cwd="/", env=worker_environment(account),
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           user=account.pw_uid, group=account.pw_gid, extra_groups=[], timeout=90)
    if check.returncode:
        raise TrialError("initial_source_not_pristine")
    return expected


def replay_settings(paths):
    options = {"workflow_profile": NATIVE_PROFILE,
               "compare_retained_directories": (paths.tape.parent / "tool-results.json").is_file()}
    if paths.instance == PILOTS[0]:
        for name in ("listing-proof-2.json", "listing-proof.json"):
            proof = paths.task / name
            if proof.is_file():
                options["listing_proof"] = proof
                break
    return options


def stop_worker(proc):
    if proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(timeout=5)
    proc.stdout.close()


def worker_environment(account):
    return {"HOME": account.pw_dir, "USER": account.pw_name, "LOGNAME": account.pw_name,
            "PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8"}


def cleanup_workspace(paths, inode, account):
    """Resolve+remove only this trial's new checkout as its ordinary owner."""
    cleanup = (
        "import os,shutil,stat,sys\n"
        "path=sys.argv[1]; st=os.lstat(path)\n"
        "if not (stat.S_ISDIR(st.st_mode) and st.st_uid==os.getuid() and "
        "(st.st_dev,st.st_ino)==tuple(map(int,sys.argv[2:])) and shutil.rmtree.avoids_symlink_attacks): "
        "raise ValueError('checkout identity changed')\n"
        "shutil.rmtree(path)\n")
    p = subprocess.run([PYTHON, "-I", "-c", cleanup, str(paths.workspace), *map(str, inode)], cwd="/",
                       env={"PATH": "/usr/bin:/bin"}, user=account.pw_uid, group=account.pw_gid, extra_groups=[],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
    return p.returncode == 0


@dataclass
class Participant:
    paths: object
    service_cpu: int
    stamp: str
    receipt: dict
    inode: tuple | None = None
    head: str | None = None
    child: object = None
    worker: object = None
    relay: object = None
    result: dict | None = None
    active: Path | None = None


def prepare_slot(runner, slot, name, campaign_dir, resources, policy, cpus, arm, label, capture, witness_directory,
                 reliability_v2, diagnose_reliability, followup09=False, fixed_outcomes=None):
    paths = slot.paths
    account = runner.account
    active = paths.work / "active-client"
    if active.exists() or active.is_symlink():
        raise TrialError("previous_client_needs_inspection")
    relay_dir = paths.task / (name + "-relay")
    if relay_dir.exists() or (paths.work / (name + "-client")).exists():
        raise TrialError("trial_name_already_used")
    active.mkdir(mode=0o700)
    os.chown(active, account.pw_uid, account.pw_gid, follow_symlinks=False)
    slot.active = active
    owned_directory(relay_dir, runner.relay.pw_uid, runner.relay.pw_gid, 0o700)
    if getattr(runner, "live", False) is True:
        slot.relay = resources.enter_context(running_relay(
            "live", paths.instance, paths.workspace, relay_dir, relay_dir / "unused", runner.relay.pw_uid,
            slot.service_cpu, runner.args.max_requests, "screening", runner.ledger,
            scripts_dir=runner.scripts, workflow_profile=NATIVE_PROFILE))
        diagnostic_commands = ()
    else:
        diagnostic_commands = prepare_replay_relay(runner, slot, resources, relay_dir, capture, witness_directory,
                                                   reliability_v2, diagnose_reliability, followup09, fixed_outcomes)
    launch_slot(runner, slot, campaign_dir, resources, policy, cpus, arm, label, diagnostic_commands)


def prepare_replay_relay(runner, slot, resources, relay_dir, capture, witness_directory, reliability_v2,
                         diagnose_reliability, followup09, fixed_outcomes):
    paths = slot.paths
    witness_fd = resources.enter_context(open_frozen_witness(witness_directory, paths.instance, slot.stamp))
    shell_fd = resources.enter_context(open_shell_witness(paths.instance, enabled=reliability_v2 and fixed_outcomes is None))
    diagnostic_commands = ()
    if diagnose_reliability:
        from benchmark_e2e_shell_capture import targets
        diagnostic_commands = tuple(targets(paths))
    slot.relay = resources.enter_context(running_relay(
        "replay", paths.instance, paths.workspace, relay_dir, paths.tape, runner.relay.pw_uid,
        slot.service_cpu, runner.args.max_requests, "screening", None, scripts_dir=runner.scripts,
        initial_git_head=slot.head, capture_patch_originals=capture, qualified_patch_witness_fd=witness_fd,
        reliability_v2=reliability_v2, followup09=followup09, diagnostic_commands=diagnostic_commands, shell_witness_fd=shell_fd,
        fixed_outcomes=fixed_outcomes,
        **(replay_settings(paths) if fixed_outcomes is None else {"workflow_profile": NATIVE_PROFILE})))
    return diagnostic_commands


def launch_slot(runner, slot, campaign_dir, resources, policy, cpus, arm, label, diagnostic_commands):
    paths, account = slot.paths, runner.account
    # The observer uses the original launcher path because it is also part of signed native hook configuration.
    control, child = pair()
    resources.enter_context(control)
    control.settimeout(45)
    with child:
        command = ["/usr/bin/taskset", "-c", str(slot.service_cpu), PYTHON, "-E", "-s", str(SCRIPTS / "benchmark_trial.py"),
                   "measure", "--workspace", paths.workspace, "--prompt-file", paths.state / "prompt.txt",
                   "--endpoint", slot.relay.endpoint, "--codex", CODEX, "--cpu", cpus[0], "--run-dir", slot.active,
                   "--timeout", runner.args.timeout, "--profile", NATIVE_PROFILE,
                   "--native-home-layout", STABLE_NATIVE_HOME_LAYOUT, "--evaluation-fd", child.fileno(),
                   "--evaluation-policy", policy, "--evaluation-cpus", ",".join(map(str, cpus))]
        if diagnostic_commands:
            command.extend(["--diagnose-shell-commands", ",".join(diagnostic_commands)])
        if arm.runtime_socket is not None:
            command.extend(["--evaluation-socket", arm.runtime_socket])
        stderr = resources.enter_context((campaign_dir / f"agent-{label}.stderr").open("xb"))
        slot.worker = subprocess.Popen(list(map(str, command)), cwd=paths.work, env=worker_environment(account),
                                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=stderr,
                                       pass_fds=(child.fileno(),), user=account.pw_uid, group=account.pw_gid,
                                       extra_groups=[], start_new_session=True)
    resources.callback(stop_worker, slot.worker)
    slot.child = NativeChild(control, paths.workspace, account, policy, cpus, urlsplit(slot.relay.endpoint).port,
                             CODEX, runner.scripts / "benchmark_e2e_launch.py", stderr)
    resources.callback(slot.child.close)
    arm.watch(slot.child.proc.pid)


# Only identifiers from trusted local verification code can enter a screened receipt.
VERIFIER_MODULES = frozenset({
    "benchmark_e2e_native", "benchmark_e2e_grade", "benchmark_native_fidelity", "benchmark_trial_fidelity",
    "benchmark_native_metrics", "benchmark_native_actions", "benchmark_tape", "benchmark_stream",
    "benchmark_directory_fidelity", "benchmark_directory_result_fidelity", "benchmark_e2e_git_metadata",
    "benchmark_e2e_patch_result", "benchmark_listing_match", "verify_real_demo",
    "benchmark_e2e_policy", "benchmark_e2e_launch", "benchmark_e2e_observe", "benchmark_relay_process",
    "benchmark_f09_result", "benchmark_f09_fidelity", "benchmark_fixed_trajectory",
})


def verification_site(exc):
    """Keep a local check's source location and error class without serializing paths or messages."""
    kind = next((base.__name__ for base in (FileNotFoundError, PermissionError, OSError, KeyError, TypeError,
                                            ValueError, RuntimeError, subprocess.SubprocessError)
                 if isinstance(exc, base)), "Exception")
    site = {"exception": kind}
    for frame, line in traceback.walk_tb(exc.__traceback__):
        source, function = Path(frame.f_code.co_filename), frame.f_code.co_name
        if (source.parent == SCRIPTS and source.suffix == ".py" and source.stem in VERIFIER_MODULES
                and function.isidentifier() and function not in ("require", "_check")):
            site.update(module=source.stem, function=function, line=line)
    return site


def verified_comparisons(receipt):
    """Publish independently checked counts only after a complete native and patch comparison."""
    maximum = receipt["matching_model_requests"]
    if type(maximum) is not int or maximum < 1:
        raise ValueError("invalid verified model count")
    if receipt.get("fixed_trajectory") is True:
        keys = ("matching_tool_calls", "matching_exit_codes", "matching_shell_actions", "matching_patch_actions",
                "matching_action_statuses", "matching_raw_output_digests", "fixed_varied_results",
                "fixed_varied_requests", "fixed_record_tool_cpu_ns", "fixed_replay_tool_cpu_ns")
        if (any(type(receipt.get(k)) is not int or receipt[k] < 0 for k in keys)
                or receipt["fixed_varied_results"] > receipt["matching_tool_calls"]
                or receipt["fixed_varied_requests"] > maximum):
            raise ValueError("invalid fixed trajectory verification counts")
        return {"fixed_trajectory": True, **{k: receipt[k] for k in keys}}
    counts = {}
    for key, bound in (("verified_initial_git_enrichments", 1), ("verified_patch_display_order_actions", 1),
                       ("verified_patch_display_order_exchanges", maximum)):
        value = receipt.get(key, 0)
        if type(value) is not int or not 0 <= value <= bound:
            raise ValueError("invalid verified comparison count")
        counts[key] = value
    if receipt.get("reliability_v2") is True:
        for key, limit in (("verified_gnu_order_actions", receipt["matching_shell_actions"]),
                           ("verified_gnu_order_exchanges", maximum)):
            value = receipt.get(key, 0)
            if type(value) is not int or not 0 <= value <= limit:
                raise ValueError("invalid verified stream-order count")
            counts[key] = value
    if receipt.get("followup09") is True:
        for key, limit in (("verified_followup09_actions", receipt["matching_shell_actions"]),
                           ("verified_followup09_exchanges", maximum)):
            value = receipt.get(key, 0)
            if type(value) is not int or not 0 <= value <= limit:
                raise ValueError("invalid Follow-up 09 comparison count")
            counts[key] = value
    if "verified_patch_timing_actions" in receipt:
        bound = receipt["matching_direct_patch_actions"]
        if type(bound) is not int or bound < 0:
            raise ValueError("invalid verified patch count")
        for key, limit in (("verified_patch_timing_actions", bound), ("verified_patch_timing_exchanges", maximum),
                           ("verified_patch_duration_changes", receipt["verified_patch_timing_actions"]),
                           ("verified_patch_path_order_changes", receipt["verified_patch_timing_actions"])):
            value = receipt[key]
            if type(value) is not int or not 0 <= value <= limit:
                raise ValueError("invalid verified patch presentation count")
            counts[key] = value
    return counts


def collect(slot, runner, name, policy, cpus, private, witness_directory=None, reliability_v2=False, followup09=False,
            fixed_trajectory=False):
    paths, result, summary = slot.paths, slot.result, slot.receipt
    diagnostic = relay_diagnostics(paths.task / (name + "-relay/journal.jsonl"))
    summary["relay"] = diagnostic
    if slot.child and slot.child.started_ns is not None:
        summary.update(started_ns=slot.child.started_ns, finished_ns=slot.child.finished_ns, pid=slot.child.proc.pid)
    if slot.active is not None and slot.active.is_dir():
        slot.active.rename(paths.work / (name + "-client"))
    if result is None:
        summary["reason"] = "native_client_receipt_missing"
        return
    write(paths.task / (name + "-client.json"), result)
    for key in ("model_requests", "tool_calls", "returncode", "policy", "affinity"):
        if key in result:
            summary[key] = result[key]
    if not result.get("ok") and result.get("reason") in NATIVE_FAILURES:
        summary["native_reason"] = result["reason"]
        if "observation_diagnostic" in result:
            # benchmark_trial.client_summary admits only the finite observation-site/cause pairs.
            summary["observation_diagnostic"] = result["observation_diagnostic"]
    # Verify patch independently even when a real client or relay fails.
    grade = evaluate_patch(paths, name, runner.account)
    write(private / (paths.instance + "-grade.json"), grade)
    summary.update(grade=grade["status"], grade_ok=grade["status"] == "accepted",
                   patch_sha256=grade["patch_sha256"], grade_method=grade["grade_method"],
                   prior_official_run_ids=grade["prior_official_run_ids"], grading_tests_rerun=False)
    if slot.relay.returncode != 0 or diagnostic.get("outbound_post_attempts") != 0:
        summary["reason"] = "offline_relay_failed"
        return
    if not result["ok"] or not summary["grade_ok"]:
        summary["reason"] = "native_workflow_failed" if not result["ok"] else "replay_patch_mismatch"
        return
    if (result["pid"], result["started_ns"], result["finished_ns"]) != (
            summary["pid"], summary["started_ns"], summary["finished_ns"]):
        raise ValueError("mismatched native lifetime receipt")
    with (open_frozen_witness(witness_directory, paths.instance, slot.stamp) as witness_fd,
          open_shell_witness(paths.instance, enabled=reliability_v2 and not fixed_trajectory) as shell_fd):
        verified = verify_pair(paths.instance, paths.tape,
                               record_journal=paths.task / "record-relay/journal.jsonl",
                               replay_journal=paths.task / (name + "-relay/journal.jsonl"),
                               record_client=read(paths.task / "record-client.json"), replay_client=result,
                               record_hooks=paths.work / "record-client/hooks.jsonl",
                               replay_hooks=paths.work / (name + "-client/hooks.jsonl"),
                               record_grade=read(paths.work / "record-grade/result.json"), replay_grade=grade,
                               evaluation_patch_witnesses=witness_fd, reliability_v2=reliability_v2, shell_witness_fd=shell_fd,
                               followup09=followup09, fixed_trajectory=fixed_trajectory,
                               evaluation={"policy": scheduling_class(policy), "cpus": cpus, "service_cpu": slot.service_cpu})
    if (verified["ok"] is not True or verified["replay_outbound_requests"] != 0
            or slot.stamp != grade["recording_sha256"] or slot.stamp != verified["recording_sha256"]):
        raise ValueError("replay differs from frozen trajectory")
    write(private / (paths.instance + "-verification.json"), verified)
    summary.update(ok=True, replay_ok=True, recording_sha256=slot.stamp, replay_outbound_requests=0,
                   frames=verified.get("frames"), matching_patch=True, **verified_comparisons(verified))


def run_trial(runner, instances, *, trial_id, policy, workload_cpus, service_cpus, workers, directory,
              worker_profile=None, calibration_window=False, capture_patch_originals=False, qualified_patch_directory=None,
              reliability_v2=False, diagnose_reliability=False, followup09=False, followup09_diagnostics=False,
              fixed_outcomes=None, scheduler_settings=None, matched_classification=False, joint_queues=False,
              overhead=False):
    """Measure each native process from gated exec to pidfd exit, then check streams and completed diffs."""
    cpus, services = tuple(sorted(set(workload_cpus))), tuple(service_cpus)
    if (not isinstance(trial_id, str) or type(overhead) is not bool or overhead != trial_id.startswith("v2-f09-overhead-")
            or overhead and (policy != "B3" or fixed_outcomes is None or scheduler_settings or joint_queues)):
        raise ValueError("CPU profiling requires a dedicated fixed-trajectory B3 session")
    if (type(diagnose_reliability) is not bool or not isinstance(trial_id, str)
            or bool(re.fullmatch(r"v2-diagnose-mixed-high-a[1-9][0-9]?", trial_id)) != diagnose_reliability
            or diagnose_reliability and (policy != "B1" or reliability_v2 or capture_patch_originals)):
        raise ValueError("private shell capture requires a named baseline diagnosis")
    if (type(reliability_v2) is not bool or trial_id.startswith("v2-") != (reliability_v2 or diagnose_reliability)
            or reliability_v2 and capture_patch_originals):
        raise ValueError("revised reliability trials require fresh v2 names and immutable replay evidence")
    if (type(followup09) is not bool or trial_id.startswith("v2-f09-") != followup09
            or followup09 and not reliability_v2):
        raise ValueError("Follow-up 09 requires a distinct corrected offline session")
    if type(followup09_diagnostics) is not bool or trial_id.startswith("v2-f09-diag-") != followup09_diagnostics:
        raise ValueError("Follow-up 09 diagnostics require a named diagnostic session")
    if fixed_outcomes is not None and (not followup09 or qualified_patch_directory is not None):
        raise ValueError("fixed trajectories require a distinct offline evaluation without output witnesses")
    if ((scheduler_settings is not None) != trial_id.startswith("v2-f09-sens-")
            or scheduler_settings is not None and (fixed_outcomes is None or policy not in ("B2", "B3"))):
        raise ValueError("scheduler settings require a dedicated fixed-trajectory session")
    if type(matched_classification) is not bool or matched_classification != trial_id.startswith("v2-f09-sens-control-"):
        raise ValueError("matched classification requires its own assigned sessions")
    if (type(joint_queues) is not bool or joint_queues != trial_id.startswith("v2-f09-joint-")
            or joint_queues and (fixed_outcomes is None or policy != "B3" or scheduler_settings is not None)):
        raise ValueError("joint queue measurement requires a dedicated fixed-trajectory B3 replay")
    worker_profile = validate_worker_profile(worker_profile)
    if (type(capture_patch_originals) is not bool or capture_patch_originals and (
            policy != "B1" or len(cpus) != 2 or workers != 0 or qualified_patch_directory is not None
            or not QUALIFICATION_SESSION.fullmatch(trial_id))):
        raise ValueError("only pre-comparison EEVDF qualification may collect a patch witness")
    unique = tuple(instances)
    live = getattr(runner, "live", False) is True
    if live and (not trial_id.startswith("live-") or policy not in ("B1", "B3") or any((
            calibration_window, capture_patch_originals, qualified_patch_directory, reliability_v2,
            diagnose_reliability, followup09, followup09_diagnostics, fixed_outcomes))):
        raise ValueError("live trials require an independent live session")
    directory = Path(directory)
    if (type(calibration_window) is not bool or (calibration_window and (policy != "B1" or not trial_id.startswith(("cal-", "v2-heavy-cal-"))))
            or os.getuid() or os.geteuid() or runner.protocol != STABLE_HOME_PROFILE or runner.profile != NATIVE_PROFILE
            or policy not in ("B1", "B2", "B3") or not re.fullmatch(r"[A-Za-z0-9-]{1,96}", trial_id)
            or not 1 <= len(unique) <= 10 or len(set(unique)) != len(unique)
            or not cpus or not services or set(cpus) & set(services) or len(set(services)) != len(services)
            or type(workers) is not int or not 0 <= workers <= 64):
        raise ValueError("invalid native evaluation trial")
    if (directory.resolve() != directory or directory.parent.stat().st_uid != 0
            or directory.parent.stat().st_mode & 0o077):
        raise ValueError("evaluation requires a private administrator-owned trial directory")
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.stat().st_uid != 0 or directory.stat().st_mode & 0o077 or any(directory.iterdir()):
        raise ValueError("trial directory is not fresh and private")
    name = "e2e-" + trial_id
    slots = []
    relay_cpus = services[1:] or services
    for i, instance in enumerate(unique):
        stamp = None if live else frozen_reference(instance)[0]
        receipt = {"instance_id": instance, "ok": False}
        if not live:
            receipt.update(replay_ok=False, grade_ok=False)
        slots.append(Participant(runner.prepare(instance), relay_cpus[i % len(relay_cpus)], stamp, receipt))
    report = {"ok": False, "agents": [s.receipt for s in slots], "pressure": {}, "cleanup": {}}
    if worker_profile is not None:
        report["worker_profile"] = worker_profile
    if diagnose_reliability:
        report.update(diagnose_reliability=True, matplotlib_exchange6_original_verified=False)
    if reliability_v2:
        report["reliability_v2"] = True
    if followup09:
        report["followup09"] = True
    if fixed_outcomes is not None:
        report["fixed_trajectory"] = True
    if followup09_diagnostics:
        report["followup09_diagnostics"] = True
    if capture_patch_originals:
        report["capture_patch_originals"] = True
    account, duration = runner.account, min(3600, runner.args.timeout + 180)
    observer, arm, background, wake_trace = None, None, None, None
    window_data = None
    stage = "restore"
    try:
        def restore(slot):
            runner.restore(slot.paths)
            info = slot.paths.workspace.lstat()
            slot.inode = (info.st_dev, info.st_ino)
            slot.head = attest_checkout(slot.paths, account, runner.args.commits[slot.paths.instance])
            write(directory / (slot.paths.instance + "-initial-source.json"),
                  {"instance_id": slot.paths.instance, "git_head": slot.head, "clean": True, "remotes": 0,
                   "workspace_dev": slot.inode[0], "workspace_inode": slot.inode[1]})
        with ThreadPoolExecutor(max_workers=len(slots)) as pool:
            list(pool.map(restore, slots))
        stage = "scheduler_arm"
        arm_options = {"settings": scheduler_settings, "matched": matched_classification} if scheduler_settings is not None else {}
        if joint_queues:
            arm_options["joint"] = True
        if overhead:
            arm_options["overhead"] = True
        arm = SchedulerArm(policy, directory, account.pw_uid, duration, services[0], **arm_options)
        with arm, ExitStack() as resources:
            if overhead:
                from overhead_measurement import Measurement
                profile = resources.enter_context(Measurement(account.pw_uid, cpus))
            stage = "native_setup"
            for i, slot in enumerate(slots):
                prepare_slot(runner, slot, name, directory, resources, policy, cpus, arm, i,
                             capture_patch_originals, qualified_patch_directory, reliability_v2, diagnose_reliability,
                             followup09, None if fixed_outcomes is None else fixed_outcomes[slot.paths.instance])
            if followup09_diagnostics:
                from followup09.wake_trace import WakeTrace
                stage = "wake_trace"
                wake_trace = WakeTrace(directory, [slot.child.proc.pid for slot in slots], service_cpu=services[0])
                resources.enter_context(wake_trace)
            stage = "contention"
            background = BackgroundWorkers(policy, cpus, workers, account.pw_uid, account.pw_gid, duration,
                                           worker_profile=worker_profile)
            observer = TrialObserver(cpus, policy, monitor_cpu=services[0])
            if live and trial_id.startswith("live-high-"):
                observer.cpu_checkpoints = []
            with background, observer:
                for i, slot in enumerate(slots):
                    observer.add_agent(i, slot.child.proc.pid)
                    observer.add_service(f"relay-{i}", slot.relay.pid, cpus=[slot.service_cpu])
                    observer.add_service(f"measurement-{i}", slot.worker.pid, cpus=[slot.service_cpu])
                for i, pid in enumerate(background.pids):
                    observer.add_worker(i, pid)
                arm.check()
                stage = "native_execution"
                with ThreadPoolExecutor(max_workers=len(slots) + int(calibration_window)) as pool:
                    if scheduler_settings is not None:
                        before_workers = [worker_schedstat(pid) for pid in background.pids]
                    if overhead:
                        services_outside = [arm.process.pid, os.getpid(), *background.pids,
                                            *(s.relay.pid for s in slots), *(s.worker.pid for s in slots)]
                        profile.begin(slots, arm, services_outside)
                    observer.begin_interval()
                    for slot in slots:
                        slot.child.release()
                    for slot in slots:
                        slot.child.started()
                    if calibration_window:
                        from benchmark_e2e_window import WindowError, sample_window
                        window_future = pool.submit(sample_window, cpus, services[0],
                                                    [slot.child.proc.pid for slot in slots] + background.pids)
                    reap_args = {"account_cpu": True} if overhead else {}
                    list(pool.map(lambda slot: slot.child.reap(runner.args.timeout + 10, **reap_args), slots))
                    observer.end_interval()
                    if overhead:
                        report["overhead"] = profile.end(slots, arm)
                    if scheduler_settings is not None:
                        for row, pid, initial in zip(background.evidence, background.pids, before_workers):
                            final = worker_schedstat(pid)
                            row["timed_schedstat"] = {k: final[k] - v for k, v in initial.items()}
                    if calibration_window:
                        try:
                            window_data = window_future.result()
                        except WindowError as exc:
                            window_data = exc
                        except (OSError, ValueError, RuntimeError):
                            pass  # Preserve the full trial independently of its optional calibration window.
                arm.check()
            stage = "native_receipt"
            for slot in slots:
                data, _ = slot.worker.communicate(timeout=30)
                if data:
                    slot.result = json.loads(data)
            stage = "scheduler_cleanup"
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
        report["infrastructure_site"] = verification_site(error)
        (directory / "infrastructure.log").write_text(traceback.format_exc())
        report.update(reason=stage + "_failed", infrastructure_error=True)
    if arm:
        report["policy_evidence"] = arm.evidence
    if wake_trace is not None:
        report["passive_wake"] = wake_trace.report
    if observer and observer.report is not None:
        report.update(observer=observer.report, pressure=observer.report["pressure"])
    if background:
        report["background"] = background.evidence
    if live:
        # All native timing and policy contexts are closed before patch grading.
        with ThreadPoolExecutor(max_workers=len(slots)) as pool:
            list(pool.map(lambda slot: runner.collect(slot, name, directory), slots))
    for slot in slots:
        try:
            if not live:
                collect(slot, runner, name, policy, cpus, directory, qualified_patch_directory, reliability_v2, followup09,
                        fixed_trajectory=fixed_outcomes is not None)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
            (directory / (slot.paths.instance + "-verification-error.log")).write_text(traceback.format_exc())
            slot.receipt.update(reason="trajectory_verification_failed", verification_site=verification_site(exc))
        if diagnose_reliability:
            from benchmark_e2e_shell_capture import summarize_capture
            try:
                observed = summarize_capture(slot.paths, name, account.pw_uid, directory, private_write=write)
                slot.receipt["diagnostic_commands"] = observed
                if slot.paths.instance == "matplotlib__matplotlib-23987":
                    report["matplotlib_exchange6_original_verified"] = any(
                        r["action"] == 6 and r["original_verified"] for r in observed)
            except (OSError, ValueError, TypeError, KeyError, RuntimeError):
                (directory / (slot.paths.instance + "-diagnostic-error.log")).write_text(traceback.format_exc())
                slot.receipt["diagnostic_capture_error"] = True
        if slot.inode is not None:
            try:
                report["cleanup"][slot.paths.instance] = cleanup_workspace(slot.paths, slot.inode, account)
            except (OSError, subprocess.SubprocessError):
                report["cleanup"][slot.paths.instance] = False
    if not all(report["cleanup"].values()):
        report.update(reason="workspace_cleanup_failed", infrastructure_error=True)
    if not report.get("infrastructure_error") and not (observer and observer.report and observer.report["ok"]):
        report.update(reason="enrollment_or_pressure_unverified", infrastructure_error=True)
    report["ok"] = not report.get("infrastructure_error") and all(slot.receipt["ok"] for slot in slots)
    if calibration_window:
        from benchmark_e2e_window import window_receipt
        report["calibration_window"] = window_receipt(window_data, observer, report, slots, name, workers)
    return report


def worker_schedstat(pid):
    runtime, wait, slices = map(int, Path(f"/proc/{pid}/schedstat").read_text().split())
    return {"runtime_ns": runtime, "wait_ns": wait, "timeslices": slices}


if __name__ == "__main__":
    if len(sys.argv) != 4 or sys.argv[1] != "check-source":
        raise SystemExit(2)
    try:
        clean_checkout(sys.argv[2], sys.argv[3])
    except (ValueError, OSError, subprocess.SubprocessError):
        raise SystemExit(1) from None
