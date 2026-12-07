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
TRANSITION_COUNTS = ("expected_exchanges", "delivered_exchanges", "no_tool_exchanges", "tool_issuing_exchanges",
                     "matched_batches", "native_started_actions", "matched_tool_actions", "unmatched_native_actions",
                     "early_m2", "missing_next_request", "unverified_next_request", "negative_m3")
TRANSITION_EXCLUSIONS = ("unverified_response_events", "unmatched_model_native_batch", "no_executed_tool_in_batch",
                         "native_start_before_first_response", "native_identity", "hook_identity",
                         "model_request_hook_order", "relay_placement_or_lifetime", "offline_journal", "journal_order",
                         "journal_count", "exchange_order_or_placement", "rejection_time",
                         "unverified_native_or_tape_lifecycle")
WAKE_COUNTS = ("classified_enqueues", "unmatched_running", "orphan_running", "invalid", "runtime_trace_dropped",
               "runtime_budget_exhausted", "trace_dropped", "policy_dropped", "late_RESPONSE_READY", "late_REQUEST_READY",
               "phase_windows", "excluded_hook_windows", "unverified_hook_agents", "all_waking_events", "all_without_wakeup",
               "all_without_switch", "classified_wakes", "classified_matched", "classified_without_wakeup",
               "classified_without_switch", "excluded_unknown_stack", "outside_phase_windows",
               "nonmatching_path_or_opener", "overwritten_wakes", "lost")
PASSIVE_EXCLUSIONS = ("passive_attachment_failed", "passive_collection_interrupted", "passive_kernel_events_lost",
                      "passive_observer_receipt_missing", "passive_kernel_count_mismatch", "passive_event_set_mismatch",
                      "unexpected_passive_record", "unrecognized_passive_record", "passive_invalid_stack_class",
                      "passive_running_precedes_wakeup", "passive_trace_byte_limit",
                      "passive_event_limit", "FileNotFoundError", "PermissionError", "TimeoutExpired",
                      "JSONDecodeError", "OSError", "ValueError")


def group(row):
    key = row["source"], row["contention"], row["composition"], row["policy"]
    if not all(v in choices for v, choices in zip(key, (SOURCES, LOADS, ROSTERS, POLICIES), strict=True)):
        raise ValueError("unrecognised experiment group")
    return key


def count(n):
    if type(n) is not int or n < 0:
        raise ValueError("invalid event count")
    return n


def selected_counts(values, keys):
    return {k: count(values[k]) for k in keys if k in values}


def grouped_reasons(values, keys):
    result = selected_counts(values, keys)
    other = sum(count(n) for k, n in values.items() if k not in keys)
    if other:
        result["other_extraction_errors"] = other
    return result


def quantiles(values, repetitions, divisor, places=2):
    """Round durations and publish endpoints only when three distinct repetitions contribute."""
    n = count(values["n"])
    result = {"n": n, "repetitions": repetitions}
    if repetitions >= MIN_REPETITIONS and n >= MIN_REPETITIONS:
        result.update(median=round(values["median"] / divisor, places), p95=round(values["p95"] / divisor, places))
    return result


def local_inputs(folder, queues):
    from report_scheduling_effectiveness import HISTORICAL, ROOT, read

    repetitions = {}
    def include(rows):
        for r in rows:
            session = r["session_id"]
            repetitions[session] = r["repetition"]
            queues[session] = r.get("policy_evidence", {}).get("queue_depths", {})

    for name, expected in HISTORICAL:
        state, _ = read(ROOT / "docs/evidence" / name / "snapshot.json", expected)
        include(state["trials"])
    path = folder / "snapshot.json"
    if path.is_file():
        state, _ = read(path)
        for stage in ("validation", "trials", "diagnostics"):
            include(state[stage])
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


def queue_quantiles(summary, trial_counts):
    depths = {}
    for kind, denominator in (("all", "samples"), ("both", "both_nonempty")):
        if sum(row.get(denominator, 0) > 0 for row in trial_counts) < MIN_REPETITIONS:
            continue
        for lane in ("normal", "preferred"):
            key = f"{kind}_{lane}"
            histogram = summary["depth"].get(key, {})
            if histogram.get("n") == summary["counts"][denominator]:
                depths[key] = selected_counts(histogram, ("median_bin", "p95_bin", "overflow_bin"))
    return depths


