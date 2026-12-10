#!/usr/bin/python3
"""Run one fresh original-B3 offline demonstration under the authenticated host controller."""
import time
ENTRY_NS = time.monotonic_ns()

import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
import fcntl
import os
from pathlib import Path
import re
import secrets
import sys
import traceback

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parents[1] / "scripts"
sys.path[:0] = [str(HERE), str(SCRIPTS)]

from benchmark_e2e_native import VERIFIER_MODULES
from benchmark_e2e_policy import DEFAULT_LOADER, FROZEN, LOADER_DIGESTS, verify_attachment
from followup09 import campaign
from followup09.run import handoff_account, prepare_replay, save_screened
from run_benchmark_cohort import CODEX, SPOOL, directory, write
from run_benchmark_e2e import CODEX_SHA256, OUTPUT as PRIOR, digest, initial, topology
from run_real_demo import state

OUTPUT = Path("/var/lib/cse506-followup14")
PROTOCOL = "1c99ed4a7f3b6a5aae91ee0559a442c72da946a710df2685c530cf5e9484d69d"
WORK = [2, 4]
SERVICE = [0, 6, 8, 10]
LOAD = {"period_ms": 40, "busy_ms": 10}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def integer(value):
    return value if type(value) is int and value >= 0 else None


def screen_agents(raw, roster):
    by_task = {a.get("instance_id"): a for a in raw.get("agents", [])}
    rows = []
    for index, task in enumerate(roster, 1):
        a = by_task.get(task, {})
        relay = a.get("relay", {})
        start, end = integer(a.get("started_ns")), integer(a.get("finished_ns"))
        duration = (end - start) / 1e9 if start and end and end > start else None
        verified = (a.get("ok") is True and a.get("replay_ok") is True and a.get("fixed_trajectory") is True
                    and relay.get("journal_status") == "complete" and relay.get("divergence_count") == 0)
        outbound = integer(a.get("replay_outbound_requests"))
        if not verified or outbound != integer(relay.get("outbound_post_attempts")):
            outbound = None
        grade = a.get("grade")
        patch = ("accepted" if grade == "accepted" and a.get("grade_ok") is True
                 else "unverified" if grade == "not_verified" else "rejected" if grade == "rejected" else "unavailable")
        rows.append(dict(id=f"A{index}", task=task, pid=integer(a.get("pid")), started_ns=start,
                         finished_ns=end, duration_s=duration, replay_verified=verified, patch=patch,
                         outbound_requests=outbound, model_requests=integer(a.get("model_requests")) if verified else None,
                         shell_exits=integer(a.get("matching_exit_codes")) if verified else None,
                         patch_actions=integer(a.get("matching_patch_actions")) if verified else None))
    return rows


def validate_trial(raw, base, loader_hash):
    try:
        if loader_hash not in LOADER_DIGESTS or not campaign.full_validation(base, raw, expected_loader=loader_hash):
            return False
        arm = raw["policy_evidence"]
        verify_attachment(arm["attached"], "refined")
        cls = arm["wake_classifier_summary"]
        start = min(a["started_ns"] for a in raw["agents"])
        end = max(a["finished_ns"] for a in raw["agents"])
        return (arm["source_commit"] == FROZEN and arm["loader_returncode"] == 0 and arm["detached"]["normal"]
                and raw["assigned_ids"] == base["design"]["compositions"]["mixed"] and raw["contention"] == "moderate"
                and raw["workload_cpus"] == WORK and raw["worker_profile"] == LOAD
                and raw["workers"] == len(raw["background"]) == len({w["pid"] for w in raw["background"]}) == 4
                and raw["pressure"]["busy_fraction"] > 0 and raw["pressure"]["sampled_excess_runnable_per_cpu"] > 0
                and arm["policy_accounting"]["policy_admissions"] > 0
                and min(cls[k] for k in ("tcp_stacks", "exit_pipe_stacks", "tcp_candidates", "exit_pipe_candidates")) > 0
                and cls["update_failures"] == 0 and all(w["load_mode"] == "periodic" and
                    (w["busy_ms"], w["period_ms"]) == (10, 40) and w["started_ns"] <= start < end <= w["finished_ns"]
                    for w in raw["background"]))
    except (KeyError, IndexError, TypeError, ValueError, RuntimeError):
        return False


def durations(rows, phases, ended_ns, verification_ns, process_cleanup_ns, start_ns):
    if not rows or any(row["duration_s"] is None for row in rows) or phases.first_collect_ns is None:
        return {"total_s": (ended_ns - start_ns) / 1e9}
    first = min(row["started_ns"] for row in rows)
    last = max(row["finished_ns"] for row in rows)
    # Native receipt gathering, orderly worker/relay shutdown and scheduler
    # detach occur between the final native exit and the first patch grade.
    cleanup = (phases.first_collect_ns - last) + phases.cleanup_ns + process_cleanup_ns
    verification = phases.verify_ns + verification_ns
    parts = dict(initialization=first-start_ns, workload=last-first, verification=verification, cleanup=cleanup)
    other = ended_ns - start_ns - sum(parts.values())
    require(min(*parts.values(), other) >= 0, "overlapping demo timing boundaries")
    return {**{key + "_s": ns / 1e9 for key, ns in parts.items()},
            "other_controller_s": other / 1e9, "total_s": (ended_ns - start_ns) / 1e9}


