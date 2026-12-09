#!/usr/bin/python3
"""Reduce Follow-up 11 host receipts to numeric evidence and render its Markdown report."""
import argparse
from collections import Counter, defaultdict
import gzip
import hashlib
import json
import math
from pathlib import Path
import statistics

from benchmark_e2e_policy import SENSITIVITY_SHA256, SchedulerSettings, verify_attachment
from run_design_sensitivity import assignments, design
from verify_refined_events import COUNTERS, check_revision

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "docs/evidence/followup11/analysis.json"
REPORT = ROOT / "docs/DESIGN_SENSITIVITY_RESULTS.md"
PHASES = ("RESPONSE_READY", "REQUEST_READY")
SERIES = ("individual_s", "makespan_s", "response_wake_ms", "request_wake_ms", "m2_ms", "m3_ms")


def summary(values):
    vals = sorted(x for x in values if x is not None)
    return dict(n=len(vals), median=statistics.median(vals), p95=vals[math.ceil(len(vals) * .95) - 1],
                min=vals[0], max=vals[-1]) if vals else dict(n=0, median=None, p95=None, min=None, max=None)


def need(condition, message):
    if not condition:
        raise ValueError(message)


def verify_debits(rows, stats, settings):
    """Reconstruct the packed response balance and uncapped continuation from successful kernel updates."""
    totals = Counter(r["kind"] for r in rows)
    need(set(totals) <= set(COUNTERS) and all(totals[k] == stats[name] for k, name in COUNTERS.items()),
         "policy events disagree with terminal counters")
    need(stats["policy_dropped"] == stats["policy_conflicts"] == 0, "lost policy decision or update")
    epochs = defaultdict(lambda: defaultdict(list))
    admissions = Counter()
    peak = revisions = 0
    enabled = {"both": {1, 2}, "response": {1}, "request": {2}, "neither": set()}[settings["preferences"]]
    for row in rows:
        candidate, kind = row["candidate"], row["kind"]
        need(candidate in (1, 2), "unknown preference class")
        if row["revision"] == 0:
            need(kind == "exit" and all(row[k] == 0 for k in ("ordinal", "remaining_before", "remaining_after",
                                                              "activation_ns", "signal_ns")), "invalid cold exit")
            continue
        need(candidate in enabled, "disabled preference changed state")
        epochs[row["window_id"]][row["revision"]].append(row)
        if kind == "admit":
            admissions[PHASES[candidate - 1]] += 1
            if candidate == 1:
                peak = max(peak, row["ordinal"])
    for versions in epochs.values():
        need(sorted(versions) == list(range(1, len(versions) + 1)), "missing signal revision")
        previous_remaining = previous_stamp = 0
        seeds = {}
        for rev, events in versions.items():
            signals = [r for r in events if r["kind"] in ("activate", "refresh")]
            need(len(signals) == 1 and signals[0]["kind"] == ("activate" if rev == 1 else "refresh"),
                 "missing or duplicate reset")
            seeds[rev] = signals[0]
        candidate = seeds[1]["candidate"]
        need(candidate == 1 or len(versions) == 1, "continuation rearmed")
        for rev in sorted(versions):
            seed, events = seeds[rev], versions[rev]
            need(all(r["pid"] == seed["pid"] and r["candidate"] == candidate for r in events), "epoch owner changed")
            following = seeds.get(rev + 1)
            limit = following["ts_ns"] if following else max(r["ts_ns"] for r in events)
            previous_remaining, _ = check_revision(seed, events, previous_remaining, previous_stamp,
                                                    limit, settings["budget"], 1_000_000_000)
            if following and any(r["kind"] == "expire" for r in events):
                need(following["signal_ns"] >= seed["activation_ns"] + 1_000_000_000, "stale refresh after expiry")
            previous_stamp = seed["activation_ns"]
            revisions += 1
    return dict(revisions=revisions, counts={k: totals[k] for k in COUNTERS},
                admissions={p: admissions[p] for p in PHASES}, max_response_ordinal=peak)


