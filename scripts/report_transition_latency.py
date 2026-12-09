"""Recover the pooled M2/M3 distributions from verified Follow-up 08 application clocks."""
from collections import Counter

from plot_queue_length import HISTORICAL, LOADS, MANIFEST_SHA, REPORT_SHA
from plot_wake_latency import mixed_archives, ms
from report_scheduling_effectiveness import transition_samples, transition_summary

DATA = "transition-latency-data.json"
METRICS = ("M2", "M3")
POLICIES = ("B1", "B2", "B3")


def verify_boundaries(agent):
    """Reconcile the already matched exchanges with the relay flush and native lifecycle records."""
    relay = {r["index"]: r for r in agent["boundaries"]["relay"] if r["type"] == "exchange"}
    native = {(r["event"], r["ts_ns"]) for r in agent["boundaries"]["native"]}
    seen = set()
    for e in agent["measurements"]["events"]:
        i = e["exchange_index"]
        start, end = e["first_tool_start_ns"], e["last_tool_end_ns"]
        first, completed, following = e["first_event_ns"], e["completed_event_ns"], e["next_request_ns"]
        req = relay[i]["request_ns"]
        flushes = relay[i]["frame_flush_offsets_ns"]
        if (i in seen or req != e["request_ns"] or not req <= first <= completed or not first <= start <= end
                or first-req not in flushes or completed-req not in flushes
                or ("item.started", start) not in native or ("item.completed", end) not in native
                or e["m2_signed_ns"] != start-completed):
            raise ValueError("M2 does not match its relay and tool lifecycle boundaries")
        if following is not None and following != relay.get(i+1, {}).get("request_ns"):
            raise ValueError("M3 next request differs from the adjacent relay exchange")
        delay = following-end if following is not None and following >= end else None
        if e["m3_ns"] != delay:
            raise ValueError("M3 does not match its tool completion and next request")
        seen.add(i)


def reduce_archive(archive):
    loads = {load: {} for load in LOADS}
    for load, policy, rows, sources, published in mixed_archives(archive, POLICIES):
        for (trial, export), source in zip(rows, sources, strict=True):
            counts = Counter()
            for agent in export["agents"]:
                verify_boundaries(agent)
                counts.update({k: len(v) for k, v in transition_samples(agent["measurements"]).items()})
            source.update(repetition=trial["repetition"], samples={m: counts[m] for m in METRICS})
        cell = transition_summary(rows)
        if (cell["coverage"] != published["transition_coverage"] or cell["exclusions"] != published["transition_exclusions"]
                or cell["agent_extraction"] != published["agent_extraction"]):
            raise ValueError("transition matching or coverage differs from the published cell")
        metrics = {}
        for name in (*METRICS, "early_M2_lead"):
            exact = cell["all_ns"][name]
            old = published["transition_ms"][name]
            if ((exact["n"], exact["trials"]) != (old["n"], old["repetitions"])
                    or any(round(exact[k]/1e6, 2) != old[k] for k in ("median", "p95") if exact["n"])):
                raise ValueError("pooled transition counts or quantiles differ from the published cell")
            if name in METRICS:
                if exact["trials"] != 3 or exact["n"] != sum(s["samples"][name] for s in sources):
                    raise ValueError("incomplete transition series")
                metrics[name] = dict(n=exact["n"], median_ns=exact["median"], p95_ns=exact["p95"])
        loads[load][policy] = dict(metrics=metrics, coverage=cell["coverage"], exclusions=cell["exclusions"],
                                  agent_extraction=cell["agent_extraction"], archives=sources)
    return dict(schema="cse506-workflow-transitions-v1", snapshot_sha256=HISTORICAL[0][1],
                manifest_sha256=MANIFEST_SHA, aggregate_sha256=REPORT_SHA, loads=loads)


def percent_change(value, reference):
    return 100 * (value / reference - 1)