def reduce(folder):
    from report_scheduling_effectiveness import read

    full, _ = read(folder / "scheduling-analysis.json")
    queue_receipts = {}
    repetitions = local_inputs(folder, queue_receipts)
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
        row["event_files"] = count(c["exports"])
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
        row["observer_files"] = {}
        for series in ("kernel_wakes", "passive_wakes"):
            trace = c[series]
            row["observer_files"][series] = selected_counts(trace["sources"], ("exported", "unavailable", "partial"))
            if trace["exclusions"]:
                row["observer_files"][series]["exclusions"] = grouped_reasons(trace["exclusions"], PASSIVE_EXCLUSIONS)
            if trace["sources"].get("exported", 0) - trace["sources"].get("partial", 0) < MIN_REPETITIONS:
                continue
            phases = {}
            for phase in PHASES:
                m = trace["phases"][phase]
                value = quantiles(m, count(m["trials"]), 1000)
                value.update(selected_counts(m["counts"], ("classified", "preferred")))
                phases[phase] = value
                total[series + "_matched"] += count(m["n"])
            row["wakes"][series] = {"latency_us": phases, "coverage": selected_counts(trace["coverage"], WAKE_COUNTS)}
        q = c["queues"]
        if q["counts"].get("trials", 0) >= MIN_REPETITIONS:
            row["queues"] = {k: count(q["counts"][k]) for k in
                             ("samples", "both_nonempty", "read_errors", "enqueues", "policy_admissions") if k in q["counts"]}
            per_trial = [queue_receipts.get(r["session_id"], {}) for r in c["trial_measurements"]]
            row["queues"].update(queue_quantiles(q, per_trial))
        row["host"] = {}
        for k, label, scale, precision in (("busy_fraction","busy_percent",0.01,1), ("waiting_per_cpu","waiting_per_cpu",1,2),
                                         ("queue_delay_ns","queue_delay_ms",1e6,2), ("worker_cpu_ns","worker_cpu_s",1e9,1),
                                         ("worker_iterations","worker_iterations_million",1e6,2)):
            m = c["host"][k]
            row["host"][label] = quantiles(m, count(m["n"]), scale, precision)
        transitions = c["transitions"]
        row["transition_coverage"] = selected_counts(transitions["coverage"], TRANSITION_COUNTS)
        row["agent_extraction"] = selected_counts(transitions["agent_extraction"], ("ok", "partial", "excluded", "unavailable"))
        row["transition_exclusions"] = grouped_reasons(transitions["exclusions"], TRANSITION_EXCLUSIONS)
    gate = full.get("high_gate")
    if gate is not None and type(gate) is not bool:
        raise ValueError("unknown high-contention qualification outcome")
    result = {"schema": 1, "minimum_repetitions": MIN_REPETITIONS, "high_gate": gate,
              "source_totals": dict(totals), "cells": cells}
    result["prior_protocols"] = len(list((folder / "previous-epochs").glob("*.json")))
    if (folder / "snapshot.json").is_file():
        snapshot, _ = read(folder / "snapshot.json")
        if snapshot.get("fixed_trajectory") is True:
            result["fixed_trajectory"] = True
            result["two_agent_pilot_passed"] = any(r.get("qualified") is True for r in snapshot.get("pilot_attempts", []))
    smoke_path = folder / "wake-smoke.json"
    if smoke_path.is_file():
        smoke, _ = read(smoke_path)
        if type(smoke.get("ok")) is not bool:
            raise ValueError("unknown passive observer preflight outcome")
        result["passive_preflight"] = {"ok": smoke["ok"]}
        if not smoke["ok"]:
            reason = smoke.get("reason", smoke.get("error_type"))
            result["passive_preflight"]["reason"] = reason if reason in PASSIVE_EXCLUSIONS else "other_preflight_failure"
    return result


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


