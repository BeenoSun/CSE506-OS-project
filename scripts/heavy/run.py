#!/usr/bin/python3
"""Characterize heavy CPU contention under EEVDF, then run the offline policy matrix."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import pwd
import re
import signal
import sys
import time
import traceback
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
sys.path[:0] = [str(HERE), str(SCRIPTS)]

import benchmark_e2e_heavy as heavy
from benchmark_e2e_heavy_design import load_revised
from benchmark_e2e_native import EvaluationRunner, run_trial
from benchmark_e2e_witness import freeze_witnesses
from benchmark_grader import candidate_inventory
from benchmark_protocol import NATIVE_PROFILE, STABLE_HOME_PROFILE, STABLE_NATIVE_HOME_LAYOUT
from run_benchmark_cohort import CODEX, SPOOL, directory, read, write
from run_benchmark_e2e import CODEX_SHA256, OUTPUT, digest, initial, topology


PUBLISHED_PROTOCOL_SHA256 = "2a89a448a5764f4e0b4c34dddec75dab5b625074169adb9ca2389dc012220406"


def prepare_native(account, source, host, private, stamp):
    inventory = candidate_inventory(40)["candidates"]
    args = SimpleNamespace(profile=NATIVE_PROFILE, protocol=STABLE_HOME_PROFILE,
                           native_home_layout=STABLE_NATIVE_HOME_LAYOUT, prepare_state=None,
                           inventory=inventory, max_requests=64, timeout=360,
                           commits={row["instance_id"]: row["base_commit"] for row in inventory})
    runner = EvaluationRunner(args, account, SPOOL)
    for instance in sorted({i for roster in source["design"]["compositions"].values() for i in roster}):
        paths = runner.prepare(instance)
        if (not (paths.state / "base.git").is_dir() or not (paths.state / "dataset.json").is_file()
                or not (paths.state / "prompt.txt").is_file() or not paths.tape.is_file()):
            raise ValueError("missing local benchmark state for offline evaluation")
    shared = source["shared_core"]
    original = OUTPUT / "private"
    frozen = original / "shared-two-patch-witnesses"
    if not frozen.is_dir():
        raise ValueError("original frozen qualification witness directory is missing")
    qualifications = []
    for row in shared["qualification"]:
        name = re.sub(r"[^A-Za-z0-9-]", "-", row["trial_id"]) + f'-a{row["attempt"]}'
        qualifications.append((original / name, row))
    if freeze_witnesses(runner, qualifications, frozen) != shared["patch_witnesses"]:
        raise ValueError("original patch witnesses differ from the frozen campaign")

    def dispatch(intent, instances, setting):
        session = intent["session_id"]
        if not session.startswith("v2-heavy-") or intent["protocol_sha256"] != stamp or heavy.protocol_digest() != stamp:
            raise ValueError("heavy campaign protocol or session changed before the trial")
        result = run_trial(
            runner, instances, trial_id=session, policy=intent["policy"],
            workload_cpus=setting["workload_cpus"], service_cpus=host["service_cpus"],
            workers=setting["workers"], worker_profile=setting.get("worker_profile"),
            calibration_window=session.startswith("v2-heavy-cal-"),
            qualified_patch_directory=frozen, reliability_v2=True, directory=private / session,
        )
        if heavy.protocol_digest() != stamp:
            raise ValueError("heavy campaign protocol changed during the trial")
        return result

    return dispatch


def campaign(uid):
    if os.geteuid() != 0 or uid < 1000:
        raise ValueError("run requires administrator handoff and an ordinary workload UID")
    try:
        stamp = heavy.protocol_digest()
    except ValueError as exc:
        raise ValueError("use the published Follow-up 08 checkout 184eb77 for a native heavy run") from exc
    if stamp != PUBLISHED_PROTOCOL_SHA256:
        raise ValueError("use the published Follow-up 08 checkout 184eb77 for a native heavy run")
    account = pwd.getpwuid(uid)
    os.umask(0o077)
    directory(OUTPUT, 0, 0, 0o711)
    original_private = directory(OUTPUT / "private", 0, 0, 0o700)
    output = directory(OUTPUT / "heavy", 0, 0, 0o711)
    private = directory(output / "private", 0, 0, 0o700)
    target = output / "status.json"
    with (original_private / "campaign.lock").open("a") as ours, (SPOOL / "batch.lock").open("a") as source_lock:
        for lock in (ours, source_lock):
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        source = load_revised(OUTPUT / "reliability-v2/status.json")
        host = topology()
        if host != source["host"] or initial(host)["design"]["pool"] != source["design"]["pool"]:
            raise ValueError("host placement or frozen recordings changed")
        state = read(target) if target.exists() else heavy.new_campaign(source, protocol_sha256=stamp)
        heavy.validate_snapshot(state, source, stamp)

        def save(snapshot):
            write(target, snapshot)
            target.chmod(0o444)
            print(json.dumps({"state": snapshot["state"], "active": (snapshot["active"] or {}).get("trial_id"),
                              "characterized": len(snapshot["characterization"]), "trials": len(snapshot["trials"])}),
                  flush=True)

        if not target.exists():
            save(state)
        if state["state"] in ("completed", "completed_with_failures"):
            return 0
        if Path("/sys/kernel/sched_ext/state").read_text().strip() != "disabled" or digest(CODEX) != CODEX_SHA256:
            raise ValueError("baseline scheduler or pinned Codex preflight failed")
        try:
            os.sched_setaffinity(0, host["service_cpus"])
            dispatch = prepare_native(account, source, host, private, stamp)
            heavy.execute_heavy(state, save, dispatch)
            heavy.validate_snapshot(state, source, stamp)
        except Exception as exc:
            with (private / f"failure-{time.time_ns()}.log").open("x") as log:
                traceback.print_exc(file=log)
            state["state"] = "stopped"
            state["error_type"] = type(exc).__name__
            save(state)
            return 2
    return 0 if state["state"] in ("completed", "completed_with_failures") else 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--plan", action="store_true", help="print the published Follow-up 08 design without privilege")
    action.add_argument("--run", action="store_true", help="run or resume the bounded offline experiment")
    parser.add_argument("--uid", type=int, default=1000, help="ordinary workload account UID")
    options = parser.parse_args()
    if options.plan:
        state = heavy.new_campaign(load_revised(), protocol_sha256=PUBLISHED_PROTOCOL_SHA256)
        print(json.dumps(state, indent=2))
        return 0
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    return campaign(options.uid)


if __name__ == "__main__":
    raise SystemExit(main())
