#!/usr/bin/env python3
"""Validate captured kernel-counter and workload evidence, not performance claims.

This checks consistency and required observations in logs. It does not authenticate
arbitrary input logs and cannot turn fabricated input into proof of a kernel run.
"""

import argparse
import json
from pathlib import Path
import sys

COUNTERS = ("init", "exit", "select_cpu", "enqueue", "dispatch", "running",
            "normal_enqueue", "boost_local", "boost_return", "expired",
            "no_credit", "id_mismatch", "normal_dispatch", "boost_dispatch",
            "fairness_turn")


class EvidenceError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise EvidenceError(message)


def integer(value):
    return isinstance(value, int) and not isinstance(value, bool)


def read_jsonl(path):
    rows = []
    for number, line in enumerate(Path(path).read_text().splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise EvidenceError(f"{path}:{number}: invalid JSON: {exc}") from exc
        require(isinstance(row, dict), f"{path}:{number}: expected JSON object")
        rows.append(row)
    require(rows, f"empty log: {path}")
    return rows


def verify(scheduler, workload, no_boost=False):
    require(not any(row.get("type") == "error" for row in scheduler + workload),
            "error record found")
    attached = [row for row in scheduler if row.get("type") == "attached"]
    require(len(attached) == 1, "expected exactly one scheduler attachment")
    require(attached[0].get("name") == "agent_demo", "unexpected scheduler name")
    require(attached[0].get("boosts_enabled") is (not no_boost), "boost mode mismatch")
    detached = [row for row in scheduler if row.get("type") == "detached"]
    require(len(detached) == 1 and detached[0].get("normal") is True,
            "missing graceful detach; scheduler may have aborted")
    require(detached[0].get("exit_code") == 0, "scheduler exited with error code")
    snapshots = [row.get("stats") for row in scheduler if row.get("type") == "stats"]
    require(snapshots, "missing BPF counter snapshots")
    previous = {key: 0 for key in COUNTERS}
    for snapshot in snapshots:
        require(isinstance(snapshot, dict), "stats must be an object")
        for key in COUNTERS:
            value = snapshot.get(key)
            require(integer(value) and value >= previous[key],
                    f"missing, invalid, or decreasing counter: {key}")
        previous = snapshot
    counters = snapshots[-1]
    for key in ("init", "enqueue", "dispatch", "running", "normal_enqueue", "normal_dispatch"):
        require(counters[key] > 0, f"no observed custom callback/queue activity: {key}")
    require(counters["id_mismatch"] == 0, "process association mismatch observed")
    require(counters["boost_dispatch"] <= counters["boost_local"] + counters["boost_return"],
            "more boosted dispatches than admissions")
    require(counters["enqueue"] == counters["normal_enqueue"] + counters["boost_local"] +
            counters["boost_return"], "enqueue classification accounting mismatch")
    events = [row for row in scheduler if row.get("type") == "event"]
    for phase in ("LOCAL", "WAIT", "RETURN", "CLEAR"):
        require(any(row.get("phase") == phase and row.get("result") == "OK" for row in events),
                f"no accepted synthetic {phase} event")
    if no_boost:
        for key in ("boost_local", "boost_return", "boost_dispatch"):
            require(counters[key] == 0, f"disabled policy still boosted: {key}")
    else:
        for key in ("boost_local", "boost_return", "boost_dispatch", "fairness_turn"):
            require(counters[key] > 0, f"agent signals did not produce observable preference: {key}")

    starts = [row for row in workload if row.get("type") == "start"]
    summaries = [row for row in workload if row.get("type") == "summary"]
    require(len(starts) == len(summaries) == 1, "missing or repeated workload start/summary")
    start, summary = starts[0], summaries[0]
    require(start.get("synthetic") is True and summary.get("synthetic") is True,
            "workload must be explicitly labeled synthetic")
    require(start.get("scheduler") == "agent_demo", "workload did not observe agent_demo")
    require(summary.get("ok") is True, "workload reported failure")
    for key in ("agents", "workers"):
        require(integer(start.get(key)) and start[key] > 0 and summary.get(key) == start[key],
                f"invalid workload population: {key}")
    require(integer(start.get("cpu")) and start["cpu"] >= 0 and summary.get("cpu") == start["cpu"],
            "invalid contention CPU")
    results = [row for row in workload if row.get("type") == "worker"]
    total = start["agents"] + start["workers"]
    require(len(results) == total and summary.get("completed_workers") == total,
            "not all workers completed")
    seen = set()
    agents = {}
    counts = {"agent": 0, "background": 0}
    for result in results:
        pid = result.get("pid")
        require(integer(pid) and pid > 0 and pid not in seen, "invalid or duplicate worker PID")
        seen.add(pid)
        kind = result.get("kind")
        require(kind in counts, "unknown worker kind")
        counts[kind] += 1
        require(result.get("completed") is True and result.get("synthetic") is True,
                f"worker {pid} incomplete or not labeled synthetic")
        require(result.get("cpu") == start["cpu"] and result.get("policy") == 7,
                f"worker {pid} did not join shared-CPU SCHED_EXT contention")
        require(integer(result.get("cpu_ns")) and result["cpu_ns"] > 0 and
                integer(result.get("rounds")) and result["rounds"] > 0,
                f"worker {pid} made no measured CPU progress")
        phases = result.get("events", {})
        require(isinstance(phases, dict), f"invalid worker {pid} events")
        for phase in ("LOCAL", "WAIT", "RETURN", "CLEAR"):
            count = phases.get(phase)
            require(integer(count) and (count > 0 if kind == "agent" else count == 0),
                    f"invalid {phase} count for {kind} worker {pid}")
        if kind == "agent":
            agents[pid] = result
    require(counts["agent"] == start["agents"] and counts["background"] == start["workers"],
            "worker kinds do not match declared population")
    accepted = {phase: 0 for phase in ("LOCAL", "WAIT", "RETURN", "CLEAR")}
    observed = {pid: dict.fromkeys(accepted, 0) for pid in agents}
    throttled = dict.fromkeys(agents, 0)
    for event in events:
        pid, phase, status = event.get("pid"), event.get("phase"), event.get("result")
        require(integer(pid) and pid in agents,
                "event sender is not an observed agent (background must remain unregistered)")
        require(phase in accepted and status in ("OK", "THROTTLED"),
                "invalid or rejected agent event")
        require(phase not in ("WAIT", "CLEAR") or status == "OK", "unexpected event throttling")
        observed[pid][phase] += 1
        accepted[phase] += status == "OK"
        throttled[pid] += status == "THROTTLED"
    for pid, result in agents.items():
        require(observed[pid] == result["events"], f"event counts do not match agent {pid}")
        require(integer(result.get("throttled")) and result["throttled"] == throttled[pid],
                f"throttle counts do not match agent {pid}")
    for phase, key in (("LOCAL", "boost_local"), ("RETURN", "boost_return")):
        require(counters[key] <= accepted[phase], f"more {phase} admissions than accepted events")
    return {"ok": True, "synthetic": True, "boosts_enabled": not no_boost,
            "cpu": start["cpu"], "completed_workers": total,
            "stats": counters, "claim": "callbacks and policy behavior observed; no speedup claim"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scheduler", required=True)
    parser.add_argument("--workload", required=True)
    parser.add_argument("--no-boost", action="store_true")
    args = parser.parse_args()
    try:
        result = verify(read_jsonl(args.scheduler), read_jsonl(args.workload), args.no_boost)
    except (EvidenceError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