def report(data):
    lines = ["# Workflow transition latency", "",
             "The panel pools application-level intervals from the same five-agent mixed-workload replay under all three policies. "
             "Each of the six policy/load cells contains three validated repetitions. Open circles show P50 and diamonds show P95 "
             "on a linear millisecond axis. [Vector PDF](transition-latency.pdf) · [Preview](transition-latency.png) · "
             "[Exact values, coverage and archive digests](transition-latency-data.json)", "",
             "| Load | Policy | M2 batches | M2 P50 (ms) | M2 P95 (ms) | M3 batches | M3 P50 (ms) | M3 P95 (ms) |",
             "|---|---|---:|---:|---:|---:|---:|---:|"]
    totals = Counter()
    for load, policies in data["loads"].items():
        for p, cell in policies.items():
            row = [load.capitalize(), p]
            for metric in METRICS:
                x = cell["metrics"][metric]
                row.extend((str(x["n"]), ms(x["median_ns"]), ms(x["p95_ns"])))
            lines.append("| " + " | ".join(row) + " |")
            totals.update(cell["coverage"])
    lines += ["", "## Relative changes", "",
              "Each entry is 100 × (comparison / reference − 1) for the indicated pooled percentile. A negative change means "
              "a shorter interval. The three repetitions share one host, and batches within a trial share its runtime conditions.", "",
              "| Load | Comparison / reference | M2 P50 | M2 P95 | M3 P50 | M3 P95 |", "|---|---|---:|---:|---:|---:|"]
    for load, policies in data["loads"].items():
        for comparison, reference in (("B2", "B1"), ("B3", "B1"), ("B3", "B2")):
            changes = [percent_change(policies[comparison]["metrics"][m][q], policies[reference]["metrics"][m][q])
                       for m in METRICS for q in ("median_ns", "p95_ns")]
            lines.append(f"| {load.capitalize()} | {comparison} / {reference} | "
                         + " | ".join(f"{v:+.2f}%" for v in changes) + " |")
    lines += ["", "At moderate contention B3 shortened both medians relative to B1 and B2, while both P95s increased "
              "relative to both policies. At low contention B3 had the shortest M2 median and P95. Its M3 median was "
              "slightly longer than both baselines, and its M3 P95 fell between B1 and B2.", "",
              "## Timing and eligibility", "",
              "- **M2, LLM to tool.** The replay endpoint timestamps the flush that completes the SSE "
              "`response.completed` event. M2 ends at the native CLI’s observed start of the first local tool requested "
              "by that response. Streaming before the terminal flush precedes this interval. A tool that starts before "
              "the terminal flush contributes to the separate early-start lead-time series.",
              "- **M3, tool to LLM.** The start is the observed completion of the last local tool in the matched response "
              "batch. The end is the replay endpoint’s receipt of the immediately following authenticated LLM request. "
              "Missing or unverified next requests and negative intervals are excluded from M3.",
              "- **Matching.** The original extractor verifies response frame bytes, flush order and request identity, matches "
              "model tool calls to native actions and their outcomes, and requires an executed tool in the batch. "
              "Responses without tools supply no transition. The reducer rechecks the stored durations against the relay and "
              "CLI clocks and pools eligible batches before calculating the ordinary median and nearest-rank P95. Application "
              "handling, delivery of CLI lifecycle observations and scheduling can all contribute to an interval.", "",
              f"All {totals['delivered_exchanges']:,} expected exchanges were delivered. {totals['no_tool_exchanges']:,} "
              f"had no tools. All {totals['matched_batches']:,} tool-issuing batches matched, covering "
              f"{totals['matched_tool_actions']:,} native actions. The selected trials recorded {totals['unmatched_native_actions']} "
              f"unmatched native actions, {totals['early_m2']} early M2 starts, {totals['missing_next_request']} missing "
              f"next requests, {totals['unverified_next_request']} unverified next requests and {totals['negative_m3']} "
              "negative M3 intervals.", "",
              "The grouped data includes counts and checksums for each trial. The original Follow-up 08 checkpoint uses "
              "`high` for the duty-cycled worker setting labeled moderate here. The 18 compressed archives are pinned by "
              "the manifest. Both percentile series and all matching counters reconcile with the published scheduling aggregate. "
              "[Checkpoint](../../../evidence/followup08-reliability/snapshot.json) · "
              "[Scheduling aggregate](../../../evidence/followup09/scheduling-aggregate.json) · "
              "[Original matcher](../../../../scripts/followup09/transitions.py) · "
              "[Data reducer](../../../../scripts/report_transition_latency.py) · [Reproduction](../README.md#overleaf-panels)", ""]
    return "\n".join(lines)
