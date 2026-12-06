#!/usr/bin/env python3
"""Run a fixed comparison on one CPU and check the synthetic scheduler on the same build."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import pwd
import subprocess
import sys

from run_real_demo import ROOT, state, write_json


# Each mode occupies matching positions around the midpoint. Fresh agents run
# the same fixture pair every time, so independent model decisions can vary.
TRIAL_MODES = ("off", "single", "process", "process", "single", "off")
REFINEMENT_MODES = ("off", "process", "refined", "refined", "process", "off")
WORKLOADS = ("intervals", "ledger")
ACQUISITION_SCRIPTS = ("run_preference_trials.py", "run_restricted_demo.py", "run_real_demo.py",
                       "run_demo.py", "preflight.py", "codex_exec_child.py", "codex_hook_probe.py",
                       "restricted_hook.py", "restricted_config.py", "restricted_workloads.py",
                       "restricted_processes.py", "socket_inventory.py", "workload.py", "verify_demo.py")


def acquisition_hashes():
    return {f"scripts/{name}": hashlib.sha256((ROOT / "scripts" / name).read_bytes()).hexdigest()
            for name in ACQUISITION_SCRIPTS}


def run_batch(output, uid, codex, cpu, blocks=2, comparison="process"):
    if blocks not in (1, 2):
        raise ValueError("blocks must be 1 or 2")
    if comparison not in ("process", "refinement"):
        raise ValueError("unknown comparison")
    refinement = comparison == "refinement"
    trial_modes = (REFINEMENT_MODES if refinement else TRIAL_MODES)[:3 * blocks]
    loader = ROOT / "build/scx_agent"
    digest = hashlib.sha256(loader.read_bytes()).hexdigest()
    scripts = ROOT / "scripts"
    account = pwd.getpwuid(uid)
    acquisition = acquisition_hashes() if refinement else {}
    output.mkdir(parents=True, exist_ok=False)
    report = {"ok": False, "cpu": cpu, "uid": uid, "workloads": list(WORKLOADS),
              "trial_order": list(trial_modes), "loader_sha256": digest, "runs": []}
    if refinement:
        report.update(comparison=comparison, queue_depths=True, acquisition_sha256=acquisition)
    manifest = output / "batch.json"
    write_json(manifest, report)
    try:
        for index, mode in enumerate((*trial_modes, None), start=1):
            if state()["state"] != "disabled":
                raise RuntimeError("scheduler_active_before_trial")
            if hashlib.sha256(loader.read_bytes()).hexdigest() != digest:
                raise RuntimeError("loader_changed_before_trial")
            if refinement and acquisition_hashes() != acquisition:
                raise RuntimeError("acquisition_changed_before_trial")
            name = f"trial-{index}-{mode}" if mode else "synthetic"
            destination = output / name
            if mode:
                command = [sys.executable, str(scripts / "run_restricted_demo.py"),
                           "--uid", str(uid), "--codex", str(codex),
                           "--workloads", *WORKLOADS, "--real-policy", mode]
                if refinement:
                    command.append("--queue-depths")
            else:
                command = [sys.executable, str(scripts / "run_demo.py"), "--seconds", "2"]
            command.extend(["--output", str(destination), "--cpu", str(cpu)])
            print(f"Running {name}", flush=True)
            run = {"name": name, "real_policy": mode, "ok": False}
            report["runs"].append(run)
            write_json(manifest, report)
            # Both privileged children own bounded workload, loader and cleanup
            # deadlines. Let them finish unwinding before the next attachment.
            run["returncode"] = subprocess.run(command, stdin=subprocess.DEVNULL).returncode
            if state()["state"] != "disabled":
                raise RuntimeError("scheduler_active_after_trial")
            recorded = json.loads((destination / "source-sha256.json").read_text())
            if recorded["build/scx_agent"] != digest:
                raise RuntimeError("trial_loader_hash_mismatch")
            if refinement and any(recorded.get(path) != stamp for path, stamp in acquisition.items()):
                raise RuntimeError("trial_acquisition_hash_mismatch")
            result = json.loads((destination / "result.json").read_text())
            if refinement and mode:
                info = json.loads((destination / "run.json").read_text())
                if info.get("queue_depths") is not True or info.get("real_policy") != mode:
                    raise RuntimeError("trial_instrumentation_mismatch")
            run["ok"] = run["returncode"] == 0 and result["ok"] is True
            if mode and not run["ok"]:
                info = json.loads((destination / "run.json").read_text())
                if (info.get("loader_returncode") != 0 or
                        info.get("active", {}).get("root/ops") != "agent_demo" or
                        result.get("cleanup_error")):
                    raise RuntimeError("trial_setup_or_cleanup_failed")
            write_json(manifest, report)
        report["ok"] = all(run["ok"] for run in report["runs"])
    except (OSError, KeyError, ValueError, RuntimeError) as exc:
        report["error"] = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
    finally:
        write_json(manifest, report)
        if os.geteuid() == 0:
            # Individual runners own their evidence. Direct root invocations can
            # lack the invoking-UID environment used by the synthetic runner.
            synthetic = output / "synthetic"
            if synthetic.is_dir():
                for item in [*synthetic.iterdir(), synthetic]:
                    os.chown(item, uid, account.pw_gid, follow_symlinks=False)
            os.chown(manifest, uid, account.pw_gid)
            os.chown(output, uid, account.pw_gid)
    return report["ok"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="fresh batch evidence directory")
    parser.add_argument("--uid", required=True, type=int)
    parser.add_argument("--codex", required=True, type=Path)
    parser.add_argument("--cpu", type=int, default=min(os.sched_getaffinity(0)))
    parser.add_argument("--comparison", choices=("process", "refinement"), default="process",
                        help="compare off/single/process, or off/process/refined with queue sampling")
    parser.add_argument("--blocks", type=int, choices=(1, 2), default=2,
                        help="run one block of three modes or repeat in reverse order (default: 2)")
    args = parser.parse_args()
    if os.geteuid() != 0 or args.uid <= 0:
        parser.error("root batch runner and non-root Codex UID required")
    if args.cpu not in os.sched_getaffinity(0):
        parser.error("CPU outside allowed affinity")
    if not args.codex.is_file() or not (ROOT / "build/scx_agent").is_file():
        parser.error("missing Codex or built scheduler")
    return 0 if run_batch(args.output.resolve(), args.uid, args.codex.resolve(), args.cpu,
                          args.blocks, args.comparison) else 1


if __name__ == "__main__":
    sys.exit(main())
