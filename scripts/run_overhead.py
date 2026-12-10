#!/usr/bin/python3
"""Run the three fixed moderate-contention B3 overhead measurements on the evaluation host."""
import argparse
from contextlib import ExitStack
import fcntl
import json
import os
from pathlib import Path
import signal
import sys

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
from benchmark_e2e_native import run_trial
from benchmark_e2e_policy import OVERHEAD_LOADER, OVERHEAD_SHA256
from build_sensitivity_control import SOURCE
from followup09 import campaign
from followup09.run import handoff_account, log_failure, prepare_replay, save_screened
from overhead_measurement import STATS_SETTING, check
from run_benchmark_cohort import CODEX, SPOOL, directory, read, write
from run_benchmark_e2e import CODEX_SHA256, OUTPUT as PRIOR, digest, initial, topology

OUTPUT = Path("/var/lib/cse506-followup13")
STATE = Path("/sys/kernel/sched_ext/state")


def design():
    stamp = campaign.protocol_digest()
    base = campaign.new_campaign(*campaign.load_sources(), stamp)
    base["fixed_trajectory"] = True
    return dict(schema=1, protocol_sha256=stamp, source_commit=SOURCE, loader_sha256=OVERHEAD_SHA256,
                patch_sha256=digest(SCRIPTS.parent / "src/followup13-overhead.patch"), codex_sha256=CODEX_SHA256,
                host=base["host"], roster=base["design"]["compositions"]["mixed"], freeze=base["freeze"]["moderate"],
                journal_sha256=campaign.REVISED_SHA256, repetitions=3, policy="B3", response_budget=4, slice_ms=2), base


def sanitize(raw, base, setting_before):
    valid = campaign.full_validation(base, raw, expected_loader=OVERHEAD_SHA256)
    arm = raw.get("policy_evidence", {})
    result = dict(session_id=raw["trial_id"], native_valid=bool(valid), reason=raw.get("reason"),
                  site=raw.get("infrastructure_site"), clean_detach=arm.get("cleanup_ok") is True)
    if not valid:
        return result
    agents, workers = raw["agents"], raw["background"]
    start, end = min(a["started_ns"] for a in agents), max(a["finished_ns"] for a in agents)
    check(len(workers) == 4 and all(w["load_mode"] == "periodic" and (w["busy_ms"], w["period_ms"]) == (10, 40)
          and w["started_ns"] <= start <= end <= w["finished_ns"] for w in workers), "moderate worker coverage differs")
    measure = raw["overhead"]
    first, last = measure["snapshots"]
    check(measure["snapshots"] == arm["overhead_snapshots"] and first["monotonic_ns"] <= start < end <= last["monotonic_ns"],
          "profile snapshots do not bracket the native clocks")
    check(arm["attached"]["queue_depths"] is False and arm["attached"]["overhead_profile"] is True,
          "diagnostic queue sampler enabled")
    cls = arm["wake_classifier_summary"]
    check(min(cls[k] for k in ("tcp_stacks", "exit_pipe_stacks", "tcp_candidates", "exit_pipe_candidates")) > 0
          and cls["update_failures"] == 0, "functional stack classifier failed")
    check(last["response_admits"] > first["response_admits"] and last["request_admits"] > first["request_admits"]
          and last["response_admits"] + last["request_admits"] <= arm["policy_accounting"]["policy_admissions"],
          "missing functional phase admissions")
    check(int(STATS_SETTING.read_text()) == setting_before and STATE.read_text().strip() == "disabled",
          "host settings did not return to original state")
    pressure = raw["pressure"]
    check(pressure["busy_fraction"] > 0 and pressure["sampled_excess_runnable_per_cpu"] > 0,
          "missing observed CPU contention")
    result.update(makespan_ns=end-start, start_ns=start, end_ns=end, workload_cpus=raw["workload_cpus"],
                  workers=[{k: w[k] for k in ("load_mode", "period_ms", "busy_ms", "cpu_ns", "stopped_by_driver")}
                           for w in workers], pressure={k: pressure[k] for k in ("busy_fraction", "mean_waiting_per_cpu",
                           "mean_runqueue_delay_ns", "sampled_excess_runnable_per_cpu")}, measurement=measure,
                  accounting=arm["policy_accounting"], classifier=cls, host_stats_restored=True,
                  agents=[{k: a[k] for k in ("instance_id", "ok", "grade", "matching_patch", "matching_exit_codes",
                          "matching_patch_actions", "replay_outbound_requests", "model_requests", "affinity", "policy",
                          "started_ns", "finished_ns")} for a in agents], enrollment=raw["observer"]["enrollment"]["ok"])
    return result


