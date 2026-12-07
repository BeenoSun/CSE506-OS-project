#!/usr/bin/env python3
"""Summarize the screened per-trial Follow-up 09 scheduling measurements."""
import argparse
from collections import Counter, defaultdict
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
from statistics import median


ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "docs/evidence/followup09"
HISTORICAL = (
    ("followup08-reliability", "13f02a52b302ba734857e9ded69467cec831062c886a1987a6f9e6d215814345"),
    ("followup08-heavy", "f7e4f43a8827a79cbc4dc81a7043b1033fcc879e132d16d77620cf9de48a790a"),
)
METRICS = ("M1", "M2", "early_M2_lead", "M3")
PHASES = ("RESPONSE_READY", "REQUEST_READY")
GROUP_NAMES = {"tool_only": "Tool", "transition_only": "Transition", "mixed": "Mixed"}


def read(path, expected=None):
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if expected is not None and digest != expected:
        raise ValueError(f"content digest differs for {path.name}")
    return json.loads(gzip.decompress(data) if path.suffix == ".gz" else data), digest


def stats(values):
    """Median and nearest-rank 95th percentile of the actual sample."""
    if not values:
        return {"n": 0, "median": None, "p95": None}
    if any(type(x) not in (int, float) or not math.isfinite(x) or x < 0 for x in values):
        raise ValueError("expected finite nonnegative observations")
    ordered = sorted(values)
    return {"n": len(ordered), "median": median(ordered), "p95": ordered[(95 * len(ordered) + 99) // 100 - 1]}


def add_counts(target, values):
    for name, n in values.items():
        if type(n) is int:
            if n < 0:
                raise ValueError("negative event count")
            target[name] += n


def transition_samples(measurements):
    samples = {metric: [] for metric in METRICS}
    for row in measurements.get("events", []):
        for metric, key in (("M1", "m1_ns"), ("M2", "m2_signed_ns"), ("M3", "m3_ns")):
            value = row.get(key)
            if value is None:
                continue
            if type(value) is not int or (metric != "M2" and value < 0):
                raise ValueError(f"invalid {metric} time")
            if metric == "M2" and value < 0:
                samples["early_M2_lead"].append(-value)
            else:
                samples[metric].append(value)
    return samples


def histogram_stats(histograms):
    """Report the 50th/95th order statistic bins and their possible overflow."""
    if not histograms:
        return {"n": 0, "median_bin": None, "p95_bin": None, "overflow_bin": None}
    sizes = {len(h) for h in histograms}
    if len(sizes) != 1 or not next(iter(sizes)):
        raise ValueError("incompatible queue depth histograms")
    totals = Counter()
    for values in histograms:
        if any(type(n) is not int or n < 0 for n in values):
            raise ValueError("invalid queue depth frequency")
        totals.update(dict(enumerate(values)))
    n = sum(totals.values())
    def select(percent):
        rank = (percent * n + 99) // 100
        for depth, mass in sorted(totals.items()):
            rank -= mass
            if rank <= 0:
                return depth
        return None
    return {"n": n, "median_bin": select(50) if n else None, "p95_bin": select(95) if n else None,
            "overflow_bin": len(histograms[0]) - 1}


def queues(rows):
    totals = Counter()
    histograms = defaultdict(list)
    maxima = defaultdict(list)
    for receipt, export in rows:
        base = receipt.get("policy_evidence", {})
        q = base.get("queue_depths")
        details = export.get("scheduler", {}).get("queue_depths", {}) if export else {}
        if q is None:
            continue
        if details and any(q[key] != details[key] for key in ("samples", "both_nonempty", "read_errors", "max")):
            raise ValueError("archive queue measurements disagree with trial receipt")
        totals["trials"] += 1
        add_counts(totals, {k: q[k] for k in ("samples", "both_nonempty", "read_errors")})
        for group in ("all", "both"):
            for lane in ("normal", "preferred"):
                key = f"{group}_{lane}"
                maxima[key].append(q["max"][group][lane])
                if group in details:
                    hist = details[group][lane]
                    if sum(hist) != q["samples" if group == "all" else "both_nonempty"]:
                        raise ValueError("queue depth histogram disagrees with sample count")
                    histograms[key].append(hist)
        accounting = base.get("policy_accounting", {})
        if accounting.get("complete") is True:
            totals["accounted_trials"] += 1
            add_counts(totals, {k: accounting[k] for k in ("enqueues", "policy_admissions")})
    return {"counts": dict(totals), "max": {k: max(v) for k,v in maxima.items()},
            "depth": {key: histogram_stats(values) for key, values in histograms.items()}}


def supporting(rows):
    raw = []
    for receipt, _ in rows:
        p = receipt.get("pressure", {})
        workers = [{k: w.get(k) for k in ("worker_index", "cpu_ns", "iterations", "wall_ns", "load_mode")}
                   for w in receipt.get("background", [])]
        raw.append({"session_id": receipt["session_id"],
                    "busy_fraction": p.get("busy_fraction"), "waiting_per_cpu": p.get("mean_waiting_per_cpu"),
                    "queue_delay_ns": p.get("mean_runqueue_delay_ns"), "workers": workers,
                    "worker_cpu_ns": sum(w["cpu_ns"] for w in workers) if all(type(w["cpu_ns"]) is int for w in workers) else None,
                    "worker_iterations": sum(w["iterations"] for w in workers) if all(type(w["iterations"]) is int for w in workers) else None})
    fields = ("busy_fraction", "waiting_per_cpu", "queue_delay_ns", "worker_cpu_ns", "worker_iterations")
    return raw, {key: stats([r[key] for r in raw if r[key] is not None]) for key in fields}


def cell_key(group):
    family, load, composition, policy = group
    return family, ("low", "moderate", "high").index(load), tuple(GROUP_NAMES).index(composition), policy


def append_series(target, series):
    for metric, values in series.items():
        target[metric].extend(values)


def transition_summary(rows):
    samples = defaultdict(list)
    passed = defaultdict(list)
    contributing = {m: set() for m in METRICS}
    statuses, coverage, exclusions = Counter(), Counter(), Counter()
    by_agent = []
    for receipt, export in rows:
        agents = {a["instance_id"]: a for a in export.get("agents", [])} if export else {}
        for agent in receipt["agents"]:
            instance = agent["instance_id"]
            item = agents.get(instance, {}).get("measurements", {})
            status = item.get("status", "unavailable")
            statuses[status] += 1
            if status == "unavailable" and item.get("reason"):
                exclusions[item["reason"]] += 1
            add_counts(coverage, item.get("coverage", {}))
            add_counts(exclusions, item.get("exclusions", {}))
            series = transition_samples(item)
            append_series(samples, series)
            if receipt["ok"]:
                append_series(passed, series)
            for metric in METRICS:
                if series[metric]:
                    contributing[metric].add(receipt["session_id"])
            by_agent.append({"session_id": receipt["session_id"], "instance_id": instance, "replay_ok": agent["replay_ok"],
                             "status": status, "coverage": item.get("coverage", {}), "exclusions": item.get("exclusions", {}),
                             "metrics_ns": {k: stats(v) for k,v in series.items()}})
    return {"all_ns": {m: dict(stats(samples[m]), trials=len(contributing[m])) for m in METRICS},
            "whole_verified_ns": {m: stats(passed[m]) for m in METRICS},
            "by_agent": by_agent, "agent_extraction": dict(statuses), "coverage": dict(coverage), "exclusions": dict(exclusions)}


def wake_summary(rows, passive):
    sample = defaultdict(list)
    sampled = defaultdict(set)
    phase_counts = defaultdict(Counter)
    statuses, counters, failures = Counter(), Counter(), Counter()
    for receipt, export in rows:
        trace = export.get("wake_trace" if passive else "scheduler", {}) if export else {}
        events_key = "events" if passive else "wake_events"
        if events_key not in trace:
            statuses["unavailable"] += 1
            if trace.get("reason"):
                failures[trace["reason"]] += 1
            continue
        statuses["exported"] += 1
        add_counts(counters, trace.get("coverage", {}))
        if not passive:
            add_counts(counters, trace.get("zero_candidate_retrospective", {}))
        phases = trace.get("phase_counts", {})
        for phase in PHASES:
            add_counts(phase_counts[phase], phases.get(phase, {}))
        members = {a["instance_id"] for a in receipt["agents"]}
        observed = Counter()
        for event in trace[events_key]:
            phase, value = event["phase"], event["latency_ns"]
            if phase not in PHASES or event["instance_id"] not in members:
                raise ValueError("wake event does not belong to a known instance and phase")
            if passive:
                phase_counts[phase]["classified"] += 1
            if value is None and (event.get("running_ns") is None or passive and event.get("wakeup_ns") is None):
                continue
            if (type(value) is not int or value < 0
                    or event["running_ns"] - event["wakeup_ns" if passive else "waking_ns"] != value):
                raise ValueError("wake latency differs from the observed phase, thread or timestamps")
            if passive and not event["waking_ns"] <= event["wakeup_ns"] <= event["running_ns"]:
                raise ValueError("wake tracepoint order differs")
            observed[phase] += 1
            if passive:
                phase_counts[phase]["matched"] += 1
            sample[phase].append(value)
            sampled[phase].add(receipt["session_id"])
        if phases and any(phases.get(phase, {}).get("matched", 0) != observed[phase] for phase in PHASES):
            raise ValueError("wake phase counts disagree with matched events")
        if trace.get("ok") is False:
            statuses["partial"] += 1
            failures[trace.get("reason", "unspecified")] += 1
        if passive:
            add_counts(counters, {k: v for k, v in trace.get("observer", {}).items()
                                  if k in ("overwritten_wakes", "lost", "wakes", "wakeups", "switches", "unresolved_stacks")})
    return {"phases": {p: dict(stats(sample[p]), trials=len(sampled[p]), counts=dict(phase_counts[p])) for p in PHASES},
            "coverage": dict(counters), "sources": dict(statuses), "exclusions": dict(failures)}


def event_evidence(path, receipt, level, source, expected=None, source_sha=None):
    if not path.is_file():
        return {}, None
    event, digest = read(path, expected)
    if (any(event.get(k) != receipt[k] for k in ("trial_id", "session_id", "policy", "composition"))
            or (source_sha and event.get("source_snapshot_sha256") != source_sha)
            or event["contention"] != level
            or event.get("ok") is not receipt["ok"]):
        raise ValueError(f"event archive does not match source trial {receipt['session_id']}")
    archived = [a["instance_id"] for a in event["agents"]]
    if len(set(archived)) != len(archived) or set(archived) != {a["instance_id"] for a in receipt["agents"]}:
        raise ValueError("event archive agent roster differs")
    return event, {"file": f"{source}/{path.name}", "sha256": digest}


def owner_clock_proxies(folder, missing):
    """Recover local hook intervals only for historical sessions with no protected event archive."""
    manifest_path = folder / "manifest.json"
    if not missing or not manifest_path.is_file():
        return None
    manifest, manifest_digest = read(manifest_path)
    if set(manifest["sources"].values()) != {digest for _, digest in HISTORICAL}:
        raise ValueError("owner clock inputs differ from the frozen snapshots")
    files = {r["file"]: r["sha256"] for r in manifest["files"]}
    if len(files) != len(manifest["files"]):
        raise ValueError("duplicate owner clock file")
    groups = defaultdict(list)
    inventory = []
    for receipt, level, digest in missing:
        session = receipt["session_id"]
        path = folder / f"{session}.json.gz"
        if path.name not in files:
            continue
        body, source = event_evidence(path, receipt, level, "owner-clocks", files[path.name], digest)
        if not source or body.get("scope") != "unprivileged_cli_hook_proxies":
            raise ValueError("expected a screened local clock file")
        by_id = {a["instance_id"]: a for a in receipt["agents"]}
        for agent in body["agents"]:
            if any(agent[k] != by_id[agent["instance_id"]][k] for k in ("pid", "started_ns", "finished_ns", "ok")):
                raise ValueError("owner clock data belong to a different native process")
        groups[(level, receipt["composition"], receipt["policy"])].append(body)
        inventory.append(dict(source, session_id=session))
    if not inventory:
        return None
    summarized = []
    for (level, comp, policy), trials in groups.items():
        values = defaultdict(list)
        exclusions = Counter()
        agents = hooks = native = 0
        for trial in trials:
            for agent in trial["agents"]:
                agents += 1
                hooks += len(agent["bounds"]["hooks"])
                native += len(agent["bounds"]["native"])
                add_counts(exclusions, agent["exclusions"])
                for event in agent["events"]:
                    offsets = [("post_hook_to_first_cli_ns", "first_cli_item_start_ns", "model_post_entry_ns"),
                               ("cli_end_to_next_pre_hook_ns", "next_model_pre_entry_ns", "last_cli_item_end_ns")]
                    for key, end, start in offsets:
                        if key in event:
                            if (type(event[key]) is not int or event[key] != event[end] - event[start]
                                    or not all(agent["started_ns"] <= event[k] <= agent["finished_ns"] for k in (end, start))):
                                raise ValueError("local interval does not match native clock boundaries")
                            values[key].append(event[key])
        def signed(values):
            if not values:
                return {"n": 0, "median": None, "p95": None, "negative": 0}
            ordered = sorted(values)
            return {"n": len(ordered), "median": median(ordered), "p95": ordered[(95*len(ordered)+99)//100-1],
                    "negative": sum(n < 0 for n in ordered)}
        summarized.append({"contention": level, "composition": comp, "policy": policy, "trials": len(trials),
                           "agents": agents, "hook_events": hooks, "native_item_events": native,
                           "post_hook_to_first_cli_ns": signed(values["post_hook_to_first_cli_ns"]),
                           "cli_end_to_next_pre_hook_ns": signed(values["cli_end_to_next_pre_hook_ns"]),
                           "exclusions": dict(exclusions)})
    return {"manifest_sha256": manifest_digest, "files": inventory, "cells": summarized}


def analyze(evidence):
    groups = defaultdict(list)
    sources = {}
    used = set()
    manifest_path = evidence / "archive/manifest.json"
    manifest_checksums = {}
    if manifest_path.is_file():
        manifest, sources["archive_manifest"] = read(manifest_path)
        for item in manifest["trials"]:
            if item["session_id"] in manifest_checksums or item["file"] != item["session_id"] + ".json.gz":
                raise ValueError("duplicate or misnamed archived file")
            manifest_checksums[item["session_id"]] = item["sha256"]
    for folder, expected in HISTORICAL:
        snapshot, digest = read(ROOT / "docs/evidence" / folder / "snapshot.json", expected)
        sources[folder] = digest
        for r in snapshot["trials"]:
            load = ("moderate" if folder == "followup08-reliability" and r["contention"] == "high"
                    else r["contention"])
            key = ("F08 policy", load, r["composition"], r["policy"])
            groups[key].append((r, "archive", digest))
    state = None
    snapshot_path = evidence / "snapshot.json"
    if snapshot_path.is_file():
        state, sources["followup09"] = read(snapshot_path)
        for stage, label in (("validation", "F09 qualification"), ("trials", "F09 policy"), ("diagnostics", "F09 diagnostic")):
            for r in state[stage]:
                key = (label, r["contention"], r["composition"], r["policy"])
                groups[key].append((r, "events", None))
    cells = []
    archives = []
    missing_historical = []
    for key, cases in sorted(groups.items(), key=lambda item: cell_key(item[0])):
        family, load, composition, policy = key
        rows = []
        for receipt, source, source_sha in cases:
            session = receipt["session_id"]
            if session in used:
                raise ValueError("duplicate trial session")
            used.add(session)
            path = evidence / source / f"{session}.json.gz"
            event_receipt = receipt.get("event_export", {})
            expected = manifest_checksums.get(session) if source == "archive" else event_receipt.get("sha256")
            if source == "events" and event_receipt.get("ok") and event_receipt.get("file") != path.name:
                raise ValueError("an event export does not name the assigned session")
            packet, identity = event_evidence(path, receipt, load, source, expected, source_sha)
            if expected and not identity:
                raise ValueError("a file listed in the archive manifest is missing")
            if identity:
                archives.append(dict(identity, session_id=session))
            elif source == "archive":
                missing_historical.append((receipt, load, source_sha))
            rows.append((receipt, packet))
        trials, machine = supporting(rows)
        cells.append({"source": family, "contention": load, "composition": composition, "policy": policy,
                      "trials": len(rows), "whole_verified": sum(receipt["ok"] for receipt, _ in rows),
                      "exports": sum(bool(e) for _, e in rows), "transitions": transition_summary(rows),
                      "kernel_wakes": wake_summary(rows, False), "passive_wakes": wake_summary(rows, True),
                      "queues": queues(rows), "host": machine, "trial_measurements": trials})
    result = {"schema": 1, "input_snapshot_sha256": sources, "event_files": archives, "cells": cells,
              "followup09_state": state["state"] if state else None, "high_gate": state["gate_ok"] if state else None}
    fallback = owner_clock_proxies(evidence / "owner-clocks", missing_historical)
    if fallback:
        result["owner_clock_proxies"] = fallback
    return result


def percentile_pair(values, scale=1e6):
    if not values["n"]:
        return "—"
    return f"{values['median']/scale:.3f} / {values['p95']/scale:.3f}"


def label(cell):
    return f"{cell['source']} | {GROUP_NAMES[cell['composition']]} | {cell['contention']} | {cell['policy']}"


def relative(base, target):
    return os.path.relpath(target, base.parent)


def render(analysis, output, evidence, data_path=None):
    cells = analysis["cells"]
    phase_trials = Counter()
    for cell in cells:
        phase_trials[cell["source"]] += cell["trials"]
    n_events = {m: sum(c["transitions"]["all_ns"][m]["n"] for c in cells) for m in METRICS}
    source_link = relative(output, data_path or evidence / "scheduling-analysis.json")
    lines = ["# Follow-up 09 — Scheduling effectiveness", "",
             f"The screened data cover {sum(phase_trials.values())} trial sessions, including "
             f"{phase_trials['F08 policy']} archived policy comparisons and {phase_trials['F09 diagnostic']} "
             f"new instrumented sessions. The extraction found {n_events['M2']:,} tool batches starting at or "
             f"after response completion, {n_events['early_M2_lead']:,} starting earlier and {n_events['M3']:,} "
             "matched intervals from a completed tool batch to the next request.", "",
             f"[Machine-readable summaries, event file digests and per-agent sample counts]({source_link})", "",
             "## Diagnostic settings and populations", "",
             "Each composition uses its frozen roster of five native agents on workload CPUs 2 and 4. "
             "Low contention uses no additional workers. Moderate uses four workers busy for 10 ms of each "
             "40 ms period. High uses four continuous workers. B1 runs Linux EEVDF, B2 uses the custom "
             "scheduler with preference disabled, and B3 enables refined preference. "
             "The replay services and measurement controller run on separate physical cores. "
             "[Evaluation settings and end-to-end gate](END_TO_END_RESULTS.md)", "",
             "| Trial source | Trial sessions | Whole-trial passes | Event files recovered |", "| --- | ---: | ---: | ---: |"]
    if "owner_clock_proxies" in analysis and not sum(n_events.values()):
        proxy = analysis["owner_clock_proxies"]["cells"]
        batches = sum(c["post_hook_to_first_cli_ns"]["n"] for c in proxy)
        lines[2] = (f"The available evidence covers {phase_trials['F08 policy']} archived Follow-up 08 policy trials "
                    f"and {phase_trials['F09 diagnostic']} new instrumented Follow-up 09 sessions. "
                    f"Local hook and CLI timestamps yield proxy intervals for {batches:,} tool batches. "
                    "The records used here lack authenticated response-send and request-receipt timestamps, "
                    "so primary M1, M2 and M3 estimates are unavailable.")
    for name, n in phase_trials.items():
        group = [c for c in cells if c["source"] == name]
        lines.append(f"| {name} | {n} | {sum(c['whole_verified'] for c in group)} | {sum(c['exports'] for c in group)} |")
    if analysis["high_gate"] is not None:
        lines += ["", ("The full five-agent high-contention replay gate passed before the policy campaign began."
                       if analysis["high_gate"] else "The full high-contention gate failed. The controller retained "
                       "the qualification attempts and selected moderate contention for the separate diagnostic runs.")]
    raw_links = [f"[{title}]({relative(output, evidence / path)})" for path, title in
                 (("archive/manifest.json", "Archived event files and checksums"), ("snapshot.json", "Follow-up 09 controller snapshot"),
                  ("events", "New per-trial event archives")) if (evidence / path).exists()]
    if raw_links:
        lines += ["", " · ".join(raw_links)]
    lines += ["", "The event tables include authenticated observations from partial and complete replays. "
              "They retain observations independently of preferred admission. A divergence shortens a trajectory "
              "and can change the mix of observed phases. The JSON also reports transition summaries restricted "
              "to whole-trial passes. The primary completion-time comparison uses its own whole-trial admission rule.", "",
              "## Local tool transitions", "",
              "M1 starts at the outbound flush containing the first response event. M2 starts at the flush "
              "containing `response.completed`. Both end at the observed start of the response’s first local tool. "
              "An early start appears in a separate lead-time column as the positive interval from tool start "
              "to response completion. M3 starts at the end of the last tool in the batch and ends when the "
              "replay endpoint receives the next request. The CLI’s native start and completion observations "
              "are lifecycle proxies and include the cost of event delivery. "
              "[Responses streaming events](https://developers.openai.com/api/reference/resources/responses/streaming-events)", "",
              "Each table entry gives the event count followed by median / nearest-rank p95 in milliseconds. "
              "Samples are pooled within each source, roster, load and policy. Events sharing a trial or "
              "an agent are dependent. The p95 describes observed variability within these runs.", "",
              "| Source | Roster | Load | Policy | M2 post-response | Early M2 lead | M3 tool-to-request | M1 response-to-tool |",
              "| --- | --- | --- | --- | ---: | ---: | ---: | ---: |"]
    for c in cells:
        stats_by_metric = c["transitions"]["all_ns"]
        fmt = lambda s: f"{s['n']} · {percentile_pair(s)}" if s["n"] else "0 · —"
        lines.append(f"| {label(c)} | " + " | ".join(fmt(stats_by_metric[m]) for m in ("M2", "early_M2_lead", "M3", "M1")) + " |")
    lines.extend(contrasts(cells))
    if "owner_clock_proxies" in analysis:
        lines.extend(owner_table(analysis["owner_clock_proxies"], output, evidence))
    lines.extend(wake_table(cells))
    lines.extend(queue_table(cells))
    lines.extend(host_table(cells))
    lines.extend(coverage_notes(analysis))
    return "\n".join(lines) + "\n"


def owner_table(proxy, output, evidence):
    cells = proxy["cells"]
    post, following = "post_hook_to_first_cli_ns", "cli_end_to_next_pre_hook_ns"
    totals = {key: sum(c[key]["n"] for c in cells) for key in (post, following)}
    manifest = relative(output, evidence / "owner-clocks/manifest.json")
    lines = ["", "### Local hook and CLI intervals", "",
             f"Owner-readable native logs supplied local clocks for {len(proxy['files'])} earlier trials "
             f"whose authenticated relay archives were unavailable. Across {sum(c['agents'] for c in cells)} agents, "
             f"{totals[post]:,} tool batches could be timed from entry to the successful PostModelRequest hook "
             f"to the first CLI tool start. For {totals[following]:,} batches, the next PreModelRequest hook "
             "also provided a local endpoint after the last CLI tool completion. These batches are grouped by "
             "local hook intervals. The server event times and model call identities required for M1, M2 and "
             f"M3 are unavailable in these logs. [Screened hook and native observations]({manifest})", "",
             "| Roster | Load | Policy | Trials | Post-model hook to first CLI start, n · median / p95 (ms) | "
             "Last CLI completion to next pre-model hook, n · median / p95 (ms) |",
             "| --- | --- | --- | ---: | ---: | ---: |"]
    for c in cells:
        fields = [f"{c[k]['n']} · {percentile_pair(c[k])}" if c[k]["n"] else "0 · —" for k in (post, following)]
        lines.append(f"| {GROUP_NAMES[c['composition']]} | {c['contention']} | {c['policy']} | {c['trials']} | "
                     + " | ".join(fields) + " |")
    lines += ["", "On the prepared host the workload account can regenerate these screened native observations "
              "with `python3 scripts/report_followup09_owner_clocks.py --output /tmp/f09-owner-clocks`. "
              "The report verifies the archive digest, source snapshot, native process identity and both "
              "local timestamps for every included interval. [Owner-clock extraction](../scripts/report_followup09_owner_clocks.py)"]
    return lines


def contrasts(cells):
    rows = []
    by_group = defaultdict(dict)
    for cell in cells:
        by_group[(cell["source"], cell["composition"], cell["contention"])][cell["policy"]] = cell
    for (source, group, load), arms in by_group.items():
        if group != "mixed" or source == "F09 qualification" or not {"B2", "B3"} <= arms.keys():
            continue
        values = []
        for metric in ("M2", "M3"):
            baseline, refined = [arms[p]["transitions"]["all_ns"][metric]["median"] for p in ("B2", "B3")]
            values.append(f"{100*(refined/baseline-1):+.2f}%" if baseline and refined is not None else "—")
        rows.append((source, load, *values))
    if not rows or not any(r[2] != "—" or r[3] != "—" for r in rows):
        return []
    return ["", "### Mixed-roster comparison", "",
            "The entries give the change in the pooled event median when refined preference is enabled "
            "relative to B2 within the same roster, load and source. Failed trajectories can yield fewer "
            "transitions. These estimates describe the observed transitions on this host.", "",
            "| Source | Load | M2 median change | M3 median change |", "| --- | --- | ---: | ---: |",
            *["| " + " | ".join(r) + " |" for r in rows]]


def wake_table(cells):
    lines = ["", "## Wakeup to first execution", "",
             "The passive diagnostic joins a successful Linux `sched_wakeup` to the first subsequent "
             "`sched_switch` selecting the same thread lifetime. Classification uses the preceding "
             "`sched_waking` stack, agent identity and matching wait phase. The custom loader also records "
             "a separate interval from `sched_waking` to its first `running` callback. The two series "
             "have different start and end boundaries and are summarized separately. "
             "[Linux wakeup latency measurement](https://docs.kernel.org/trace/histogram.html)", "",
             "For the passive trace, RESPONSE_READY requires a TCP readiness stack between PreModelRequest "
             "hook publication and PostModelRequest hook entry. REQUEST_READY requires an exit/pipe wake "
             "of the matching PostToolUse opener before the next PreModelRequest or PreToolUse entry. "
             "The latter includes continuation between tools in a batch. Captured classified wakeups enter the latency "
             "distribution whether they went to the preferred or normal queue. The preferred fraction "
             "uses all captured classified enqueues in its phase, including those without a paired run.", "",
             "| Source | Roster | Load | Policy | Trace | Phase | Matched events | Median / p95 (µs) | Preferred / classified |",
             "| --- | --- | --- | --- | --- | --- | ---: | ---: | ---: |"]
    count = 0
    for c in cells:
        for name, trace in (("Passive", c["passive_wakes"]), ("Custom", c["kernel_wakes"])):
            if not trace["sources"].get("exported"):
                continue
            for phase, value in trace["phases"].items():
                counts = value["counts"]
                admitted = f"{counts['preferred']} / {counts['classified']}" if "preferred" in counts else "—"
                lines.append(f"| {label(c)} | {name} | {phase} | {value['n']} | {percentile_pair(value, 1000)} | {admitted} |")
                count += 1
    if not count:
        lines += ["| — | — | — | — | — | — | 0 | — | — |", "", "No authenticated per-wake pairs were available."]
    else:
        mixed = {(c["source"], c["contention"], c["policy"]): c for c in cells if c["composition"] == "mixed"}
        comparisons = []
        for source, key, method in (("F08 policy", "kernel_wakes", "Custom"), ("F09 diagnostic", "passive_wakes", "Passive")):
            for load in ("low", "moderate", "high"):
                arms = [mixed.get((source, load, policy)) for policy in ("B2", "B3")]
                if not all(arms):
                    continue
                values = []
                for phase in PHASES:
                    ctrl, pref = (arm[key]["phases"][phase] for arm in arms)
                    if ctrl["median"] and pref["n"]:
                        values.append(f"{100*(pref['median']/ctrl['median']-1):+.2f}%")
                    else:
                        values.append("—")
                if values != ["—", "—"]:
                    comparisons.append(f"| {source} | {method} | {load} | " + " | ".join(values) + " |")
        if comparisons:
            lines += ["", "For the mixed roster, the following differences compare the B3 and B2 median wake "
                      "latencies within each measurement method. Negative values indicate a shorter observed "
                      "median with preference enabled.", "",
                      "| Source | Trace | Load | RESPONSE_READY median change | REQUEST_READY median change |",
                      "| --- | --- | --- | ---: | ---: |", *comparisons]
    lines += ["", "The frozen custom loader caps runtime enqueue observations at 2,048 per active observation "
              "window. Its userspace classifier also has a warm-up period before a stack acquires a published "
              "class. Coverage below reports the captured population, including loss and exhausted budgets. "
              "EEVDF supplies no custom-loader queue or admission data."]
    return lines


def queue_table(cells):
    def pair(h):
        if not h or not h["n"]:
            return "—"
        def field(value):
            return f"≥{value}" if value == h["overflow_bin"] else str(value)
        return f"{field(h['median_bin'])} / {field(h['p95_bin'])}"
    lines = ["", "## Queue depth and admissions", "",
             "Each sample measures both scheduler queues at a dispatch callback. The table pools histogram "
             "counts across trials in the cell. Depth entries show the 50th and 95th percentile queue lengths "
             "in tasks. The both-nonempty columns condition on positive depth in each queue. A value in the "
             "overflow bin is a lower bound. Admission totals include all preferred enqueues under the policy. "
             "The wakeup table reports the narrower classified-wakeup denominator.", "",
             "| Source | Roster | Load | Policy | Dispatch samples | Both nonempty | All normal | All preferred | "
             "Both normal | Both preferred | Preferred admissions |",
             "| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for c in cells:
        q = c["queues"]
        counts, depth = q["counts"], q["depth"]
        if not counts:
            continue
        n, both = counts["samples"], counts["both_nonempty"]
        ratio = f"{both:,} ({100*both/n:.1f}%)" if n else "0"
        depths = " | ".join(pair(depth.get(k)) for k in ("all_normal", "all_preferred", "both_normal", "both_preferred"))
        lines.append(f"| {label(c)} | {n:,} | {ratio} | {depths} | {counts.get('policy_admissions', '—')} |")
    levels = [c for c in cells if c["source"] == "F08 policy" and c["policy"] == "B3" and c["composition"] == "mixed"]
    if all(c["queues"]["counts"].get("samples") for c in levels) and levels:
        proportions = [f"{100*c['queues']['counts']['both_nonempty']/c['queues']['counts']['samples']:.1f}% at {c['contention']} load"
                       for c in levels]
        lines += ["", "For the archived B3 mixed roster, both queues were nonempty on " + ", ".join(proportions) +
                  ". These are fractions of dispatch samples captured over the observed trajectories. "
                  "Higher-load trials could end early after replay divergence."]
    return lines


def host_table(cells):
    lines = ["", "## CPU contention and competing workers", "",
             "Each entry is the median across trials in its cell. Runnable waiting per CPU and mean delay "
             "per dispatch use kernel schedstat counters over the full measured interval. Worker CPU service "
             "and iterations are summed across that trial’s workers before taking the median. Worker lifetime "
             "includes the interval immediately around gated agent execution. The analysis preserves every "
             "worker’s CPU nanoseconds, wall time and progress counter.", "",
             "| Source | Roster | Load | Policy | Trials | CPU busy (%) | Waiting per CPU | "
             "Runqueue delay (ms) | Worker CPU (s) | Worker iterations |",
             "| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for c in cells:
        h = c["host"]
        values = []
        for k, scale, places in (("busy_fraction", .01, 1), ("waiting_per_cpu", 1, 3), ("queue_delay_ns", 1e6, 3),
                                 ("worker_cpu_ns", 1e9, 3), ("worker_iterations", 1, 0)):
            v = h[k]["median"]
            values.append(f"{v/scale:,.{places}f}" if v is not None else "—")
        lines.append(f"| {label(c)} | {c['trials']} | " + " | ".join(values) + " |")
    return lines


def coverage_notes(analysis):
    by_source = defaultdict(list)
    for c in analysis["cells"]:
        by_source[c["source"]].append(c)
    lines = ["", "## Measurement coverage", "",
             "| Source | Agent sessions | Available / partial / excluded / unavailable | Delivered / expected exchanges | "
             "Matched / tool-issuing batches | Matched / started tools | No next request | End observed after next request |",
             "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for name, cases in by_source.items():
        statuses, counts = Counter(), Counter()
        for c in cases:
            statuses.update(c["transitions"]["agent_extraction"])
            counts.update(c["transitions"]["coverage"])
        kinds = " / ".join(str(statuses[s]) for s in ("ok", "partial", "excluded", "unavailable"))
        lines.append(f"| {name} | {sum(statuses.values())} | {kinds} | {counts['delivered_exchanges']} / "
                     f"{counts['expected_exchanges']} | {counts['matched_batches']} / {counts['tool_issuing_exchanges']} | "
                     f"{counts['matched_tool_actions']} / {counts['native_started_actions']} | "
                     f"{counts['missing_next_request']} | {counts['negative_m3']} |")
    why = Counter()
    for c in analysis["cells"]:
        why.update(c["transitions"]["exclusions"])
    if why:
        lines += ["", "The recorded batch or agent exclusions are " +
                  ", ".join(f"{n:,} `{key}`" for key, n in sorted(why.items())) + "."]
    lines += ["", "A terminal tool batch with no subsequent verified request contributes M1 and M2 when "
              "its boundaries match. M3 additionally requires a chronologically valid next request. "
              "The machine-readable analysis records per-cell reason counts, per-agent coverage and "
              "trial worker service.", "",
              "| Source | Captured classified enqueues | Matched runs | Missing runs | Invalid pairs | "
              "Runtime trace drops | Runtime budget exhausted | Queue read errors |",
              "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for name, cases in by_source.items():
        counts = Counter()
        for c in cases:
            counts.update(c["kernel_wakes"]["coverage"])
        errors = sum(c["queues"]["counts"].get("read_errors", 0) for c in cases)
        keys = ("classified_enqueues", "matched", "unmatched_running", "invalid", "runtime_trace_dropped", "runtime_budget_exhausted")
        lines.append(f"| {name} | " + " | ".join(f"{counts[k]:,}" if k in counts else "—" for k in keys) + f" | {errors} |")
    cold = Counter()
    for c in analysis["cells"]:
        cold.update(c["kernel_wakes"]["coverage"])
    if cold.get("late_RESPONSE_READY") or cold.get("late_REQUEST_READY"):
        lines += ["", f"A retrospective stack lookup identified {cold['late_RESPONSE_READY']:,} additional RESPONSE_READY "
                  f"and {cold['late_REQUEST_READY']:,} REQUEST_READY enqueues for which the online classifier "
                  "had not yet published a class. They are reported as a separate count. Their latency distribution "
                  "was unavailable in the archive export."]
    diag = by_source.get("F09 diagnostic", [])
    if diag:
        lines += ["", "### Passive diagnostic coverage", "",
                  "| Load | Policy | Usable / attempted | Observed wakings | Matched classified / classified | "
                  "Classified missing wakeup | Classified missing switch | All missing switch | Overwritten pending wakes | "
                  "Transport losses | Excluded hook windows | Export failures |",
                  "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |"]
        for c in diag:
            trace = c["passive_wakes"]
            count = trace["coverage"]
            reasons = ", ".join(f"{n} × `{k}`" for k,n in sorted(trace["exclusions"].items())) or "—"
            matched = count.get("classified_matched", "—")
            denom = count.get("classified_wakes", "—")
            usable = trace["sources"].get("exported", 0) - trace["sources"].get("partial", 0)
            lines.append(f"| {c['contention']} | {c['policy']} | {usable} / {c['trials']} | "
                         f"{count.get('all_waking_events','—')} | {matched} / {denom} | {count.get('classified_without_wakeup','—')} | "
                         f"{count.get('classified_without_switch','—')} | {count.get('all_without_switch','—')} | "
                         f"{count.get('overwritten_wakes','—')} | {count.get('lost','—')} | "
                         f"{count.get('excluded_hook_windows','—')} | {reasons} |")
        lines += ["", "The passive decoder rejects an incomplete trial trace if the kernel reports lost events "
                  "or paired identifiers and observer counters disagree. Loss counts above describe decoded "
                  "traces. An overwrite occurs when a new wake replaces a pending wake for the same thread "
                  "before its first switch. That counter can be positive with zero transport loss. A dash "
                  "indicates an absent counter."]
    lines += ["", "## Reproduction", "",
              "From the repository root, regenerate this report and its numerical summary from the screened "
              "trial archives and the published scheduler receipts.", "",
              "```sh", "python3 scripts/report_scheduling_effectiveness.py", "```", "",
              "The JSON input list pins the compressed event files by SHA-256. The archived Follow-up 08 "
              "snapshots are checked against their published digests before analysis. Durations and anchors "
              "in the raw events use the Linux monotonic clock in nanoseconds. "
              "[Analysis code](../scripts/report_scheduling_effectiveness.py) · "
              "[Transition extraction](../scripts/followup09/transitions.py) · "
              "[Archived kernel events](../scripts/followup09/scheduler_archive.py)"]
    return lines


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, default=EVIDENCE)
    parser.add_argument("--output", type=Path, default=ROOT / "docs/SCHEDULING_EFFECTIVENESS_RESULTS.md")
    parser.add_argument("--analysis", type=Path)
    args = parser.parse_args()
    analysis = analyze(args.evidence)
    data = args.analysis or args.evidence / "scheduling-analysis.json"
    markdown = render(analysis, args.output, args.evidence, data)
    data.parent.mkdir(exist_ok=True, parents=True)
    data.write_text(json.dumps(analysis, allow_nan=False, indent=2) + "\n")
    args.output.write_text(markdown)


if __name__ == "__main__":
    main()