def publish_lines(out, result):
    for row in result.get("agents", []):
        elapsed = "unavailable" if row["duration_s"] is None else f"{row['duration_s']:.2f}s"
        replay = "verified" if row["replay_verified"] else "unverified"
        out.say(f"{row['id']} native time={elapsed}  replay={replay}  patch={row['patch']}")
    if result.get("replay_verified"):
        out.say(f"Replay verified for five agents: {result['model_requests']} recorded requests, "
                f"{result['shell_exits']} shell exits, {result['patch_actions']} patch actions; "
                f"outbound requests={result['outbound_requests']}.")
    else:
        out.say("Replay verification incomplete. Aggregate outbound count unavailable.")
    counters = result.get("monitor", {}).get("counters", {})
    if counters.get("reconciled") is True:
        out.say(f"Reconciled kernel totals: RESPONSE_READY {counters['response_ready']}  "
                f"REQUEST_READY {counters['request_ready']}  normal {counters['normal_admissions']}  "
                f"preferred {counters['preferred_admissions']}.")
    if result.get("scheduler_detached"):
        cleanup = result.get("process_cleanup", {})
        out.say("Scheduler detached; sched_ext=disabled. " + (
            "All tracked agent, worker and service processes exited." if cleanup.get("ok") else "Process cleanup unverified."))
    else:
        out.say("Scheduler detachment unverified for this run.")
    t = result["timings"]
    if "workload_s" in t:
        out.say(f"Five-agent makespan={t['workload_s']:.2f}s  initialization={t['initialization_s']:.2f}s  "
                f"verification={t['verification_s']:.2f}s  cleanup={t['cleanup_s']:.2f}s  total={t['total_s']:.2f}s")
    site = f" ({result['failure_site']})" if result.get("failure_site") else ""
    out.say("Demo verified." if result["ok"] else f"Demo {result['status']}; check={result['stage']}{site}.")


def execute(account, tag, private, out, result):
    from monitor import LiveMonitor
    from phases import TrialPhases

    start_ns = ENTRY_NS
    trial = private / "trial"
    trial.mkdir(mode=0o700)
    result["stage"] = "frozen_inputs"
    require(campaign.protocol_digest() == PROTOCOL, "frozen replay protocol differs")
    base = campaign.new_campaign(*campaign.load_sources(), PROTOCOL)
    base["fixed_trajectory"] = True
    host, roster, load = base["host"], base["design"]["compositions"]["mixed"], base["freeze"]["moderate"]
    require(result["host"] == host and host["workload_cpus"] == WORK and host["service_cpus"] == SERVICE
            and initial(host)["design"]["pool"] == base["design"]["pool"], "host placement or roster differs")
    require(load["workers"] == 4 and load["worker_profile"] == LOAD and load["workload_cpus"] == WORK,
            "invalid frozen setting")
    loader_hash = digest(DEFAULT_LOADER)
    require(loader_hash in LOADER_DIGESTS and digest(CODEX) == CODEX_SHA256, "wrong demo executable")
    before = state()
    require(before["state"] == "disabled" and before["root/ops"] is None, "another scheduler is attached")
    result.update(loader_sha256=loader_hash, scheduler_source=FROZEN, protocol_sha256=PROTOCOL,
                  codex_sha256=CODEX_SHA256, roster=roster, settings=dict(policy="B3", response_budget=4,
                  slice_ms=2, readiness=["response", "request"], workers=4, worker_profile=LOAD,
                  workload_cpus=WORK, service_cpus=SERVICE, offline=True))
    result["stage"] = "replay_setup"
    runner, paths, outcomes = prepare_replay(account, roster)
    require(not getattr(runner, "live", False), "unexpected network workload")
    monitor = LiveMonitor(trial, roster, {k: v.work / "active-client" for k, v in paths.items()},
                          account.pw_uid, SERVICE, out.emit, start_ns=start_ns)
    phases = TrialPhases(monitor, out)
    raw = {}
    process_cleanup_ns = verification_ns = 0
    try:
        monitor.start()
        result["stage"] = "native_trial"
        with phases:
            try:
                raw = phases.run_trial(runner, roster, trial_id=tag, policy="B3", workload_cpus=WORK, service_cpus=SERVICE,
                                       workers=4, worker_profile=LOAD, directory=trial, reliability_v2=True,
                                       followup09=True, fixed_outcomes=outcomes)
            finally:
                cleanup_begin = time.monotonic_ns()
        process_cleanup_ns = time.monotonic_ns() - cleanup_begin
        raw.update(trial_id=tag, assigned_ids=roster, policy="B3", stage="trials", composition="mixed",
                   contention="moderate", workload_cpus=WORK, workers=4)
        write(private / "native.json", raw)
        result["stage"] = "replay_validation"
        verify_begin = time.monotonic_ns()
        result["agents"] = screen_agents(raw, roster)
        result["replay_verified"] = validate_trial(raw, base, loader_hash) and all(
            a["replay_verified"] and a["patch"] == "accepted" and a["outbound_requests"] == 0
            and all(a[k] is not None for k in ("pid", "duration_s", "model_requests", "shell_exits", "patch_actions"))
            for a in result["agents"])
        if result["replay_verified"]:
            for field in ("model_requests", "shell_exits", "patch_actions", "outbound_requests"):
                result[field] = sum(row[field] for row in result["agents"])
        if phases.interrupted:
            result["status"] = "interrupted"
            return
        if not result["replay_verified"]:
            site = raw.get("infrastructure_site") or next((a["verification_site"] for a in raw["agents"]
                                                          if a.get("verification_site")), {})
            if site.get("module") in VERIFIER_MODULES and integer(site.get("line")):
                result["failure_site"] = f"{site['module']}:{site['line']}"
            return
        result["stage"] = "live_monitor"
        result["monitor"] = monitor.finish(raw)
        result["stage"] = "cleanup"
        require(result["monitor"]["ok"] and result["monitor"]["counters"]["reconciled"], "unverified monitor")
        require(phases.cleanup["ok"] and not phases.cleanup["adopted_terminated"] and phases.cleanup["tracked"] ==
                {"loader": 1, "relay": 5, "measurement": 5, "agent": 5, "worker": 4}, "processes not fully accounted")
        result["stage"] = "complete"
        result["ok"] = True
        result["status"] = "passed"
    finally:
        if "verify_begin" in locals():
            verification_ns = time.monotonic_ns() - verify_begin
        monitor.close()
        if isinstance(monitor.error, str) and re.fullmatch(r"(monitor|scheduler_feed)(:[0-9]+)?", monitor.error):
            result["failure_site"] = monitor.error
        if hasattr(phases, "cleanup"):
            result["process_cleanup"] = phases.cleanup
        after = state()
        result["scheduler_detached"] = (raw.get("policy_evidence", {}).get("cleanup_ok") is True
                                        and after["state"] == "disabled" and after["root/ops"] is None)
        result["host_state_after"] = {"state": "disabled" if after["state"] == "disabled" else "active",
                                      "ops_cleared": after["root/ops"] is None}
        result["timings"] = durations(result.get("agents", []), phases, time.monotonic_ns(),
                                      verification_ns, process_cleanup_ns, start_ns)
        if result["ok"] and not result["scheduler_detached"]:
            result.update(ok=False, status="failed", stage="detach")


