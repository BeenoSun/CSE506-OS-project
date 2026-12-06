#!/usr/bin/env python3
"""Prepare private, reusable base checkouts for the prospective SWE-bench pool."""

import argparse
import errno
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

from benchmark_grader import EVIDENCE, candidate_inventory, digest, git, grading_pins, prepare


def verify(directory, candidate):
    state, checkout = directory / "state", directory / "checkout"
    # Read bytes so CRLF in a dataset problem statement survives the check.
    prompt = (state / "prompt.txt").read_bytes()
    if digest(prompt) != candidate["problem_statement_sha256"]:
        raise ValueError("cached issue statement differs from inventory")
    grading_row, = json.loads((state / "dataset.json").read_text())
    if any(grading_row[key] != candidate[key] for key in ("instance_id", "base_commit", "repo", "version")):
        raise ValueError("cached grading row differs from inventory")
    base = candidate["base_commit"]
    if (git("rev-list", "--all", cwd=checkout).decode().splitlines() != [base]
            or git("rev-parse", "HEAD", cwd=checkout).decode().strip() != base
            or git("remote", cwd=checkout) or git("--no-optional-locks", "status", "--porcelain", "--ignored", cwd=checkout)):
        raise ValueError("candidate checkout differs from pristine, single-commit base")
    if (git("--git-dir", state / "base.git", "rev-list", "--all").decode().splitlines() != [base]
            or git("--git-dir", state / "base.git", "remote")):
        raise ValueError("private source repository differs from pinned base")


def prepare_one(cache, candidate, *, reserve_through=None):
    instance = candidate["instance_id"]
    target = cache / instance
    if target.is_dir():
        verify(target, candidate)
    else:
        with tempfile.TemporaryDirectory(dir=cache, prefix=f".{instance}-") as temporary:
            stage = Path(temporary) / "prepared"
            stage.mkdir(mode=0o700)
            prepare(SimpleNamespace(instance=instance, state=stage / "state",
                                    workspace=stage / "checkout", reserve_through=reserve_through))
            verify(stage, candidate)
            try:
                stage.rename(target)
            except OSError as error:
                if error.errno not in (errno.EEXIST, errno.ENOTEMPTY):
                    raise
                verify(target, candidate)
    print(f"{candidate['position']:02d} {instance} {candidate['base_commit']}", flush=True)


def verify_ready(cache, inventory, row):
    grading_pins(inventory, row, evidence=EVIDENCE)
    verify(cache / row["instance_id"], row)
    print(f"{row['position']:02d} {row['instance_id']} verified", flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path.home() / ".cache/cse506-followup07/sources")
    parser.add_argument("--first", type=int, default=1, help="first inventory position, inclusive")
    parser.add_argument("--last", type=int, help="last inventory position, inclusive")
    parser.add_argument("--reserve-through", type=int, choices=(40, 50))
    parser.add_argument("--verify-only", action="store_true", help="check existing source caches and grading image pins offline")
    args = parser.parse_args(argv)
    if os.geteuid() == 0:
        parser.error("run source preparation as the unprivileged cache owner")
    inventory = candidate_inventory(args.reserve_through, evidence=EVIDENCE)
    candidates = inventory["candidates"]
    last = len(candidates) if args.last is None else args.last
    if not 1 <= args.first <= last <= len(candidates):
        parser.error("requested position is outside the candidate sample")
    cache = args.cache.resolve()
    os.umask(0o077)
    if not args.verify_only:
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not cache.is_dir() or cache.stat().st_uid != os.getuid() or cache.stat().st_mode & 0o077:
        parser.error("source cache must be private to the preparation user")
    selected = candidates[args.first - 1:last]
    with ThreadPoolExecutor(max_workers=3) as workers:
        if args.verify_only:
            jobs = [workers.submit(verify_ready, cache, inventory, row) for row in selected]
        else:
            jobs = [workers.submit(prepare_one, cache, row, reserve_through=args.reserve_through) for row in selected]
        failures = 0
        for row, job in zip(selected, jobs):
            try:
                job.result()
            except Exception as error:
                print(row["instance_id"], str(error), file=sys.stderr)
                failures += 1
    return bool(failures)


if __name__ == "__main__":
    sys.exit(main())
