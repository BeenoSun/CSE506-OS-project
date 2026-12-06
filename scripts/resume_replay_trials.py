#!/usr/bin/env python3
"""Reuse a verified intervals prefix, then record ledger and run both measured pairs."""
import argparse
import json
import os
from pathlib import Path
import pwd
import sys
import tempfile

from run_replay_trials import (ROOT, TRIALS, BatchFailure, copy_artifact, local_model_identity,
                               run_trial, script_hashes, server_cpu_for, sha256, state, validate_local_upstream)
from run_real_demo import write_json
from verify_replay import bind_manifest, verify_run
from replay_local_checks import compare_local


PREFIX = TRIALS[:3]
PROOF = Path("origins") / "interval-prefix" / "batch.json"
TAPE = Path("tapes/intervals.json")


def require(ok, code):
    if not ok:
        raise BatchFailure(code)


def read(path):
    return json.loads(path.read_bytes())


def verify_prefix_runs(staging, manifest, digest):
    results = []
    for name, mode, workloads in PREFIX:
        trial = verify_run(staging, name, mode, workloads, {"intervals": staging / TAPE},
                           authenticated_record=False)
        bind_manifest(manifest, trial, {"intervals": digest})
        summary = trial["workloads"]["intervals"]["local"]
        if results:
            compare_local(results[0], summary)
        results.append(summary)


def copy_interval_prefix(source, destination, uid, model, cpu):
    """Independently recheck three accepted stages before publishing any copied evidence."""
    gid = pwd.getpwuid(uid).pw_gid
    with tempfile.TemporaryDirectory(dir=destination) as directory:
        staging = Path(directory)
        (staging / PROOF).parent.mkdir(parents=True)
        copy_artifact(source / "batch.json", staging / PROOF, uid)
        manifest = read(staging / PROOF)
        require(manifest.get("state_after", {}).get("state") == "disabled", "unfinished_origin_batch")
        require(manifest.get("uid") == uid and manifest.get("model") == model and manifest.get("cpu") == cpu
                and manifest.get("response_source") == "local_model" and manifest.get("real_policy") == "refined"
                and not manifest.get("scripted_local_control") and not manifest.get("prefix_origins"),
                "unexpected_origin_configuration")
        require(len(manifest.get("runs", [])) >= 3 and
                len(set(r["name"] for r in manifest["runs"])) == len(manifest["runs"]), "missing_or_duplicate_prefix_stage")
        require(manifest.get("tapes", {}).get("intervals"), "missing_accepted_intervals_tape")
        (staging / TAPE).parent.mkdir()
        copy_artifact(source / TAPE, staging / TAPE, uid)
        digest, proof_digest = sha256(staging / TAPE), sha256(staging / PROOF)
        require(digest == manifest["tapes"]["intervals"], "origin_tape_changed")
        rows, origins, publish = [], {}, [TAPE, PROOF.parent]
        for index, (name, mode, workloads) in enumerate(PREFIX):
            row = manifest["runs"][index]
            require(row.get("name") == name and row.get("mode") == mode and row.get("workloads") == list(workloads)
                    and row.get("ok") is True and len(row.get("servers", [])) == 1 and
                    row["servers"][0].get("returncode") == 0 and "origin" not in row, "incomplete_origin_stage")
            journal = Path("streams") / name / "intervals.jsonl"
            inputs = [journal]
            stage = source / name
            require(stage.is_dir() and not stage.is_symlink(), "missing_origin_stage")
            for path in stage.rglob("*"):
                require(not path.is_symlink() and (path.is_file() or path.is_dir()), "unexpected_origin_link")
                if path.is_file():
                    inputs.append(path.relative_to(source))
            inventory = {str(TAPE): digest}
            for rel in sorted(inputs):
                dst = staging / rel
                dst.parent.mkdir(exist_ok=True, parents=True)
                copy_artifact(source / rel, dst, uid)
                inventory[str(rel)] = sha256(dst)
            recorded = read(staging / name / "source-sha256.json")
            require(isinstance(manifest.get("acquisition_sha256"), dict) and manifest["acquisition_sha256"]
                    and recorded.get("build/scx_agent") == manifest["loader_sha256"] and
                    all(recorded.get(k) == v for k, v in manifest["acquisition_sha256"].items()), "origin_source_hash_mismatch")
            rows.append({**row, "origin": "verified_prior_run"})
            origins[name] = {"manifest_sha256": proof_digest, "manifest_path": str(PROOF),
                             "tape_sha256": digest, "stage_files_sha256": inventory,
                             "acquisition_sha256": manifest["acquisition_sha256"], "loader_sha256": manifest["loader_sha256"]}
            publish.extend([Path(name), journal.parent])
        verify_prefix_runs(staging, manifest, digest)
        require(sha256(source / "batch.json") == proof_digest, "origin_manifest_changed")
        require(all(not (destination / rel).exists() for rel in publish), "origin_destination_exists")
        for entry in staging.rglob("*"):
            os.chown(entry, uid, gid, follow_symlinks=False)
        for rel in publish:
            parent = (destination / rel).parent
            parent.mkdir(exist_ok=True, parents=True)
            os.chown(parent, uid, gid)
            (staging / rel).rename(destination / rel)
        return rows, origins


