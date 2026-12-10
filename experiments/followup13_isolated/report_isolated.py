#!/usr/bin/env python3
"""Reduce all three isolated Follow-up 13 trials from screened host receipts."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from report_scheduler_overhead import KERNEL, PROGRAM_GROUPS, USER, programs, ratios, require

OUT = ROOT / "docs/figures/overhead/isolated"
SPOOL = Path("/var/lib/cse506-followup13-isolated")
VARIANT = "followup13-isolated"
SCHEMA = "cse506-followup13-isolated-v1"
TAG = "v2-f09-overhead-isolated-r"
SUM_FIELDS = (
    "makespan_ns", "tree_ns", "tree_user_ns", "tree_system_ns", "wait4_ns",
    "reference_ns", "reference_user_ns", "reference_system_ns", "hooks",
    "full_parent_ns", "parent_user_ns", "parent_system_ns", "scheduler_descendants", "scheduler_descendants_ns",
    "scheduler_descendants_user_ns", "scheduler_descendants_system_ns", "guard_descendants", "guard_descendants_ns", "guard_ns",
    "guard_user_ns", "guard_system_ns", "gate_ns", "loader_ns", "loader_rusage_ns",
    "loader_diagnostic_state_ns", "loader_diagnostic_other_ns", "loader_functional_ns",
)


BOUNDARY_CPU = (
    "tree_ns", "wait4_ns", "full_parent_ns", "scheduler_descendants_ns", "guard_ns", "guard_descendants_ns",
    "gate_ns", "loader_ns", "loader_functional_ns", "loader_diagnostic_state_ns", "loader_diagnostic_other_ns",
)


def boundary_percent(row):
    return ratios({k: row[k] for k in BOUNDARY_CPU}, row["reference_ns"])


def encoded(value):
    return (json.dumps(value, indent=2, allow_nan=False) + "\n").encode()


def read(path):
    return json.loads(path.read_bytes())


def verify_design(design):
    require(design["campaign"] == design["variant"] == VARIANT and design["repetitions"] == 3,
            "expected the isolated three-trial campaign")
    require(design["policy"] == "B3" and design["response_budget"] == 4 and design["slice_ms"] == 2,
            "unexpected scheduler configuration")
    load = design["freeze"]
    require(load["workload_cpus"] == [2, 4] and load["workers"] == 4
            and load["worker_profile"] == {"period_ms": 40, "busy_ms": 10}, "unexpected contention setting")
    require(len(set(design["roster"])) == len(design["roster"]) == 5, "expected five distinct agents")


def validate_trial(receipt):
    require(receipt["native_valid"] and receipt["clean_detach"] and receipt["enrollment"]
            and receipt["host_stats_restored"], "unvalidated run or incomplete cleanup")
    require(len(receipt["agents"]) == 5 and all(a["grade"] == "accepted" and a["matching_patch"]
            and a["policy"] == 7 and a["affinity"] == [2, 4] and a["replay_outbound_requests"] == 0
            for a in receipt["agents"]), "fixed replay, enrollment or grading failed")
    require(receipt["workload_cpus"] == [2, 4] and len(receipt["workers"]) == 4
            and all(w["load_mode"] == "periodic" and (w["busy_ms"], w["period_ms"]) == (10, 40)
                    and w["cpu_ns"] > 0 for w in receipt["workers"])
            and receipt["pressure"]["sampled_excess_runnable_per_cpu"] > 0, "moderate contention unverified")
    m = receipt["measurement"]
    first, last = m["snapshots"]
    require(receipt["makespan_ns"] == receipt["end_ns"] - receipt["start_ns"]
            and first["sequence"] == 1 and last["sequence"] == 2 and first["monotonic_ns"]
            <= receipt["start_ns"] < receipt["end_ns"] <= last["monotonic_ns"], "unbracketed execution")
    require(m["enrolled"] == 5 and m["empty_at_end"] and m["excluded_services"]
            and len(m["wait4_us"]) == 5, "agent cgroup enrollment or lifetime incomplete")
    cls = receipt["classifier"]
    require(min(cls[key] for key in ("tcp_stacks", "exit_pipe_stacks", "tcp_candidates", "exit_pipe_candidates")) > 0
            and cls["lookup_failures"] == cls["update_failures"] == 0, "cold-stack learning failed")
    evidence = m["validation"]
    require(evidence["n_targets"] == 5 and evidence["authenticated_window_markers"] > 0
            and evidence["guard_reaped_before_policy"] == evidence["authenticated_policy_markers"] == m["hooks"]["n"] > 0,
            "native ownership or guard ordering unverified")
    require(evidence["request_opener_exit_matches"] == evidence["request_activations"]
            and evidence["tcp_stacks"] == cls["tcp_stacks"] and evidence["exit_pipe_stacks"] == cls["exit_pipe_stacks"],
            "cold classification or authenticated request opener unverified")
    for phase in ("request", "response"):
        require(evidence[f"{phase}_revocations"] > 0 and
                0 < evidence[f"{phase}_after_observed_publication"] <= evidence[f"{phase}_activations"],
                f"{phase} activation, stack publication or revocation unverified")
        key = f"{phase}_admits"
        require(evidence[key] == last[key] - first[key] > 0, f"{phase} admissions missing")
    end = receipt["accounting"]
    require(end["complete"] and end["admission_evidence"] == "phase_counters"
            and end["learning_ring_drops"] == 0 and end["learning_samples"] > 0
            and end["activation_witnesses"] == end["counted_activations"]
            == evidence["request_activations"] + evidence["response_activations"]
            and end["policy_admissions"] == evidence["request_admits"] + evidence["response_admits"],
            "classification, activations or admissions differ from terminal counters")


def agent_tree(m):
    """Subtract every hook thread and descendant once. Guard totals already include their descendants."""
    h = m["hooks"]
    require(h["method"] == "taskstats_exit" and h["n"] > 0, "full lifetime hook accounting required")
    parent_ns = (h["scheduler_user_us"] + h["scheduler_system_us"]) * 1000
    guard_ns = (h["guard_user_us"] + h["guard_system_us"]) * 1000
    desc_user, desc_system = (h["scheduler_descendants_user_us"] * 1000, h["scheduler_descendants_system_us"] * 1000)
    descendants = desc_user + desc_system
    guard_desc = 1000 * (h["guard_descendants_user_us"] + h["guard_descendants_system_us"])
    require(descendants == h["scheduler_descendants_cpu_ns"] >= 0 and 0 <= guard_desc <= guard_ns
            and guard_desc == h["guard_descendants_cpu_ns"], "helper descendant CPU disagrees")
    require(0 < h["gate_cpu_ns"] < parent_ns == h["full_parent_cpu_ns"]
            and h["scheduler_cpu_ns"] == parent_ns - h["gate_cpu_ns"] + descendants
            and guard_ns == h["guard_cpu_ns"] > 0, "helper lifetime split does not reconcile")
    cg = m["cgroup_delta_us"]
    require(all(cg[k] == m["cgroup_after"][k] - m["cgroup_before"][k] for k in cg)
            and abs(cg["usage_usec"] - cg["user_usec"] - cg["system_usec"]) <= 5, "cgroup totals disagree")
    tree_ns = cg["usage_usec"] * 1000
    reference = tree_ns - parent_ns - descendants - guard_ns
    reference_user = (cg["user_usec"] - h["scheduler_user_us"] - h["guard_user_us"]) * 1000 - desc_user
    reference_system = (cg["system_usec"] - h["scheduler_system_us"] - h["guard_system_us"]) * 1000 - desc_system
    require(min(reference, reference_user, reference_system) > 0, "nonpositive agent workload denominator")

    return dict(tree_ns=tree_ns, tree_user_ns=cg["user_usec"] * 1000, tree_system_ns=cg["system_usec"] * 1000,
                wait4_ns=1000 * sum(v["user"] + v["system"] for v in m["wait4_us"]),
                reference_ns=reference, reference_user_ns=reference_user, reference_system_ns=reference_system,
                hooks=h["n"], full_parent_ns=parent_ns, parent_user_ns=h["scheduler_user_us"] * 1000,
                parent_system_ns=h["scheduler_system_us"] * 1000, scheduler_descendants=h["scheduler_descendants"],
                scheduler_descendants_ns=descendants, scheduler_descendants_user_ns=desc_user,
                scheduler_descendants_system_ns=desc_system, guard_descendants=h["guard_descendants"],
                guard_descendants_ns=guard_desc, guard_ns=guard_ns,
                guard_user_ns=h["guard_user_us"] * 1000, guard_system_ns=h["guard_system_us"] * 1000,
                gate_ns=h["gate_cpu_ns"])


def reduce_trial(receipt):
    validate_trial(receipt)
    m = receipt["measurement"]
    first, last = m["snapshots"]
    h = m["hooks"]
    tree = agent_tree(m)
    reference = tree["reference_ns"]

    def delta(key):
        value = last[key] - first[key]
        require(value >= 0, f"{key} regressed")
        return value

    loader, raw_state, learn = [delta(k) for k in ("loader_ns", "state_ns", "learn_ns")]
    diag_state, diag_other = [delta(k) for k in ("diagnostic_state_ns", "diagnostic_other_ns")]
    state, other = raw_state - diag_state, loader - raw_state - learn - diag_other
    loader_functional = loader - diag_state - diag_other
    require(min(state, learn, other) >= 0 and loader_functional > 0, "loader timing scopes overlap or regress")
    loader_rusage = 1000 * (delta("user_us") + delta("system_us"))
    require(abs(loader - loader_rusage) <= 100_000, "loader clock disagrees with getrusage")
    rows = programs(first, last)
    require(all(rows[name]["ns"] is not None for name in PROGRAM_GROUPS),
            "incomplete steady-state BPF coverage for the isolated full-cost figure")
    for row in rows.values():
        row["percent"] = None if row["ns"] is None else 100 * row["ns"] / reference
    costs = {group: sum(rows[n]["ns"] for n, g in PROGRAM_GROUPS.items() if g == group) for group in KERNEL}
    costs["kernel"] = sum(costs.values())
    costs.update(hooks=h["scheduler_cpu_ns"], state=state, stack=learn, user_other=other)
    costs["userspace"] = sum(costs[k] for k in USER)
    require(costs["userspace"] == h["scheduler_cpu_ns"] + loader_functional, "userspace components disagree")
    trial = dict(id=receipt["session_id"], makespan_ns=receipt["makespan_ns"], **tree,
                loader_ns=loader, loader_rusage_ns=loader_rusage,
                loader_diagnostic_state_ns=diag_state, loader_diagnostic_other_ns=diag_other,
                loader_functional_ns=loader_functional, programs=rows, costs_ns=costs,
                percent=ratios(costs, reference), bracket_ns=[receipt["start_ns"] - first["monotonic_ns"],
                last["monotonic_ns"] - receipt["end_ns"]])
    trial["accounting_percent"] = boundary_percent(trial)
    return trial


def pool(trials):
    require(len(trials) == 3 and len({t["id"] for t in trials}) == 3, "three distinct trials required")
    totals = {k: sum(t[k] for t in trials) for k in SUM_FIELDS}
    costs = {k: sum(t["costs_ns"][k] for t in trials) for k in (*KERNEL, *USER, "kernel", "userspace")}
    pooled_programs = {}
    for name in trials[0]["programs"]:
        rows = [t["programs"][name] for t in trials]
        ids = [r["id"] for r in rows]
        methods = [r["method"] for r in rows]
        ns = sum(r["ns"] for r in rows) if name in PROGRAM_GROUPS else None
        count = sum(r["count"] for r in rows) if name in PROGRAM_GROUPS else None
        pooled_programs[name] = dict(ids=ids, methods=methods, ns=ns, count=count,
                                     percent=None if ns is None else 100 * ns / totals["reference_ns"])
    return dict(**totals, costs_ns=costs, percent=ratios(costs, totals["reference_ns"]),
                accounting_percent=boundary_percent(totals), programs=pooled_programs)


def summarize(design, receipts, hashes, invalid):
    verify_design(design)
    require(len(receipts) == len(hashes) == design["repetitions"], "three completed runs required")
    for rep, r in enumerate(receipts, 1):
        tag = r["session_id"]
        require(re.fullmatch(rf"{TAG}{rep}-a[1-3]", tag) and tag in hashes, "unexpected repetition")
        require(hashes[tag] == sha256(encoded(r)).hexdigest(), "screened receipt hash differs")
        require(r["variant"] == VARIANT and all(r[k] == design[k] for k in ("loader_sha256", "protocol_sha256")),
                "receipt belongs to another loader or protocol")
        require([a["instance_id"] for a in r["agents"]] == design["roster"], "agent roster changed")
    require(all(r.get("native_valid") is False for r in invalid), "unassigned valid trial in campaign")
    trials = [reduce_trial(r) for r in receipts]
    return dict(schema=SCHEMA, design=design, receipt_sha256=hashes, receipts=receipts,
                invalid_attempts=invalid, trials=trials, pooled=pool(trials))


def extract(spool):
    design, status = read(spool / "design.json"), read(spool / "status.json")
    require(status["state"] == "completed" and status["planned"] == len(status["completed"]) == 3,
            "three completed validated trials are required")
    receipts, hashes = [], {}
    for rep, tag in enumerate(status["completed"], 1):
        require(re.fullmatch(rf"{TAG}{rep}-a[1-3]", tag), "invalid campaign session ID")
        raw = (spool / "trials" / (tag + ".json")).read_bytes()
        parsed = json.loads(raw)
        require(parsed["session_id"] == tag, "receipt session ID differs")
        receipts.append(parsed)
        hashes[tag] = sha256(raw).hexdigest()
    invalid = [read(p) for p in sorted((spool / "trials").glob("*.json")) if p.stem not in hashes]
    return summarize(design, receipts, hashes, invalid)


def verify_release(path):
    release = read(path)
    require(release["schema"] == SCHEMA, "expected isolated Follow-up 13 evidence")
    keys = ("design", "receipts", "receipt_sha256", "invalid_attempts")
    reduced = summarize(*(release[k] for k in keys))
    require(reduced == release, "published reductions disagree with the screened receipts")
    return reduced


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--spool", type=Path, default=SPOOL)
    source.add_argument("--verify", type=Path, help="verify a public data.json directly from its embedded receipts")
    parser.add_argument("--output", type=Path, help="output JSON (defaults to the figure directory for acquisition)")
    args = parser.parse_args()
    if args.verify:
        data = verify_release(args.verify)
        print(f"Verified all three isolated trials, component totals and pooled percentages in {args.verify}")
    else:
        data = extract(args.spool)
    destination = args.output if args.verify else args.output or OUT / "data.json"
    if destination is not None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(encoded(data))


if __name__ == "__main__":
    main()
