#!/usr/bin/python3
"""Run the frozen Follow-up 11 offline scheduler experiment on the prepared host."""
import argparse
from contextlib import ExitStack
from dataclasses import asdict
import fcntl
import json
import os
from pathlib import Path
import random
import signal
import sys

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
from benchmark_e2e_native import run_trial
from benchmark_e2e_policy import SENSITIVITY_LOADER, SENSITIVITY_SHA256, SchedulerArm, SchedulerSettings
from followup09 import campaign
from followup09.run import handoff_account, log_failure, prepare_replay, save_screened
from followup09.archive import extract_trial, write_artifact
from run_benchmark_cohort import CODEX, SPOOL, directory, read, write
from run_benchmark_e2e import CODEX_SHA256, OUTPUT as PRIOR, digest, initial, topology

OUTPUT = Path("/var/lib/cse506-followup11")
SEED = 50611


def assignments():
    cells = []
    for load in ("moderate", "high"):
        cells.extend((load, mechanism, 4, 2) for mechanism in ("neither", "response", "request", "both"))
        cells.extend((load, "both", budget, 2) for budget in (1, 8))
        if load == "high":
            cells.extend((load, mechanism, 4, ms) for ms in (1, 4) for mechanism in ("neither", "both"))
    rng = random.Random(SEED)
    order = []
    for rep in range(1, 4):
        block = cells.copy()
        rng.shuffle(block)
        for load, mechanism, budget, ms in block:
            tag = f"v2-f09-sens-r{rep}-{load}-{mechanism}-b{budget}-s{ms}"
            order.append(dict(session_id=tag, trial_id=tag, repetition=rep, order=len(order) + 1,
                              contention=load, composition="mixed", stage="sensitivity",
                              policy="B2" if mechanism == "neither" else "B3",
                              settings=asdict(SchedulerSettings(mechanism, budget, ms))))
    return order


def design():
    stamp = campaign.protocol_digest()
    baseline = campaign.new_campaign(*campaign.load_sources(), stamp)
    baseline["fixed_trajectory"] = True
    frozen = dict(seed=SEED, protocol_sha256=stamp, loader_sha256=SENSITIVITY_SHA256, codex_sha256=CODEX_SHA256,
                  freeze={k: baseline["freeze"][k] for k in ("moderate", "high")}, host=baseline["host"],
                  roster=baseline["design"]["compositions"]["mixed"], assignments=assignments(),
                  heavy_sha256=campaign.HEAVY_SHA256, revised_sha256=campaign.REVISED_SHA256)
    return frozen, baseline


def export(row, destination, baseline, events):
    archive = extract_trial(row, destination, contention=row["contention"], origin="followup11")
    archive.update(settings=row["settings"], repetition=row["repetition"])
    target = events / (row["session_id"] + ".json.gz")
    checksum = write_artifact(target, archive, compressed=True)
    agents = [{k: a[k] for k in ("instance_id", "started_ns", "finished_ns", "ok", "grade", "timed_out",
                                  "matching_exit_codes", "matching_patch_actions", "replay_outbound_requests",
                                  "model_requests", "tool_calls", "matching_action_statuses", "matching_patch",
                                  "fixed_record_tool_cpu_ns", "fixed_replay_tool_cpu_ns", "reason") if k in a}
              for a in row.get("agents", [])]
    arm = row.get("policy_evidence", {})
    return dict(native_valid=campaign.full_validation(baseline, row, expected_loader=SENSITIVITY_SHA256),
                agents=agents, reason=row.get("reason"), infrastructure_error=row.get("infrastructure_error", False),
                attachment=arm.get("attached"), loader_sha256=arm.get("loader_sha256"),
                accounting=arm.get("policy_accounting"), stats=arm.get("final_stats"), cleanup=arm.get("cleanup_ok"),
                observer_ok=row.get("observer", {}).get("ok"), pressure=row.get("pressure"),
                workers=[{k: w[k] for k in ("cpu_ns", "iterations", "load_mode", "timed_schedstat", "stopped_by_driver",
                                             "started_ns", "finished_ns") if k in w} for w in row.get("background", [])],
                events_sha256=checksum)