def verify_origin_files(destination):
    manifest = read(destination / "batch.json")
    old = read(destination / PROOF)
    prior_names = [name for name, _, _ in PREFIX]
    require(set(manifest["prefix_origins"]) == set(prior_names)
            and [r["name"] for r in manifest["runs"] if r.get("origin")] == prior_names,
            "unexpected_prefix_origins")
    require(all(old.get(k) == manifest.get(k) for k in ("uid", "model", "cpu", "server_cpu", "real_policy", "loader_sha256", "response_source")),
            "origin_configuration_changed")
    digest = sha256(destination / PROOF)
    for index, (name, mode, _) in enumerate(PREFIX):
        origin = manifest["prefix_origins"][name]
        require(origin["manifest_sha256"] == digest and origin["manifest_path"] == str(PROOF)
                and origin["loader_sha256"] == old["loader_sha256"]
                and origin["acquisition_sha256"] == old["acquisition_sha256"]
                and origin["tape_sha256"] == old["tapes"]["intervals"], "origin_manifest_mismatch")
        require(manifest["runs"][index] == {**old["runs"][index], "origin": "verified_prior_run"}, "origin_row_changed")
        raw_sources = read(destination / name / "source-sha256.json")
        require(raw_sources.get("build/scx_agent") == old["loader_sha256"] and
                all(raw_sources.get(k) == v for k, v in old["acquisition_sha256"].items()), "origin_source_hash_mismatch")
        stage_entries = list((destination / name).rglob("*"))
        require(not any(p.is_symlink() for p in stage_entries), "origin_contains_link")
        files = sorted(str(p.relative_to(destination)) for p in stage_entries if p.is_file())
        expected = {str(TAPE), str(Path("streams") / name / "intervals.jsonl"), *files}
        require(expected == set(origin["stage_files_sha256"]), "origin_inventory_mismatch")
        for rel, stamp in origin["stage_files_sha256"].items():
            require(sha256(destination / rel) == stamp, "origin_file_changed")
    return {"ok": True, "verified_prior_runs": len(PREFIX), "original_manifest_sha256": digest}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--from-batch", type=Path)
    parser.add_argument("--verify-origins", action="store_true")
    parser.add_argument("--uid", type=int)
    parser.add_argument("--codex", type=Path)
    parser.add_argument("--local-upstream")
    parser.add_argument("--local-model-pid", type=int)
    parser.add_argument("--task-timeout", type=int, default=480)
    args = parser.parse_args()
    dest = args.output.resolve()
    if args.verify_origins:
        print(json.dumps(verify_origin_files(dest), sort_keys=True))
        return 0
    if not args.from_batch or not args.uid or args.uid <= 0 or os.geteuid() != 0 or not args.codex or not args.codex.is_file():
        parser.error("new output, original batch, existing Codex and non-root UID required for collection")
    if not 30 <= args.task_timeout <= 480:
        parser.error("task timeout must be 30..480 s")
    port = validate_local_upstream(args.local_upstream)
    old = read(args.from_batch / "batch.json")
    cpu, server_cpu, model = old["cpu"], old["server_cpu"], old["model"]
    server_cpu_for(cpu, server_cpu, os.sched_getaffinity(0))
    account = pwd.getpwuid(args.uid)
    digest = sha256(ROOT / "build/scx_agent")
    require(digest == old["loader_sha256"], "different_scheduler_requires_new_measurement")
    require(state()["state"] == "disabled", "scheduler_active_before_resume")
    dest.mkdir(parents=True, exist_ok=False)
    dest.chmod(0o755)
    hashes = script_hashes()
    report = {"ok": False, "schema": 1, "uid": args.uid, "cpu": cpu, "server_cpu": server_cpu, "model": model,
              "real_policy": "refined", "response_source": "local_model", "imported_tapes": False,
              "task_timeout_seconds": args.task_timeout, "tapes": {}, "runs": [], "prefix_origins": {},
              "state_before": state(), "loader_sha256": digest, "acquisition_sha256": hashes,
              "resume_driver_sha256": sha256(Path(__file__)), "local_upstream_port": port}
    filename = dest / "batch.json"
    try:
        report["runs"], report["prefix_origins"] = copy_interval_prefix(args.from_batch, dest, args.uid, model, cpu)
        report["tapes"]["intervals"] = old["tapes"]["intervals"]
        if args.local_model_pid:
            report["local_model_process"] = local_model_identity(args.local_model_pid, port, args.uid, cpu, server_cpu)
        write_json(filename, report)
        with tempfile.TemporaryDirectory(prefix="cse506-resumed-streams-") as temp:
            scratch = Path(temp)
            scratch.chmod(0o711)
            for name, mode, workloads in TRIALS[3:]:
                require(state()["state"] == "disabled", "scheduler_active_before_trial")
                require(sha256(ROOT / "build/scx_agent") == digest and script_hashes() == hashes, "acquisition_changed")
                row = {"name": name, "mode": mode, "workloads": list(workloads), "ok": False}
                report["runs"].append(row)
                write_json(filename, report)
                print("Running", name, flush=True)
                details = run_trial(name, mode, workloads, dest, account, args.codex.resolve(), cpu,
                                    server_cpu, scratch, model=model, task_timeout=args.task_timeout,
                                    local_upstream=args.local_upstream if mode == "record" else None)
                require(state()["state"] == "disabled", "scheduler_active_after_trial")
                require(sha256(ROOT / "build/scx_agent") == digest and script_hashes() == hashes, "acquisition_changed")
                for fixture, stamp in report["tapes"].items():
                    require(sha256(dest / "tapes" / (fixture + ".json")) == stamp, "tape_changed")
                if mode == "record":
                    ledger = dest / "tapes/ledger.json"
                    report["tapes"]["ledger"] = sha256(ledger)
                    os.chown(ledger, args.uid, account.pw_gid)
                row.update(details, ok=True)
                write_json(filename, report)
        verify_origin_files(dest)
        report["ok"] = True
    except (ValueError, OSError, BatchFailure, KeyError, RuntimeError) as exc:
        report["error"] = str(exc) if isinstance(exc, BatchFailure) else type(exc).__name__
    finally:
        report["state_after"] = state()
        write_json(filename, report)
        os.chown(filename, args.uid, account.pw_gid)
        os.chown(dest, args.uid, account.pw_gid)
    return int(not report["ok"])


if __name__ == "__main__":
    sys.exit(main())
