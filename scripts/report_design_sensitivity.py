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


def trial_metrics(receipt, archive, *, matched=False):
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
            mode = "off" if settings["preferences"] == "neither" else "refined"
            expected = SENSITIVITY_SHA256
            if matched:
                from benchmark_e2e_policy import MATCHED_SHA256
                expected = MATCHED_SHA256
                verify_attachment(receipt["attachment"], mode, SchedulerSettings(**settings), matched=True)
            else:
                verify_attachment(receipt["attachment"], mode, SchedulerSettings(**settings))
            need(receipt["loader_sha256"] == expected, "unrecognized loader")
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
    checks["both_classified"] = all(phase_counts.get(p, {}).get("classified", 0) > 0 for p in PHASES)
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
            enabled = (settings["preferences"] in ("both", "response"), settings["preferences"] in ("both", "request"))
            checks["active_preferences"] = all((debits["admissions"][p] > 0) == active for p, active in zip(PHASES, enabled))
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
    capacity_s = len(pressure.get("workload_cpus", [])) * seconds
    worker_rates = [w["iterations"] * 1e9 / (w["finished_ns"] - w["started_ns"]) for w in workers
                    if "iterations" in w and w.get("finished_ns", 0) > w.get("started_ns", 0) > 0]
    granular = dict(workers_measured=len(timed_workers), worker_slices=slices,
                    worker_cpu_s=cpu_s, worker_ms_per_slice=1000 * cpu_s / slices if slices else None,
                    worker_cpu_share=cpu_s / capacity_s if capacity_s and len(timed_workers) == 4 else None,
                    worker_iterations=sum(w.get("iterations", 0) for w in workers),
                    worker_iterations_per_s=sum(worker_rates) if len(worker_rates) == 4 else None,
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
    checks["worker_granularity"] = len(timed_workers) == 4 and cpu_s > 0
    if receipt["contention"] == "high":
        checks["sustained_high_pressure"] = ((granular["busy_fraction"] or 0) >= .9 and
            (granular["waiting_per_cpu"] or 0) >= 1 and (granular["runqueue_delay_ms"] or 0) >= 1)
    totals = dict(assigned=5, timed=len(timed), verified=sum(a.get("ok") is True for a in agents),
                  accepted=sum(a.get("grade") == "accepted" for a in agents),
                  replay_outbound=sum(a.get("replay_outbound_requests", 0) for a in agents),
                  outbound_receipts=sum("replay_outbound_requests" in a for a in agents),
                  matched_exit_codes=sum(a.get("matching_exit_codes", 0) for a in agents),
                  matched_patches=sum(a.get("matching_patch_actions", 0) for a in agents),
                  requests=sum(a.get("model_requests", 0) for a in agents))
    trial = dict(order=receipt["order"], repetition=receipt["repetition"], event_archive_sha256=receipt.get("events_sha256"),
                 checks=checks, errors=errors, reason=receipt.get("reason"),
                 totals=totals, observed_makespan_s=makespan, series={k: summary(v) for k, v in data.items()},
                 transitions=dict(transitions), wake_counts=phase_counts, trace_coverage=scheduler.get("coverage", {}),
                 debits=debits, granularity=granular)
    if matched:
        observed = {k: stats.get("postcap_" + k) for k in ("classifications", "response_candidates", "request_candidates")}
        observed["enqueues_beyond_limit"] = trial["trace_coverage"].get("runtime_budget_exhausted")
        trial["beyond_limit"] = observed
        checks["postcap_witness"] = (all(type(v) is int and v >= 0 for v in observed.values())
            and observed["enqueues_beyond_limit"] > 0 and observed["classifications"] > 0
            and observed["response_candidates"] + observed["request_candidates"] <= observed["classifications"])
    return trial, data, queue


def cell_key(load, preferences, budget=4, slice_ms=2):
    return f"{load}/{preferences}/{budget}/{slice_ms}"


def aggregate(spool, *, matched=False):
    def read(path):
        return json.loads(path.read_bytes())
    status, spec = read(spool / "status.json"), read(spool / "design.json")
    expected = SENSITIVITY_SHA256
    plan = assignments()
    if matched:
        from benchmark_e2e_policy import MATCHED_SHA256
        expected = MATCHED_SHA256
        plan = assignments(True)
    need(spec["assignments"] == plan and status["protocol_sha256"] == spec["protocol_sha256"]
         and spec["loader_sha256"] == expected, "assignment or build mismatch")
    need(len(status["trials"]) <= len(plan) and (status["state"] != "completed" or len(status["trials"]) == len(plan)),
         "completed trial count differs from frozen schedule")
    result = dict(schema=1, state=status["state"], planned=len(plan), attempted=len(status["trials"]),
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
        trial, measured, queue = trial_metrics(receipt, archive, matched=matched)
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
    if matched:
        names = ("response minus neither", "request minus neither", "both minus neither", "interaction")
        result["contrasts"] = {f"moderate/{n}": result["contrasts"][f"moderate/{n}"] for n in names}
    return result


def planned():
    spec, _ = design()
    return dict(schema=1, state="awaiting_host_run", planned=len(spec["assignments"]), attempted=0,
                design={k: v for k, v in spec.items() if k != "assignments"}, cells={}, totals={}, contrasts={})


def contrasts(cells):
    output = {}
    by_rep = {(key, t["repetition"]): t["series"] for key, cell in cells.items() for t in cell["trials"]
              if t["series"].get("makespan_s", {}).get("median") is not None}
    for load in ("moderate", "high"):
        def evaluate(label, terms):
            def paired(metric, statistic):
                reps, deltas = [], []
                for rep in (1, 2, 3):
                    values = [by_rep.get((key, rep), {}).get(metric, {}).get(statistic) for key, _ in terms]
                    if all(v is not None for v in values):
                        reps.append(rep)
                        deltas.append(sum(v * weight for v, (_, weight) in zip(values, terms)))
                return dict(n=len(deltas), repetitions=reps, differences=deltas,
                            mean=statistics.mean(deltas) if deltas else None)
            time = paired("makespan_s", "median")
            latency = {metric: {stat: paired(metric, stat) for stat in ("median", "p95")}
                       for metric in ("response_wake_ms", "request_wake_ms", "m2_ms", "m3_ms")}
            output[load + "/" + label] = dict(n=time["n"], by_repetition_s=time["differences"],
                                               repetitions=time["repetitions"], mean_s=time["mean"], latency_ms=latency)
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
            for mode, policy in (("neither", "B2"), ("both", "B3")):
                for ms in (1, 4):
                    evaluate(f"{policy} slice {ms} minus 2 ms", [(cell_key(load, mode, slice_ms=ms), 1),
                                                                 (cell_key(load, mode, slice_ms=2), -1)])
    return output


def fmt(value, places=2):
    return "—" if value is None else f"{value:,.{places}f}"


def matched_section(result, original):
    trials = [t for c in result["cells"].values() for t in c["trials"]]
    witnessed = sum(t["checks"]["postcap_witness"] for t in trials)
    accepted = result["totals"].get("accepted", 0)
    lines = ["## Matched moderate-load signal comparison", "",
             f'{len(trials)} of the 12 supplemental trials have receipts. {sum(t["checks"]["native_valid"] for t in trials)} '
             f'passed frozen replay, and {accepted} of {len(trials) * 5} patches matched their accepted references. '
             f'All four arms used a loader that keeps both classifiers active after the 2,048-enqueue recording limit. '
             f'The kernel directly witnessed continued classification in {witnessed} of {len(trials)} trials.', ""]
    delta = result["contrasts"]["moderate/both minus neither"]
    if delta["n"]:
        original_delta = original["contrasts"]["moderate/both minus neither"]
        lines += [f'With classifier work matched, enabling both preferences changed five-agent makespan by '
                  f'**{delta["mean_s"]:+.2f} s** on average over {delta["n"]} matched blocks.']
        if original_delta["n"]:
            lines[-1] += (f' The original moderate-load estimate was {original_delta["mean_s"]:+.2f} s. '
                          'The difference between these two collections includes run-to-run variation '
                          'as well as the change in classifier handling.')
        lines.append("")
    lines += ["These three additional randomized blocks used seed 50612 and the original moderate-load roster, "
              "4-credit budget and 2 ms slice. The original 48 trials finished before the supplemental schedule began. "
              "Each estimate pairs arms from the same block and collection period. "
              "[Matched measurement evidence](evidence/followup11/matched-moderate.json)", "",
              "| Preferred signal | Makespan by repetition (s) | Individual time, n · median / p95 (s) | Response wake, n · median / p95 (ms) | Request wake, n · median / p95 (ms) | M2, n · median / p95 (ms) | M3, n · median / p95 (ms) |",
              "|---|---|---|---|---|---|---|"]
    cells = [result["cells"][k] for k in (cell_key("moderate", m) for m in ("neither", "response", "request", "both"))
             if k in result["cells"]]
    for c in cells:
        spans = " / ".join(fmt(t["observed_makespan_s"]) for t in c["trials"])
        metrics = [c["series"][k] for k in ("individual_s", "response_wake_ms", "request_wake_ms", "m2_ms", "m3_ms")]
        desc = [f'{m["n"]:,} · {fmt(m["median"])} / {fmt(m["p95"])}' for m in metrics]
        lines.append("| " + " | ".join([c["settings"]["preferences"], spans, *desc]) + " |")
    lines += ["", "| Contrast | Original moderate mean (s) | Matched mean (s) | Matched differences by repetition (s) | Matched median wake change, response / request (ms) | Matched median transition change, M2 / M3 (ms) |",
              "|---|---:|---:|---|---|---|"]
    for key, d in result["contrasts"].items():
        old = original["contrasts"][key]
        by_rep = " / ".join(f"{v:+.2f}" for v in d["by_repetition_s"]) or "—"
        med = [fmt(d["latency_ms"][k]["median"]["mean"]) for k in ("response_wake_ms", "request_wake_ms", "m2_ms", "m3_ms")]
        lines.append(f'| {key.split("/", 1)[1]} | {fmt(old["mean_s"])} | {fmt(d["mean_s"])} | {by_rep} | '
                     f'{med[0]} / {med[1]} | {med[2]} / {med[3]} |')
    lines += ["", "| Preferred signal | Wake callbacks classified after limit | Response / request candidates after limit | Enqueues beyond recording limit | All response / request admissions | Both queues occupied / sampled | CPU busy, median (%) | Worker CPU per execution, median (ms) |",
              "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for c in cells:
        runs = c["trials"]
        post = Counter()
        for t in runs:
            post.update({k: v for k, v in t["beyond_limit"].items() if v is not None})
        gates = [sum(t["debits"]["admissions"][p] for t in runs if t["debits"]) for p in PHASES]
        busy = summary(t["granularity"]["busy_fraction"] for t in runs)["median"]
        worker = summary(t["granularity"]["worker_ms_per_slice"] for t in runs)["median"]
        q = c["queue"]
        lines.append(f'| {c["settings"]["preferences"]} | {post["classifications"]:,} | {post["response_candidates"]:,} / '
                     f'{post["request_candidates"]:,} | {post["enqueues_beyond_limit"]:,} | {gates[0]:,} / {gates[1]:,} | '
                     f'{q["both_normal"]["n"]:,} / {q["all_normal"]["n"]:,} | {fmt(100*busy if busy is not None else None)} | {fmt(worker)} |')
    errors = [(c["settings"]["preferences"], t["repetition"], t["reason"], t["errors"],
               [k for k, v in t["checks"].items() if not v]) for c in cells for t in c["trials"]
              if t["reason"] or t["errors"] or not all(t["checks"].values())]
    if errors:
        lines += ["", "Supplemental trial checks requiring interpretation follow.", ""]
        for mode, rep, reason, issues, failed in errors:
            lines.append(f'- {mode}, repetition {rep} had ' + ", ".join(x for x in [reason, *issues, *failed] if x) + ".")
    coverage = Counter()
    for t in trials:
        coverage.update(t["trace_coverage"])
    totals = result["totals"]
    lines += ["", f'The supplemental archive paired {coverage["matched"]:,} of {coverage["classified_enqueues"]:,} '
              f'classified wakes and recovered {sum(t["series"]["m2_ms"]["n"] for t in trials):,} M2 and '
              f'{sum(t["series"]["m3_ms"]["n"] for t in trials):,} M3 intervals. Its runtime trace drop counter was '
              f'{coverage["runtime_trace_dropped"]:,}. The policy event drop counter was {coverage["policy_dropped"]:,}. '
              f'The host verified placements and worker lifetimes in '
              f'{sum(t["checks"]["enrollment"] and t["checks"].get("workers_spanned", False) for t in trials)} trials '
              f'and clean detachments in {sum(t["checks"]["detached"] for t in trials)}. '
              f'The local verifier matched {totals.get("matched_exit_codes", 0):,} real shell exits and '
              f'{totals.get("matched_patches", 0):,} native patch operations.']
    lines += ["", "The continued-classification counter is taken at the wake callback. The observation-limit counter "
              "is taken at enqueue. Their denominators can differ. The three new counters aggregate events on each CPU "
              "without emitting additional per-event records. The supplemental results give the signal ablation with "
              "matched post-limit classifier work. The original high-load, budget and slice comparisons follow.", "",
              "### Reproduce the matched comparison", "", "```sh", "python3 -B scripts/build_sensitivity_control.py",
              "python3 -I scripts/run_design_sensitivity.py --plan --matched-moderate",
              'pkexec --disable-internal-agent /usr/bin/python3 -I -B "$PWD/scripts/run_design_sensitivity.py" --run --matched-moderate --uid "$(id -u)"',
              "python3 scripts/report_design_sensitivity.py --from-host /var/lib/cse506-followup11", "```", ""]
    return lines


def render(result, matched=None):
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
                latency = [diff["latency_ms"][m]["median"] for m in ("response_wake_ms", "request_wake_ms", "m2_ms", "m3_ms")]
                if all(v["n"] == 3 for v in latency):
                    response, request, m2, m3 = [v["mean"] for v in latency]
                    lines[-1] += (f" Mean paired changes in the per-trial median wake latency were {response:+.2f} ms "
                                  f"for RESPONSE_READY and {request:+.2f} ms for REQUEST_READY. The corresponding "
                                  f"M2 and M3 changes were {m2:+.2f} and {m3:+.2f} ms.")
                lines.append("")
    lines += ["Five native Codex agents shared CPUs 2 and 4. Moderate contention added four workers active for "
              "10 of every 40 ms. High contention used four continuously runnable workers. Each repetition "
              "ran every one of the 16 load and configuration combinations once in a seeded random order. "
              "The same loader and the same in-kernel wake classifier, queue sampler and endpoint instrumentation "
              "ran in every arm. Both policies expose the same in-kernel wake clocks. Follow-up 09 used an "
              "additional passive probe for comparisons with EEVDF. "
              "[Grouped and per-repetition measurements](evidence/followup11/analysis.json)", "",
              "## End-to-end timing", "",
              "Makespan spans the first native launch through the last of the five exits. The repetition column "
              "gives all observed makespans in run-block order. The individual distribution and policy contrasts "
              "use trials that passed frozen replay and attachment validation. The five concurrent agents "
              "share a trial and their times are dependent. With 15 individual times in a complete cell, "
              "the nearest-rank p95 is its slowest observed agent.", "",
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
    for load in ("moderate", "high"):
        items = [result["contrasts"][load + "/" + name] for name in ("response minus neither", "request minus neither",
                 "interaction", "budget 1 minus 4", "budget 8 minus 4")]
        if all(d["n"] == 3 for d in items):
            response, request, interaction, one, eight = [d["mean_s"] for d in items]
            lines += ["", f"At {load} contention, RESPONSE_READY alone changed makespan by {response:+.2f} s "
                      f"and REQUEST_READY alone by {request:+.2f} s. Their interaction was {interaction:+.2f} s. "
                      f"With both preferences enabled, changing the response budget from 4 to 1 changed makespan "
                      f"by {one:+.2f} s. Changing it from 4 to 8 changed makespan by {eight:+.2f} s."]
    slice_diffs = [result["contrasts"][f"high/{p} slice {ms} minus 2 ms"] for p in ("B2", "B3") for ms in (1, 4)]
    if all(d["n"] == 3 for d in slice_diffs):
        b2_short, b2_long, b3_short, b3_long = [d["mean_s"] for d in slice_diffs]
        lines += ["", f"Under high contention, moving from 2 ms to 1 ms changed makespan by {b2_short:+.2f} s for "
                  f"B2 and {b3_short:+.2f} s for B3. Moving from 2 ms to 4 ms changed it by {b2_long:+.2f} s "
                  f"and {b3_long:+.2f} s, respectively."]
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
    lines += ["", "The following differences use the median and p95 within each trial and then average the "
              "within-repetition contrasts. Each entry is a change in milliseconds (median / p95). The per-repetition "
              "differences and sample counts are in the numeric evidence.", "",
              "| Load | Contrast | Response wake | Request wake | M2 | M3 |", "|---|---|---:|---:|---:|---:|"]
    for key, d in result["contrasts"].items():
        load, name = key.split("/", 1)
        measures = [d["latency_ms"][m] for m in ("response_wake_ms", "request_wake_ms", "m2_ms", "m3_ms")]
        fields = [f'{fmt(v["median"]["mean"])} / {fmt(v["p95"]["mean"])}' for v in measures]
        lines.append("| " + " | ".join([load, name, *fields]) + " |")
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
    peak = {n: max((t["debits"]["max_response_ordinal"] for c in ordered if c["settings"]["budget"] == n
                   and c["settings"]["preferences"] == "both" for t in c["trials"] if t["debits"]), default=None)
            for n in (1, 4, 8)}
    if all(peak.values()):
        lines += ["", f'At requested response budgets 1, 4 and 8 the largest verified admission ordinals were '
                  f'{peak[1]}, {peak[4]} and {peak[8]}, respectively. Each new response signal reset the balance '
                  f'for its revision. Request continuation checks used the uncapped state in every arm that enabled it.']
    lines += ["", "## CPU pressure, worker progress and effective slice", "",
              "The table reports medians of trial measurements. Worker CPU time per scheduled execution divides "
              "timed CPU service by the four workers’ Linux schedstat timeslice count. Continuous high-load workers "
              "give the closest view of effective granularity. Duty-cycled workers can yield early. The workload-CPU "
              "counters also include other work scheduled on those CPUs. Dispatch calls and worker counters have "
              "different scopes. Worker CPU share uses the two workload CPUs' timed capacity. Worker progress "
              "includes startup and shutdown, and its rate sums the four workers' iterations per lifetime second.", "",
              "| Configuration | CPU busy (%) | Waiting threads / CPU | Runqueue delay (ms) | Worker CPU / execution (ms) | Workload CPU / execution (ms) | Worker executions | Dispatch calls | Worker CPU (s / % of capacity) | Worker iterations (total / per s) |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for c in ordered:
        def med(k):
            return summary(t["granularity"][k] for t in c["trials"])["median"]
        busy = med("busy_fraction")
        share = med("worker_cpu_share")
        cols = [fmt(busy * 100 if busy is not None else None), fmt(med("waiting_per_cpu")), fmt(med("runqueue_delay_ms")),
                fmt(med("worker_ms_per_slice")), fmt(med("cpu_ms_per_slice")), fmt(med("worker_slices"), 0),
                fmt(med("dispatch_calls"), 0), f'{fmt(med("worker_cpu_s"))} / {fmt(100 * share if share is not None else None)}',
                f'{fmt(med("worker_iterations"), 0)} / {fmt(med("worker_iterations_per_s"), 0)}']
        lines.append("| " + " | ".join([label(c), *cols]) + " |")
    for mechanism, policy in (("neither", "B2"), ("both", "B3")):
        medians = [summary(t["granularity"]["worker_ms_per_slice"]
                           for t in cells.get(cell_key("high", mechanism, slice_ms=ms), {}).get("trials", []))["median"]
                   for ms in (1, 2, 4)]
        if all(v is not None for v in medians):
            lines += ["", f'At requested slices of 1, 2 and 4 ms, the {policy} high-load workers actually received '
                      f'{fmt(medians[0])}, {fmt(medians[1])} and {fmt(medians[2])} ms per scheduled execution '
                      f'(median across repetitions).']
    high_checks = [t["checks"].get("sustained_high_pressure", False) for c in ordered
                   if c["contention"] == "high" for t in c["trials"]]
    if high_checks:
        lines += ["", f'{sum(high_checks)} of {len(high_checks)} high-contention trials met the frozen full-run thresholds '
                  f'of 90% busy, one waiting thread per CPU and 1 ms mean runqueue delay.']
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
              f'Both readiness classes produced classified wakes in {sum(t["checks"]["both_classified"] for t in trials)} '
              f'trials. Per-phase admission counts matched the enabled preferences in '
              f'{sum(t["checks"].get("active_preferences", False) for t in trials)} trials.', "",
              f'The offline relay receipts covered {totals.get("outbound_receipts", 0)} agents and recorded '
              f'{totals.get("replay_outbound", 0)} outbound inference requests. The verifier matched '
              f'{totals.get("matched_exit_codes", 0):,} real shell exits and {totals.get("matched_patches", 0):,} '
              f'native patch operations. It checked the final patches against the accepted SWE-bench references.', "",
              f'The kernel archive paired {coverage["matched"]:,} of {coverage["classified_enqueues"]:,} classified '
              f'enqueues, with {coverage["unmatched_running"]:,} missing first executions, {coverage["orphan_running"]:,} '
              f'orphan running events and {coverage["invalid"]:,} invalid pairs. The kernel runtime trace drop counter '
              f'was {coverage["runtime_trace_dropped"]:,}. It includes missing wake metadata and failed delivery. The per-window observation cap omitted '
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
    for load in ("moderate", "high"):
        off = [t["trace_coverage"] for c in ordered if c["contention"] == load and c["settings"]["preferences"] == "neither"
               for t in c["trials"] if t["trace_coverage"]]
        over = sum(t["runtime_budget_exhausted"] for t in off)
        wake = sum(t["runtime_wake"] for t in off)
        if off and wake + over:
            lines += [f'In {len(off)} {load}-contention B2 trials, {over:,} of {wake + over:,} window wake enqueues '
                      f'({100 * over / (wake + over):.2f}%) fell beyond the 2,048-enqueue observation limit.', ""]
    lines += ["Both signal classifiers were enabled and used the same recording limit. The original B2 off path "
              "stops collecting stacks once a window fills. Each refined arm continues classifying to drive its "
              "enabled preferences beyond that point. In windows that fill, end-to-end comparisons with B2 include "
              "this difference in classifier work. The recorded wake distributions cover the common observation "
              "range. [Kernel wake and enqueue paths](../src/scx_agent.bpf.c)", ""]
    lines += ["This experiment used the existing fixed-trajectory mixed roster and a common in-kernel observer. "
              "The observational limit and cold stack classifications restrict the wake sample. Earlier replay "
              "and live-inference measurements retain their original instrumentation and budgets. The original "
              "scheduler defaults remain four response admissions and a 2 ms slice. "
              "[Implementation](IMPLEMENTATION_DETAILS.md#follow-up-11--mechanism-ablation-and-parameter-sensitivity)", "",
              "## Reproduction", "",
              "From the project root on the prepared laptop, build the loader, display the frozen assignment, "
              "run or resume it, and regenerate the public evidence. The host retains the original trial receipts, "
              "trace files and endpoint clocks under `/var/lib/cse506-followup11`. The exact acquisition source "
              "for a fresh original 48-trial replication is archived in "
              "[commit 270a6ab](https://github.com/BeenoSun/CSE506-OS-project/commit/270a6ab8eaec83a5563bee70b930513e4c43cfc5).", "",
              "```sh", "make -j2", "python3 -I scripts/run_design_sensitivity.py --plan",
              'pkexec --disable-internal-agent /usr/bin/python3 -I -B "$PWD/scripts/run_design_sensitivity.py" --run --uid "$(id -u)"',
              "python3 scripts/report_design_sensitivity.py --from-host /var/lib/cse506-followup11",
              "python3 scripts/report_design_sensitivity.py --render docs/evidence/followup11/analysis.json", "```", ""]
    if matched is not None:
        n = result["attempted"] + matched["attempted"]
        solved = result["totals"].get("accepted", 0) + matched["totals"].get("accepted", 0)
        assigned = result["totals"].get("assigned", 0) + matched["totals"].get("assigned", 0)
        outbound = result["totals"].get("replay_outbound", 0) + matched["totals"].get("replay_outbound", 0)
        lines = [*lines[:2], f'Across the original and supplemental schedules, {n} trials produced {solved} verified '
                 f'accepted patches from {assigned} assigned agents. The offline relays recorded {outbound} outbound model requests.',
                 "", *matched_section(matched, result), "## Original 48-trial sensitivity experiment", "", *lines[2:]]
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--from-host", type=Path, metavar="SPOOL")
    action.add_argument("--render", type=Path, metavar="ANALYSIS")
    action.add_argument("--planned", action="store_true", help="render the pre-measurement checkpoint")
    parser.add_argument("--evidence", type=Path, default=EVIDENCE)
    parser.add_argument("--matched-evidence", type=Path, help="matched evidence file alongside the original analysis")
    parser.add_argument("--report", type=Path, default=REPORT)
    args = parser.parse_args()
    matched = None
    matched_path = args.matched_evidence or (args.render or args.evidence).with_name("matched-moderate.json")
    if args.from_host or args.planned:
        data = aggregate(args.from_host) if args.from_host else planned()
        if args.planned and args.evidence.is_file() and json.loads(args.evidence.read_bytes()).get("attempted"):
            parser.error("measured evidence already exists at the output path")
        args.evidence.parent.mkdir(parents=True, exist_ok=True)
        args.evidence.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")
        if args.from_host and (args.from_host / "matched-moderate/status.json").is_file():
            matched = aggregate(args.from_host / "matched-moderate", matched=True)
            matched_path.parent.mkdir(parents=True, exist_ok=True)
            matched_path.write_text(json.dumps(matched, indent=2, allow_nan=False) + "\n")
    else:
        data = json.loads(args.render.read_bytes())
        if matched_path.is_file():
            matched = json.loads(matched_path.read_bytes())
        elif args.matched_evidence:
            parser.error("specified matched evidence file is missing")
    args.report.write_text(render(data, matched))