def quantile_bin(bins, fraction):
    total = sum(bins)
    if total:
        target, count = math.ceil(total * fraction), 0
        for depth, n in enumerate(bins):
            count += n
            if count >= target:
                return depth
    return None


def trial_metrics(receipt, archive):
    data = {k: [] for k in SERIES}
    agents, settings = receipt.get("agents", []), receipt["settings"]
    timed = [a for a in agents if 0 < a.get("started_ns", 0) < a.get("finished_ns", 0)]
    individual = [(a["finished_ns"] - a["started_ns"]) / 1e9 for a in timed]
    makespan = (max(a["finished_ns"] for a in timed) - min(a["started_ns"] for a in timed)) / 1e9 if len(timed) == 5 else None
    checks = dict(native_valid=receipt["native_valid"], detached=receipt.get("cleanup") is True,
                  enrollment=receipt.get("observer_ok") is True, attachment=False, debits=False)
    errors = []
    if receipt.get("attachment"):
        try:
            verify_attachment(receipt["attachment"], "off" if settings["preferences"] == "neither" else "refined",
                              SchedulerSettings(**settings))
            need(receipt["loader_sha256"] == SENSITIVITY_SHA256, "unrecognized loader")
            checks["attachment"] = True
        except (ValueError, RuntimeError) as exc:
            errors.append(str(exc))
    if checks["native_valid"] and checks["attachment"]:
        data["individual_s"] = individual
        if makespan is not None:
            data["makespan_s"] = [makespan]
    transitions = Counter()
    for a in archive.get("agents", []):
        measurement = a.get("measurements", {})
        transitions["agents_" + measurement.get("status", "unavailable")] += 1
        transitions.update(measurement.get("coverage", {}))
        for e in measurement.get("events", []):
            if e["m2_signed_ns"] >= 0:
                data["m2_ms"].append(e["m2_signed_ns"] / 1e6)
            if e["m3_ns"] is not None:
                data["m3_ms"].append(e["m3_ns"] / 1e6)
    scheduler, stats = archive.get("scheduler", {}), receipt.get("stats") or {}
    phase_counts = scheduler.get("phase_counts", {})
    queue, debits = scheduler.get("queue_depths"), None
    if scheduler.get("status") == "observed":
        for e in scheduler["wake_events"]:
            if e["latency_ns"] is not None:
                key = "response_wake_ms" if e["phase"] == "RESPONSE_READY" else "request_wake_ms"
                data[key].append(e["latency_ns"] / 1e6)
        need(all(len(data[k]) == phase_counts[p]["matched"] for p, k in zip(PHASES, ("response_wake_ms", "request_wake_ms"))),
             "wake archive counts differ")
        try:
            debits = verify_debits(scheduler["sensitivity_events"], stats, settings)
            checks["debits"] = True
        except (KeyError, ValueError) as exc:
            errors.append(str(exc))
    else:
        errors.append("scheduler archive " + scheduler.get("status", "missing"))
    pressure = receipt.get("pressure") or {}
    seconds = pressure.get("elapsed_ns", 0) / 1e9
    workers = receipt.get("workers", [])
    timed_workers = [w["timed_schedstat"] for w in workers if w.get("timed_schedstat", {}).get("timeslices", 0) > 0]
    slices = sum(w["timeslices"] for w in timed_workers)
    cpu_s = sum(w["runtime_ns"] for w in timed_workers) / 1e9
    cpu_runs = pressure.get("timeslices")
    cpu_ns = sum(c["runtime_ns"] or 0 for c in pressure.get("per_cpu", {}).values())
    granular = dict(workers_measured=len(timed_workers), worker_slices=slices,
                    worker_cpu_s=cpu_s, worker_ms_per_slice=1000 * cpu_s / slices if slices else None,
                    worker_iterations=sum(w.get("iterations", 0) for w in workers),
                    worker_lifetime_cpu_s=sum(w.get("cpu_ns", 0) for w in workers) / 1e9,
                    cpu_timeslices=cpu_runs, cpu_ms_per_slice=cpu_ns / cpu_runs / 1e6 if cpu_runs else None,
                    dispatch_calls=stats.get("dispatch"), successful_dispatches=(stats.get("normal_dispatch", 0) +
                    stats.get("boost_dispatch", 0)) if stats else None,
                    window_s=seconds, busy_fraction=pressure.get("busy_fraction"),
                    waiting_per_cpu=pressure.get("mean_waiting_per_cpu"), runqueue_delay_ms=(
                    pressure["mean_runqueue_delay_ns"] / 1e6 if pressure.get("mean_runqueue_delay_ns") is not None else None))
    if timed:
        start, end = min(a["started_ns"] for a in timed), max(a["finished_ns"] for a in timed)
        checks["workers_spanned"] = len(workers) == 4 and all(w["stopped_by_driver"] and
            0 < w.get("started_ns", 0) <= start <= end <= w.get("finished_ns", 0) for w in workers)
    totals = dict(assigned=5, timed=len(timed), verified=sum(a.get("ok") is True for a in agents),
                  accepted=sum(a.get("grade") == "accepted" for a in agents),
                  replay_outbound=sum(a.get("replay_outbound_requests", 0) for a in agents),
                  outbound_receipts=sum("replay_outbound_requests" in a for a in agents),
                  matched_exit_codes=sum(a.get("matching_exit_codes", 0) for a in agents),
                  matched_patches=sum(a.get("matching_patch_actions", 0) for a in agents),
                  requests=sum(a.get("model_requests", 0) for a in agents))
    trial = dict(repetition=receipt["repetition"], checks=checks, errors=errors, reason=receipt.get("reason"),
                 totals=totals, observed_makespan_s=makespan, series={k: summary(v) for k, v in data.items()},
                 transitions=dict(transitions), wake_counts=phase_counts, trace_coverage=scheduler.get("coverage", {}),
                 debits=debits, granularity=granular)
    return trial, data, queue


