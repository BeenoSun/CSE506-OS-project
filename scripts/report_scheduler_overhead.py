#!/usr/bin/env python3
"""Reduce Follow-up 13 screened host receipts to CPU seconds and ratios of sums."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs/figures/overhead"
SPOOL = Path("/var/lib/cse506-followup13")
PROGRAM_GROUPS = {"runtime_waking": "readiness", "agent_enqueue": "enqueue", "agent_dispatch": "dispatch",
                  "agent_select_cpu": "dispatch", "policy_process_exit": "kernel_other", "agent_running": "kernel_other"}
SETUP = {"agent_init", "agent_exit"}
KERNEL = ("readiness", "enqueue", "dispatch", "kernel_other")
USER = ("hooks", "state", "stack", "user_other")
LABEL = dict(readiness="Readiness detection", enqueue="Enqueue", dispatch="Dispatch and CPU selection",
             kernel_other="Other callbacks", hooks="Lifecycle helpers", state="State management",
             stack="Stack classification", user_other="Other loader work", kernel="Kernel-side total",
             userspace="User-space total")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def programs(first, last):
    old, new = first["programs"], last["programs"]
    require(set(old) == set(new) == set(PROGRAM_GROUPS) | SETUP, "unexpected attached program set")
    require(len({r["id"] for r in old.values()}) == len(old), "duplicate program ID")
    rows = {}
    for name, start in old.items():
        end = new[name]
        require(start["id"] == end["id"] > 0 and start["type"] == end["type"], "program identity changed")
        delta = {k: end[k] - start[k] for k in ("count", "ns", "inner_count", "inner_ns")}
        require(min(delta.values()) >= 0, "program counter regressed")
        row = dict(id=start["id"], type=start["type"], raw=delta, count=None, ns=None)
        if name in SETUP:
            require(delta["count"] == delta["ns"] == 0, "unexpected setup callback inside measured interval")
            row["method"] = "outside interval"
        elif first["stats_enabled"] and last["stats_enabled"] and delta["count"] > 0 and delta["ns"] > 0:
            row.update(method="kernel info", ns=delta["ns"], count=delta["count"])
        elif first["inner_enabled"] and delta["inner_count"] > 0 and delta["inner_ns"] > 0:
            row.update(method="callback body", ns=delta["inner_ns"], count=delta["inner_count"])
        else:
            row["method"] = "unavailable"
        rows[name] = row
    return rows


def ratios(costs, reference_ns):
    require(reference_ns > 0, "nonpositive workload CPU denominator")
    return {k: None if v is None else 100 * v / reference_ns for k, v in costs.items()}


def reduce_trial(receipt):
    require(receipt["native_valid"] and receipt["clean_detach"] and receipt["host_stats_restored"]
            and receipt["enrollment"] and len(receipt["agents"]) == 5, "invalid trial or host cleanup")
    measure = receipt["measurement"]
    first, last = measure["snapshots"]
    require(first["sequence"] == 1 and last["sequence"] == 2
            and first["monotonic_ns"] <= receipt["start_ns"] < receipt["end_ns"] <= last["monotonic_ns"],
            "measurement interval differs from gated executions")
    rows = programs(first, last)
    missing = [n for n in PROGRAM_GROUPS if rows[n]["ns"] is None]
    costs = {}
    for group in KERNEL:
        values = [rows[n]["ns"] for n, g in PROGRAM_GROUPS.items() if g == group and rows[n]["ns"] is not None]
        costs[group] = sum(values) if values else None
    # Preserve missing program names and label the covered total in partial collections.
    covered = [costs[k] for k in KERNEL if costs[k] is not None]
    costs["kernel"] = sum(covered) if covered else None
    loader = last["loader_ns"] - first["loader_ns"]
    state = last["state_ns"] - first["state_ns"]
    learn = last["learn_ns"] - first["learn_ns"]
    hooks = measure["hooks"]
    cgroup_ns = measure["cgroup_delta_us"]["usage_usec"] * 1000
    reference = cgroup_ns - hooks["cpu_ns"]
    require(min(loader, hooks["cpu_ns"], hooks["n"], reference) > 0 and 0 <= state + learn <= loader
            and 0 < hooks["notify_ns"] + hooks["validation_tree_ns"] <= hooks["cpu_ns"], "CPU components overlap or regress")
    for row in rows.values():
        row["percent"] = None if row["ns"] is None else 100 * row["ns"] / reference
    costs.update(hooks=hooks["cpu_ns"] - hooks["validation_tree_ns"], state=state, stack=learn,
                 user_other=loader-state-learn)
    costs["userspace"] = sum(costs[k] for k in USER)
    loader_rusage = 1000 * (last["user_us"] + last["system_us"] - first["user_us"] - first["system_us"])
    wait = 1000 * sum(v["user"] + v["system"] for v in measure["wait4_us"])
    require(abs(loader-loader_rusage) <= 100_000 and len(measure["wait4_us"]) == 5,
            "loader process clock or five native wait records do not reconcile")
    return dict(id=receipt["session_id"], makespan_ns=receipt["makespan_ns"], tree_ns=cgroup_ns, wait4_ns=wait,
                reference_ns=reference, hook_total_ns=hooks["cpu_ns"], validation_tree_ns=hooks["validation_tree_ns"],
                hook_method=hooks["method"], notify_ns=hooks["notify_ns"], hooks=hooks["n"], loader_ns=loader,
                loader_rusage_ns=loader_rusage, programs=rows, missing_programs=missing, costs_ns=costs,
                percent=ratios(costs, reference), bracket_ns=[receipt["start_ns"]-first["monotonic_ns"],
                last["monotonic_ns"]-receipt["end_ns"]])


def pool(trials):
    require(len(trials) == 3 and len({t["id"] for t in trials}) == 3, "expected three distinct valid trials")
    # Only pool comparable coverage. Unknown CPU time stays explicitly missing.
    require(all(set(t["missing_programs"]) == set(trials[0]["missing_programs"]) for t in trials),
            "program coverage differs among trials")
    costs = {k: None if any(t["costs_ns"][k] is None for t in trials) else sum(t["costs_ns"][k] for t in trials)
             for k in (*KERNEL, *USER, "kernel", "userspace")}
    totals = {k: sum(t[k] for t in trials) for k in ("reference_ns", "tree_ns", "wait4_ns", "hook_total_ns",
              "validation_tree_ns", "notify_ns", "loader_ns", "hooks")}
    pooled_programs = {}
    for name in trials[0]["programs"]:
        rows = [t["programs"][name] for t in trials]
        available = all(row["ns"] is not None for row in rows)
        ns = sum(row["ns"] for row in rows) if available else None
        pooled_programs[name] = dict(ids=[row["id"] for row in rows], ns=ns,
                                     count=sum(row["count"] for row in rows) if available else None,
                                     percent=None if ns is None else 100 * ns / totals["reference_ns"])
    return dict(**totals, costs_ns=costs, percent=ratios(costs, totals["reference_ns"]), programs=pooled_programs,
                missing_programs=trials[0]["missing_programs"])


def extract(spool):
    def read(path):
        return json.loads(path.read_bytes())
    design = read(spool / "design.json")
    status = read(spool / "status.json")
    require(status["state"] == "completed" and len(status["completed"]) == status["planned"] == 3,
            "three completed validated trials are required")
    receipts, hashes = [], {}
    for rep, tag in enumerate(status["completed"], 1):
        path = spool / "trials" / (tag + ".json")
        raw = path.read_bytes()
        receipt = json.loads(raw)
        require(tag.startswith(f"v2-f09-overhead-r{rep}-a") and receipt["session_id"] == tag, "unexpected repetition")
        require([a["instance_id"] for a in receipt["agents"]] == design["roster"], "roster changed")
        receipts.append(receipt)
        hashes[tag] = sha256(raw).hexdigest()
    trials = [reduce_trial(r) for r in receipts]
    invalid = [read(path) for path in sorted((spool / "trials").glob("*.json")) if path.stem not in hashes]
    return dict(schema="cse506-followup13-v1", design=design, receipt_sha256=hashes, receipts=receipts,
                invalid_attempts=invalid, trials=trials, pooled=pool(trials))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spool", type=Path, default=SPOOL)
    parser.add_argument("--output", type=Path, default=OUT / "data.json")
    args = parser.parse_args()
    data = extract(args.spool)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
