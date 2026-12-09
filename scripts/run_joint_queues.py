#!/usr/bin/python3
"""Run the six assigned Follow-up 12 fixed-trajectory B3 replay trials."""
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
from benchmark_e2e_policy import FROZEN, JOINT_LOADER, JOINT_SHA256, SchedulerArm
from followup09 import campaign
from followup09.run import handoff_account, log_failure, prepare_replay, save_screened
from joint_queues import checked, read_log
from run_benchmark_cohort import CODEX, SPOOL, directory, read, write
from run_benchmark_e2e import CODEX_SHA256, OUTPUT as PRIOR, digest, initial, topology

OUTPUT = Path("/var/lib/cse506-followup12")
STATE = Path("/sys/kernel/sched_ext/state")


def assignments():
    result = []
    for rep in range(1, 4):
        for load in (("low", "moderate") if rep % 2 else ("moderate", "low")):
            result.append(dict(session_id=f"v2-f09-joint-r{rep}-{load}", repetition=rep,
                               contention=load, order=len(result) + 1))
    return result


def design():
    stamp = campaign.protocol_digest()
    base = campaign.new_campaign(*campaign.load_sources(), stamp)
    base["fixed_trajectory"] = True
    spec = dict(schema=1, protocol_sha256=stamp, scheduler_commit=FROZEN, loader_sha256=JOINT_SHA256,
                sampler_patch_sha256=digest(SCRIPTS.parent / "src/followup12-joint-depths.patch"),
                codex_sha256=CODEX_SHA256, host=base["host"], assignments=assignments(),
                roster=base["design"]["compositions"]["mixed"], followup08_sha256=campaign.REVISED_SHA256,
                freeze={load: base["freeze"][load] for load in ("low", "moderate")})
    return spec, base


def receipt(item, raw, folder, base):
    valid = campaign.full_validation(base, raw, expected_loader=JOINT_SHA256)
    arm = raw.get("policy_evidence", {})
    agents, workers = raw["agents"], raw.get("background", [])
    result = dict(**item, native_valid=valid, reason=raw.get("reason"), cleanup=arm.get("cleanup_ok"),
                  enrollment=raw.get("observer", {}).get("enrollment", {}).get("ok"),
                  agents=len(agents), accepted=sum(a.get("grade") == "accepted" for a in agents),
                  outbound_requests=sum(a.get("replay_outbound_requests", 0) for a in agents),
                  loader_sha256=arm.get("loader_sha256"), workers=len(workers))
    if valid:
        checked(arm["attached"]["joint_overflow_bin"] == 16, "missing paired sampler attachment")
        checked(all(w["load_mode"] == "periodic" and (w["busy_ms"], w["period_ms"]) == (10, 40)
                    and w["started_ns"] <= min(a["started_ns"] for a in agents)
                    and w["finished_ns"] >= max(a["finished_ns"] for a in agents) for w in workers),
                "worker profile or coverage differs from the frozen moderate setting")
        result["queue"] = read_log(folder / "scheduler.jsonl", arm, raw["workload_cpus"][0])
    return result


def run(uid):
    account = handoff_account(uid)
    os.umask(0o077)
    spec, base = design()
    output = directory(OUTPUT, 0, 0, 0o711)
    private = directory(output / "private", 0, 0, 0o700)
    trials = directory(output / "trials", 0, 0, 0o755)
    with ExitStack() as stack:
        for path in (private / "campaign.lock", PRIOR / "private/campaign.lock", SPOOL / "batch.lock"):
            lock = stack.enter_context(path.open("a"))
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        frozen = output / "design.json"
        if frozen.exists():
            checked(read(frozen) == spec, "frozen experiment configuration changed")
        else:
            save_screened(frozen, spec)
        host, roster = spec["host"], spec["roster"]
        checked(topology() == host and initial(host)["design"]["pool"] == base["design"]["pool"],
                "frozen host or roster pool changed")
        checked(digest(CODEX) == CODEX_SHA256 and digest(JOINT_LOADER) == JOINT_SHA256,
                "client or sampler executable differs")
        checked(STATE.read_text().strip() == "disabled", "another scheduler is active")
        os.sched_setaffinity(0, host["service_cpus"])
        if not (output / "smoke.json").exists():
            from time import time_ns
            with SchedulerArm("B3", private / f"attach-{time_ns()}", uid, 20, host["service_cpus"][0], joint=True) as arm:
                arm.check()
            checked(arm.evidence["cleanup_ok"], "joint sampler did not detach")
            save_screened(output / "smoke.json", dict(attached=True, detached=True, loader_sha256=JOINT_SHA256))
        runner = None
        complete = []
        def progress(state, active=None):
            data = dict(state=state, completed=complete, active=active, planned=len(spec["assignments"]))
            save_screened(output / "status.json", data)
            print(json.dumps(data), flush=True)
        for item in spec["assignments"]:
            tag = item["session_id"]
            intent, raw_file = private / (tag + "-intent.json"), private / (tag + ".json")
            receipt_file = trials / (tag + ".json")
            folder = private / tag
            if not receipt_file.exists():
                if raw_file.exists():
                    raw = read(raw_file)
                else:
                    checked(not intent.exists(), "trial was interrupted before its native receipt")
                    checked(campaign.protocol_digest() == spec["protocol_sha256"], "runtime changed before trial")
                    if runner is None:
                        runner, _, outcomes = prepare_replay(account, roster)
                    load = spec["freeze"][item["contention"]]
                    assignment = dict(**item, trial_id=tag, policy="B3", composition="mixed", stage="trials",
                                      assigned_ids=roster, workload_cpus=load["workload_cpus"], workers=load["workers"])
                    write(intent, assignment)
                    progress("running", tag)
                    raw = run_trial(runner, roster, trial_id=tag, policy="B3", workload_cpus=load["workload_cpus"],
                                    service_cpus=host["service_cpus"], workers=load["workers"],
                                    worker_profile=load.get("worker_profile"), directory=folder,
                                    reliability_v2=True, followup09=True, fixed_outcomes=outcomes, joint_queues=True)
                    raw.update(assignment)
                    write(raw_file, raw)
                try:
                    record = receipt(item, raw, folder, base)
                except Exception as exc:
                    save_screened(output / "export-error.json", log_failure(private, "export", exc))
                    progress("export_failed", tag)
                    raise
                save_screened(receipt_file, record)
            record = read(receipt_file)
            checked(STATE.read_text().strip() == "disabled", "scheduler did not detach")
            if not record["native_valid"]:
                progress("invalid_trial", tag)
                return 2
            complete.append(tag)
        progress("completed")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--plan", action="store_true")
    actions.add_argument("--run", action="store_true")
    parser.add_argument("--uid", type=int, default=1000)
    args = parser.parse_args()
    if args.plan:
        print(json.dumps(design()[0], indent=2))
    else:
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
        raise SystemExit(run(args.uid))