def run(uid):
    account = handoff_account(uid)
    os.umask(0o077)
    spec, base = design()
    output = directory(OUTPUT, 0, 0, 0o711)
    trials = directory(output / "trials", 0, 0, 0o755)
    private = directory(output / "private", 0, 0, 0o700)
    host, load, roster = spec["host"], spec["freeze"], spec["roster"]
    with ExitStack() as stack:
        for path in (private / "campaign.lock", PRIOR / "private/campaign.lock", SPOOL / "batch.lock"):
            lock = stack.enter_context(path.open("a"))
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        check(topology() == host and initial(host)["design"]["pool"] == base["design"]["pool"], "host topology changed")
        check(digest(OVERHEAD_LOADER) == OVERHEAD_SHA256 and digest(CODEX) == CODEX_SHA256, "wrong executable")
        check(STATE.read_text().strip() == "disabled", "another scheduler is active")
        os.sched_setaffinity(0, host["service_cpus"])
        previous = int(STATS_SETTING.read_text())
        frozen = output / "design.json"
        if frozen.exists() and read(frozen) != spec:
            check(not any(read(p)["native_valid"] for p in trials.glob("*.json")),
                  "cannot combine valid trials from different protocols")
            prior = read(frozen)
            save_screened(output / ("superseded-" + prior["protocol_sha256"] + ".json"), prior)
        if not frozen.exists() or read(frozen) != spec:
            save_screened(frozen, spec)
        runner = None
        completed = []
        def progress(state, active=None):
            status = dict(state=state, completed=completed, active=active, planned=spec["repetitions"])
            save_screened(output / "status.json", status)
            print(json.dumps(status), flush=True)
        for rep in range(1, spec["repetitions"] + 1):
            for attempt in range(1, 4):
                tag = f"v2-f09-overhead-r{rep}-a{attempt}"
                public = trials / (tag + ".json")
                if public.exists():
                    if read(public)["native_valid"]:
                        completed.append(tag)
                        break
                    continue
                raw_file, folder = private / (tag + ".json"), private / tag
                if not raw_file.exists() and folder.exists():
                    save_screened(public, dict(session_id=tag, native_valid=False, reason="interrupted"))
                    continue
                if not raw_file.exists():
                    if runner is None:
                        runner, _, outcomes = prepare_replay(account, roster)
                    check(campaign.protocol_digest() == spec["protocol_sha256"], "runtime changed during measurement")
                    progress("running", tag)
                    raw = run_trial(runner, roster, trial_id=tag, policy="B3", workload_cpus=load["workload_cpus"],
                                    service_cpus=host["service_cpus"], workers=load["workers"],
                                    worker_profile=load["worker_profile"], directory=folder, reliability_v2=True,
                                    followup09=True, fixed_outcomes=outcomes, overhead=True)
                    raw.update(trial_id=tag, assigned_ids=roster, policy="B3", stage="trials", composition="mixed",
                               contention="moderate", workload_cpus=load["workload_cpus"], workers=load["workers"])
                    write(raw_file, raw)
                raw = read(raw_file)
                try:
                    result = sanitize(raw, base, previous)
                except Exception as exc:
                    result = dict(session_id=tag, native_valid=False, reason="export_failed",
                                  detail=log_failure(private, tag, exc))
                save_screened(public, result)
                if not result["native_valid"]:
                    progress("invalid_trial", tag)
                    print(json.dumps(result), flush=True)
                    return 2
                completed.append(tag)
                break
            else:
                progress("attempts_exhausted")
                return 2
        progress("completed")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--run", action="store_true")
    actions.add_argument("--plan", action="store_true")
    parser.add_argument("--uid", type=int, default=1000)
    args = parser.parse_args()
    if args.plan:
        print(json.dumps(design()[0], indent=2))
    else:
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
        raise SystemExit(run(args.uid))