def run(uid):
    from output import ScreenedOutput
    account = handoff_account(uid)
    os.umask(0o077)
    host = topology()
    os.sched_setscheduler(0, os.SCHED_OTHER, os.sched_param(0))
    os.sched_setaffinity(0, SERVICE)
    root = directory(OUTPUT, 0, 0, 0o711)
    protected = directory(root / "private", 0, 0, 0o700)
    runs = directory(root / "runs", 0, 0, 0o755)
    tag = "v2-f09-video-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(4)
    with ExitStack() as stack:
        for name in (protected / "demo.lock", PRIOR / "private/campaign.lock", SPOOL / "batch.lock"):
            lock = stack.enter_context(name.open("a"))
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        public = runs / tag
        private = protected / tag
        private.mkdir(mode=0o700)
        public.mkdir(mode=0o700)
        public.chmod(0o755)
        result = dict(schema=1, session_id=tag, ok=False, status="failed", stage="initialization",
                      replay_verified=False, host=host)
        with ScreenedOutput(public / "terminal.txt", start_ns=ENTRY_NS) as out:
            out.say("Starting fresh five-agent offline replay. Checking frozen inputs.")
            try:
                execute(account, tag, private, out, result)
            except (Exception, KeyboardInterrupt) as exc:
                (private / "failure.log").write_text(traceback.format_exc())
                if "failure_site" not in result:
                    for frame, line in traceback.walk_tb(exc.__traceback__):
                        file = Path(frame.f_code.co_filename)
                        if file.parent == HERE and file.stem in ("run", "phases", "monitor", "scheduler_feed"):
                            result["failure_site"] = f"{file.stem}:{line}"
                result.update(ok=False, status="interrupted" if isinstance(exc, KeyboardInterrupt) else "failed")
            result.setdefault("timings", {"total_s": (time.monotonic_ns() - ENTRY_NS) / 1e9})
            publish_lines(out, result)
        result["through_transcript_close_s"] = (time.monotonic_ns() - ENTRY_NS) / 1e9
        save_screened(public / "summary.json", result)
        save_screened(root / "latest.json", {"session_id": tag, "ok": result["ok"]})
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", required=True)
    parser.add_argument("--uid", type=int, required=True)
    options = parser.parse_args()
    try:
        raise SystemExit(run(options.uid))
    except BlockingIOError:
        print("Demo unavailable: another evaluation holds the host lock.", file=sys.stderr)
    except (ValueError, OSError, RuntimeError):
        print("Demo unavailable: authenticated host setup failed before publication.", file=sys.stderr)
    raise SystemExit(2)
