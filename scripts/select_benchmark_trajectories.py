#!/usr/bin/env python3
"""Rank a complete, single-configuration Follow-up 07 candidate manifest.

The JSON input is an array with one row per sampled instance, including candidates
still pending or skipped. Each row has instance_id and screening, plus optional
reason, replay and replay_reason. Accepted rows require the four integer counters
in METRICS. A 'passed' replay denotes successful independent replay validation.
"""
import argparse
from fractions import Fraction
import json
from pathlib import Path
import re
from statistics import median


TARGET = 5
MINUTE_NS = 60_000_000_000
METRICS = ("tool_cpu_ns", "wall_ns", "llm_to_tool", "tool_to_llm")
SCREENING = ("pending", "accepted", "rejected", "failed", "skipped")
REPLAY = ("pending", "passed", "failed")


def _measure(row):
    for key in METRICS:
        if key not in row:
            if row["screening"] == "accepted":
                raise ValueError(f"accepted candidate missing {key}")
        elif type(row[key]) is not int or row[key] < 0 or (key == "wall_ns" and row[key] == 0):
            raise ValueError(f"invalid {key}")
    if all(key in row for key in METRICS):
        return (Fraction(row["tool_cpu_ns"], row["wall_ns"]),
                Fraction((row["llm_to_tool"] + row["tool_to_llm"]) * MINUTE_NS, row["wall_ns"]))
    return None, None


def _distribution(values):
    if not values:
        return None
    return {"min": str(min(values)), "median": str(median(values)), "max": str(max(values))}


def rank_candidates(rows):
    """Return an order-independent, JSON-serializable ranking and screened audit."""
    if not isinstance(rows, list):
        raise ValueError("candidate manifest must be a JSON array")
    candidates = {}
    accepted = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("invalid candidate row")
        instance = row.get("instance_id")
        if not isinstance(instance, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}", instance):
            raise ValueError("invalid instance_id")
        if instance in candidates:
            raise ValueError("duplicate instance_id")
        screening, replay = row.get("screening"), row.get("replay", "pending")
        if screening not in SCREENING or replay not in REPLAY:
            raise ValueError("invalid screening or replay status")
        if screening != "accepted" and replay != "pending":
            raise ValueError("only independently accepted recordings can enter replay validation")
        cpu, frequency = _measure(row)
        report = {"instance_id": instance, "screening": screening, "replay": replay,
                  "C": str(cpu) if cpu is not None else None,
                  "F": str(frequency) if frequency is not None else None}
        report.update({key: row[key] for key in METRICS if key in row})
        for key in ("reason", "replay_reason"):
            if key in row:
                if not isinstance(row[key], str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", row[key]):
                    raise ValueError(f"expected a category code for {key}")
                report[key] = row[key]
        candidates[instance] = report
        if screening == "accepted":
            accepted[instance] = (cpu, frequency)

    # Replay failures affect availability, never the cutoff of the measured cohort.
    cpus = [cpu for cpu, _ in accepted.values()]
    cutoff = median(cpus) if cpus else None
    available = [instance for instance in accepted if candidates[instance]["replay"] != "failed"]
    tools = sorted(available, key=lambda i: (-accepted[i][0], i))[:TARGET]
    below = [i for i in available if i not in tools and accepted[i][0] < cutoff]
    transitions = sorted(below, key=lambda i: (-accepted[i][1], i))[:TARGET]
    for instance, row in candidates.items():
        if instance in tools:
            decision = "tool_intensive"
        elif instance in transitions:
            decision = "transition_intensive"
        elif row["screening"] != "accepted":
            decision = "screening_" + row["screening"]
        elif row["replay"] == "failed":
            decision = "replay_failed"
        elif accepted[instance][0] >= cutoff:
            decision = "outside_tool_quota_and_above_or_at_median"
        else:
            decision = "outside_transition_quota"
        row["decision"] = decision

    winners = tools + transitions
    if any(row["screening"] == "pending" for row in candidates.values()) or any(
            candidates[i]["replay"] != "passed" for i in winners):
        status = "provisional"
    elif winners:
        status = "frozen"
    else:
        status = "empty"
    return {"status": status, "eligible_count": len(accepted),
            "median_C": str(cutoff) if cutoff is not None else None,
            "distributions": {"C": _distribution(cpus),
                              "F": _distribution([f for _, f in accepted.values()])},
            "tool_intensive": tools, "transition_intensive": transitions,
            "shortfall": {"tool_intensive": TARGET - len(tools),
                          "transition_intensive": TARGET - len(transitions)},
            "candidates": [candidates[i] for i in sorted(candidates)]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    try:
        ranking = rank_candidates(json.loads(args.manifest.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        parser.exit(1, f"invalid candidate manifest: {exc}\n")
    print(json.dumps(ranking, indent=2))


if __name__ == "__main__":
    main()
