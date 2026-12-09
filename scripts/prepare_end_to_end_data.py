#!/usr/bin/env python3
"""Reduce the original end-to-end clocks to publication statistics. Read-only, offline."""
import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import sha256
import json
from math import isclose
from pathlib import Path
from statistics import geometric_mean, mean, median
import sys

EVIDENCE = Path(__file__).resolve().parents[1] / "docs/evidence"
HIGH_REPLAY = Path("/var/lib/cse506-followup09/status.json")
LIVE = Path("/var/lib/cse506-followup10")
PANEL = {"tool_only": "replay-tool-heavy", "transition_only": "replay-tool-light", "mixed": "replay-mixed"}
LOADS = ("low", "moderate", "high")
POLICIES = ("B1", "B2", "B3")
NS = 1_000_000_000
PINS = {
    "followup08-reliability/snapshot.json": "13f02a52b302ba734857e9ded69467cec831062c886a1987a6f9e6d215814345",
    "followup08-heavy/analysis.json": "f127b9a2c9b05201026b2f8dcca93e03129f08a2137fa36641396e92956f4410",
    "followup09/status.json": "095c8c22738ae394ec668a3e227c2354cae5a33d6ae6827a464cd8b281f88c0f",
    "followup09/end-to-end-aggregate.json": "a192b315bb75343d04d5cb07457a7c68d1ffe2743cc03661d1e774ba7d42cefb",
    "followup10/status.json": "40265c405bb85ce1cb1829e73612051ba0f2e7c4b248d4b4e0f7b02f090c2e70",
    "followup10/analysis.json": "07e8a682c04fbc90920749e7a8e0d896e0e86a287b82517587e86be0de8c24e0",
    "followup10-high/status.json": "63291de378cd33763cfbf735c8df9100d496201cc80a0f796b3aff17b4954776",
    "followup10-high/analysis.json": "0cd8e0022dba8ed50d9fdb847ffe423abdbd173597ad2b533273cf9ea4fe5c31",
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def pinned(key, path=None):
    raw = (path or EVIDENCE / key).read_bytes()
    require(sha256(raw).hexdigest() == PINS[key], "source fingerprint differs: " + key)
    return json.loads(raw)


def quantile(values, p):
    """Linear interpolation at (n - 1) p, for already sorted observations."""
    pos = (len(values) - 1) * p
    left = int(pos)
    return values[left] + (pos - left) * (values[min(left + 1, len(values) - 1)] - values[left])


def tukey(samples):
    values = sorted(samples)
    q1, q3 = quantile(values, .25), quantile(values, .75)
    fence = 1.5 * (q3 - q1)
    lo = min(q1, next(x for x in values if x >= q1 - fence))
    hi = max(q3, next(x for x in reversed(values) if x <= q3 + fence))
    return dict(n=len(values), q1=q1, med=median(values), q3=q3, whislo=lo, whishi=hi,
                fliers=[x for x in values if x < lo or x > hi])


@dataclass
class Trial:
    policy: str
    assigned: int
    completed: int
    grades: Counter
    individuals: dict  # eligible task -> native process duration, ns
    makespan: int | None  # first native launch through last exit; includes incomplete live turns


def clock_bounds(agents):
    for a in agents:
        start, end = a["started_ns"], a["finished_ns"]
        require(type(start) is int and type(end) is int and 0 < start < end, "invalid native clock")
    require(max(a["started_ns"] for a in agents) < min(a["finished_ns"] for a in agents),
            "expected five overlapping native executions")
    durations = {a["instance_id"]: a["finished_ns"] - a["started_ns"] for a in agents}
    return durations, max(a["finished_ns"] for a in agents) - min(a["started_ns"] for a in agents)


def normalize(trials, roster, policies):
    """Denominators are local to this method, roster and load. Pool only after dividing per task."""
    baseline = [t for t in trials if t.policy == "B1" and t.makespan is not None]
    by_task = {task: [t.individuals[task] for t in baseline if task in t.individuals] for task in roster}
    require(baseline and all(by_task.values()), "missing matching B1 reference")
    refs = {task: median(values) for task, values in by_task.items()}
    makespan_ref = median(t.makespan for t in baseline)
    reference = dict(tasks={task: dict(n=len(by_task[task]), median_s=refs[task] / NS) for task in roster},
                     makespan=dict(n=len(baseline), median_s=makespan_ref / NS))
    cells = {}
    for policy in policies:
        rows = [t for t in trials if t.policy == policy]
        norm = [elapsed / refs[task] for t in rows for task, elapsed in t.individuals.items()]
        spans = [t.makespan for t in rows if t.makespan is not None]
        require(norm and spans, "missing observations for " + policy)
        grades = sum((t.grades for t in rows), Counter())
        cells[policy] = dict(attempts=len(rows), assigned=sum(t.assigned for t in rows),
                             completed=sum(t.completed for t in rows), grades=dict(sorted(grades.items())),
                             individual=tukey(norm), individual_geomean=geometric_mean(norm),
                             makespan=dict(n=len(spans), min=min(spans) / makespan_ref,
                                           med=median(spans) / makespan_ref, max=max(spans) / makespan_ref,
                                           median_s=median(spans) / NS))
    return dict(reference=reference, policies=cells)


def check_timing(values, published):
    seconds = sorted(t / NS for t in values)
    require(len(seconds) == published["n"], "timing sample count differs")
    for key, value in (("mean_s", mean(seconds)), ("median_s", median(seconds)), ("p90_s", quantile(seconds, .9))):
        require(isclose(value, published[key], rel_tol=1e-13), "clock does not reproduce public " + key)


def live_trial(raw, receipt, roster):
    agents = raw["agents"]
    require([a["instance_id"] for a in agents] == roster and len(roster) == 5, "live roster differs")
    durations, makespan = clock_bounds(agents)
    selected = {}
    for a in agents:
        completed = a.get("turn_completed") is True and a.get("returncode") == 0 and a.get("timed_out") is False
        require(a["execution_completed"] is completed and a["lifetime_verified"] is True, "live lifetime differs")
        if completed:
            selected[a["instance_id"]] = durations[a["instance_id"]]
    grades = Counter(a["grade"] for a in agents)
    require(len(selected) == receipt["completed"] and receipt["grades"] == grades and
            receipt["measured"] == len(durations) and receipt["makespan_s"] == makespan / NS and
            receipt["enrollment_verified"] and receipt["detached"] and receipt["issue"] is None,
            "live selection, placement, grades or makespan differ from the public receipt")
    check_timing(list(durations.values()), receipt["timing"])
    check_timing(list(selected.values()), receipt["completed_timing"])
    return Trial(receipt["policy"], len(agents), len(selected), grades, selected, makespan)


def live_data():
    """This mode reads only the fixed host receipts and emits anonymous grouped statistics."""
    result = {}
    for folder, base, loads in (("followup10", LIVE, LOADS[:2]), ("followup10-high", LIVE / "high", LOADS[2:])):
        status = pinned(folder + "/status.json", base / "status.json")
        roster = status["design"]["roster"]
        receipts = {a["id"]: a for a in status["attempts"] if a["block"] != 0}
        require(status["state"] == "completed" and len(receipts) == 20 * len(loads), "live schedule incomplete")
        for load in loads:
            trials = []
            for block in range(1, 11):
                for policy in ("B1", "B3"):
                    name = f"live-{load}-{block:02d}-{policy.lower()}"
                    receipt = receipts[name]
                    require((receipt["load"], receipt["block"], receipt["policy"]) == (load, block, policy),
                            "live block assignment differs")
                    raw = json.loads((base / "private" / (name + ".json")).read_bytes())
                    trials.append(live_trial(raw, receipt, roster))
            result[load] = normalize(trials, roster, ("B1", "B3"))
    return result


def replay_data(high_path):
    low = pinned("followup08-reliability/snapshot.json")
    high = pinned("followup09/status.json", high_path)
    rosters = low["design"]["compositions"]
    require(high["design"]["compositions"] == rosters and high["fixed_trajectory"] and
            high["gate_ok"] and high["state"] == "completed", "invalid high replay campaign")
    groups = defaultdict(list)
    for state, expected in ((low, 54), (high, 27)):
        rows, schedule = state["trials"], state["design"]["order"]
        require(len(rows) == len(schedule) == expected, "incomplete replay schedule")
        for row, slot in zip(rows, schedule, strict=True):
            require(all(row[k] == v for k, v in slot.items()), "replay trial differs from the clean schedule")
            comp = row["composition"]
            load = "moderate" if state is low and row["contention"] == "high" else row["contention"]
            agents = row["agents"]
            require(len(agents) == 5 and {a["instance_id"] for a in agents} == set(rosters[comp]), "replay roster differs")
            grades = Counter(a["grade"] for a in agents)
            completed = sum(a["replay_ok"] is True for a in agents)
            eligible, span = {}, None
            if row["ok"]:
                require(completed == 5 and grades == {"accepted": 5} and all(row["cleanup"].values()) and
                        all(a["ok"] and a["grade_ok"] and a["relay"]["outbound_post_attempts"] == 0 for a in agents),
                        "eligible replay failed validation")
                eligible, span = clock_bounds(agents)
            groups[comp, load].append(Trial(row["policy"], 5, completed, grades, eligible, span))
    panels = {name: {load: normalize(groups[comp, load], rosters[comp], POLICIES) for load in LOADS}
              for comp, name in PANEL.items()}

    # Compare independently recomputed ratios with the published analyses, at their original precision.
    for row in pinned("followup08-heavy/analysis.json")["summary"]:
        if row["contention"] == "high":
            continue
        cell = panels[PANEL[row["composition"]]][row["contention"]]["policies"][row["policy"]]
        require(cell["individual"]["n"] == row["normalized_individual_n"] and
                cell["makespan"]["n"] == row["normalized_makespan_n"] and
                isclose(cell["individual_geomean"], row["normalized_individual_geomean"], rel_tol=1e-13) and
                isclose(cell["makespan"]["med"], row["normalized_median_makespan"], rel_tol=1e-13),
                "low/moderate replay differs from the archived analysis")
    for row in pinned("followup09/end-to-end-aggregate.json")["high_cells"]:
        cell = panels[PANEL[row["composition"]]]["high"]["policies"][row["policy"]]
        require(cell["makespan"]["n"] == row["passed"] == 3 and cell["individual"]["n"] == row["normalized_agents"] and
                round(cell["individual_geomean"], 4) == row["individual_geomean_ratio"] and
                round(cell["makespan"]["med"], 4) == row["median_makespan_ratio"] and
                round(cell["makespan"]["median_s"], 3) == row["median_makespan_s"],
                "high replay differs from the clean published aggregate")
    return panels


def assemble(live, high_path):
    panels = replay_data(high_path)
    paired = {}
    for phase in ("followup10", "followup10-high"):
        for load, report in pinned(phase + "/analysis.json").items():
            for policy, old in report["cells"].items():
                cell = live[load]["policies"][policy]
                require(cell["attempts"] == old["trials"] and cell["individual"]["n"] == old["completed"] and
                        cell["assigned"] == old["assigned"] and cell["grades"] == old["grades"] and
                        cell["makespan"]["n"] == old["makespans"] and
                        isclose(cell["makespan"]["median_s"], old["median_makespan_s"], rel_tol=1e-13),
                        "live group differs from the published analysis")
            paired[load] = report["contrasts"]
    panels["live-mixed"] = live
    return dict(schema="cse506-end-to-end-figure-v1", source_sha256=PINS, panels=panels, live_paired=paired)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--live", action="store_true", help="read the protected live receipts and print only plot statistics")
    mode.add_argument("--assemble", type=Path, metavar="LIVE_STATS", help="combine grouped live statistics and replay clocks")
    parser.add_argument("--high-replay", type=Path, default=HIGH_REPLAY, help="pinned final high replay checkpoint")
    args = parser.parse_args()
    data = live_data() if args.live else assemble(json.loads(args.assemble.read_bytes()), args.high_replay)
    json.dump(data, sys.stdout, indent=2, allow_nan=False)
    print()
