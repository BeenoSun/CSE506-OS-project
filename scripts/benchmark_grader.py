#!/usr/bin/env python3
"""Prepare a shallow pilot checkout and grade its final diff with pinned SWE-bench."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urlencode
from urllib.request import urlopen
from uuid import uuid4

EVIDENCE = Path(__file__).resolve().parents[1] / "docs/evidence"
MODEL = "gpt-6.2-sol"
RESERVE_PINS = "followup07-reserve-grader-pins.json"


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


def candidate_inventory(reserve_through=None, *, evidence=None):
    evidence = EVIDENCE if evidence is None else evidence
    if reserve_through is None:
        return load(evidence / "followup07-candidates.json")
    from benchmark_reserve import draw
    return draw(evidence, reserve_through)


def candidate_row(instance, reserve_through=None):
    inventory = candidate_inventory(reserve_through)
    candidates = {item["instance_id"]: item for item in inventory["candidates"]}
    if instance not in candidates:
        if reserve_through is None and (EVIDENCE / RESERVE_PINS).is_file():
            inventory, candidate = candidate_row(instance, 50)
            grading_pins(inventory, candidate)
            return inventory, candidate
        raise ValueError("instance is not in the pinned candidate inventory")
    return inventory, candidates[instance]


def validate_image(row, image):
    digests = (image["platform_manifest_digest"], image["index_digest"])
    if (image["instance_id"] != row["instance_id"] or image["base_commit"] != row["base_commit"] or
            row["image"] != image["repository"] + ":latest" or
            not all(isinstance(d, str) and re.fullmatch(r"sha256:[a-f0-9]{64}", d) for d in digests) or
            type(image["compressed_size_bytes"]) is not int or image["compressed_size_bytes"] <= 0):
        raise ValueError("candidate and grading pins disagree")


def reserve_images(evidence, primary):
    overlay = load(evidence / RESERVE_PINS)
    if any(overlay[key] != primary[key] for key in ("dataset", "grader", "platform")):
        raise ValueError("reserve and original grading environments disagree")
    images = overlay["instances"]
    if len(images) not in (10, 20):
        raise ValueError("reserve image pins require a complete 10- or 20-instance prefix")
    rows = candidate_inventory(30 + len(images), evidence=evidence)["candidates"][30:]
    for row, image in zip(rows, images, strict=True):
        validate_image(row, image)
    return images


def grading_pins(inventory, row, *, evidence=None):
    evidence = EVIDENCE if evidence is None else evidence
    primary = load(evidence / "followup07-grader-pins.json")
    expected = dict(repository=inventory["dataset"], revision=inventory["revision"], split=inventory["split"])
    if primary["dataset"] != expected:
        raise ValueError("candidate and grading dataset revisions disagree")
    images = primary["instances"]
    if row["position"] > 30:
        if not (evidence / RESERVE_PINS).is_file():
            raise ValueError("instance lacks a pinned reserve grading image")
        images = reserve_images(evidence, primary)
    matching = [image for image in images if image["instance_id"] == row["instance_id"]]
    if len(matching) != 1:
        raise ValueError("instance lacks a unique pinned grading image")
    validate_image(row, matching[0])
    return matching[0], primary["grader"]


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
    inventory, candidate = candidate_row(args.instance, getattr(args, "reserve_through", None))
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


def official_test_timeout(summary, logdir, instance, timeout):
    """Recognize the pinned harness's test-stage deadline, independently of candidate output."""
    expected = {"submitted_ids": [instance], "error_ids": [instance], "completed_ids": [],
                "resolved_ids": [], "unresolved_ids": [], "empty_patch_ids": []}
    if (not isinstance(summary, dict) or any(summary.get(key) != value for key, value in expected.items())
            or (logdir / "report.json").exists()):
        return False
    footer = f"\n\nTimeout error: {timeout} seconds exceeded.".encode()
    try:
        with (logdir / "test_output.txt").open("rb") as output:
            length = output.seek(0, os.SEEK_END)
            output.seek(max(0, length - len(footer)))
            if output.read() != footer:
                return False
        pattern = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} - INFO - Test runtime: ([\d_]+\.\d\d) seconds")
        exception = f"swebench.harness.utils.EvaluationError: {instance}: Test timed out after {timeout} seconds."
        runtimes, found_exception = [], False
        # EvaluationError.__str__ can log many recursive tracebacks before cleanup.
        # Read each host-log line so the earlier elapsed-time record survives this output.
        with (logdir / "run_instance.log").open(encoding="utf-8", errors="replace") as log:
            for line in log:
                line = line.rstrip("\r\n")
                if match := pattern.fullmatch(line):
                    runtimes.append(float(match[1].replace("_", "")))
                if line == exception:
                    found_exception = True
    except FileNotFoundError:
        return False
    return len(runtimes) == 1 and runtimes[0] >= timeout and found_exception


def timeout_result(run_id, timeout):
    return dict(status="unresolved", grade_reason="official_test_timeout", timeout_seconds=timeout,
                official_run_id=run_id)


def archived_timeout(output, identity, patch, timeout):
    # The coordinator keeps closed attempts adjacent to the new private output path.
    for archived in sorted(output.parent.glob(output.name + "-*"), reverse=True):
        if not re.fullmatch(re.escape(output.name) + r"-(failed|incomplete)-\d+", archived.name):
            continue
        receipt = archived / "result.json"
        if not receipt.is_file() or not (archived / "model.patch").is_file():
            continue
        try:
            old = load(receipt)
            if not isinstance(old, dict) or any(old.get(key) != value for key, value in identity.items()):
                continue
            if (archived / "model.patch").read_bytes() != patch:
                continue
            summaries = list(archived.glob(f"{MODEL}.pilot-*.json"))
            if len(summaries) != 1:
                continue
            run_id = summaries[0].name.removeprefix(MODEL + ".").removesuffix(".json")
            if not re.fullmatch(r"pilot-[a-f0-9]{32}", run_id):
                continue
            instance = identity["instance_id"]
            logdir = archived / "logs/run_evaluation" / run_id / MODEL / instance
            if (logdir / "patch.diff").read_bytes() == patch and official_test_timeout(
                    load(summaries[0]), logdir, instance, timeout):
                return timeout_result(run_id, timeout)
        except (FileNotFoundError, ValueError):
            continue
    return None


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
    logdir = args.output / "logs/run_evaluation" / run_id / MODEL / instance
    if official_test_timeout(summary, logdir, instance, args.timeout):
        return timeout_result(run_id, args.timeout)
    if summary["submitted_ids"] != [instance] or summary["completed_ids"] != [instance]:
        raise ValueError("official harness did not complete the submitted instance")
    details = load(logdir / "report.json")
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
                previous = archived_timeout(args.output, result, patch, args.timeout)
                result.update(previous or evaluate(args, row, image, grader, patch, log))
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
            sub.add_argument("--reserve-through", type=int, choices=(40, 50))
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
