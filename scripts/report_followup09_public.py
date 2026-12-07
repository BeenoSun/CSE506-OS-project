#!/usr/bin/env python3
"""Reduce local scheduling observations to group statistics, or render that aggregate alone."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

SOURCES = ("F08 policy", "F09 qualification", "F09 policy", "F09 diagnostic")
LOADS = ("low", "moderate", "high")
ROSTERS = ("tool_only", "transition_only", "mixed")
POLICIES = ("B1", "B2", "B3")
TRANSITIONS = ("M1", "M2", "early_M2_lead", "M3")
PROXIES = ("post_hook_to_first_cli_ns", "cli_end_to_next_pre_hook_ns")
PHASES = ("RESPONSE_READY", "REQUEST_READY")
MIN_REPETITIONS = 3


def group(row):
    key = row["source"], row["contention"], row["composition"], row["policy"]
    if not all(v in choices for v, choices in zip(key, (SOURCES, LOADS, ROSTERS, POLICIES), strict=True)):
        raise ValueError("unrecognised experiment group")
    return key


def count(n):
    if type(n) is not int or n < 0:
        raise ValueError("invalid event count")
    return n


def quantiles(values, repetitions, divisor, places=2):
    """Round durations and publish endpoints only when three distinct repetitions contribute."""
    n = count(values["n"])
    result = {"n": n, "repetitions": repetitions}
    if repetitions >= MIN_REPETITIONS and n >= MIN_REPETITIONS:
        result.update(median=round(values["median"] / divisor, places), p95=round(values["p95"] / divisor, places))
    return result


def local_inputs(folder):
    from report_scheduling_effectiveness import HISTORICAL, ROOT, read

    repetitions = {}
    for name, expected in HISTORICAL:
        state, _ = read(ROOT / "docs/evidence" / name / "snapshot.json", expected)
        for r in state["trials"]:
            repetitions[r["session_id"]] = r["repetition"]
    path = folder / "snapshot.json"
    if path.is_file():
        state, _ = read(path)
        for stage in ("validation", "trials", "diagnostics"):
            repetitions.update((r["session_id"], r["repetition"]) for r in state[stage])
    return repetitions


def fallback_repetitions(folder, fallback, repetitions):
    from report_scheduling_effectiveness import read

    contributions = defaultdict(set)
    for entry in fallback.get("files", []):
        data, _ = read(folder / entry["file"], entry["sha256"])
        key = (data["contention"], data["composition"], data["policy"])
        for agent in data["agents"]:
            for event in agent["events"]:
                for metric in PROXIES:
                    if event.get(metric) is not None:
                        contributions[(*key, metric)].add(repetitions[data["session_id"]])
    return contributions


def reduce(folder):
    from report_scheduling_effectiveness import read

    full, _ = read(folder / "scheduling-analysis.json")
    repetitions = local_inputs(folder)
    fallback = full.get("owner_clock_proxies", {})
    proxy_cells = {(r["contention"], r["composition"], r["policy"]): r for r in fallback.get("cells", [])}
    proxy_runs = fallback_repetitions(folder, fallback, repetitions)
    cells = []
    totals = defaultdict(Counter)
    for c in full["cells"]:
        source, load, roster, policy = group(c)
        runs = [repetitions[r["session_id"]] for r in c["trial_measurements"]]
        if len(runs) != c["trials"] or any(type(n) is not int or n < 1 for n in runs):
            raise ValueError("inconsistent repetition identity")
        row = {"source": source, "contention": load, "composition": roster, "policy": policy,
               "trials": len(runs), "repetitions": len(set(runs))}
        cells.append(row)
        total = totals[source]
        total["trial_sessions"] += len(runs)
        if len(set(runs)) < MIN_REPETITIONS or len(set(runs)) != len(runs):
            continue
        row["whole_verified"] = count(c["whole_verified"])
        total["publishable_trial_sessions"] += len(runs)
        total["whole_verified"] += row["whole_verified"]
        row["transition_ms"] = {}
        for metric in TRANSITIONS:
            measure = c["transitions"]["all_ns"][metric]
            row["transition_ms"][metric] = quantiles(measure, count(measure["trials"]), 1e6)
            total[metric] += count(measure["n"])
        proxy = proxy_cells.get((load, roster, policy)) if source == "F08 policy" else None
        if proxy:
            row["local_clock_ms"] = {}
            for metric in PROXIES:
                name = metric.removesuffix("_ns")
                m = proxy[metric]
                n_runs = len(proxy_runs[(load, roster, policy, metric)])
                row["local_clock_ms"][name] = quantiles(m, n_runs, 1e6)
                total[name] += count(m["n"])
        row["wakes"] = {}
        for series in ("kernel_wakes", "passive_wakes"):
            trace = c[series]
            if trace["sources"].get("exported", 0) - trace["sources"].get("partial", 0) < MIN_REPETITIONS:
                continue
            phases = {}
            for phase in PHASES:
                m = trace["phases"][phase]
                value = quantiles(m, count(m["trials"]), 1000)
                if "median" in value:
                    value.update({key: count(m["counts"][key]) for key in ("classified", "preferred") if key in m["counts"]})
                phases[phase] = value
                total[series + "_matched"] += count(m["n"])
            row["wakes"][series] = {"latency_us": phases, "coverage": {
                k: count(trace["coverage"][k]) for k in ("classified_enqueues", "unmatched_running", "invalid",
                    "runtime_trace_dropped", "runtime_budget_exhausted", "all_waking_events", "classified_wakes",
                    "classified_without_wakeup", "classified_without_switch", "lost") if k in trace["coverage"]}}
        q = c["queues"]
        if q["counts"].get("trials", 0) >= MIN_REPETITIONS:
            row["queues"] = {k: count(q["counts"][k]) for k in
                             ("samples", "both_nonempty", "read_errors", "enqueues", "policy_admissions") if k in q["counts"]}
            for k in ("all_normal", "all_preferred", "both_normal", "both_preferred"):
                # Only pool conditional quantiles across a large enough observed population.
                # The archived histogram does not retain the count of contributing repetitions.
                if k.startswith("all_") and c["exports"] == len(runs) and q["depth"].get(k, {}).get("n", 0):
                    h = q["depth"][k]
                    if h["n"] == q["counts"]["samples"]:
                        row["queues"][k] = {s: count(h[s]) for s in ("median_bin", "p95_bin", "overflow_bin")}
        row["host"] = {}
        for k, label, scale, precision in (("busy_fraction","busy_percent",0.01,1), ("waiting_per_cpu","waiting_per_cpu",1,2),
                                         ("queue_delay_ns","queue_delay_ms",1e6,2), ("worker_cpu_ns","worker_cpu_s",1e9,1),
                                         ("worker_iterations","worker_iterations_million",1e6,2)):
            m = c["host"][k]
            row["host"][label] = quantiles(m, count(m["n"]), scale, precision)
        coverage = c["transitions"]["coverage"]
        row["transition_coverage"] = {k: count(coverage[k]) for k in ("expected_exchanges","delivered_exchanges",
            "tool_issuing_exchanges","matched_batches","matched_tool_actions","unmatched_native_actions",
            "missing_next_request","negative_m3") if k in coverage}
    return {"schema": 1, "minimum_repetitions": MIN_REPETITIONS, "source_totals": dict(totals), "cells": cells}


def show(value):
    return f"{value['n']:,} · {value['median']:g} / {value['p95']:g}" if "median" in value else f"{value['n']:,} · —"


def output_link(output, aggregate):
    if aggregate.name != "scheduling-aggregate.json":
        raise ValueError("expected the public scheduling aggregate")
    content, doc = aggregate.resolve().parent, output.resolve().parent
    if content == doc:
        return "scheduling-aggregate.json"
    if content == doc / "evidence/followup09":
        return "evidence/followup09/scheduling-aggregate.json"
    raise ValueError("place the grouped data alongside the report or under its evidence/followup09 directory")


def markdown(result, aggregate_link="scheduling-aggregate.json"):
    if result["schema"] != 1 or result["minimum_repetitions"] != MIN_REPETITIONS:
        raise ValueError("unknown public aggregate format")
    cells = result["cells"]
    for cell in cells:
        group(cell)
    lines = ["# Follow-up 09 — Scheduling effectiveness", "",
             "The public evidence groups measurements by source, workload composition, CPU contention and scheduling policy. "
             "Each timing entry gives the event count and the median / nearest-rank p95. A timing distribution requires "
             f"at least three contributing repetitions. [Grouped measurements]({aggregate_link})", "",
             "| Source | Attempted trial sessions | Sessions in eligible cells | Verified sessions in eligible cells |",
             "| --- | ---: | ---: | ---: |"]
    if set(result["source_totals"]) == {"F08 policy"}:
        lines[2:2] = ["**The available measurements come from the earlier Follow-up 08 trials.** The aggregate "
                      "contains zero Follow-up 09 high-load policy trials and zero new endpoint-timed diagnostic "
                      "comparisons. The local hook results below describe the earlier runs.", ""]
    for source in SOURCES:
        if source in result["source_totals"]:
            s = result["source_totals"][source]
            lines.append(f"| {source} | {s['trial_sessions']} | {s.get('publishable_trial_sessions',0)} | {s.get('whole_verified',0)} |")
    lines += ["", "Five agents share two workload CPUs. Low contention adds no workers, moderate adds four duty-cycled "
              "workers, and high adds four continuously runnable workers. B1 uses EEVDF. B2 disables preference on the "
              "custom scheduler and B3 enables refined preference. A trial may contribute measured events before a replay divergence.", ""]
    def label(c):
        return " | ".join((c["source"], c["composition"], c["contention"], c["policy"]))
    qualified = [c for c in cells if "whole_verified" in c]
    if any(c["transition_ms"][k]["n"] for c in qualified for k in TRANSITIONS):
        lines += ["## Response and tool transitions", "",
                  "M1 starts at the replay endpoint’s first sent response event. M2 starts at its completed event. Both end "
                  "at initiation of the response’s first local tool. A negative M2 appears separately as lead time. "
                  "M3 runs from completion of the last tool to receipt of the next request. The CLI’s item lifecycle "
                  "observations provide the tool boundaries. Values are in milliseconds.", "",
                  "| Source | Composition | Load | Policy | M2 | Early lead | M3 | M1 |",
                  "| --- | --- | --- | --- | ---: | ---: | ---: | ---: |"]
        for c in qualified:
            lines.append(f"| {label(c)} | " + " | ".join(show(c["transition_ms"][k]) for k in ("M2","early_M2_lead","M3","M1")) + " |")
    else:
        lines += ["## Response and tool transitions", "",
                  "The available measurements lack authenticated response-send and next-request receipt times. M1, M2 and M3 "
                  "therefore have no publishable estimates."]
    proxies = [c for c in qualified if "local_clock_ms" in c]
    if proxies:
        keys = [k.removesuffix("_ns") for k in PROXIES]
        ns = [sum(c["local_clock_ms"][k]["n"] for c in proxies) for k in keys]
        lines += ["", "### Local hook and CLI clocks", "",
                  f"There are {ns[0]:,} intervals from the successful post-model hook to the first tool start and {ns[1]:,} "
                  "from the last tool completion to the next pre-model hook. Grouping uses local hook intervals. "
                  "These proxies do not identify the server response event or next request arrival. Values are in milliseconds.", "",
                  "| Source | Composition | Load | Policy | Post-model hook to tool start | Tool completion to next pre-model hook |",
                  "| --- | --- | --- | --- | ---: | ---: |"]
        for c in proxies:
            lines.append(f"| {label(c)} | " + " | ".join(show(c["local_clock_ms"][k]) for k in keys) + " |")
    lines += ["", "## Wakeup to first execution", ""]
    if any(c["wakes"] for c in qualified):
        lines += ["The passive observer starts at successful runnable wakeup and ends at the first switch to that "
                  "thread. The custom observer starts at waking and ends at its first running callback. Each trace "
                  "uses its own paired events; summaries include both normal and preferred classifications. The custom "
                  "trace caps runtime observations at 2,048 per window. Latencies are in microseconds.", "",
                  "| Source | Composition | Load | Policy | Observer | Phase | Wake latency | Preferred / classified |",
                  "| --- | --- | --- | --- | --- | --- | ---: | ---: |"]
        for c in qualified:
            for series in ("kernel_wakes", "passive_wakes"):
                if series not in c["wakes"]:
                    continue
                trace = c["wakes"][series]
                for phase in PHASES:
                    m = trace["latency_us"][phase]
                    fraction = f"{m['preferred']:,} / {m['classified']:,}" if "preferred" in m else "—"
                    lines.append(f"| {label(c)} | {series} | {phase} | {show(m)} | {fraction} |")
    else:
        lines += ["No phase-specific wake-to-run distribution has publishable observations across three repetitions."]
    lines += ["", "## CPU contention and scheduler queues", "",
              "CPU busy and waiting tasks per CPU are medians across trials. Queue samples count dispatch observations, "
              "including samples with both preferred and normal queues occupied. The grouped data also contain trial "
              "percentiles for worker CPU service and progress.", "",
              "| Source | Composition | Load | Policy | Repetitions | CPU busy (%) | Waiting per CPU | "
              "Dispatch samples | Both nonempty | Preferred admissions |",
              "| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for c in cells:
        host, q = c.get("host", {}), c.get("queues", {})
        busy, wait = (host.get(k, {}).get("median", "—") for k in ("busy_percent","waiting_per_cpu"))
        steps = " | ".join(f"{q[k]:,}" if k in q else "—" for k in ("samples","both_nonempty","policy_admissions"))
        lines.append(f"| {label(c)} | {c['repetitions']} | {busy} | {wait} | {steps} |")
    lines += ["", "## Reproduction", "",
              "Run the following command from the repository root to regenerate the Markdown from the grouped JSON.", "",
              "```sh", "python3 scripts/report_followup09_public.py render --aggregate docs/evidence/followup09/scheduling-aggregate.json --output docs/SCHEDULING_EFFECTIVENESS_RESULTS.md",
              "```", "",
              "On the measurement host, the `reduce` subcommand reads the local full scheduling analysis and its "
              "source archives. It emits only aggregate cells and source totals. Individual observations and event "
              "identifiers stay on the measurement host.", "",
              "```sh", "python3 scripts/report_followup09_public.py reduce --local docs/evidence/followup09 --output /tmp/scheduling-aggregate.json", "```"]
    return "\n".join(lines)+"\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(required=True, dest="action")
    reduced = sub.add_parser("reduce")
    reduced.add_argument("--local", type=Path, required=True)
    reduced.add_argument("--output", type=Path, required=True)
    rendered = sub.add_parser("render")
    rendered.add_argument("--aggregate", type=Path, required=True)
    rendered.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.action == "reduce":
        content = json.dumps(reduce(args.local), indent=2, allow_nan=False) + "\n"
    else:
        content = markdown(json.loads(args.aggregate.read_bytes()), output_link(args.output, args.aggregate))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(content)


if __name__ == "__main__":
    main()
