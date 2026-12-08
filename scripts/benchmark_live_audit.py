"""Recompute pooled distributions and placement counts using fixed private measurement receipts."""
from collections import Counter, defaultdict
import hashlib
import json
import re
from statistics import mean

from benchmark_budget import _reservation
from benchmark_live_results import quantile, trial_summary
from followup09.archive import open_source


def summary(values):
    if not values:
        return {"n": 0}
    return {"n": len(values), "mean": mean(values), "min": min(values), "max": max(values),
            **{key: quantile(values, p) for key, p in (("p10", .1), ("median", .5), ("p90", .9), ("p95", .95))}}


def compile_audit(status, fetch):
    cells = {}
    lower = upper = settled = posted = count = holds = 0
    reservations = set()
    planned = [{"id": "live-pilot", "block": 0, "load": "low", "policy": "B3", "agents": 1},
               *status["design"]["schedule"]]
    for item, published in zip(planned, status["attempts"]):
        raw = fetch(item["id"])
        expected = status["design"]["roster"][:item["agents"]]
        if [a["instance_id"] for a in raw["agents"]] != expected or trial_summary(item, raw) != published:
            raise ValueError("raw receipts do not reproduce the published trial")
        count += 1
        key = "pilot" if item["block"] == 0 else item["load"] + "-" + item["policy"]
        series, checks = cells.setdefault(key, (defaultdict(list), Counter()))
        scheduling_class = 0 if item["policy"] == "B1" else 7
        timed = [a for a in raw["agents"] if type(a.get("started_ns")) is int and type(a.get("finished_ns")) is int]
        checks["common_native_interval"] += int(len(timed) == len(expected)
                                               and max(a["started_ns"] for a in timed) < min(a["finished_ns"] for a in timed))
        observer = raw.get("observer", {})
        service_groups = [g for g in observer.get("enrollment", {}).get("groups", []) if g["kind"] == "service"]
        for g in service_groups:
            service = g["roles"].get("service", {})
            checks["services_observed"] += 1
            checks["services_verified"] += int(len(g["expected_cpus"]) == 1
                and g["expected_cpus"][0] in status["design"]["host"]["service_cpus"] and service.get("checks", 0) > 0
                and service.get("invalid_checks") == 0)
        workers = raw.get("background", [])
        checks["worker_trials_verified"] += int(len(workers) == (4 if item["load"] == "moderate" else 0)
                                                and not raw.get("infrastructure_error"))
        for w in workers:
            verified = (w.get("period_ms"), w.get("busy_ms"), w.get("phase_origin_ns"), w.get("phase_clock")) == (
                40, 10, 0, "CLOCK_MONOTONIC") and w.get("policy") == scheduling_class and w.get("affinity") == [2, 4]
            checks["workers_observed"] += 1
            checks["workers_verified"] += int(verified and w.get("enrollment", {}).get("ok") is True
                                               and w.get("iterations", 0) > 0 and w.get("cpu_ns", 0) > 0)
        provider_events = []
        for a in raw["agents"]:
            start, end = a.get("started_ns"), a.get("finished_ns")
            if type(start) is int and type(end) is int and 0 < start <= end:
                series["time_to_exit_s"].append((end - start) / 1e9)
                if a.get("execution_completed"):
                    series["individual_completion_s"].append((end - start) / 1e9)
            checks["native_affinity_and_class"] += int(a.get("affinity") == [2, 4] and a.get("policy") == scheduling_class)
            checks["native_lifetimes_reconciled"] += int(a.get("lifetime_verified") is True)
            checks["completed_and_accepted"] += int(bool(a.get("execution_completed")) and a.get("grade") == "accepted")
            checks["incomplete_and_accepted"] += int(not a.get("execution_completed") and a.get("grade") == "accepted")
            checks["incomplete_and_empty"] += int(not a.get("execution_completed") and a.get("grade") == "empty_patch")
            if type(a.get("model_requests")) is int:
                checks["native_request_hooks"] += a["model_requests"]
                checks["native_request_counts_available"] += 1
            if type(a.get("tool_cpu_ns")) is int:
                series["tool_cpu_s"].append(a["tool_cpu_ns"] / 1e9)
            for r in a["requests"]:
                posted += int(r.get("posted") is True)
                if "reservation" in r:
                    if r["reservation"] in reservations:
                        raise ValueError("duplicate request reservation in raw receipts")
                    reservations.add(r["reservation"])
                    if "amounts" not in r:
                        holds += _reservation(r["settings"]["max_output_tokens"])
                if r.get("posted") is True and "start_ns" in r and "end_ns" in r:
                    provider_events.extend(((r["start_ns"], 1), (r.get("terminal_ns", r["end_ns"]), -1)))
                if "amounts" in r:
                    settled += 1
                    lower += r["amounts"]["lower_cost_nanousd"]
                    upper += r["amounts"]["upper_cost_nanousd"]
                if "terminal_ns" in r:
                    series["remote_response_s"].append((r["terminal_ns"] - r["start_ns"]) / 1e9)
                if "start_ns" in r:
                    series["reservation_delay_s"].append((r["start_ns"] - r["received_ns"]) / 1e9)
        if provider_events:
            active = peak = 0
            for _, delta in sorted(provider_events):
                active += delta
                peak = max(peak, active)
            series["peak_inflight_requests"].append(peak)
        if published["makespan_s"] is not None:
            series["makespan_s"].append(published["makespan_s"])
    budget = status["budget"]
    if settled > budget["settled_attempts"] or lower > budget["lower_cost_nanousd"] or upper > budget["upper_cost_nanousd"]:
        raise ValueError("per-request accounting exceeds the round ledger")
    exact = (settled == budget["settled_attempts"] and lower == budget["lower_cost_nanousd"]
             and upper == budget["upper_cost_nanousd"] and not budget["unsettled_attempts"])
    accounted = (reservations == set(range(1, budget.get("reserved_attempts", 0) + 1))
                 and settled == budget["settled_attempts"] and lower == budget["lower_cost_nanousd"]
                 and upper + holds == budget["upper_cost_nanousd"])
    return {"trials_reconstructed_including_pilot": count, "receipt_posts": posted,
            "terminal_receipts": settled, "terminal_lower_nanousd": lower, "terminal_upper_nanousd": upper,
            "outstanding_hold_nanousd": holds, "ledger_reconciled_including_holds": accounted,
            "all_charges_settled": exact, "groups": {key: {"checks": dict(checks),
                "distributions": {metric: summary(values) for metric, values in series.items()}}
                for key, (series, checks) in cells.items() if key != "pilot"}}