def transition_coverage(cells):
    lines = ["", "### Matching and exclusions", "",
             "Counts cover the policy or diagnostic cells with three independent repetitions. "
             "An exchange enters M1 and M2 when the recorded response frames and observed native tool batch match. "
             "M3 also requires an authenticated next request. Runs that diverge can still contribute their earlier "
             "matched transitions.", "",
             "| Source | Expected / delivered exchanges | Tool-issuing exchanges / matched batches | "
             "Matched / unmatched native actions | Early M2 | Missing / unverified next request | Negative M3 excluded |",
             "| --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for source in SOURCES:
        subset = [r for r in cells if r["source"] == source and r.get("transition_coverage")]
        if not subset:
            continue
        total = Counter()
        for row in subset:
            total.update(row["transition_coverage"])
        lines.append(f"| {source} | {total['expected_exchanges']:,} / {total['delivered_exchanges']:,} | "
                     f"{total['tool_issuing_exchanges']:,} / {total['matched_batches']:,} | "
                     f"{total['matched_tool_actions']:,} / {total['unmatched_native_actions']:,} | {total['early_m2']:,} | "
                     f"{total['missing_next_request']:,} / {total['unverified_next_request']:,} | {total['negative_m3']:,} |")
    for source in SOURCES:
        subset = [r for r in cells if r["source"] == source and r.get("agent_extraction")]
        if not subset:
            continue
        status, excluded = Counter(), Counter()
        for row in subset:
            status.update(row["agent_extraction"])
            excluded.update(row["transition_exclusions"])
        details = (". Extractor exclusions included " + ", ".join(f"{k} ({v:,})" for k,v in sorted(excluded.items()))
                   if excluded else "")
        lines += ["", f"{source} had {status['ok']:,} complete, {status['partial']:,} partial, {status['excluded']:,} "
                  f"excluded and {status['unavailable']:,} unavailable agent extractions{details}."]
    return lines


def mixed_comparison(cells):
    grouped = defaultdict(dict)
    for row in cells:
        if row["composition"] == "mixed":
            grouped[row["source"], row["contention"]][row["policy"]] = row
    rows = []
    for (source, load), arms in grouped.items():
        if "B2" not in arms or "B3" not in arms:
            continue
        diffs = []
        def difference(values):
            base, refined = (m.get("median") for m in values)
            return f"{100*(refined/base-1):+.1f}%" if base and refined is not None else "—"

        for k in ("M2", "M3"):
            diffs.append(difference(arms[p]["transition_ms"][k] for p in ("B2", "B3")))
        parallel_passive = all(p in arms and "passive_wakes" in arms[p]["wakes"] for p in ("B2", "B3"))
        observer = "passive_wakes" if source == "F09 diagnostic" and parallel_passive else "kernel_wakes"
        for phase in PHASES:
            diffs.append(difference(arms[p]["wakes"].get(observer, {}).get("latency_us", {}).get(phase, {})
                                    for p in ("B2", "B3")))
        if any(d != "—" for d in diffs):
            name = "passive" if observer == "passive_wakes" else "custom"
            rows.append(f"| {source} | {load} | {name} | " + " | ".join(diffs) + " |")
    if not rows:
        return []
    return ["", "### Effect of preference in the mixed roster", "",
            "The percent change compares the pooled B3 median with B2 under the same protocol and load. "
            "Negative values indicate shorter observed intervals. The archived and new protocols are reported separately. "
            "Events from one run share scheduling conditions. With three repetitions, these differences describe this "
            "host and workload, and replay failures can change which tools contribute.", "",
            "| Source | Load | Wake observer | M2 median change | M3 median change | RESPONSE_READY median change | "
            "REQUEST_READY median change |", "| --- | --- | --- | ---: | ---: | ---: | ---: |", *rows]


def wake_coverage(cells):
    lines = []
    for source in SOURCES:
        subset = [r for r in cells if r["source"] == source]
        for series in ("passive_wakes", "kernel_wakes"):
            rows = [r for r in subset if (series == "passive_wakes" and source == "F09 diagnostic")
                    or (series == "kernel_wakes" and r["policy"] in ("B2", "B3"))]
            if not rows:
                continue
            sources, failures, coverage = Counter(), Counter(), Counter()
            for row in rows:
                status = row.get("observer_files", {}).get(series, {})
                sources.update(selected_counts(status, ("exported", "unavailable", "partial")))
                failures.update(status.get("exclusions", {}))
                coverage.update(row["wakes"].get(series, {}).get("coverage", {}))
            if not sources:
                continue
            name = "passive trace" if series == "passive_wakes" else "custom scheduler trace"
            report = (f"{source}, {name}. Of {sum(r['trials'] for r in rows)} trials, "
                      f"{sources['exported'] - sources['partial']} passed trace extraction, {sources['partial']} "
                      f"had a partial trace and {sources['unavailable']} lacked this observer.")
            if series == "passive_wakes" and "all_waking_events" in coverage:
                def reported(key):
                    return f"{coverage[key]:,}" if key in coverage else "unavailable"

                report += (f" Across released cells, {coverage['all_waking_events']:,} waking events included "
                           f"{coverage['outside_phase_windows']:,} outside the hook windows, "
                           f"{coverage['excluded_unknown_stack']:,} with an unknown stack and "
                           f"{coverage['nonmatching_path_or_opener']:,} with a different path or opener. "
                           f"{coverage['classified_wakes']:,} qualified and {coverage['classified_matched']:,} paired. "
                           f"Missing wakeup and switch edges among classified wakes numbered "
                           f"{reported('classified_without_wakeup')} and {reported('classified_without_switch')}. "
                           f"Across all wakings, missing switches totaled {reported('all_without_switch')}.")
                if "overwritten_wakes" in coverage:
                    report += (f" The observer counted {coverage['overwritten_wakes']:,} pending wakes overwritten by "
                               "a new wake for the same thread before its first switch.")
                else:
                    report += " The observer supplied no overwrite count."
                report += (f" Reported transport losses totaled {coverage['lost']:,}."
                           if "lost" in coverage else " The observer supplied no transport loss count.")
            if series == "kernel_wakes" and "classified_enqueues" in coverage:
                late = coverage["late_RESPONSE_READY"] + coverage["late_REQUEST_READY"]
                report += (f" Across released cells there were {coverage['classified_enqueues']:,} classified enqueues, "
                           f"{coverage['unmatched_running']:,} missing runs and {coverage['invalid']:,} invalid pairs. "
                           f"The runtime trace dropped {coverage['runtime_trace_dropped']:,} records and its per-window "
                           f"observation cap omitted {coverage['runtime_budget_exhausted']:,} observations. The stack classifier recognized "
                           f"{late:,} additional candidates after enqueue. They lack matching classified pairs.")
            if failures:
                report += " Reported reasons included " + ", ".join(f"{k} ({v:,})" for k,v in sorted(failures.items())) + "."
            lines += ["", report]
    return lines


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
    if result.get("high_gate") is False:
        lines[2:2] = ["**Five-agent qualification failed at high contention.** The controller retained the failed attempts "
                      "and ran the mixed-roster diagnostics at moderate contention. The high-load observations here "
                      "come from Follow-up 08. [End-to-end outcomes](END_TO_END_RESULTS.md)", ""]
    elif result.get("high_gate") is True:
        lines[2:2] = ["**All five high-contention qualification checks passed.** The clean comparative campaign and the "
                      "separate instrumented diagnostic runs use the same frozen trajectories. "
                      "[End-to-end outcomes](END_TO_END_RESULTS.md)", ""]
    elif set(result["source_totals"]) == {"F08 policy"}:
        lines[2:2] = ["**The available measurements come from the earlier Follow-up 08 trials.** The aggregate "
                      "contains zero Follow-up 09 high-load policy trials and zero new endpoint-timed diagnostic "
                      "comparisons.", ""]
    for source in SOURCES:
        if source in result["source_totals"]:
            s = result["source_totals"][source]
            lines.append(f"| {source} | {s['trial_sessions']} | {s.get('publishable_trial_sessions',0)} | {s.get('whole_verified',0)} |")
    if result.get("prior_protocols", 0):
        earlier = (Path(aggregate_link).parent / "first-protocol/scheduling-aggregate.json").as_posix()
        lines += ["", "The Follow-up 09 rows use the latest replay and observation protocol. "
                  "The first protocol’s retained measurements are available in a separate aggregate. "
                  f"[First protocol measurements]({earlier})"]
    if result.get("fixed_trajectory"):
        totals = result["source_totals"].get("F09 diagnostic", {})
        finished = totals.get("trial_sessions", 0)
        if result["high_gate"] is True and finished < 18:
            lines += ["", f"The checkpoint includes {finished} of 18 planned mixed-roster diagnostics. "
                      "A policy and load need three contributing repetitions for a timing distribution."]
        if finished == 18:
            coverage = []
            for load in ("moderate", "high"):
                diagnostic = [c for c in cells if c["source"] == "F09 diagnostic" and c["contention"] == load]
                observed = [c.get("observer_files", {}).get("passive_wakes", {}) for c in diagnostic]
                valid = sum(v.get("exported", 0) - v.get("partial", 0) for v in observed)
                coverage.append(f"{valid} of {sum(c['trials'] for c in diagnostic)} at {load} contention")
            lines += ["", f"{totals['whole_verified']} of 18 mixed-roster diagnostics passed five-agent replay validation. "
                      f"The endpoint records contain {totals['M2']:,} post-response intervals and "
                      f"{totals['M3']:,} tool-to-request intervals across the two loads. The common passive observer "
                      f"produced valid traces in {' and '.join(coverage)}."]
        lines += ["", "The fixed-trajectory run checks each real native action and its outcome, and allows ordinary "
                  "tool-result text to vary across policies. The two-agent high-contention pilot contributes no "
                  "transition or wakeup timing samples. Earlier epochs have their own qualification and diagnostic data. "
                  "[Previous corrected-protocol measurements](https://github.com/BeenoSun/CSE506-OS-project/blob/"
                  "58bc161440c0a9861c0ab0a507e8038a53a7d3e2/docs/SCHEDULING_EFFECTIVENESS_RESULTS.md)"]
    lines += ["", "Five agents share two workload CPUs. Low contention adds no workers, moderate adds four duty-cycled "
              "workers, and high adds four continuously runnable workers. B1 uses EEVDF. B2 disables preference on the "
              "custom scheduler and B3 enables refined preference. Each diagnostic uses the mixed roster and the same "
              "passive observer across all three policies. A trial may contribute measurements before a replay divergence. "
              "The five qualification assignments and any same-repetition retries supply no three-repetition timing estimates.", ""]
    def label(c):
        return " | ".join((c["source"], c["composition"], c["contention"], c["policy"]))
    qualified = [c for c in cells if "whole_verified" in c]
    historical = [c for c in qualified if c["source"] == "F08 policy"]
    if historical:
        passes = []
        for load in LOADS:
            part = [r for r in historical if r["contention"] == load]
            if part:
                passes.append(f"{sum(r['whole_verified'] for r in part)} of {sum(r['trials'] for r in part)} at {load} load")
        high = [r for r in historical if r["contention"] == "high"]
        note = (" The archived high-load transition and wake tables cover the portions that replayed before divergence."
                if high and all(r["whole_verified"] == 0 for r in high) else "")
        lines += ["Follow-up 08 whole-trial passes were " + ", ".join(passes) + "." + note, ""]
    if any(c["transition_ms"][k]["n"] for c in qualified for k in TRANSITIONS):
        lines += ["## Response and tool transitions", "",
                  "M1 starts at the replay endpoint’s first sent response event. M2 starts at its completed event. Both end "
                  "at initiation of the response’s first local tool. A negative M2 appears separately as lead time. "
                  "M3 runs from completion of the last tool to receipt of the next request. The CLI’s item lifecycle "
                  "observations provide the tool boundaries and include the cost of event delivery. Counts and pooled "
                  "median / p95 values are shown in milliseconds. [Responses streaming events]"
                  "(https://developers.openai.com/api/reference/resources/responses/streaming-events)", "",
                  "| Source | Composition | Load | Policy | M2 | Early lead | M3 | M1 |",
                  "| --- | --- | --- | --- | ---: | ---: | ---: | ---: |"]
        for c in qualified:
            lines.append(f"| {label(c)} | " + " | ".join(show(c["transition_ms"][k]) for k in ("M2","early_M2_lead","M3","M1")) + " |")
        lines.extend(mixed_comparison(qualified))
        lines.extend(transition_coverage(qualified))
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
    if "passive_preflight" in result:
        smoke = result["passive_preflight"]
        if smoke["ok"]:
            lines += ["The passive-observer preflight paired both wake paths on each of five local fixtures.", ""]
        else:
            lines += [f"The passive-observer preflight failed with `{smoke['reason']}`. Diagnostic trace coverage "
                      "below reports what the trial observers captured.", ""]
    if any(c["wakes"] for c in qualified):
        lines += ["The passive observer pairs a successful `sched_wakeup` with the first `sched_switch` selecting "
                  "that thread. The custom observer pairs `sched_waking` with the first running callback. Both series "
                  "include every captured qualifying pair, regardless of admission. RESPONSE_READY requires a TCP "
                  "readiness stack inside the model-wait window. REQUEST_READY requires an exit/pipe wake from the "
                  "matching post-tool hook opener. The passive trace uses hook clock boundaries and the custom "
                  "loader uses its in-kernel window. Custom observations have a budget of 2,048 per window. "
                  "Latencies are in microseconds. [Linux wakeup latency measurement](https://docs.kernel.org/trace/histogram.html)", "",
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
    lines.extend(wake_coverage(qualified))
    passive = [c for c in qualified if c["source"] == "F09 diagnostic" and "passive_wakes" in c["wakes"]]
    if passive:
        lines += ["", "| Passive diagnostic | Policy | All waking events | All missing first switch | "
                  "Classified missing first switch | Pending wakes overwritten | Transport loss |",
                  "| --- | --- | ---: | ---: | ---: | ---: | ---: |"]
        for c in passive:
            coverage = c["wakes"]["passive_wakes"]["coverage"]
            cols = [f"{coverage[k]:,}" if k in coverage else "—" for k in
                    ("all_waking_events", "all_without_switch", "classified_without_switch", "overwritten_wakes", "lost")]
            lines.append(f"| {c['contention']} | {c['policy']} | " + " | ".join(cols) + " |")
    for load in LOADS:
        diagnostics = [c for c in qualified if c["source"] == "F09 diagnostic" and c["contention"] == load]
        covered = set()
        for c in diagnostics:
            phases = c["wakes"].get("passive_wakes", {}).get("latency_us", {})
            if all("median" in phases.get(phase, {}) for phase in PHASES):
                covered.add(c["policy"])
        if diagnostics and covered != set(POLICIES):
            lines += ["", f"At {load} contention the passive observer lacks a three-repetition latency distribution "
                      "for at least one policy or phase. An equivalent three-policy wake-latency comparison is unavailable "
                      "at this load. The custom observer can still compare B2 and B3 wherever it captured both arms."]
    lines += ["", "## CPU contention and scheduler queues", "",
              "CPU busy and waiting tasks per CPU are medians across trials. Queue samples count dispatch observations, "
              "including samples with both preferred and normal queues occupied. Preferred admissions count all "
              "preferred enqueues. The phase-specific ratios above use only classified wakeups. The grouped JSON "
              "also gives trial medians and p95s for runqueue delay and the four workers’ summed CPU time and iteration count. "
              "Earlier replay divergence can shorten the workers’ opportunity to accumulate service. "
              "EEVDF has no custom-queue or preferred-admission counters.", "",
              "| Source | Composition | Load | Policy | Repetitions | CPU busy (%) | Waiting per CPU | "
              "Dispatch samples | Both nonempty | Preferred admissions |",
              "| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for c in qualified:
        host, q = c.get("host", {}), c.get("queues", {})
        busy, wait = (host.get(k, {}).get("median", "—") for k in ("busy_percent","waiting_per_cpu"))
        steps = " | ".join(f"{q[k]:,}" if k in q else "—" for k in ("samples","both_nonempty","policy_admissions"))
        lines.append(f"| {label(c)} | {c['repetitions']} | {busy} | {wait} | {steps} |")
    queue_rows = [c for c in qualified if c["composition"] == "mixed" and c.get("queues", {}).get("all_normal")]
    if queue_rows:
        lines += ["", "### Queue depth in the mixed roster", "",
                  "Each entry gives the pooled median / p95 number of tasks. Both-nonempty samples contribute to "
                  "the conditional depth columns. A dash means fewer than three repetitions supplied the relevant "
                  "histogram. Depths of 64 or greater share the final bin.", "",
                  "| Source | Load | Policy | Both nonempty (%) | Normal | Preferred | Normal when both nonempty | "
                  "Preferred when both nonempty |", "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |"]
        for c in queue_rows:
            q = c["queues"]
            bins = [f"{q[k]['median_bin']} / {q[k]['p95_bin']}" if k in q else "—"
                    for k in ("all_normal", "all_preferred", "both_normal", "both_preferred")]
            fraction = 100 * q["both_nonempty"] / q["samples"]
            lines.append(f"| {c['source']} | {c['contention']} | {c['policy']} | {fraction:.2f} | " + " | ".join(bins) + " |")
    folder = "../followup09-local-evidence/fixed-trajectory" if result.get("fixed_trajectory") else "../followup09-local-evidence"
    lines += ["", "## Reproduction", "",
              "Run the following command from the repository root to regenerate the Markdown from the grouped JSON.", "",
              "```sh", "python3 scripts/report_followup09_public.py render --aggregate docs/evidence/followup09/scheduling-aggregate.json --output docs/SCHEDULING_EFFECTIVENESS_RESULTS.md",
              "```", "",
              "On the measurement host, the `reduce` subcommand reads the local full scheduling analysis and its "
              "source archives. It emits only aggregate cells and source totals. Individual observations and event "
              "identifiers stay on the measurement host.", "",
              "```sh", f"python3 scripts/report_scheduling_effectiveness.py --evidence {folder} "
              f"--output {folder}/local-scheduling-report.md --analysis {folder}/scheduling-analysis.json",
              f"python3 scripts/report_followup09_public.py reduce --local {folder} --output /tmp/scheduling-aggregate.json", "```"]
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