def run(uid, *, export_only=False):
    account = handoff_account(uid)
    os.umask(0o077)
    spec, baseline = design()
    host, roster = spec["host"], spec["roster"]
    output = directory(OUTPUT, 0, 0, 0o711)
    private = directory(output / "private", 0, 0, 0o700)
    events = directory(output / "events", 0, 0, 0o755)
    receipts = directory(output / "trials", 0, 0, 0o755)
    with ExitStack() as stack:
        for path in (private / "campaign.lock", PRIOR / "private/campaign.lock", SPOOL / "batch.lock"):
            lock = stack.enter_context(path.open("a"))
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        frozen = output / "design.json"
        if frozen.exists() and read(frozen) != spec:
            raise ValueError("acquisition sources or frozen assignment changed")
        if not frozen.exists():
            save_screened(frozen, spec)
        if topology() != host or initial(host)["design"]["pool"] != baseline["design"]["pool"]:
            raise ValueError("host configuration or frozen pool differs")
        if digest(CODEX) != CODEX_SHA256 or digest(SENSITIVITY_LOADER) != SENSITIVITY_SHA256:
            raise ValueError("pinned scheduler or client differs")
        if Path("/sys/kernel/sched_ext/state").read_text().strip() != "disabled":
            raise ValueError("another scheduler is active")
        os.sched_setaffinity(0, host["service_cpus"])
        if not export_only and not (output / "smoke.json").exists():
            smoke = private / "attach-smoke"
            smoke.mkdir(exist_ok=True)
            for i, settings in enumerate((SchedulerSettings("neither", 4, 2), SchedulerSettings("both", 8, 1))):
                arm = SchedulerArm("B2" if i == 0 else "B3", smoke / f"{i}-{os.getpid()}", uid, 20,
                                   host["service_cpus"][0], settings=settings)
                with arm:
                    arm.check()
                if not arm.evidence["cleanup_ok"]:
                    raise RuntimeError("scheduler did not detach after the configuration smoke test")
            save_screened(output / "smoke.json", dict(attachments=2, detached=True, loader_sha256=SENSITIVITY_SHA256))
        runner = None
        summaries = []
        def progress(state, active=None):
            data = dict(state=state, active=active, trials=summaries, planned=len(spec["assignments"]),
                        protocol_sha256=spec["protocol_sha256"])
            save_screened(output / "status.json", data)
            print(json.dumps(dict(state=state, completed=len(summaries), active=active)), flush=True)
        for item in spec["assignments"]:
            tag = item["session_id"]
            intent = private / (tag + "-intent.json")
            raw = private / (tag + ".json")
            receipt = receipts / (tag + ".json")
            setting = spec["freeze"][item["contention"]]
            assignment = dict(item, assigned_ids=roster, workload_cpus=setting["workload_cpus"],
                              workers=setting["workers"], sensitivity=True)
            already = receipt.exists()
            if already and not export_only:
                result = read(receipt)
            else:
                if raw.exists():
                    row = read(raw)
                elif export_only:
                    break
                elif intent.exists():
                    row = dict(assignment, ok=False, agents=[], reason="interrupted_before_native_receipt")
                    write(raw, row)
                else:
                    if campaign.protocol_digest() != spec["protocol_sha256"]:
                        raise ValueError("runtime changed during acquisition")
                    if runner is None:
                        runner, _, outcomes = prepare_replay(account, roster)
                    write(intent, assignment)
                    progress("running", tag)
                    row = run_trial(runner, roster, trial_id=tag, policy=item["policy"],
                                    workload_cpus=setting["workload_cpus"], service_cpus=host["service_cpus"],
                                    workers=setting["workers"], worker_profile=setting.get("worker_profile"),
                                    directory=private / tag, reliability_v2=True, followup09=True,
                                    fixed_outcomes=outcomes, scheduler_settings=SchedulerSettings(**item["settings"]))
                    row.update(assignment)
                    write(raw, row)
                try:
                    result = export(row, private / tag, baseline, events)
                except Exception as exc:
                    result = dict(native_valid=campaign.full_validation(baseline, row, expected_loader=SENSITIVITY_SHA256),
                                  reason=row.get("reason"), export_error=log_failure(private, "export", exc))
                result.update(item)
                save_screened(receipt, result)
            summaries.append({k: result.get(k) for k in ("order", "session_id", "native_valid", "reason",
                                                          "events_sha256", "export_error")})
            if not already and not export_only:
                progress("measured")
                if result.get("infrastructure_error") or Path("/sys/kernel/sched_ext/state").read_text().strip() != "disabled":
                    progress("stopped_after_infrastructure_error")
                    return 2
        complete = len(summaries) == len(spec["assignments"])
        progress("completed" if complete else "partial")
        return 0 if complete else 2


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group(required=True)
    for name in ("plan", "run", "export"):
        actions.add_argument("--" + name, action="store_true")
    parser.add_argument("--uid", type=int, default=1000)
    opts = parser.parse_args()
    if opts.plan:
        print(json.dumps(design()[0], indent=2))
    else:
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
        raise SystemExit(run(opts.uid, export_only=opts.export))
