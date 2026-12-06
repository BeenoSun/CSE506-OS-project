"""Admit a preselected reserve prefix after a completed native cohort has a measured shortfall."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from benchmark_protocol import (NATIVE_PROFILE, PILOTS, STABLE_HOME_PROFILE, STABLE_NATIVE_HOME_LAYOUT,
                                candidates_in_order)
from select_benchmark_trajectories import rank_candidates


INITIAL = "followup07-candidates.json"
RESERVE = "followup07-reserve-candidates.json"
HASHES = {INITIAL: "8a1edb5265bb4a2867856609fa028a6c30c839e10f91a827dab6ab8d13f613ae",
          RESERVE: "d11d13d9f0509e26e7169c97b2596aac4654ee0c56ace59ae9e619567337957f"}


class ReserveError(ValueError):
    """Fixed admission failure suitable for the public CLI."""


def encoded(value):
    return (json.dumps(value, indent=2, allow_nan=False) + "\n").encode("utf-8")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def draw(evidence, count):
    if count not in (30, 40, 50):
        raise ReserveError("invalid_reserve_prefix")

    def load(name):
        data = (evidence / name).read_bytes()
        if digest(data) != HASHES[name]:
            raise ReserveError("reserve_inventory_digest_mismatch")
        return json.loads(data)

    initial = load(INITIAL)
    if count == 30:
        return initial
    reserve = load(RESERVE)
    if initial != {**reserve, "candidates": reserve["candidates"][:30]}:
        raise ReserveError("reserve_initial_prefix_differs")
    return {**reserve, "candidates": reserve["candidates"][:count]}


def active_draw(evidence, reports, protocol):
    """Only a complete, atomically published admission can change future runs or reports."""
    count = 30
    for through in (40, 50):
        path = reports / f"reserve-{through}"
        if not path.exists():
            continue
        receipt = json.loads((path / "admission.json").read_bytes())
        manifest = draw(evidence, through)
        if (receipt.get("schema") != 1 or receipt["from_count"] != count or receipt["through_count"] != through
                or receipt["protocol_profile"] != protocol or receipt["workflow_profile"] != NATIVE_PROFILE
                or receipt["initial_inventory_sha256"] != HASHES[INITIAL] or receipt["reserve_draw_sha256"] != HASHES[RESERVE]
                or receipt["prior_inventory_sha256"] != digest(encoded(draw(evidence, count)))
                or receipt["inventory_sha256"] != digest(encoded(manifest))
                or (path / "inventory.json").read_bytes() != encoded(manifest)):
            raise ReserveError("conflicting_reserve_admission")
        count = through
    return draw(evidence, count)


def completed_ranking(snapshot, inventory, protocol):
    rows = snapshot["candidates"]
    if (protocol not in (NATIVE_PROFILE, STABLE_HOME_PROFILE)
            or snapshot.get("protocol_profile") != protocol
            or [r["instance_id"] for r in rows] != [r["instance_id"] for r in inventory["candidates"]]):
        raise ReserveError("reserve_requires_prior_native_cohort")
    if any(r.get("stage") not in ("graded", "done") or r.get("screening") not in ("accepted", "rejected")
           or r.get("workflow_profile") != NATIVE_PROFILE or r.get("protocol_profile", protocol) != protocol
           or (protocol == STABLE_HOME_PROFILE and r.get("native_home_layout") != STABLE_NATIVE_HOME_LAYOUT)
           for r in rows):
        raise ReserveError("reserve_requires_completed_native_screening")
    if not any(r["instance_id"] in PILOTS and r["screening"] == "accepted" and r.get("replay") == "passed"
               for r in rows):
        raise ReserveError("reserve_requires_validated_pilot")
    ranking = rank_candidates(rows)
    if ranking["status"] != "frozen" or not any(ranking["shortfall"].values()):
        raise ReserveError("reserve_requires_final_shortfall")
    if "selection" in snapshot and ranking != snapshot["selection"]:
        raise ReserveError("reserve_prior_selection_differs")
    return ranking


def check_lanes(rows, lanes):
    ordered = candidates_in_order(rows, NATIVE_PROFILE)
    if not lanes or any((r.get("client_cpu"), r.get("relay_cpu")) != tuple(lanes[i % len(lanes)])
                        for i, r in enumerate(ordered)):
        raise ReserveError("reserve_cpu_lanes_differ")


def verify_active_lanes(reports, count, lanes):
    if count > 30:
        receipt = json.loads((reports / f"reserve-{count}" / "admission.json").read_bytes())
        if receipt["cpu_lanes"] != [list(pair) for pair in lanes]:
            raise ReserveError("reserve_cpu_lanes_differ")


def admit(evidence, reports, protocol, through, snapshot, *, check_ready, group, lanes=None):
    """Caller owns the batch lock; publish a complete immutable receipt and copies of prior evidence."""
    prior = active_draw(evidence, reports, protocol)
    before = len(prior["candidates"])
    if through not in (40, 50) or through < before:
        raise ReserveError("invalid_reserve_progression")
    if through == before:
        return prior
    ranking = completed_ranking(snapshot, prior, protocol)
    if lanes is not None:
        check_lanes(snapshot["candidates"], lanes)
    expanded = draw(evidence, through)
    check_ready(expanded["candidates"][before:])
    receipt = {"schema": 1, "from_count": before, "through_count": through, "protocol_profile": protocol,
               "workflow_profile": NATIVE_PROFILE, "initial_inventory_sha256": HASHES[INITIAL],
               "reserve_draw_sha256": HASHES[RESERVE], "prior_inventory_sha256": digest(encoded(prior)),
               "inventory_sha256": digest(encoded(expanded)), "prior_shortfall": ranking["shortfall"],
               "prior_median_C": ranking["median_C"], "cpu_lanes": [list(pair) for pair in (lanes or [])]}
    files = {"admission.json": receipt, "inventory.json": expanded, "previous-snapshot.json": snapshot,
             "previous-selection.json": ranking}
    if "concurrent" in snapshot:
        files["previous-concurrent.json"] = snapshot["concurrent"]
    # Subdirectories and files are owned by the coordinator. The login group can read these
    # screened reports, while only the coordinator can change any admission state.
    with tempfile.TemporaryDirectory(dir=reports, prefix=".reserve-") as temporary:
        stage = Path(temporary) / "evidence"
        stage.mkdir(mode=0o700)
        for name, content in files.items():
            with (stage / name).open("xb") as out:
                out.write(encoded(content))
                out.flush()
                os.fchown(out.fileno(), -1, group)
                os.fchmod(out.fileno(), 0o440)
                os.fsync(out.fileno())
        os.chown(stage, -1, group)
        stage.chmod(0o750)
        fsync_dir(stage)
        stage.rename(reports / f"reserve-{through}")
        fsync_dir(reports)
    return expanded


def fsync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def coordinator_inventory(runner, evidence, through, prior_snapshot, lanes):
    """Called under the native round's existing lock, before publishing or scheduling a new wave."""
    active = active_draw(evidence, runner.reports, runner.protocol)
    before = len(active["candidates"])
    verify_active_lanes(runner.reports, before, lanes)
    if through is None or through == before:
        return active["candidates"]

    def prepared(rows):
        if any((runner.jobs / row["instance_id"]).exists() for row in rows):
            raise ReserveError("reserve_task_precedes_admission")
        account = runner.account
        script = evidence.parent.parent / "scripts/prepare_benchmark_sources.py"
        result = subprocess.run(
            [sys.executable, "-E", "-s", str(script), "--verify-only", "--first", str(before + 1),
             "--last", str(through), "--reserve-through", str(through)],
            user=account.pw_uid, group=account.pw_gid, extra_groups=[], cwd=account.pw_dir,
            env={"HOME": account.pw_dir, "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if result.returncode:
            raise ReserveError("reserve_sources_or_grading_pins_unverified")

    snapshot = prior_snapshot(active["candidates"])
    if (runner.root / "selection.json").is_file():
        snapshot["selection"] = json.loads((runner.root / "selection.json").read_bytes())
    proof = runner.root / "concurrent-verification.json"
    if proof.exists():
        from benchmark_concurrent_replay import matches_frozen_pool
        previous = json.loads(proof.read_bytes())
        if matches_frozen_pool(previous, rank_candidates(snapshot["candidates"]), snapshot["candidates"]):
            snapshot["concurrent"] = previous
    expanded = admit(evidence, runner.reports, runner.protocol, through, snapshot, check_ready=prepared,
                     group=runner.account.pw_gid, lanes=lanes)
    return expanded["candidates"]