def cell_key(load, preferences, budget=4, slice_ms=2):
    return f"{load}/{preferences}/{budget}/{slice_ms}"


def aggregate(spool):
    def read(path):
        return json.loads(path.read_bytes())
    status, spec = read(spool / "status.json"), read(spool / "design.json")
    plan = assignments()
    need(spec["assignments"] == plan and status["protocol_sha256"] == spec["protocol_sha256"]
         and spec["loader_sha256"] == SENSITIVITY_SHA256, "assignment or build mismatch")
    result = dict(schema=1, state=status["state"], planned=48, attempted=len(status["trials"]),
                  design={k: v for k, v in spec.items() if k != "assignments"}, cells={}, totals={})
    series, queues = defaultdict(lambda: defaultdict(list)), defaultdict(list)
    total = Counter()
    for item, stage in zip(plan, status["trials"], strict=False):
        tag = item["session_id"]
        need(tag == stage["session_id"], "trial differs from assigned order")
        receipt = read(spool / "trials" / (tag + ".json"))
        need(all(receipt[k] == value for k, value in item.items()) and receipt["native_valid"] == stage["native_valid"],
             "trial receipt differs from assignment")
        key = cell_key(item["contention"], **item["settings"])
        cell = result["cells"].setdefault(key, dict(contention=item["contention"], settings=item["settings"], trials=[]))
        archive = {}
        if stage.get("events_sha256"):
            raw = (spool / "events" / (tag + ".json.gz")).read_bytes()
            need(hashlib.sha256(raw).hexdigest() == stage["events_sha256"] == receipt["events_sha256"], "archive digest mismatch")
            archive = json.loads(gzip.decompress(raw))
            need(archive["session_id"] == tag and archive["settings"] == item["settings"], "wrong event archive")
        trial, measured, queue = trial_metrics(receipt, archive)
        if receipt.get("export_error"):
            trial["errors"].append("event export failed")
        cell["trials"].append(trial)
        total.update(trial["totals"])
        for k, values in measured.items():
            series[key][k].extend(values)
        if queue:
            queues[key].append(queue)
    for key, cell in result["cells"].items():
        cell["series"] = {k: summary(series[key][k]) for k in SERIES}
        cell["queue"] = {}
        for scope in ("all", "both"):
            for dsq in ("normal", "preferred"):
                histograms = [q[scope][dsq] for q in queues[key]]
                bins = [sum(v) for v in zip(*histograms, strict=True)]
                cell["queue"][scope + "_" + dsq] = dict(n=sum(bins), median=quantile_bin(bins, .5), p95=quantile_bin(bins, .95))
        cell["queue"]["read_errors"] = sum(q["read_errors"] for q in queues[key])
    result["totals"] = dict(total)
    result["contrasts"] = contrasts(result["cells"])
    return result


