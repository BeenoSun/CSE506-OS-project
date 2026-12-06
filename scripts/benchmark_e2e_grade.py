#!/usr/bin/env python3
"""Check a completed evaluation workspace against two pinned Follow-up 07 official grades."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from benchmark_concurrent_replay import selected_recordings
from benchmark_grader import EVIDENCE, MODEL, candidate_row, capture_patch, digest, git, load, separate
from benchmark_trial_fidelity import verify_grade


FROZEN_REPORT = EVIDENCE / "followup07-stable-home-results.json"
FROZEN_SHA256 = "46a37ab6561f3a66b81216cc7858dc3b32dcd71df1c4150cbefa41c62eaae7bf"
METHOD = "exact_patch_prior_official_grades"


def frozen_reference(instance):
    data = FROZEN_REPORT.read_bytes()
    if digest(data) != FROZEN_SHA256:
        raise ValueError("frozen Follow-up 07 report differs")
    report = json.loads(data)
    frozen = selected_recordings(report["selection"], report["candidates"])
    stamps = [r["recording_sha256"] for group in frozen.values() for r in group if r["instance_id"] == instance]
    if len(stamps) != 1:
        raise ValueError("instance outside the frozen selection")
    row = next(r for r in report["candidates"] if r["instance_id"] == instance)
    replay = row["replay_verification"]
    if replay.get("matching_patch") is not True or replay.get("independent_grades") != 2:
        raise ValueError("missing frozen independent replay grade")
    return stamps[0], row["independent_tests"]


def checked_official_patch(folder, instance, state_row, tests):
    receipt = load(folder / "result.json")
    verify_grade(instance, receipt)
    run_id = receipt["official_run_id"]
    aggregate = load(folder / f"{MODEL}.{run_id}.json")
    if (receipt["tests"] != tests or any(aggregate[k] != [instance] for k in
                                        ("submitted_ids", "completed_ids", "resolved_ids")) or
            any(aggregate[k] for k in ("unresolved_ids", "error_ids", "empty_patch_ids"))):
        raise ValueError("official summary differs from the frozen accepted grade")
    logs = folder / "logs/run_evaluation" / run_id / MODEL / instance
    patch = (folder / "model.patch").read_bytes()
    if (digest(patch) != receipt["patch_sha256"] or len(patch) != receipt["patch_bytes"] or
            (logs / "patch.diff").read_bytes() != patch):
        raise ValueError("official grading input differs from the archived patch")
    detail = load(logs / "report.json")[instance]
    if detail["resolved"] is not True or detail["patch_successfully_applied"] is not True:
        raise ValueError("official suite did not resolve the reference patch")
    for group in ("FAIL_TO_PASS", "PASS_TO_PASS"):
        expected = state_row[group]
        if isinstance(expected, str):
            expected = json.loads(expected)
        actual = detail["tests_status"][group]
        if (actual["failure"] or len(expected) != tests[group]["expected"] or
                sorted(actual["success"]) != sorted(expected)):
            raise ValueError("official tests differ from the pinned benchmark expectations")
    return receipt, patch


def check_workspace(instance, name, state, workspace, reference_work):
    """Call after process-tree exit, outside the scheduler/timing interval, as the workload user."""
    if os.geteuid() == 0:
        raise ValueError("run workspace comparison as an unprivileged user")
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", name) is None:
        raise ValueError("invalid evaluation session name")
    separate(state, workspace)
    separate(reference_work / "record-grade", workspace)
    separate(reference_work / "replay-grade", workspace)
    tape, tests = frozen_reference(instance)
    _, candidate = candidate_row(instance)
    state_row, = load(state / "dataset.json")
    if (any(state_row[k] != candidate[k] for k in ("instance_id", "repo", "version", "base_commit")) or
            digest((state / "prompt.txt").read_bytes()) != candidate["problem_statement_sha256"] or
            git("--git-dir", state / "base.git", "rev-parse", "refs/heads/pilot").decode().strip() != candidate["base_commit"]):
        raise ValueError("source or grading state differs from frozen task")
    record, original = checked_official_patch(reference_work / "record-grade", instance, state_row, tests)
    replay, prior_replay = checked_official_patch(reference_work / "replay-grade", instance, state_row, tests)
    ids = {"record": record["official_run_id"], "replay": replay["official_run_id"]}
    if original != prior_replay or ids["record"] == ids["replay"]:
        raise ValueError("two distinct official runs on identical patch bytes required")
    with tempfile.TemporaryDirectory(prefix="cse506-e2e-patch-") as tmp:
        current = capture_patch(state, workspace, Path(tmp), candidate["base_commit"])
    identity = ("instance_id", "base_commit", "dataset_revision", "grader_commit", "image_manifest")
    result = {k: replay[k] for k in identity}
    result.update(evaluation_session=name, recording_sha256=tape, grade_method=METHOD,
                  prior_official_run_ids=ids, grading_tests_rerun=False,
                  patch_sha256=digest(current), patch_bytes=len(current))
    if current != original:
        return dict(result, status="not_verified", reason="patch_differs_from_frozen_trajectory",
                    expected_patch_sha256=record["patch_sha256"])
    return dict(result, status="accepted", tests=tests, official_run_id=ids["replay"])


def evaluate_patch(paths, name, account):
    """Coordinator API. The unprivileged child is the sole process that reads the agent worktree."""
    if account.pw_uid == 0 or os.geteuid() not in (0, account.pw_uid):
        raise ValueError("invalid grading account")
    command = [sys.executable, "-E", "-s", str(Path(__file__).resolve()), "--instance", paths.instance,
               "--name", name, "--state", str(paths.state), "--workspace", str(paths.workspace),
               "--reference-work", str(paths.work)]
    privilege = dict(user=account.pw_uid, group=account.pw_gid, extra_groups=[]) if os.geteuid() == 0 else {}
    proc = subprocess.run(command, cwd="/", env={"HOME": account.pw_dir, "PATH": "/usr/bin:/bin",
                                                "LANG": "C.UTF-8"}, **privilege, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=120, close_fds=True)
    if proc.returncode not in (0, 1) or not proc.stdout:
        raise ValueError("failed to independently verify replay workspace")
    receipt = json.loads(proc.stdout)
    expected = "accepted" if proc.returncode == 0 else "not_verified"
    if receipt.get("instance_id") != paths.instance or receipt.get("evaluation_session") != name or receipt.get("status") != expected:
        raise ValueError("invalid evaluation grading receipt")
    return receipt


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--instance", required=True)
    cli.add_argument("--name", required=True)
    for option in ("state", "workspace", "reference-work"):
        cli.add_argument("--" + option, required=True, type=Path)
    args = cli.parse_args()
    os.umask(0o077)
    try:
        receipt = check_workspace(args.instance, args.name, args.state, args.workspace, args.reference_work)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        # Neither official logs nor candidate-controlled output should enter a public receipt.
        return 2
    print(json.dumps(receipt, sort_keys=True))
    return 0 if receipt["status"] == "accepted" else 1


if __name__ == "__main__":
    sys.exit(main())