def export(output):
    from run_benchmark_cohort import write
    from report_live_evaluation import validate
    with open_source(output / "status.json", 0, 2 * 1024 * 1024) as f:
        status = json.load(f)
    validate(status)
    def fetch(tag):
        with open_source(output / "private" / (tag + ".json"), 0, 32 * 1024 * 1024) as f:
            return json.load(f)
    checked = compile_audit(status, fetch)
    inodes = set()
    checkouts = 0
    for trial in status["attempts"]:
        for instance in status["design"]["roster"][:trial["agents"]]:
            proof = output / "private" / trial["id"] / (instance + "-initial-source.json")
            if not proof.exists():
                continue
            with open_source(proof, 0, 8192) as f:
                source = json.load(f)
            if ((source["instance_id"], source["clean"], source["remotes"], source["git_head"]) !=
                    (instance, True, 0, status["design"]["commits"][instance])):
                raise ValueError("initial checkout differs from its assigned clean commit")
            checkouts += 1
            inodes.add((source["workspace_dev"], source["workspace_inode"]))
    checked.update(clean_pinned_checkouts=checkouts, distinct_initial_workspaces=len(inodes))
    namespace = output / "protocols/native-tools-v3-stable-home"
    runtime_sources = {}
    for folder in sorted(namespace.glob("runtime-*")):
        if not re.fullmatch(r"runtime-[a-f0-9]{24}", folder.name):
            raise ValueError("unexpected runtime archive name")
        components = {}
        for name in ("benchmark_live_relay", "benchmark_stream", "benchmark_budget", "benchmark_e2e_launch",
                     "benchmark_e2e_native", "benchmark_e2e_policy", "benchmark_native_session", "benchmark_trial",
                     "run_live_evaluation"):
            with open_source(folder / (name + ".py"), 0, 1024 * 1024) as f:
                components[name] = hashlib.sha256(f.read()).hexdigest()
        runtime_sources[folder.name] = components
    checked["retained_runtime_sha256"] = runtime_sources
    target = output / "distributions.json"
    write(target, checked)
    target.chmod(0o444)
    return checked["trials_reconstructed_including_pilot"]