def planned():
    spec, _ = design()
    return dict(schema=1, state="awaiting_host_run", planned=len(spec["assignments"]), attempted=0,
                design={k: v for k, v in spec.items() if k != "assignments"}, cells={}, totals={}, contrasts={})


def contrasts(cells):
    output = {}
    for load in ("moderate", "high"):
        def evaluate(label, terms):
            values = []
            for rep in (1, 2, 3):
                parts = []
                for key, weight in terms:
                    trial = next((t for t in cells.get(key, {}).get("trials", []) if t["repetition"] == rep), {})
                    seconds = trial.get("series", {}).get("makespan_s", {}).get("median")
                    if seconds is None:
                        break
                    parts.append(weight * seconds)
                if len(parts) == len(terms):
                    values.append(sum(parts))
            output[load + "/" + label] = dict(n=len(values), by_repetition_s=values,
                                                mean_s=statistics.mean(values) if values else None)
        ref = cell_key(load, "neither")
        both = cell_key(load, "both")
        response = cell_key(load, "response")
        request = cell_key(load, "request")
        evaluate("response minus neither", [(response, 1), (ref, -1)])
        evaluate("request minus neither", [(request, 1), (ref, -1)])
        evaluate("both minus neither", [(both, 1), (ref, -1)])
        evaluate("interaction", [(both, 1), (response, -1), (request, -1), (ref, 1)])
        for budget in (1, 8):
            evaluate(f"budget {budget} minus 4", [(cell_key(load, "both", budget), 1), (both, -1)])
        if load == "high":
            for ms in (1, 2, 4):
                evaluate(f"B3 minus B2 at {ms} ms", [(cell_key(load, "both", slice_ms=ms), 1),
                                                     (cell_key(load, "neither", slice_ms=ms), -1)])
    return output


def fmt(value, places=2):
    return "—" if value is None else f"{value:,.{places}f}"


