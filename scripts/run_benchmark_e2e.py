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


def revise_after_calibration(snapshot):
    """Replace a divergent mixed workload by frozen rank before policy comparisons."""
    admission = snapshot.get("admission", {})
    rows = snapshot["prior_attempts"]
    if (not admission.get("decision") or snapshot["freeze"] or snapshot["trials"] or not rows):
        return False
    latest = rows[-1]
    if (latest.get("ok") is not False or latest.get("infrastructure_error")
            or latest.get("reason") != "calibration_trajectory_validation_failed"):
        return False
    design = snapshot["design"]
    if [a["instance_id"] for a in latest.get("agents", [])] != design["compositions"]["mixed"]:
        return False
    from benchmark_e2e_admission import revise_rosters
    revisions = admission.get("revisions", [])
    previous = revisions[-1]["decision"] if revisions else admission["decision"]
    decision = revise_rosters(design, previous, latest)
    admission.setdefault("revisions", []).append({"trial_id": latest["trial_id"],
                                                "attempt": latest["attempt"], "decision": decision})
    # Calibration pressure is specific to its exact set of simultaneous agents.
    rows.extend(snapshot["characterization"])
    snapshot["characterization"] = []
    if decision["ok"]:
        design["compositions"] = decision["compositions"]
        snapshot["state"] = "characterizing"
    else:
        snapshot["state"] = "insufficient_validated_workloads"
    return True


def execute(snapshot, save, run_trial):
    """Checkpoint each intent and receipt, including failures, before advancing."""
    design = snapshot["design"]
    if snapshot["state"] == "insufficient_validated_workloads":
        return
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
            if revise_after_calibration(snapshot):
                save(snapshot)
                if snapshot["state"] == "insufficient_validated_workloads":
                    return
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
                if ("original_compositions" in design and not measured.get("infrastructure_error")
                        and measured.get("agents")):
                    continue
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


def native_factory(account, host, *, shared=False):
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
    def trial_name(descriptor):
        return re.sub("[^a-zA-Z0-9-]", "-", descriptor["trial_id"]) + f'-a{descriptor["attempt"]}'

    frozen_directory = OUTPUT / "private/shared-two-patch-witnesses"

    def run(descriptor, instances, setting):
        trial_id = trial_name(descriptor)
        options = {}
        if shared:
            qualify = trial_id.startswith("qualify-patches-")
            options.update(worker_profile=setting.get("worker_profile"), capture_patch_originals=qualify,
                           calibration_window=trial_id.startswith("cal-shared-"),
                           qualified_patch_directory=None if qualify else frozen_directory)
        return run_trial(runner, instances, trial_id=trial_id, policy=descriptor["policy"],
                         workload_cpus=setting["workload_cpus"], service_cpus=host["service_cpus"],
                         workers=setting["workers"], directory=OUTPUT / "private" / trial_id, **options)
    if not shared:
        return run

    from benchmark_e2e_patch_inventory import inspect_inventory
    from benchmark_e2e_witness import freeze_witnesses
    from benchmark_e2e_load_control import load_control

    def freeze(rows):
        sources = [(OUTPUT / "private" / trial_name(row), row) for row in rows]
        return freeze_witnesses(runner, sources, frozen_directory)

    def control(setting):
        return load_control(setting["workload_cpus"], host["service_cpus"][0], account,
                            setting["workers"], setting.get("worker_profile"))

    return run, freeze, control, lambda: inspect_inventory(runner)


def campaign(uid, *, shared=False):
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
        shared = shared or "shared_core" in snapshot
        if "shared_core" in snapshot:
            from benchmark_e2e_shared_design import shared_decision, shared_settings
            check_design = dict(snapshot["design"], settings=expected["design"]["settings"],
                                compositions=expected["design"]["compositions"])
            if snapshot["design"]["settings"] != shared_settings(host["workload_cpus"]):
                raise ValueError("shared CPU settings changed since qualification")
            stored = snapshot["shared_core"].get("decision")
            if stored:
                decision = shared_decision(expected["design"], snapshot["shared_core"]["qualification"])
                if decision != stored or (decision["ok"] and decision["compositions"] != snapshot["design"]["compositions"]):
                    raise ValueError("qualified roster differs from EEVDF receipts")
        else:
            check_design = dict(snapshot["design"])
            if "original_compositions" in check_design:
                from benchmark_e2e_admission import verified_decision
                check_design["compositions"] = check_design.pop("original_compositions")
                verified_decision(snapshot)
        if check_design != expected["design"] or any(snapshot[k] != expected[k] for k in ("host", "schema")):
            raise ValueError("campaign design or host changed after admission")
        if shared and "shared_core" not in snapshot:
            from benchmark_e2e_shared import open_protocol
            snapshot = open_protocol(snapshot, initial(host))
            write(target, snapshot)
            target.chmod(0o444)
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
            if shared:
                from benchmark_e2e_shared import execute_shared
                run_trial, freeze, control, inventory = native_factory(account, host, shared=True)
                if "original_patch_inventory" not in snapshot["shared_core"]:
                    snapshot["shared_core"]["original_patch_inventory"] = inventory()
                    save(snapshot)
                execute_shared(snapshot, save, run_trial, freeze, control)
            else:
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
    parser.add_argument("--shared-cores", action="store_true", help="hold the workload CPU mask fixed across load levels")
    parser.add_argument("--uid", type=int, default=1000, help="ordinary workload account UID")
    options = parser.parse_args()
    if options.plan:
        design = initial(topology())
        if options.shared_cores:
            from benchmark_e2e_shared import open_protocol
            design = open_protocol({}, design)
        print(json.dumps(design, indent=2))
        return 0
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    return campaign(options.uid, shared=options.shared_cores)


if __name__ == "__main__":
    raise SystemExit(main())
