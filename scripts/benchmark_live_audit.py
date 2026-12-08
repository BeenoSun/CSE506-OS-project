"""Recompute pooled distributions and placement counts using fixed private measurement receipts."""
from collections import Counter, defaultdict
import hashlib
import json
import re
from statistics import mean

from benchmark_budget import _reservation
from benchmark_live_results import quantile, trial_summary
from followup09.archive import open_source


def receipt_digest(receipt):
    canonical = json.dumps(receipt, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(canonical).hexdigest()


def summary(values):
    if not values:
        return {"n": 0}
    return {"n": len(values), "mean": mean(values), "min": min(values), "max": max(values),
            **{key: quantile(values, p) for key, p in (("p10", .1), ("median", .5), ("p90", .9), ("p95", .95))}}


def ledger_exposure(entries, opening, closing):
    """Reconstruct the bound after every reservation and settlement in append order."""
    if next(entries, None) != {"ledger": "followup10-live-standard-v1"}:
        raise ValueError("unexpected live ledger header")
    outstanding = {}
    reserved = settled = lower = upper = overall_peak = extension_peak = peak_holds = 0
    extension_started = False
    def reconcile(snapshot):
        if (reserved, settled, len(outstanding), lower, upper) != tuple(snapshot[k] for k in
                ("reserved_attempts", "settled_attempts", "unsettled_attempts", "lower_cost_nanousd", "upper_cost_nanousd")):
            raise ValueError("ordered ledger differs from the cumulative checkpoint")
    for entry in entries:
        number = entry["attempt"]
        if "cap" in entry:
            if number == opening["reserved_attempts"] + 1:
                reconcile(opening)
                extension_started = True
            if number != reserved + 1 or not 0 < entry["cap"] <= closing["output_token_limit"]:
                raise ValueError("nonsequential reservation or invalid output cap")
            outstanding[number] = _reservation(entry["cap"])
            upper += outstanding[number]
            reserved += 1
        else:
            held = outstanding.pop(number, None)
            low, high = entry["lower_cost_nanousd"], entry["upper_cost_nanousd"]
            if held is None or not 0 <= low <= high <= held:
                raise ValueError("settlement exceeds the reserved maximum")
            lower += low
            upper += high - held
            settled += 1
        if upper > closing["authorized_max_nanousd"]:
            raise ValueError("ledger exceeded the cumulative ceiling between checkpoints")
        overall_peak = max(overall_peak, upper)
        if extension_started:
            extension_peak = max(extension_peak, upper)
            peak_holds = max(peak_holds, len(outstanding))
    if not extension_started:
        reconcile(opening)
    reconcile(closing)
    return dict(campaign_peak_upper_nanousd=overall_peak, high_peak_upper_nanousd=extension_peak,
                high_peak_simultaneous_holds=peak_holds, ordered_reservations_verified=reserved,
                ordered_settlements_verified=settled)


def compile_audit(status, fetch):
    from run_live_evaluation import assignments

    cells = {}
    lower = upper = settled = posted = count = holds = 0
    reservations = set()
    planned = assignments(status["design"])
    opening = status["design"].get("opening_budget", {})
    previous_budget = opening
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
        checks["worker_trials_verified"] += int(len(workers) == (0 if item["load"] == "low" else 4)
                                                and not raw.get("infrastructure_error"))
        for w in workers:
            verified = (w.get("period_ms"), w.get("busy_ms"), w.get("phase_origin_ns"), w.get("phase_clock")) == (
                40, 10, 0, "CLOCK_MONOTONIC") and w.get("policy") == scheduling_class and w.get("affinity") == [2, 4]
            if item["load"] == "high":
                p = raw.get("pressure", {})
                verified = (w.get("load_mode") == "continuous" and w.get("target_duty_fraction") == 1
                            and w.get("policy") == scheduling_class and w.get("affinity") == status["design"]["host"]["workload_cpus"]
                            and w.get("stopped_by_driver") is True and p.get("start_ns") is not None
                            and w["started_ns"] <= p["start_ns"] < p["end_ns"] <= w["finished_ns"])
            checks["workers_observed"] += 1
            checks["workers_verified"] += int(verified and w.get("enrollment", {}).get("ok") is True
                                               and w.get("iterations", 0) > 0 and w.get("cpu_ns", 0) > 0)
        provider_events = []
        if item["load"] == "high":
            pressure = raw.get("pressure", {})
            windows = pressure.get("windows", [])
            if windows:
                if (windows[0]["start_ns"] != pressure["start_ns"] or windows[-1]["end_ns"] != pressure["end_ns"]
                        or any(a["end_ns"] != b["start_ns"] for a, b in zip(windows, windows[1:]))
                        or any(sum(w[k] for w in windows) != pressure[k] for k in ("elapsed_ns", "busy_ticks", "total_ticks"))):
                    raise ValueError("pressure windows do not partition the measured interval and CPU counters")
                checks["pressure_intervals_reconciled"] += 1
            for w in windows:
                if w["busy_fraction"] is not None:
                    series["window_cpu_busy_pct"].append(100 * w["busy_fraction"])
            before, after = raw.get("budget_before"), raw.get("budget_after")
            if before is not None and after is not None:
                if before != previous_budget:
                    raise ValueError("cumulative ledger snapshots do not join across high trials")
                previous_budget = after
                checks["budget_checkpoints_joined"] += 1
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
                if "hold_wait_ns" in r:
                    delay = r["hold_wait_ns"]
                    if not 0 <= delay <= r.get("start_ns", r["end_ns"]) - r["received_ns"] or (delay > 0) != (r["hold_denials"] > 0):
                        raise ValueError("hold wait is inconsistent with the relay request interval")
                    series["hold_wait_s"].append(delay / 1e9)
                    if r["hold_denials"]:
                        series["blocked_hold_wait_s"].append(delay / 1e9)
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
    new_settled = budget["settled_attempts"] - opening.get("settled_attempts", 0)
    new_lower = budget["lower_cost_nanousd"] - opening.get("lower_cost_nanousd", 0)
    new_upper = budget["upper_cost_nanousd"] - opening.get("upper_cost_nanousd", 0)
    if settled > new_settled or lower > new_lower or upper > new_upper:
        raise ValueError("per-request accounting exceeds the round ledger")
    exact = settled == new_settled and lower == new_lower and upper == new_upper and not budget["unsettled_attempts"]
    accounted = (reservations == set(range(opening.get("reserved_attempts", 0) + 1, budget.get("reserved_attempts", 0) + 1))
                 and settled == new_settled and lower == new_lower and upper + holds == new_upper)
    count_key = "high_trials_reconstructed" if opening else "trials_reconstructed_including_pilot"
    result = {count_key: count, "receipt_posts": posted,
            "terminal_receipts": settled, "terminal_lower_nanousd": lower, "terminal_upper_nanousd": upper,
            "outstanding_hold_nanousd": holds, "ledger_reconciled_including_holds": accounted,
            "all_charges_settled": exact, "groups": {key: {"checks": dict(checks),
                "distributions": {metric: summary(values) for metric, values in series.items()}}
                for key, (series, checks) in cells.items() if key != "pilot"}}
    if opening:
        result.update(status_sha256=receipt_digest(status), opening_upper_nanousd=opening["upper_cost_nanousd"],
                      opening_unsettled_attempts=opening["unsettled_attempts"],
                      cumulative_upper_nanousd=budget["upper_cost_nanousd"],
                      extension_charges_settled=accounted and not holds and
                      len(reservations) == settled)
    return result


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
    high = status["design"].get("phase") == "high"
    if high:
        with open_source(output.parent / "budget/usage.jsonl", 0, 4 * 1024 * 1024) as f:
            checked["ordered_ledger"] = ledger_exposure((json.loads(line) for line in f),
                                                        status["design"]["opening_budget"], status["budget"])
    namespace = (output.parent if high else output) / "protocols/native-tools-v3-stable-home"
    from report_live_evaluation import EVIDENCE
    extension_exists = high or (output / "high/private/design.json").exists()
    earlier_runtimes = (set(json.loads((EVIDENCE / "distributions.json").read_text())["retained_runtime_sha256"])
                        if extension_exists else set())
    runtime_sources = {}
    for folder in sorted(namespace.glob("runtime-*")):
        if not re.fullmatch(r"runtime-[a-f0-9]{24}", folder.name):
            raise ValueError("unexpected runtime archive name")
        if high and folder.name in earlier_runtimes:
            continue
        if not high and earlier_runtimes and folder.name not in earlier_runtimes:
            continue
        components = {}
        names = ("benchmark_live_relay", "benchmark_stream", "benchmark_budget", "benchmark_e2e_launch",
                     "benchmark_e2e_native", "benchmark_e2e_policy", "benchmark_native_session", "benchmark_trial",
                     "run_live_evaluation")
        if high:
            names += ("benchmark_e2e_observe", "benchmark_live_results")
        for name in names:
            with open_source(folder / (name + ".py"), 0, 1024 * 1024) as f:
                components[name] = hashlib.sha256(f.read()).hexdigest()
        runtime_sources[folder.name] = components
    checked["retained_runtime_sha256"] = runtime_sources
    target = output / "distributions.json"
    write(target, checked)
    target.chmod(0o444)
    return len(status["attempts"])
