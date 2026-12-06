#!/usr/bin/env python3
"""Prepare a shallow pilot checkout and grade its final diff with pinned SWE-bench."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlencode
from urllib.request import urlopen
from uuid import uuid4

EVIDENCE = Path(__file__).resolve().parents[1] / "docs/evidence"
MODEL = "gpt-6.2-sol"


def load(path):
    return json.loads(path.read_text())


def write(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def git(*args, cwd=None, index=None, objects=None, alternates=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_TERMINAL_PROMPT="0")
    if index:
        env["GIT_INDEX_FILE"] = str(index)
    if objects:
        env.update(GIT_OBJECT_DIRECTORY=str(objects), GIT_ALTERNATE_OBJECT_DIRECTORIES=str(alternates))
    return subprocess.check_output(
        ["git", "-c", "core.hooksPath=/dev/null", *args], env=env, cwd=cwd)


def candidate_row(instance):
    inventory = load(EVIDENCE / "followup07-candidates.json")
    candidates = {item["instance_id"]: item for item in inventory["candidates"]}
    if instance not in candidates:
        raise ValueError("instance is not in the pinned candidate inventory")
    return inventory, candidates[instance]


def grading_pins(inventory, row):
    pins = load(EVIDENCE / "followup07-grader-pins.json")
    images = {item["instance_id"]: item for item in pins["instances"]}
    if row["instance_id"] not in images:
        raise ValueError("instance lacks a pinned grading image")
    image = images[row["instance_id"]]
    if (row["base_commit"] != image["base_commit"] or
            row["image"] != image["repository"] + ":latest" or
            inventory["revision"] != pins["dataset"]["revision"]):
        raise ValueError("candidate and grading pins disagree")
    return image, pins["grader"]


def fetch_row(inventory, candidate):
    offset = candidate["dataset_row_index"]
    query = urlencode({**{k: inventory[k] for k in ("dataset", "config", "split", "revision")},
                       "offset": offset, "length": 1})
    with urlopen("https://datasets-server.huggingface.co/rows?" + query, timeout=45) as res:
        if res.headers.get("x-revision") != inventory["revision"]:
            raise ValueError("dataset response revision differs")
        records = json.load(res)["rows"]
    if len(records) != 1 or records[0]["row_idx"] != offset or records[0]["truncated_cells"]:
        raise ValueError("dataset response truncated or row index differs")
    row = records[0]["row"]
    if (any(row[k] != candidate[k] for k in ("instance_id", "base_commit", "repo", "version"))
            or digest(row["problem_statement"].encode()) != candidate["problem_statement_sha256"]):
        raise ValueError("dataset row differs from pinned inventory")
    required = ("instance_id", "base_commit", "repo", "version", "environment_setup_commit",
                "test_patch", "FAIL_TO_PASS", "PASS_TO_PASS")
    return row["problem_statement"], {k: row[k] for k in required}


def separate(a, b):
    a, b = a.resolve(), b.resolve()
    if a.is_relative_to(b) or b.is_relative_to(a):
        raise ValueError("workspace and private state/output must be in disjoint directories")


def make_checkout(state, workspace):
    separate(state, workspace)
    base = load(state / "dataset.json")[0]["base_commit"]
    workspace.mkdir(mode=0o700)
    git("init", "--template=", "-b", "pilot", workspace)
    # Upload-pack sends only reachable objects. Never copy private refs, config
    # or dangling objects into the native task, including on a replay.
    git("-c", "core.logAllRefUpdates=false", "fetch", "--depth=1", "--no-tags",
        "--no-write-fetch-head", "--update-head-ok",
        (state / "base.git").as_uri(), "refs/heads/pilot:refs/heads/pilot", cwd=workspace)
    git("reset", "--hard", base, cwd=workspace)
    if git("rev-list", "--all", cwd=workspace).decode().splitlines() != [base]:
        raise ValueError("unexpected Git history in native checkout")


def prepare(args):
    separate(args.state, args.workspace)
    inventory, candidate = candidate_row(args.instance)
    statement, row = fetch_row(inventory, candidate)
    args.state.mkdir(mode=0o700)
    write(args.state / "dataset.json", [row])
    (args.state / "prompt.txt").write_bytes(statement.encode("utf-8"))
    base = candidate["base_commit"]
    bare = args.state / "base.git"
    git("init", "--bare", "--template=", "-b", "pilot", bare)
    git("--git-dir", bare, "fetch", "--no-tags", "--depth=1",
        "https://github.com/" + candidate["repo"] + ".git", base + ":refs/heads/pilot")
    make_checkout(args.state, args.workspace)


def capture_patch(state, workspace, output, base):
    # Ignore agent-owned refs, index, hooks and config, including any new commits.
    # The worker must run unprivileged after all agent processes have exited.
    args = ("--git-dir", state / "base.git", "--work-tree", workspace)
    objects = output / "objects"
    objects.mkdir(mode=0o700)
    context = {"cwd": workspace, "index": output / "index", "objects": objects,
               "alternates": state / "base.git/objects"}
    git(*args, "read-tree", base, **context)
    git(*args, "add", "-A", "--", ".", **context)
    return git(*args, "diff", "--cached", "--binary", "--full-index", "--no-ext-diff",
               "--no-textconv", base, "--", **context)


def pin_image(image, log):
    repo, manifest = image["repository"], image["platform_manifest_digest"]
    ref = repo + "@" + manifest
    tag = manifest.replace(":", "-")
    tagged = repo + ":" + tag
    inspect = ["docker", "image", "inspect", "--format", "{{.Id}}"]
    if subprocess.run([*inspect, ref], stdout=log, stderr=log).returncode:
        subprocess.run(["docker", "pull", "--platform", "linux/amd64", ref], check=True,
                       stdout=log, stderr=subprocess.STDOUT)
    subprocess.run(["docker", "tag", ref, tagged], check=True, stdout=log)
    image_id = subprocess.check_output([*inspect, ref]).strip()
    if subprocess.check_output([*inspect, tagged]).strip() != image_id:
        raise ValueError("local SWEBench image tag does not identify pinned image")
    return tag


def evaluate(args, row, image, grader, patch, log):
    source = args.harness_source
    if (git("-C", source, "rev-parse", "HEAD").decode().strip() != grader["commit"]
            or git("-C", source, "status", "--porcelain")):
        raise ValueError("a clean checkout of the pinned grading harness is required")
    tag = pin_image(image, log)
    instance = row["instance_id"]
    run_id = "pilot-" + uuid4().hex
    predictions = args.output / "predictions.json"
    write(predictions, [{"instance_id": instance, "model_name_or_path": MODEL,
                         "model_patch": patch.decode("utf-8")}])
    env = dict(os.environ, PYTHONPATH=str(source), PYTHONNOUSERSITE="1")
    command = [str(args.grader_python), "-m", grader["module"],
               "--dataset_name", str(args.state / "dataset.json"), "--instance_ids", instance,
               "--predictions_path", str(predictions), "--namespace", "swebench",
               "--instance_image_tag", tag, "--cache_level", "instance",
               "--max_workers", "1", "--timeout", str(args.timeout), "--run_id", run_id]
    subprocess.run(command, check=True, cwd=args.output, env=env, stdout=log, stderr=subprocess.STDOUT)
    summary = load(args.output / f"{MODEL}.{run_id}.json")
    if summary["submitted_ids"] != [instance] or summary["completed_ids"] != [instance]:
        raise ValueError("official harness did not complete the submitted instance")
    details = load(args.output / "logs/run_evaluation" / run_id / MODEL / instance / "report.json")
    detail = details[instance]
    resolved = summary["resolved_ids"] == [instance]
    if resolved != detail["resolved"]:
        raise ValueError("official aggregate and instance reports disagree")
    counts = {}
    for group in ("FAIL_TO_PASS", "PASS_TO_PASS"):
        expected = row[group] if isinstance(row[group], list) else json.loads(row[group])
        statuses = detail.get("tests_status", {}).get(group, {"success": [], "failure": []})
        passed, failed = statuses["success"], statuses["failure"]
        if resolved and (failed or sorted(passed) != sorted(expected)):
            raise ValueError("resolved report differs from official expected tests")
        counts[group] = {"expected": len(expected), "passed": len(passed), "failed": len(failed)}
    if resolved and not (detail["patch_successfully_applied"] and counts["FAIL_TO_PASS"]["expected"]):
        raise ValueError("resolved report lacks an applied patch or a regression test")
    return {"status": "accepted" if resolved else "unresolved", "tests": counts,
            "official_run_id": run_id}


def grade(args):
    separate(args.state, args.workspace)
    separate(args.output, args.workspace)
    separate(args.output, args.state)
    args.output.mkdir(mode=0o700)
    row, = load(args.state / "dataset.json")
    inventory, candidate = candidate_row(row["instance_id"])
    image, grader = grading_pins(inventory, candidate)
    if row["base_commit"] != candidate["base_commit"]:
        raise ValueError("private state and inventory disagree")
    result = dict(instance_id=row["instance_id"], base_commit=row["base_commit"],
                  dataset_revision=inventory["revision"], grader_commit=grader["commit"],
                  image_manifest=image["platform_manifest_digest"], status="grader_error")
    with (args.output / "grader.log").open("w") as log:
        try:
            patch = capture_patch(args.state, args.workspace, args.output, row["base_commit"])
            (args.output / "model.patch").write_bytes(patch)
            result.update(patch_sha256=digest(patch), patch_bytes=len(patch))
            if patch:
                result.update(evaluate(args, row, image, grader, patch, log))
            else:
                result["status"] = "empty_patch"
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            print(error, file=log)
    write(args.output / "result.json", result)
    print(result["status"])
    return {"accepted": 0, "grader_error": 2}.get(result["status"], 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="action", required=True)
    for action in ("prepare", "checkout", "grade"):
        sub = subs.add_parser(action)
        sub.add_argument("--state", type=Path, required=True)
        sub.add_argument("--workspace", type=Path, required=True)
        if action == "prepare":
            sub.add_argument("--instance", required=True)
        if action == "grade":
            sub.add_argument("--output", type=Path, required=True)
            sub.add_argument("--harness-source", type=Path, required=True)
            sub.add_argument("--grader-python", type=Path, required=True)
            sub.add_argument("--timeout", type=int, default=600)
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error("run the benchmark worker as an unprivileged grading user")
    os.umask(0o077)
    for k, v in vars(args).items():
        if isinstance(v, Path):
            # A venv interpreter is commonly a symlink to system Python.
            setattr(args, k, v.absolute() if k == "grader_python" else v.resolve())
    if args.action == "prepare":
        prepare(args)
    elif args.action == "checkout":
        make_checkout(args.state, args.workspace)
    else:
        if args.timeout < 1:
            parser.error("timeout must be positive")
        return grade(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