def render(result):
    cells = result["cells"]
    trials = [t for c in cells.values() for t in c["trials"]]
    native_ok = sum(t["checks"]["native_valid"] for t in trials)
    audited = sum(t["checks"]["debits"] for t in trials)
    totals = result["totals"]
    if not trials:
        return "\n".join(["# Scheduler mechanism ablation and parameter sensitivity", "",
            "The 48-trial assignment is prepared. At this checkpoint, no timed trial has started, and there are "
            "no measured effects for the signal, budget or slice comparisons.", "",
            "Each of three randomized blocks contains six moderate- and ten high-contention configurations. "
            "Five agents replay the frozen Follow-up 09 trajectories on two workload CPUs with four workers. "
            "The default-policy decision sequence matched the archived implementation over 65,536 events. "
            "[Study design and validation](IMPLEMENTATION_DETAILS.md#follow-up-11--mechanism-ablation-and-parameter-sensitivity)", "",
            "On the prepared laptop, these commands display the assignment, run or resume it and generate "
            "the measurements from the retained host receipts.", "", "```sh", "make -j2",
            "python3 -I scripts/run_design_sensitivity.py --plan",
            'pkexec --disable-internal-agent /usr/bin/python3 -I -B "$PWD/scripts/run_design_sensitivity.py" --run --uid "$(id -u)"',
            "python3 scripts/report_design_sensitivity.py --from-host /var/lib/cse506-followup11", "```", ""])
    lines = ["# Scheduler mechanism ablation and parameter sensitivity", "",
             f"The campaign recorded {len(trials)} of 48 assigned trials. {native_ok} passed the full five-agent "
             f"offline replay check. {totals.get('accepted', 0)} of {totals.get('assigned', 0)} assigned patches "
             f"matched their independently accepted frozen reference. The controller state is `{result['state']}`.", ""]
    if cells:
        for load in ("moderate", "high"):
            diff = result["contrasts"][load + "/both minus neither"]
            if diff["n"]:
                lines.append(f"Under {load} contention, enabling both preferences changed five-agent makespan by "
                             f"**{diff['mean_s']:+.2f} s** on average across {diff['n']} matched repetitions.")
        lines.append("")
    lines += ["Five native Codex agents shared CPUs 2 and 4. Moderate contention added four workers active for "
              "10 of every 40 ms. High contention used four continuously runnable workers. Each repetition "
              "ran every one of the 16 load and configuration combinations once in a seeded random order. "
              "The same loader and the same in-kernel wake classifier, queue sampler and endpoint instrumentation "
              "ran in every arm. [Grouped and per-repetition measurements](evidence/followup11/analysis.json)", "",
              "## End-to-end timing", "",
              "Makespan spans the first native launch through the last of the five exits. The repetition column "
              "gives all observed makespans in run-block order. The individual distribution and policy contrasts "
              "use trials that passed frozen replay and attachment validation. The five concurrent agents "
              "share a trial and their times are dependent.", "",
              "| Load | Preferred signal | Response budget | Slice (ms) | Valid / run | Makespan by repetition (s) | Individual time, n · median / p95 (s) |",
              "|---|---|---:|---:|---:|---|---|"]
    def config_order(c):
        modes = ("neither", "response", "request", "both")
        s = c["settings"]
        return (("moderate", "high").index(c["contention"]), s["slice_ms"] != 2, s["slice_ms"],
                s["budget"] != 4, modes.index(s["preferences"]), s["budget"])
    ordered = sorted(cells.values(), key=config_order)
    def label(cell):
        s = cell["settings"]
        return f'{cell["contention"]} · {s["preferences"]} · {s["budget"]} · {s["slice_ms"]}'
    def dist(s):
        return f'{s["n"]:,} · {fmt(s["median"])} / {fmt(s["p95"])}'
    for c in ordered:
        s, runs = c["settings"], c["trials"]
        makespans = " / ".join(fmt(t["observed_makespan_s"]) for t in runs)
        lines.append(f'| {c["contention"]} | {s["preferences"]} | {s["budget"]} | {s["slice_ms"]} | '
                     f'{sum(t["checks"]["native_valid"] for t in runs)} / {len(runs)} | {makespans} | {dist(c["series"]["individual_s"])} |')
    lines += ["", "## Mechanism, budget and slice contrasts", "",
              "Each difference uses two settings from the same randomized repetition block. The interaction is "
              "the change from enabling both signals after subtracting the two individual signal changes from the "
              "neither baseline (both − response − request + neither). B2 uses neither preference and B3 uses both. "
              "Negative values indicate shorter makespan for the first setting. Three repetitions provide a "
              "descriptive comparison for this roster and host.", "",
              "| Load | Contrast | Matched blocks | Mean difference (s) | Differences by repetition (s) |",
              "|---|---|---:|---:|---|"]
    for key, d in result["contrasts"].items():
        load, name = key.split("/", 1)
        delta = " / ".join(f"{v:+.2f}" for v in d["by_repetition_s"]) or "—"
        lines.append(f'| {load} | {name} | {d["n"]} | {fmt(d["mean_s"])} | {delta} |')
    lines += ["", "## Wakeups and tool transitions", "",
              "The configuration column gives load, preferred signal, response budget and requested slice in ms. "
              "Each entry shows count, median and nearest-rank p95 in milliseconds. Wake latency runs from the "
              "recognized kernel wake to its first execution. M2 spans the last emitted response event to the first "
              "local tool start. M3 spans the last tool end to receipt of the next request. Matched observations "
              "before a divergence retain their measurements. Early tool starts are counted separately.", "",
              "| Configuration | RESPONSE_READY | REQUEST_READY | M2 | M3 |",
              "|---|---|---|---|---|"]
    for c in ordered:
        cols = [dist(c["series"][k]) for k in ("response_wake_ms", "request_wake_ms", "m2_ms", "m3_ms")]
        lines.append("| " + " | ".join([label(c), *cols]) + " |")
    lines += ["", "## Preferred admissions and queues", "",
              "The two wake columns give preferred enqueues over all classified enqueues for each signal. "
              "Process-wide admission counts also include later enqueues within active epochs. Queue depths "
              "come from the same dispatch-time samples in every arm.", "",
              "| Configuration | Preferred / classified response wakes | Preferred / classified request wakes | All preferred admissions, response / request | Exhausted response revisions | Dispatches with both queues nonempty / sampled | Normal / preferred queue p95 |",
              "|---|---:|---:|---:|---:|---:|---:|"]
    for c in ordered:
        runs, q = c["trials"], c["queue"]
        counts = []
        for phase in PHASES:
            p = [r["wake_counts"].get(phase, {}) for r in runs]
            counts.append(f'{sum(v.get("preferred", 0) for v in p):,} / {sum(v.get("classified", 0) for v in p):,}')
        valid = [r["debits"] for r in runs if r["debits"] is not None]
        admit = " / ".join(f'{sum(d["admissions"][p] for d in valid):,}' for p in PHASES) if valid else "—"
        exhaust = f'{sum(d["counts"]["budget"] for d in valid):,}' if valid else "—"
        lines.append(f'| {label(c)} | {counts[0]} | {counts[1]} | {admit} | {exhaust} | '
                     f'{q["both_normal"]["n"]:,} / {q["all_normal"]["n"]:,} | '
                     f'{fmt(q["all_normal"]["p95"], 0)} / {fmt(q["all_preferred"]["p95"], 0)} |')
    lines += ["", "## CPU pressure, worker progress and effective slice", "",
              "The table reports medians of trial measurements. Worker CPU time per scheduled execution divides "
              "timed CPU service by the four workers’ Linux schedstat timeslice count. Continuous high-load workers "
              "give the closest view of effective granularity. Duty-cycled workers can yield early. The workload-CPU "
              "counters also include other work scheduled on those CPUs. Dispatch calls and worker counters have "
              "different scopes. Full worker-loop counts include startup and shutdown.", "",
              "| Configuration | CPU busy (%) | Waiting threads / CPU | Runqueue delay (ms) | Worker CPU / execution (ms) | Workload CPU / execution (ms) | Worker executions | Dispatch calls | Worker CPU (s) | Worker iterations |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for c in ordered:
        def med(k):
            return summary(t["granularity"][k] for t in c["trials"])["median"]
        busy = med("busy_fraction")
        cols = [fmt(busy * 100 if busy is not None else None), fmt(med("waiting_per_cpu")), fmt(med("runqueue_delay_ms")),
                fmt(med("worker_ms_per_slice")), fmt(med("cpu_ms_per_slice")), fmt(med("worker_slices"), 0),
                fmt(med("dispatch_calls"), 0), fmt(med("worker_cpu_s")), fmt(med("worker_iterations"), 0)]
        lines.append("| " + " | ".join([label(c), *cols]) + " |")
    coverage = Counter()
    trans = Counter()
    for t in trials:
        coverage.update(t["trace_coverage"])
        trans.update(t["transitions"])
    failures = [(c, t) for c in ordered for t in c["trials"] if t["reason"] or t["errors"] or not all(t["checks"].values())]
    lines += ["", "## Validation and limitations", "",
              f'The independent verifier reconciled the response credit resets, debits, exhaustion and expiry, the '
              f'uncapped request continuations, and the final accounting in {audited} of {len(trials)} trials. '
              f'{sum(t["checks"]["attachment"] for t in trials)} attachments matched their assigned configuration. '
              f'{sum(t["checks"]["enrollment"] for t in trials)} trials verified scheduler enrollment, '
              f'{sum(t["checks"].get("workers_spanned", False) for t in trials)} verified that all four workers '
              f'spanned the native interval and {sum(t["checks"]["detached"] for t in trials)} verified detachment.', "",
              f'The offline relay receipts covered {totals.get("outbound_receipts", 0)} agents and recorded '
              f'{totals.get("replay_outbound", 0)} outbound inference requests. The verifier matched '
              f'{totals.get("matched_exit_codes", 0):,} real shell exits and {totals.get("matched_patches", 0):,} '
              f'native patch operations. It checked the final patches against the accepted SWE-bench references.', "",
              f'The kernel archive paired {coverage["matched"]:,} of {coverage["classified_enqueues"]:,} classified '
              f'enqueues, with {coverage["unmatched_running"]:,} missing first executions, {coverage["orphan_running"]:,} '
              f'orphan running events and {coverage["invalid"]:,} invalid pairs. The ring buffer dropped '
              f'{coverage["runtime_trace_dropped"]:,} runtime trace records. The per-window observation cap omitted '
              f'{coverage["runtime_budget_exhausted"]:,} enqueue observations. The endpoint matcher found '
              f'{trans["early_m2"]:,} early starts, {trans["missing_next_request"]:,} missing next requests and '
              f'{trans["unmatched_native_actions"]:,} unmatched native actions. Per-repetition summaries include '
              f'the complete coverage counters.', ""]
    if failures:
        for c, t in failures:
            why = [t["reason"]] if t.get("reason") else []
            why.extend(t["errors"])
            why.extend(k for k, v in t["checks"].items() if not v)
            lines.append(f'- {label(c)}, repetition {t["repetition"]}: ' + ", ".join(why) + ".")
        lines.append("")
    lines += ["This experiment used the existing fixed-trajectory mixed roster and a common in-kernel observer. "
              "The observational limit and cold stack classifications restrict the wake sample. Earlier replay "
              "and live-inference measurements retain their original instrumentation and budgets. The original "
              "scheduler defaults remain four response admissions and a 2 ms slice. "
              "[Implementation](IMPLEMENTATION_DETAILS.md#follow-up-11--mechanism-ablation-and-parameter-sensitivity)", "",
              "## Reproduction", "",
              "From the project root on the prepared laptop, build the loader, display the frozen assignment, "
              "run or resume it, and regenerate the public evidence. The host retains the original trial receipts, "
              "trace files and endpoint clocks under `/var/lib/cse506-followup11`.", "",
              "```sh", "make -j2", "python3 -I scripts/run_design_sensitivity.py --plan",
              'pkexec --disable-internal-agent /usr/bin/python3 -I -B "$PWD/scripts/run_design_sensitivity.py" --run --uid "$(id -u)"',
              "python3 scripts/report_design_sensitivity.py --from-host /var/lib/cse506-followup11",
              "python3 scripts/report_design_sensitivity.py --render docs/evidence/followup11/analysis.json", "```", ""]
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--from-host", type=Path, metavar="SPOOL")
    action.add_argument("--render", type=Path, metavar="ANALYSIS")
    action.add_argument("--planned", action="store_true", help="render the pre-measurement checkpoint")
    parser.add_argument("--evidence", type=Path, default=EVIDENCE)
    parser.add_argument("--report", type=Path, default=REPORT)
    args = parser.parse_args()
    if args.from_host or args.planned:
        data = aggregate(args.from_host) if args.from_host else planned()
        if args.planned and args.evidence.is_file() and json.loads(args.evidence.read_bytes()).get("attempted"):
            parser.error("measured evidence already exists at the output path")
        args.evidence.parent.mkdir(parents=True, exist_ok=True)
        args.evidence.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")
    else:
        data = json.loads(args.render.read_bytes())
    args.report.write_text(render(data))
