#!/usr/bin/python3
"""Characterize contention under EEVDF and run the frozen offline policy matrix."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import pwd
import re
import signal
import sys
import time
import traceback
from types import SimpleNamespace

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

from benchmark_concurrent_replay import matches_frozen_pool
from benchmark_e2e_design import (characterization_settings, compositions, freeze_contention,
                                  trial_order)
from benchmark_protocol import NATIVE_PROFILE, STABLE_HOME_PROFILE, STABLE_NATIVE_HOME_LAYOUT
from run_benchmark_cohort import CODEX, EVIDENCE, SPOOL, directory, read, write

OUTPUT = Path("/var/lib/cse506-followup08")
SOURCE = EVIDENCE / "followup07-stable-home-results.json"
SOURCE_SHA256 = "46a37ab6561f3a66b81216cc7858dc3b32dcd71df1c4150cbefa41c62eaae7bf"
CODEX_SHA256 = "b452ca20f838a8855a88a41050ee4a694033fff4ea3ecdad5633e6e0e8d13f2b"
SCHEDULER_REVISION = "9d2bd66b0773977395d56948ef1464b68d4b0d29"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def topology(allowed=None, sysfs=Path("/sys/devices/system/cpu")):
    cpus = sorted(os.sched_getaffinity(0) if allowed is None else allowed)
    representatives = {}
    for cpu in cpus:
        root = sysfs / f"cpu{cpu}/topology"
        key = tuple(int((root / field).read_text()) for field in ("physical_package_id", "core_id"))
        representatives.setdefault(key, cpu)
    cores = list(representatives.values())
    if len(cores) < 4:
        raise ValueError("evaluation requires two workload cores and separate coordinator and relay cores")
    return {"physical_core_representatives": cores, "workload_cpus": cores[1:3],
            "service_cpus": [cores[0], *cores[3:]], "kernel": platform.release(),
            "machine": platform.machine()}


def initial(host):
    source = read(SOURCE)
    if (digest(SOURCE) != SOURCE_SHA256 or
            not matches_frozen_pool(source["concurrent"], source["selection"], source["candidates"])):
        raise ValueError("Follow-up 07 inventory differs from its frozen evidence")
    design = {"compositions": compositions(source["selection"]),
              "pool": source["concurrent"]["selected_recordings"],
              "settings": characterization_settings(host["workload_cpus"]), "order": trial_order(),
              "snapshot_sha256": SOURCE_SHA256, "scheduler_revision": SCHEDULER_REVISION,
              "codex_sha256": CODEX_SHA256}
    return {"schema": 1, "host": host, "design": design, "state": "planned", "active": None,
            "characterization": [], "freeze": None, "trials": [], "prior_attempts": []}


def execute(snapshot, save, run_trial):
    """Checkpoint each intent and receipt, including failures, before advancing."""
    design = snapshot["design"]
    snapshot.pop("error_type", None)
    snapshot.pop("reason", None)
    if snapshot["active"] is not None:
        snapshot["prior_attempts"].append(dict(snapshot["active"], ok=False, reason="interrupted"))
        snapshot["active"] = None
        save(snapshot)

    if snapshot["state"] == "measurement_failed":
        # A diagnosed infrastructure stop is retryable. Preserve the exact former
        # receipt and ordinal. Timing or performance never triggers a repetition.
        failed = snapshot["trials"][-1]
        if failed["ok"] is False and failed.get("infrastructure_error"):
            snapshot["prior_attempts"].append(snapshot["trials"].pop())
            snapshot["state"] = "resuming"
            save(snapshot)

    def measure(descriptor, setting, instances=None):
        trial_id = descriptor["trial_id"]
        attempt = 1 + sum(r["trial_id"] == trial_id for r in snapshot["prior_attempts"])
        active = dict(descriptor, attempt=attempt, setting=setting["name"],
                      workload_cpus=setting["workload_cpus"], workers=setting["workers"])
        snapshot["active"] = active
        save(snapshot)
        if instances is None:
            instances = design["compositions"][descriptor["composition"]]
        result = run_trial(active, instances, setting)
        if type(result.get("ok")) is not bool:
            raise ValueError("missing trial verdict")
        if any(k in result and result[k] != v for k, v in active.items()):
            raise ValueError("trial receipt differs from its scheduled configuration")
        snapshot["active"] = None
        return {**result, **active}

    if snapshot["freeze"] is None:
        snapshot["state"] = "characterizing"
        while snapshot["freeze"] is None:
            # Resolve a repeatable replay shortfall on baseline data alone. The
            # prospective comparison schedule and per-trial placements stay fixed.
            unsuccessful = [r for r in snapshot["prior_attempts"]
                            if r["trial_id"] == "cal-natural_two" and not r["ok"]
                            and r.get("agents") and not r.get("infrastructure_error")]
            if (len(unsuccessful) >= 2 and not snapshot["characterization"]
                    and "original_compositions" not in design and not snapshot["trials"]):
                from benchmark_e2e_admission import complement, reduced_rosters
                admission = snapshot.setdefault("admission", {})
                setting = design["settings"][0]
                if "complement" not in admission:
                    descriptor = {"trial_id": "admit-complement", "policy": "B1", "composition": "complement"}
                    receipt = measure(descriptor, setting, complement(design))
                    if receipt.get("infrastructure_error"):
                        snapshot["prior_attempts"].append(receipt)
                        snapshot["state"] = "admission_failed"
                        save(snapshot)
                        return
                    admission["complement"] = receipt
                    save(snapshot)
                decision = reduced_rosters(design, unsuccessful[-1], admission["complement"])
                admission["decision"] = decision
                if not decision["ok"]:
                    snapshot["state"] = "insufficient_validated_workloads"
                    save(snapshot)
                    return
                design["original_compositions"] = design["compositions"]
                design["compositions"] = decision["compositions"]
                save(snapshot)
            selected = freeze_contention(design["settings"], snapshot["characterization"])
            if selected is not None:
                snapshot["freeze"] = selected
                snapshot["freeze_monotonic_ns"] = time.monotonic_ns()
                snapshot["freeze_unix_ns"] = time.time_ns()
                save(snapshot)
                break
            setting = design["settings"][len(snapshot["characterization"])]
            descriptor = {"trial_id": "cal-" + setting["name"], "policy": "B1", "composition": "mixed"}
            measured = measure(descriptor, setting)
            if not measured["ok"]:
                measured.setdefault("reason", "calibration_trajectory_validation_failed")
                snapshot["prior_attempts"].append(measured)
                snapshot["state"] = "characterization_failed"
                save(snapshot)
                if (setting["name"] == "natural_two" and unsuccessful and not measured.get("infrastructure_error")
                        and "original_compositions" not in design and measured.get("agents")):
                    continue
                return
            snapshot["characterization"].append(measured)
            save(snapshot)

    snapshot["state"] = "measuring"
    done = {r["trial_id"] for r in snapshot["trials"]}
    for descriptor in design["order"]:
        if descriptor["trial_id"] in done:
            continue
        result = measure(descriptor, snapshot["freeze"][descriptor["contention"]])
        snapshot["trials"].append(result)
        if not result["ok"] and result.get("infrastructure_error"):
            snapshot["state"] = "measurement_failed"
            save(snapshot)
            return
        save(snapshot)
    snapshot["state"] = "completed" if all(r["ok"] for r in snapshot["trials"]) else "completed_with_failures"
    save(snapshot)


def native_factory(account, host):
    from benchmark_e2e_native import EvaluationRunner, run_trial
    from benchmark_grader import candidate_inventory

    inventory = candidate_inventory(40)["candidates"]
    args = SimpleNamespace(profile=NATIVE_PROFILE, protocol=STABLE_HOME_PROFILE,
                           native_home_layout=STABLE_NATIVE_HOME_LAYOUT, prepare_state=None,
                           inventory=inventory, max_requests=64, timeout=360,
                           commits={r["instance_id"]: r["base_commit"] for r in inventory})
    runner = EvaluationRunner(args, account, SPOOL)
    selected = {instance for members in compositions().values() for instance in members}
    for instance in sorted(selected):
        job = runner.prepare(instance)
        if (not (job.state / "base.git").is_dir() or not (job.state / "dataset.json").is_file()
                or not (job.state / "prompt.txt").is_file() or not job.tape.is_file()):
            raise ValueError("missing local benchmark state for offline evaluation")
    def run(descriptor, instances, setting):
        trial_id = re.sub("[^a-zA-Z0-9-]", "-", descriptor["trial_id"]) + f'-a{descriptor["attempt"]}'
        private = OUTPUT / "private" / trial_id
        return run_trial(runner, instances, trial_id=trial_id, policy=descriptor["policy"],
                         workload_cpus=setting["workload_cpus"], service_cpus=host["service_cpus"],
                         workers=setting["workers"], directory=private)
    return run


def campaign(uid):
    if os.geteuid() != 0 or uid < 1000:
        raise ValueError("run requires an administrator handoff and an ordinary workload UID")
    account = pwd.getpwuid(uid)
    os.umask(0o077)
    directory(OUTPUT, 0, 0, 0o711)
    private = directory(OUTPUT / "private", 0, 0, 0o700)
    target = OUTPUT / "status.json"
    with (private / "campaign.lock").open("a") as ours, (SPOOL / "batch.lock").open("a") as source_lock:
        for lock in (ours, source_lock):
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        host = topology()
        expected = initial(host)
        snapshot = read(target) if target.exists() else expected
        check_design = dict(snapshot["design"])
        if "original_compositions" in check_design:
            from benchmark_e2e_admission import reduced_rosters
            active_rosters = check_design["compositions"]
            check_design["compositions"] = check_design.pop("original_compositions")
            original_failures = [r for r in snapshot["prior_attempts"] if r["trial_id"] == "cal-natural_two"
                                 and not r["ok"] and r.get("agents") and not r.get("infrastructure_error")
                                 and len(r["agents"]) == len(check_design["compositions"]["mixed"])]
            decision = reduced_rosters(check_design, original_failures[-1], snapshot["admission"]["complement"])
            if decision != snapshot["admission"]["decision"] or active_rosters != decision["compositions"]:
                raise ValueError("evaluation roster differs from the recorded baseline qualification")
        if check_design != expected["design"] or any(snapshot[k] != expected[k] for k in ("host", "schema")):
            raise ValueError("campaign design or host changed after admission")
        def save(data):
            write(target, data)
            target.chmod(0o444)
            active = data["active"]["trial_id"] if data["active"] else None
            print(json.dumps({"state": data["state"], "active": active,
                              "characterized": len(data["characterization"]), "trials": len(data["trials"])}),
                  flush=True)
        if not target.exists():
            save(snapshot)
        if snapshot["state"] in ("completed", "completed_with_failures"):
            print(json.dumps({"state": snapshot["state"], "trials": len(snapshot["trials"])}))
            return 0
        if (Path("/sys/kernel/sched_ext/state").read_text().strip() != "disabled"
                or digest(CODEX) != CODEX_SHA256):
            raise ValueError("baseline scheduler or pinned Codex preflight failed")
        try:
            # The child gate explicitly enrolls workloads. Everything else inherits
            # the physical service cores, including an idle supervisor or reaper.
            os.sched_setaffinity(0, host["service_cpus"])
            execute(snapshot, save, native_factory(account, host))
        except Exception as exc:
            # Private diagnostics may contain paths or subprocess output.
            with (private / f"failure-{time.time_ns()}.log").open("x") as log:
                traceback.print_exc(file=log)
            snapshot["state"] = "stopped"
            snapshot["error_type"] = type(exc).__name__
            frames = [frame for frame in traceback.extract_tb(exc.__traceback__)
                      if Path(frame.filename).parent == SCRIPTS]
            if frames:
                site = frames[-1]
                snapshot["reason"] = f"{Path(site.filename).name}:{site.lineno} ({type(exc).__name__})"
            save(snapshot)
            return 2
    return 0 if snapshot["state"] in ("completed", "completed_with_failures") else 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--plan", action="store_true", help="print the prospective matrix without privilege")
    action.add_argument("--run", action="store_true", help="run or resume the bounded offline experiment")
    parser.add_argument("--uid", type=int, default=1000, help="ordinary workload account UID")
    options = parser.parse_args()
    if options.plan:
        print(json.dumps(initial(topology()), indent=2))
        return 0
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    return campaign(options.uid)


if __name__ == "__main__":
    raise SystemExit(main())
