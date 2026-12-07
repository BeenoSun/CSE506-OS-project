#!/usr/bin/env python3
"""Regenerate the public Follow-up 08 analysis, figure and Markdown from screened receipts."""
import argparse
from collections import Counter
import hashlib
import json
import math
import os
from pathlib import Path
import re
from statistics import median
import subprocess
import sys
import tempfile
from urllib.parse import quote

from benchmark_e2e_admission import verified_decision
from benchmark_e2e_design import COMPOSITIONS, POLICIES, analyze, compositions, freeze_contention, trial_order


ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
EVIDENCE = DOCS / "evidence/followup08"
REVISED_EVIDENCE = DOCS / "evidence/followup08-reliability"
HEAVY_EVIDENCE = DOCS / "evidence/followup08-heavy"
ORIGINAL_COMMIT = "2a41aacab160eb6676e5d7c3ab5cbe51ca4df3c7"
NAMES = {"tool_only": "Tool-intensive", "transition_only": "Transition-intensive", "mixed": "Mixed"}
NS = 1_000_000_000
ABSENT = "—"


def fmt(value, digits=3):
    if value is None:
        return ABSENT
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("invalid numeric measurement")
    return f"{value:.{digits}f}"


def scaled(value, divisor, digits=3):
    return ABSENT if value is None else fmt(value / divisor, digits)


def cpu_list(cpus):
    return ", ".join(str(cpu) for cpu in cpus) if cpus else ABSENT


def label(value):
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_+. /-]{0,119}", value):
        return value
    return ABSENT


def link(output, target):
    return quote(os.path.relpath(target, output.parent), safe="/._-")


def median_value(rows, key):
    values = [row[key] for row in rows if row.get(key) is not None]
    return median(values) if values else None


def failure_reason(row):
    primary = label(row.get("reason"))
    causes = Counter(label(a.get("reason")) for a in row.get("agents", []) if a.get("reason"))
    terms = [f"`{primary}`"] if primary != ABSENT else []
    terms.extend(f"{count} × `{cause}`" for cause, count in sorted(causes.items()))
    return ", ".join(terms) or ABSENT


def passed(items, field):
    measured = [a[field] for a in items if type(a.get(field)) is bool]
    return f"{sum(measured)} / {len(measured)}" if measured else ABSENT


def upstream_count(agents):
    posts = [(a.get("relay") or {}).get("outbound_post_attempts") for a in agents]
    return sum(posts) if posts and all(type(p) is int and p >= 0 for p in posts) else ABSENT


def contention_table(snapshot):
    if "shared_core" in snapshot:
        return shared_contention(snapshot)
    lines = ["## Contention characterization", "",
             "Baseline calibration uses the mixed composition on EEVDF. The prospective criterion "
             "requires an increase of at least 0.20 waiting tasks per workload CPU, together with either a "
             "12-percentage-point increase in busy time or an increase in mean runqueue delay of at least "
             "100 µs and 25%. The controller tries natural contention before adding CPU workers.", ""]
    excluded = [r for r in snapshot.get("prior_attempts", []) if r["trial_id"].startswith("cal-")]
    settings = {s["name"]: s for s in snapshot["design"].get("settings", [])}
    observations = sorted([*snapshot.get("characterization", []), *excluded],
                          key=lambda r: (list(settings).index(r["setting"]), r.get("attempt", 1)))
    if observations:
        lines += ["| Candidate | Agent receipts | Workload CPUs | Workers | Outcome | Samples | Busy (%) | Waiting per CPU | "
                  "Sampled excess runnable per CPU | Mean runqueue delay (µs) |",
                  "| --- | ---: | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |"]
        for obs in observations:
            name = obs["setting"]
            setting = settings.get(name, {})
            pressure = obs.get("pressure", {})
            success = "Passed" if obs["ok"] else "Failed"
            if obs["ok"] and obs in excluded:
                success = "Passed under an earlier roster"
            if not obs["ok"] and failure_reason(obs) != ABSENT:
                success += f" ({failure_reason(obs)})"
            busy = pressure.get("busy_fraction")
            lines.append(f"| {label(name)} (attempt {obs.get('attempt', 1)}) | {len(obs['agents']) if 'agents' in obs else ABSENT} | "
                         f"{cpu_list(setting.get('workload_cpus'))} | "
                         f"{setting.get('workers', ABSENT)} | {success} | {pressure.get('sample_count', ABSENT)} | "
                         f"{fmt(100 * busy if busy is not None else None, 1)} | {fmt(pressure.get('mean_waiting_per_cpu'))} | "
                         f"{fmt(pressure.get('sampled_excess_runnable_per_cpu'))} | "
                         f"{scaled(pressure.get('mean_runqueue_delay_ns'), 1000)} |")
    else:
        lines.append("The snapshot contains no contention characterization trials.")
    frozen = snapshot.get("freeze")
    if frozen:
        change = frozen["comparison"]
        lines += ["", f"The frozen low setting is **{label(frozen['low']['name'])}** and the high setting is "
                  f"**{label(frozen['high']['name'])}**. The high setting increased "
                  f"`{label(change['pressure_metric'])}` by {fmt(change['waiting_increase'])} "
                  f"and changed CPU busy time by {fmt(100 * change['busy_fraction_increase'], 1)} percentage points."]
    else:
        lines += ["", "The snapshot contains no frozen contention pair. Comparative results are unavailable."]
    return lines


def shared_contention(snapshot):
    from benchmark_e2e_shared import pressure_observations
    shared = snapshot["shared_core"]
    lines = ["## Contention characterization", "",
             "All candidates share the same two workload CPUs. The natural setting has no extra workers. "
             "The three higher-load candidates use four synchronized ordinary CPU workers, each busy for "
             "10, 15 or 20 ms of each 40 ms period. The low and high settings must differ by at least "
             "0.20 waiting tasks per CPU and either 12 percentage points of busy time or at least "
             "100 µs and 25% in mean runqueue delay.", "",
             "The native EEVDF trials measure pressure in a fixed 12-second window. Window eligibility "
             "and full-trajectory replay are checked separately. Only whole validated policy trials "
             "supply completion times and makespans."]
    for method, title, rows in (("native_window", "Concurrent native agents", snapshot["characterization"]),
                                ("load_control", "Stressor-only control", shared.get("controls", []))):
        if not rows:
            continue
        lines += ["", f"### {title}", "",
                  "| Candidate | Workers | Busy ms / period ms | Window (s) | Pressure eligible | Samples | "
                  "CPU busy (%) | Waiting per CPU | Sampled excess per CPU | Runqueue delay (µs) | Whole native trial | Full-run replay | Accepted patches |",
                  "| --- | ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: |"]
        observations = pressure_observations(snapshot, method)
        for r, obs in zip(rows, observations, strict=True):
            pressure = obs.get("pressure") or {}
            window = r.get("calibration_window") or {}
            profile = obs.get("worker_profile")
            duty = f"{profile['busy_ms']} / {profile['period_ms']}" if profile else ABSENT
            duration = window.get("elapsed_ns") if method == "native_window" else pressure.get("elapsed_ns")
            verified = "Yes" if obs["eligible"] else f"No ({label(window.get('reason') or r.get('reason'))})"
            full = ("Passed" if r["ok"] else "Failed") if method == "native_window" else ABSENT
            busy = pressure.get("busy_fraction")
            lines.append(f"| {label(obs['setting'])} | {obs['workers']} | {duty} | {scaled(duration, NS)} | "
                         f"{verified} | {pressure.get('sample_count', ABSENT)} | "
                         f"{fmt(busy * 100 if busy is not None else None, 1)} | {fmt(pressure.get('mean_waiting_per_cpu'))} | "
                         f"{fmt(pressure.get('sampled_excess_runnable_per_cpu'))} | "
                         f"{scaled(pressure.get('mean_runqueue_delay_ns'), 1000)} | {full} | "
                         f"{passed(r.get('agents', []), 'replay_ok')} | {passed(r.get('agents', []), 'grade_ok')} |")
    frozen = snapshot.get("freeze")
    if frozen:
        source = {"native_window": "concurrent native replay", "load_control": "stressor-only control"}
        change = frozen["comparison"]
        lines += ["", f"The controller froze **{label(frozen['low']['name'])}** and **{label(frozen['high']['name'])}** "
                  f"from the {source[frozen['method']]} measurements. The high setting increased "
                  f"`{label(change['pressure_metric'])}` by {fmt(change['waiting_increase'])} and changed CPU busy time "
                  f"by {fmt(100 * change['busy_fraction_increase'], 1)} percentage points."]
        if frozen["method"] == "load_control":
            lines += ["", "The worker-only tests establish load separation without native agents. "
                      "The native replay windows did not establish a qualifying pressure comparison."]
    else:
        lines += ["", "The snapshot contains no frozen shared-core contention pair."]
    return lines


def shared_admission(snapshot):
    shared = snapshot["shared_core"]
    previous = shared["previous"]
    earlier = previous.get("prior_attempts", []) + previous.get("characterization", [])
    lines = ["", "### Earlier contention protocol", "",
             f"The earlier campaign recorded {len(previous.get('trials', []))} policy trials before the "
             "two-core protocol began. The screened snapshot retains its original rosters, decisions, "
             "per-agent outcomes and full pressure receipts in `shared_core.previous`."]
    if earlier:
        lines += ["", "| Earlier B1 setting | Attempt | CPUs | Full-run verdict | Replay verified | Accepted patches | Reasons |",
                  "| --- | ---: | --- | --- | ---: | ---: | --- |"]
        for r in sorted(earlier, key=lambda r: (r.get("setting", ""), r.get("attempt", 1))):
            agents = r.get("agents", [])
            lines.append(f"| {label(r.get('setting'))} | {r.get('attempt', ABSENT)} | {cpu_list(r.get('workload_cpus'))} | "
                         f"{'Passed' if r['ok'] else 'Failed'} | {passed(agents, 'replay_ok')} | "
                         f"{passed(agents, 'grade_ok')} | {failure_reason(r)} |")
    qualification = shared.get("qualification", [])
    lines += ["", "### Two-core workload qualification", "",
              "EEVDF replays first cover two complementary five-agent groups on the two workload CPUs. Each "
              "initially unqualified instance can receive one individual retry. Qualification precedes contention "
              "selection and uses the recorded replay, patch, enrollment, interval, tape and offline-transport checks."]
    if qualification:
        lines += ["", "| Qualification trial | Assigned instances | Verified replays | Accepted patches | Outbound POST attempts |",
                  "| --- | --- | ---: | ---: | ---: |"]
        for row in qualification:
            agents = row.get("agents", [])
            lines.append(f"| {label(row['trial_id'])} | {member_list(row['assigned_ids'])} | {passed(agents, 'replay_ok')} | "
                         f"{passed(agents, 'grade_ok')} | {upstream_count(agents)} |")
    decision = shared.get("decision")
    if decision:
        lines += ["", "| Frozen instance | Category | Rank | Attempts | Latest source | Qualified | Selected | Reason |",
                  "| --- | --- | ---: | ---: | --- | --- | --- | --- |"]
        for row in decision["candidates"]:
            lines.append(f"| `{label(row['instance_id'])}` | {label(row['category'])} | {row['rank']} | "
                         f"{len(row['attempts'])} | {label(row['source'])} | {'Yes' if row['qualified'] else 'No'} | "
                         f"{'Yes' if row['selected'] else 'No'} | {label(row.get('reason'))} |")
    else:
        lines += ["", "The controller has not committed a two-core workload roster."]
    inventory = shared.get("original_patch_inventory")
    if inventory:
        totals = inventory["totals"]
        verified = sum(r.get("sidecar") != "unverified" for r in inventory["instances"])
        lines += ["", f"The original inventory could classify {verified} of {len(inventory['instances'])} "
                  f"recordings. These contained {totals['patch_actions']} native patch actions with "
                  f"{totals['sealed_patch_results']} sealed original results."]
    witnesses = shared.get("patch_witnesses")
    if witnesses:
        entries = list(witnesses["instances"].values())
        lines += ["", f"The frozen patch evidence covers {sum(r['entries'] > 0 for r in entries)} of "
                  f"{len(entries)} inventory instances with {sum(r['entries'] for r in entries)} qualified "
                  "patch-result observations. These observations support replay checks of recorded patch outputs."]
    return lines


def check_shared_pressure(snapshot, method):
    from benchmark_e2e_shared import pressure_observations
    from benchmark_e2e_window import CLOCK_TOLERANCE_NS, DURATION_NS
    observations = pressure_observations(snapshot, method)
    native = method == "native_window"
    rows = snapshot["characterization"] if native else snapshot["shared_core"]["controls"]
    for row, obs in zip(rows, observations, strict=True):
        if native and row["assigned_ids"] != snapshot["design"]["compositions"]["mixed"]:
            raise ValueError("native pressure trial differs from the qualified mixed roster")
        if not obs["eligible"]:
            continue
        if native:
            window = row["calibration_window"]
            start, end = window.get("start_ns"), window.get("end_ns")
            agents = window.get("agents", [])
            if (type(start) is not int or type(end) is not int or window.get("duration_ns") != DURATION_NS
                    or window.get("elapsed_ns") != end - start or not DURATION_NS <= end - start <= DURATION_NS + CLOCK_TOLERANCE_NS
                    or [a["instance_id"] for a in agents] != row["assigned_ids"] or any(
                        a.get(k) is not True for a in agents for k in ("verified_initial_exchange", "zero_outbound", "native_covered_window"))):
                raise ValueError("eligible pressure window lacks matched native interval or offline evidence")
        else:
            if (row.get("scope") != "stressor_only" or row.get("agent_count") != 0 or row.get("requested_duration_seconds") != 12
                    or any(row.get(k, {}).get("ok") is not True for k in ("worker_enrollment", "monitor_enrollment", "scheduler"))
                    or any(row.get("cleanup", {}).get(k) is not True for k in ("workers_reaped", "scheduler_unchanged"))):
                raise ValueError("eligible stressor control lacks enrollment or cleanup evidence")
    return observations


def result_table(analysis):
    lines = ["## Completion time and makespan", ""]
    if not analysis["individuals"]:
        return lines + ["No whole policy trial passed validation. There are no completion-time or makespan estimates."]
    lines += ["Individual time runs from native agent launch to completion and includes replayed model waits. "
              "Makespan runs from the first launch to the last completion in the same trial. Times below use "
              "seconds. Individual ratios use each instance’s B1 median within its composition and contention "
              "level. Makespan ratios use the corresponding B1 trial median. Lower ratios indicate faster "
              "completion. A dash denotes a missing measurement or baseline.", "",
              "| Composition | Load | Policy | Trials passed / failed / missing | Agents with B1 reference | "
              "Median individual (s) | Individual geometric mean (× B1) | Median makespan (s) | Median makespan (× B1) |",
              "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for cell in analysis["summary"]:
        identity = tuple(cell[k] for k in ("composition", "contention", "policy"))
        def matches(row):
            return (row["composition"], row["contention"], row["policy"]) == identity
        agents = [row for row in analysis["individuals"] if matches(row)]
        spans = [row for row in analysis["makespans"] if matches(row)]
        counts = " / ".join(str(cell[k]) for k in ("trials_passed", "trials_failed", "trials_missing"))
        lines.append(f"| {NAMES[identity[0]]} | {identity[1]} | {identity[2]} | {counts} | "
                     f"{cell['normalized_individual_n']} | {scaled(median_value(agents, 'elapsed_ns'), NS)} | "
                     f"{fmt(cell['normalized_individual_geomean'])} | {scaled(median_value(spans, 'elapsed_ns'), NS)} | "
                     f"{fmt(cell['normalized_median_makespan'])} |")
    return lines


def policy_comparisons(analysis, groups):
    """Compare complete settings and describe available B3/B2 timings when none is complete."""
    cells = {(r["composition"], r["contention"], r["policy"]): r for r in analysis["summary"]}
    contrasts = []
    available_b2 = []
    for group in COMPOSITIONS:
        for level in analysis["contention_levels"]:
            rows = [cells[group, level, policy] for policy in POLICIES]
            complete = all(r["trials_passed"] == 3 and r["normalized_makespan_n"] == 3 and
                           r["normalized_individual_n"] == 3 * len(groups[group]) for r in rows)
            for control in rows[:2]:
                if any(r[k] is None for r in (rows[2], control)
                       for k in ("normalized_individual_geomean", "normalized_median_makespan")):
                    continue
                individual = rows[2]["normalized_individual_geomean"] / control["normalized_individual_geomean"]
                span = rows[2]["normalized_median_makespan"] / control["normalized_median_makespan"]
                if complete:
                    contrasts.append((group, level, control["policy"], individual, span))
                if control["policy"] == "B2":
                    available_b2.append((100 * (individual - 1), 100 * (span - 1)))
    if not any(r["normalized_individual_n"] or r["normalized_makespan_n"] for r in cells.values()):
        return []
    lines = ["", "### Effect of refined preference", ""]
    partial_note = "If replay failure rates differ by policy, that can affect which trials enter the comparison."
    if not contrasts:
        text = ("No setting has three verified repetitions for every policy. "
                "The available timing estimates describe successful trials only.")
        if available_b2:
            individual, span = zip(*available_b2)
            planned = len(COMPOSITIONS) * len(analysis["contention_levels"])
            text += (f" Across {len(available_b2)} of {planned} planned settings, successful-trial B3 versus B2 "
                     f"differences ranged from {min(individual):+.2f}% to {max(individual):+.2f}% for individual "
                     f"geometric means and from {min(span):+.2f}% to {max(span):+.2f}% for median makespans.")
        return lines + [text + " " + partial_note]
    lines += ["Each difference compares the B3 time with the named control in the same fully measured "
             "composition and load. Negative values indicate faster completion. "
             "The B3-to-B2 comparison measures the change associated with enabling refined preference.", "",
             "| Composition | Load | Control | Individual geometric mean change (%) | Median makespan change (%) |",
             "| --- | --- | --- | ---: | ---: |"]
    for group, level, control, individual, span in contrasts:
        lines.append(f"| {NAMES[group]} | {level} | {control} | {100 * (individual - 1):+.2f} | {100 * (span - 1):+.2f} |")
    against_b2 = [r for r in contrasts if r[2] == "B2"]
    unit = "setting" if len(against_b2) == 1 else "settings"
    lines += ["", f"Across the {len(against_b2)} fully measured {unit}, enabling preference reduced the observed "
              f"individual geometric mean in {sum(r[3] < 1 for r in against_b2)} and the observed median makespan in "
              f"{sum(r[4] < 1 for r in against_b2)}. Each setting has three repetitions per policy. "
              "These descriptive comparisons do not quantify statistical uncertainty."]
    if len(against_b2) < len(COMPOSITIONS) * len(analysis["contention_levels"]):
        lines += ["", partial_note]
    return lines


def build_analysis(snapshot):
    if "heavy" in snapshot:
        from report_benchmark_e2e_heavy import combined_analysis
        return combined_analysis(snapshot)
    design = snapshot["design"]
    expected = compositions()
    if design.get("original_compositions", expected) != expected or design.get("order") != trial_order():
        raise ValueError("controller design differs from the frozen workloads or trial order")
    frozen = snapshot.get("freeze")
    if "shared_core" in snapshot:
        from benchmark_e2e_shared_design import select_shared, shared_decision, shared_settings
        shared = snapshot["shared_core"]
        if design["settings"] != shared_settings(snapshot["host"]["workload_cpus"]):
            raise ValueError("shared CPU settings differ from the prospective design")
        decision = shared.get("decision")
        if decision:
            original = dict(design, compositions=expected)
            if shared_decision(original, shared["qualification"]) != decision:
                raise ValueError("shared roster differs from the qualification receipts")
            if decision["ok"] and decision["compositions"] != design["compositions"]:
                raise ValueError("active shared roster differs from the qualification decision")
        if (snapshot.get("trials") or frozen) and (not decision or not decision["ok"]):
            raise ValueError("shared policy comparison requires a qualified roster")
        if frozen:
            method = shared["pressure_method"]
            native = check_shared_pressure(snapshot, "native_window")
            controls = check_shared_pressure(snapshot, "load_control")
            if (method not in ("native_window", "load_control") or method != frozen.get("method")
                    or frozen != select_shared(design["settings"], native + controls)):
                raise ValueError("frozen contention differs from verified shared-core pressure")
    else:
        if snapshot.get("admission", {}).get("decision"):
            verified_decision(snapshot)
        if frozen and frozen != freeze_contention(design["settings"], snapshot["characterization"]):
            raise ValueError("frozen contention differs from the recorded baseline characterization")
    if frozen:
        for receipt in snapshot.get("trials", []):
            setting = frozen[receipt["contention"]]
            if (receipt.get("setting") != setting["name"] or receipt.get("workers") != setting["workers"]
                    or receipt.get("workload_cpus") != setting["workload_cpus"]
                    or receipt.get("worker_profile") != setting.get("worker_profile")):
                raise ValueError("trial configuration differs from frozen contention")
    elif snapshot.get("trials"):
        raise ValueError("policy trials require a preceding frozen contention pair")
    result = analyze(snapshot.get("trials", []), groups=design["compositions"])
    if "reliability" in snapshot:
        from benchmark_e2e_reliability import load_original, validate_snapshot
        original = load_original()
        protocol_sha256 = snapshot["reliability"]["protocol_sha256"]
        validate_snapshot(snapshot, original, protocol_sha256)
        comparison = {"source_commit": ORIGINAL_COMMIT, "source_sha256": snapshot["reliability"]["source_sha256"],
                      "protocol_sha256": protocol_sha256}
        for name, campaign in (("original", original), ("revised", snapshot)):
            rates, failures = {}, {}
            for policy in POLICIES:
                trials = [r for r in campaign["trials"] if r["policy"] == policy]
                rates[policy] = {"passed": sum(r["ok"] is True for r in trials), "attempted": len(trials)}
                for r in trials:
                    for agent in r.get("agents", []):
                        if type(agent.get("replay_ok")) is bool:
                            instance = agent["instance_id"]
                            counts = failures.setdefault(instance, {"failed": 0, "checked": 0})
                            counts["checked"] += 1
                            counts["failed"] += int(not agent["replay_ok"])
            comparison[name] = {"policies": rates, "agent_replays": failures}
        result["replay_reliability"] = comparison
    return result


def admission_summary(snapshot):
    admission = snapshot.get("admission")
    if admission is None:
        return []
    lines = ["", "### Workload admission", "",
             "After two failed baseline calibration attempts, the admission procedure checks the five remaining "
             "frozen instances on EEVDF. The decision uses replay, correctness, timing interval, offline "
             "transport and recording identity before any policy comparison."]
    complement = admission.get("complement")
    if complement:
        agents = complement.get("agents", [])
        lines += ["", f"The complementary baseline trial verified {passed(agents, 'replay_ok')} replays "
                  f"and {passed(agents, 'grade_ok')} patches. Its relay journals recorded "
                  f"{upstream_count(agents)} outbound POST attempts."]
    decision = admission.get("decision")
    if not decision:
        return lines + ["", "The snapshot contains no final roster decision."]
    if decision["ok"]:
        lines += ["", f"The initial admission selected {decision['concurrency']} agents per composition. "
                  "Within each category, the controller retains qualified recordings in frozen rank order "
                  "up to the common concurrency."]
    else:
        lines += ["", f"The baseline qualification did not produce an admissible roster "
                  f"(`{label(decision.get('reason'))}`)."]
    lines += ["", "| Frozen instance | Category | Rank | Baseline source | Qualified | Selected | Recorded reason |",
              "| --- | --- | ---: | --- | --- | --- | --- |"]
    for row in decision["candidates"]:
        yes = {True: "Yes", False: "No"}
        lines.append(f"| `{label(row['instance_id'])}` | {label(row['category'])} | {row['rank']} | "
                     f"`{label(row['source'])}` | {yes[row['qualified']]} | {yes[row['selected']]} | "
                     f"{label(row.get('reason'))} |")
    for revision in admission.get("revisions", []):
        revised = revision["decision"]
        trial, attempt = revision["trial_id"], revision["attempt"]
        receipt = next(r for r in snapshot["prior_attempts"]
                       if r["trial_id"] == trial and r["attempt"] == attempt)
        lines += ["", f"#### Roster revision after `{label(trial)}`, attempt {attempt}", "",
                  f"The baseline trial verified {passed(receipt['agents'], 'replay_ok')} replays and "
                  f"{passed(receipt['agents'], 'grade_ok')} patches. The controller excluded "
                  + ", ".join(f"`{label(r['instance_id'])}` (`{label(r['reason'])}`)"
                              for r in revised["candidates"] if r["instance_id"] in revised["excluded_now"]) + "."]
        if not revised["ok"]:
            lines += ["", f"The remaining qualified recordings could not fill two slots in each category "
                      f"(`{label(revised.get('reason'))}`). No roster advanced to policy comparison."]
        else:
            lines += ["", f"The revised roster contains {revised['concurrency']} agents per composition.", "",
                      "| Composition | Removed | Added | Revised order |", "| --- | --- | --- | --- |"]
            for group in COMPOSITIONS:
                previous = decision["compositions"][group]
                current = revised["compositions"][group]
                lines.append(f"| {NAMES[group]} | {member_list(i for i in previous if i not in current)} | "
                             f"{member_list(i for i in current if i not in previous)} | {member_list(current)} |")
        decision = revised
    return lines


def member_list(ids):
    return ", ".join(f"`{label(i)}`" for i in ids) or ABSENT


def policy_mode_table(trials):
    lines = ["", "### Observed policy modes", "",
             "| Policy | Observed mode (trial count) | Passed trials | Failed trials | Complete kernel accounting / available trials | "
             "Preferred admissions (sum) | Admissions from failed trials |",
             "| --- | --- | ---: | ---: | ---: | ---: | ---: |"]
    for policy in POLICIES:
        rows = [r for r in trials if r["policy"] == policy]
        if not rows:
            continue
        modes = Counter()
        admissions, failed_admissions = [], []
        for row in rows:
            arm = row.get("policy_evidence") or {}
            mode = label((arm.get("attached") or {}).get("real_policy"))
            if (mode == ABSENT and policy == "B1" and arm.get("design_hooks_enabled") is False
                    and (arm.get("active") or {}).get("state") == "disabled"):
                mode = "EEVDF without hooks"
            modes["unrecorded" if mode == ABSENT else mode] += 1
            accounting = arm.get("policy_accounting") or {}
            if policy != "B1" and accounting.get("complete") is True:
                count = accounting.get("policy_admissions")
                if type(count) is not int or count < 0:
                    raise ValueError("complete kernel accounting lacks a valid preferred admission count")
                admissions.append(count)
                if row["ok"] is False:
                    failed_admissions.append(count)
        failed = sum(r["ok"] is False for r in rows)
        observed = ", ".join(f"{mode} ({n})" for mode, n in sorted(modes.items()))
        complete = ABSENT if policy == "B1" else f"{len(admissions)} / {len(rows)}"
        total = f"{sum(admissions):,}" if admissions else ABSENT
        failed_total = f"{sum(failed_admissions):,}" if failed_admissions else ABSENT
        lines.append(f"| {policy} | {observed} | {len(rows) - failed} | {failed} | {complete} | {total} | {failed_total} |")
    lines += ["", "B2 and B3 modes come from the scheduler attachment receipts. Admission totals cover complete "
              "kernel accounting receipts from both passed and failed policy trials. A dash marks an inapplicable "
              "or unavailable count. B1 runs EEVDF without design hooks."]
    return lines


def validation_summary(snapshot, output):
    lines = ["Each replay runs in its own fresh workspace with a separate offline session. The checker "
             "captures the complete Git patch and compares its bytes with both independently accepted "
             "Follow-up 07 patches. It rechecks the grading inputs and the two prior official grades. "
             "The official test suite ran in Follow-up 07. "
             "[Correctness checker](" + link(output, ROOT / "scripts/benchmark_e2e_grade.py") + ")"]
    for title, rows in (("Calibration", snapshot.get("characterization", [])),
                        ("Policy comparison", snapshot.get("trials", []))):
        if not rows:
            continue
        lines += ["", f"### {title} evidence", "",
                  "| Policy | Trial receipts | Agents matching offline replay | Accepted patches | "
                  "Observer confirmed scheduler | Enrollment passed | External tool witnessed | Clean scheduler after trial |",
                  "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
        role_counts = []
        for policy in POLICIES:
            receipts = [r for r in rows if r["policy"] == policy]
            if not receipts:
                continue
            agents = [agent for r in receipts for agent in r.get("agents", [])]
            observations = [r.get("observer") or {} for r in receipts]
            enrollments = [r.get("enrollment") or {} for r in observations]
            schedulers = [r.get("scheduler") or {} for r in observations]
            arms = [r.get("policy_evidence") or {} for r in receipts]
            lines.append(f"| {policy} | {len(receipts)} | {passed(agents, 'replay_ok')} | "
                         f"{passed(agents, 'grade_ok')} | {passed(schedulers, 'ok')} | "
                         f"{passed(enrollments, 'ok')} | {passed(enrollments, 'external_tool_observed')} | "
                         f"{passed(arms, 'cleanup_ok')} |")
            groups = [group for e in enrollments for group in e.get("groups", [])]
            if groups:
                counts = []
                for role in ("agent", "tool", "worker", "service"):
                    witnesses = [group["roles"][role] for group in groups if role in group["roles"]]
                    counts.append(sum(r["checks"] for r in witnesses))
                invalid = sum(r["invalid_checks"] for group in groups for r in group["roles"].values())
                role_counts.append([policy, *counts, invalid])
        lines += ["", "Fractions count passed checks among receipts containing that check. "
                  "The enrollment observer samples agent, tool and worker threads and checks task scheduling "
                  "class, CPU affinity and kernel enrollment. Short-lived tools can exit between samples."]
        if role_counts:
            lines += ["", "| Policy | Agent thread checks | Tool thread checks | Worker thread checks | "
                      "Off-workload service thread checks | Mismatched checks across all roles |",
                      "| --- | ---: | ---: | ---: | ---: | ---: |"]
            for counts in role_counts:
                lines.append("| " + " | ".join(map(str, counts)) + " |")
        agents = [a for row in rows for a in row.get("agents", [])]
        posts = upstream_count(agents)
        cleanup = [ok for row in rows for ok in row.get("cleanup", {}).values() if type(ok) is bool]
        if posts != ABSENT:
            lines += ["", f"The local relay journals recorded {posts} outbound POST attempts across "
                      f"{len(agents)} agent receipts."]
        if cleanup:
            lines += ["", f"The controller confirmed cleanup of {sum(cleanup)} of {len(cleanup)} recorded workspaces."]
    if snapshot.get("trials"):
        lines += policy_mode_table(snapshot["trials"])
    prior = snapshot.get("prior_attempts", [])
    if prior:
        lines += ["", "### Earlier attempts", "", "| Trial | Attempt | Recorded reason | Agent receipts | "
                  "Replays verified | Accepted patches | Outbound POST attempts | Scheduler cleanup |",
                  "| --- | ---: | --- | ---: | ---: | ---: | ---: | --- |"]
        for r in prior:
            agents = r.get("agents", [])
            lines.append(f"| `{label(r['trial_id'])}` | {r['attempt']} | {failure_reason(r)} | "
                         f"{len(agents)} | {passed(agents, 'replay_ok')} | {passed(agents, 'grade_ok')} | "
                         f"{upstream_count(agents)} | {passed([r.get('policy_evidence') or {}], 'cleanup_ok')} |")
    active = snapshot.get("active")
    if active:
        lines += ["", f"The controller had opened attempt {active['attempt']} of `{label(active['trial_id'])}` "
                  "at the time of this snapshot. Its terminal receipt is pending."]
    return lines


def replay_reliability(snapshot, comparison, output, source_sha256=None):
    original = comparison["original"]
    revised = comparison["revised"]
    old_report = f"https://github.com/BeenoSun/CSE506-OS-project/blob/{ORIGINAL_COMMIT}/docs/END_TO_END_RESULTS.md"
    lines = ["", "## Replay reliability", "",
             "The revised offline campaign uses the original ten recordings, rosters, calibrated contention "
             "settings, policy order and scheduler. Qualification and pressure calibration come from the original "
             "campaign. The timing analysis and figure use only revised policy trials "
             "and their matching revised B1 references. The original report and artifacts remain available. "
             f"[Original report]({old_report}) · [Original snapshot]({link(output, EVIDENCE / 'snapshot.json')}) · "
             f"[Original timing data]({link(output, EVIDENCE / 'analysis.json')}) · "
             f"[Original SVG]({link(output, EVIDENCE / 'normalized-times.svg')}) · "
             f"[Original PDF]({link(output, EVIDENCE / 'normalized-times.pdf')}) · "
             f"[Original PNG]({link(output, EVIDENCE / 'normalized-times.png')})", "",
             f"The revised replay protocol has SHA-256 `{comparison['protocol_sha256']}`. Each new session "
             "executes the local tools, plays recorded model responses offline and checks the complete final patch "
             "against both accepted Follow-up 07 patches. Each whole trial "
             "must pass the replay, correctness, enrollment and cleanup checks to supply timing measurements.", "",
             "The original campaign validated 35 of 54 whole trials (64.8%). The other 19 contained 21 failed "
             "agent replay checks. Checking both the native and model-visible output hashes explains 21 of 21 "
             "original divergences. All 19 failed trials retain their original verdicts. "
             "All nine pytest 9359 failures produced the accepted patch. Moving one GNU "
             "`ls` error line to the end of its 213-line shell output reproduces both observed digests "
             "(native transcript and model-visible result). Every other byte and the exit code of 2 agree. "
             "The seven Matplotlib 23987 failures stopped at two shell results before producing the accepted "
             "patch. In two cases, moving one `ls` diagnostic and accounting for the previously verified "
             "directory display times and `/proc` link count reproduces both output digests. A separate "
             "concurrent EEVDF capture located one reordered GNU diagnostic in the 249-line output of the "
             "other command and reproduced both hashes for all five remaining Matplotlib failures. All seven "
             "commands retained their original exit status. "
             f"[Concurrent diagnostic capture]({link(output, REVISED_EVIDENCE / 'concurrent-diagnostic.json')})", "",
             "Four additional original failures in Astropy and scikit-learn arose from reordering either GNU "
             "missing-file diagnostics or the shell's message that the `rg` executable was unavailable. In "
             "pytest 5692, a single Bash message that `python` was unavailable moved two positions earlier in "
             "the complete 371-line native output. The reconstruction matched the full native digest and "
             "reproduced the original clipping, which also matched the signed model-visible result for the failed run. "
             f"[pytest 5692 diagnostic]({link(output, REVISED_EVIDENCE / 'pytest-5692-diagnostic.json')}) · "
             f"[Original failure inventory]({link(output, REVISED_EVIDENCE / 'original-failures.json')}) · "
             f"[Action diagnostics]({link(output, REVISED_EVIDENCE / 'original-diagnostics.json')})", "",
             "For eligible frozen shell results, the revised matcher can reconcile the position of a complete "
             "GNU missing-file diagnostic or a Bash message that a specific program was unavailable. "
             "It checks the operand or program against the recorded command, keeps the "
             "diagnostics and remaining output in their respective orders, and validates the reconstructed "
             "result against the native and model-facing receipts. Other command output and unrelated request "
             "fields retain their existing checks. "
             f"[GNU output comparison]({link(output, ROOT / 'scripts/benchmark_gnu_stream_order.py')}) · "
             f"[Bash output comparison]({link(output, ROOT / 'scripts/benchmark_shell_missing_order.py')}) · "
             f"[Independent verification]({link(output, ROOT / 'scripts/benchmark_e2e_gnu_fidelity.py')})", "",
             "| Policy | Original verified / attempted | Original pass rate | Revised verified / attempted | "
             "Revised pass rate | Change (percentage points) |", "| --- | ---: | ---: | ---: | ---: | ---: |"]
    for policy in POLICIES:
        old, new = original["policies"][policy], revised["policies"][policy]
        old_rate = 100 * old["passed"] / old["attempted"]  # The completed, byte-pinned original has 18 per policy.
        new_rate = 100 * new["passed"] / new["attempted"] if new["attempted"] else None
        new_percent = f"{new_rate:.1f}%" if new_rate is not None else ABSENT
        difference = f"{new_rate - old_rate:+.1f}" if new_rate is not None else ABSENT
        lines.append(f"| {policy} | {old['passed']} / {old['attempted']} | {old_rate:.1f}% | "
                     f"{new['passed']} / {new['attempted']} | {new_percent} | {difference} |")
    lines += ["", "### Concurrent validation", "",
              "The revised protocol first launches the five mixed-roster agents together on high contention "
              "under EEVDF. These validation trials are excluded from all policy times and pass rates."]
    validations = snapshot["reliability"]["validation"]
    if validations:
        from benchmark_e2e_reliability import PRIORITIES
        lines += ["", "| Attempt | pytest 9359 replay / patch | Matplotlib 23987 replay / patch | "
                  "Both priority workloads validated | Full trial | Verified replays | Accepted patches | "
                  "Outbound POST attempts |", "| ---: | --- | --- | --- | --- | ---: | ---: | ---: |"]
        for r in validations:
            agents = r.get("agents", [])
            by_id = {a["instance_id"]: a for a in agents}
            checks = {True: "Passed", False: "Failed", None: ABSENT}
            priority = [" / ".join(checks[by_id.get(instance, {}).get(k)] for k in ("replay_ok", "grade_ok"))
                        for instance in PRIORITIES]
            lines.append(f"| {r['attempt']} | {priority[0]} | {priority[1]} | {'Yes' if r['priority_validated'] else 'No'} | "
                         f"{'Passed' if r['ok'] else 'Failed'} | {passed(agents, 'replay_ok')} | "
                         f"{passed(agents, 'grade_ok')} | {upstream_count(agents)} |")
    else:
        lines += ["", "Concurrent validation is pending."]

    if validations or snapshot["trials"]:
        lines += ["", "The verifier counts distinct shell actions requiring a GNU tool diagnostic or a Bash "
                  "missing-executable error to move within "
                  "the combined output. A model request can repeat an earlier tool result. The exchange count "
                  "includes those repeats. Counts cover agents returning both verified counters.", "",
                  "| Phase | Agent receipts with counters / observed | Actions with reordered GNU or Bash diagnostics | Receiving exchanges |",
                  "| --- | ---: | ---: | ---: |"]
        for phase, rows in (("Concurrent validation", validations), ("Policy comparison", snapshot["trials"])):
            agents = [a for row in rows for a in row.get("agents", [])]
            keys = ("verified_gnu_order_actions", "verified_gnu_order_exchanges")
            counters = [a for a in agents if all(k in a for k in keys)]
            if any(type(a[k]) is not int or a[k] < 0 for a in counters for k in keys):
                raise ValueError("invalid verified GNU comparison counters")
            values = [sum(a[k] for a in counters) if counters else ABSENT for k in keys]
            lines.append(f"| {phase} | {len(counters)} / {len(agents)} | {values[0]} | {values[1]} |")

    lines += ["", "### Replay failures by workload", "",
              "Counts below show failed individual replay checks among the available agent receipts. "
              "Several agents can fail in one trial.", "",
              "| Workload | Original failed / checked | Revised failed / checked |",
              "| --- | ---: | ---: |"]
    old_agents, new_agents = original["agent_replays"], revised["agent_replays"]
    for instance in sorted(old_agents.keys() | new_agents.keys()):
        previous, current = old_agents.get(instance, {}), new_agents.get(instance, {})
        if previous.get("failed") or current.get("failed"):
            nums = [f"{a['failed']} / {a['checked']}" if a.get("checked") else ABSENT for a in (previous, current)]
            lines.append(f"| `{label(instance)}` | {nums[0]} | {nums[1]} |")
    failed_agents = [(row, agent) for row in snapshot["trials"] for agent in row.get("agents", [])
                     if agent.get("replay_ok") is False]
    if failed_agents:
        lines += ["", "Each row below identifies a failed revised policy replay. Served exchanges count "
                  "locally delivered responses. Residual fields come from the relay after its permitted "
                  "comparisons. A dash marks an unavailable receipt.", "",
                  "| Trial | Workload | Served exchanges | Recorded reason | Residual request fields | Exact accepted patch |",
                  "| --- | --- | ---: | --- | --- | --- |"]
        for row, agent in failed_agents:
            relay = agent.get("relay") or {}
            categories = relay.get("categories") or {}
            reasons = ", ".join(f"`{label(key)}`" for key in sorted(categories.get("reason", {})))
            residual = sorted(key for key in categories.get("residual_signature_mismatch_fields", {})
                              if re.fullmatch(r"input\[\d+\]|[a-z][a-z0-9_]*", key))
            fields = ", ".join(f"`{key}`" for key in residual) or ABSENT
            grade = {True: "Yes", False: "No", None: ABSENT}[agent.get("grade_ok")]
            lines.append(f"| `{label(row['trial_id'])}` | `{label(agent['instance_id'])}` | "
                         f"{relay.get('exchange_count', ABSENT)} | {reasons or label(agent.get('reason'))} | "
                         f"{fields} | {grade} |")
        evidence = REVISED_EVIDENCE / "remaining-failures.json"
        if source_sha256 and evidence.is_file():
            diagnosis = json.loads(evidence.read_text())
            if diagnosis["source_snapshot_sha256"] == source_sha256:
                for finding in diagnosis["findings"]:
                    lines += ["", finding]
                lines[-1] += f" [Post-run diagnostic evidence]({link(output, evidence)})"
    return lines


def render(snapshot, analysis, output, source, analyses, figure_base=None):
    if "heavy" in snapshot:
        from report_benchmark_e2e_heavy import heavy_report
        return heavy_report(snapshot, analysis, output, source, analyses, figure_base)
    counts = Counter(t["status"] for t in analysis["trials"])
    attempted = counts["passed"] + counts["failed"]
    planned = len(analysis["trials"])
    host = snapshot.get("host", {})
    state = label(snapshot.get("state"))
    groups = snapshot["design"]["compositions"]
    concurrency = len(groups["mixed"])
    admission = snapshot.get("admission", {})
    revisions = admission.get("revisions", [])
    current = revisions[-1]["decision"] if revisions else admission.get("decision")
    shared = snapshot.get("shared_core")
    revised = "reliability" in snapshot
    evidence = (REVISED_EVIDENCE if revised else EVIDENCE).relative_to(ROOT)
    campaign_args = '--reliability-v2 --uid "$(id -u)" ' if revised else ('--shared-cores ' if shared is not None else '')
    private_snapshot = "/var/lib/cse506-followup08/" + ("reliability-v2/" if revised else "") + "status.json"
    if shared is not None:
        current = shared.get("decision")
    pending = shared is not None and current is None
    admitted = not pending and (current is None or current["ok"])
    roster = (f"The policy-comparison roster covers {len(set(groups['tool_only'] + groups['transition_only']))} "
              f"of the ten frozen trajectories, with {concurrency} concurrent agents per trial." if admitted else
              "The controller is qualifying the frozen recordings for the common two-core roster." if pending else
              "The remaining qualified recordings could not fill a balanced policy-comparison roster.")
    lines = ["# Follow-up 08 — End-to-end performance evaluation", ""]
    if not attempted:
        lines.append(f"**No policy trials completed.** All {planned} planned trials remain unmeasured. "
                     "The snapshot provides no policy performance comparison.")
    elif not counts["passed"]:
        lines.append(f"**No policy trial passed validation.** Of {planned} planned policy trials, "
                     f"{counts['failed']} failed and {counts['not_run']} have no receipt. "
                     "There are no validated timing comparisons.")
    elif counts["passed"] == planned:
        lines.append(f"**All {planned} policy trials passed.** The experiment measured "
                     f"{len(analysis['individuals'])} agent completions and {len(analysis['makespans'])} makespans.")
    elif attempted == planned:
        lines.append(f"**All {planned} planned policy trials ran.** {counts['passed']} passed every check "
                     f"and {counts['failed']} failed validation. The passing trials supplied "
                     f"{len(analysis['individuals'])} individual completion times and "
                     f"{len(analysis['makespans'])} makespans for the timing comparison.")
    else:
        lines.append(f"**Partial evaluation.** Of {planned} planned policy trials, {counts['passed']} passed, "
                     f"{counts['failed']} failed and {counts['not_run']} have no receipt. Only whole validated "
                     "trials enter the timing comparison.")
    reason = label(snapshot.get("reason") or snapshot.get("error_type"))
    lines += ["", f"The controller recorded state `{state}`." + (f" The recorded stop reason is `{reason}`." if reason != ABSENT else "") +
              f" [Screened controller snapshot]({link(output, source)}) · [Portable trial data and references]({link(output, analyses)})",
              *(replay_reliability(snapshot, analysis["replay_reliability"], output,
                                   analysis.get("source_snapshot_sha256")) if "reliability" in snapshot else []),
              "", "## Experimental settings", "",
              f"The Linux host ran kernel `{label(host.get('kernel'))}` on `{label(host.get('machine'))}`. "
              f"CPUs {cpu_list(host.get('physical_core_representatives'))} represent distinct physical cores. "
              f"The controller allocated CPUs {cpu_list(host.get('workload_cpus'))} to the workload and "
              f"CPUs {cpu_list(host.get('service_cpus'))} to services.",
              "", "B1 uses default EEVDF without preference hooks. B2 runs the custom scheduler with preference "
              "disabled. B3 runs the same scheduler with refined preference enabled. The design rotates policy "
              "order so each policy occupies each of the three positions once per composition and load. "
              f"{roster} "
              "Set-up and independent grading fall outside the timed interval.", "",
              "The workload names are relative to the Follow-up 07 cohort. Its tool-intensive trajectories used "
              "3.576–5.515% of agent wall time as local tool CPU and had 18.431–33.290 transitions/min. The "
              "transition-intensive group used 2.463–3.228% and had 23.929–27.125 transitions/min. "
              "The transition rates overlap. [Frozen workload characterization](" + link(output, DOCS / "BENCHMARK_WORKLOAD_RESULTS.md") + ")",
              ""]
    if admitted:
        lines += ["| Composition | Concurrent instances in each repetition |", "| --- | --- |"]
        for group in COMPOSITIONS:
            lines.append(f"| {NAMES[group]} | {member_list(groups[group])} |")
    provenance = snapshot["design"]
    if provenance.get("scheduler_revision") and provenance.get("codex_sha256") and provenance.get("snapshot_sha256"):
        lines += ["", f"The controller pinned scheduler revision `{label(provenance['scheduler_revision'])}`, "
                  f"Codex binary SHA-256 `{label(provenance['codex_sha256'])}` and "
                  f"Follow-up 07 inventory SHA-256 `{label(provenance['snapshot_sha256'])}`."]
    lines += [*(shared_admission(snapshot) if shared is not None else admission_summary(snapshot)), "", *contention_table(snapshot),
              "", *result_table(analysis), *policy_comparisons(analysis, groups)]
    if figure_base:
        lines += ["", f"![Individual normalized times and trial makespans across policies]({link(output, figure_base.with_suffix('.svg'))})",
                  "", "Boxes cover the interquartile range of individual times with Tukey whiskers. Diamonds mark "
                  "median normalized makespans with whiskers spanning the observed repetitions. The horizontal line "
                  "marks the B1 reference of 1.0. "
                  f"[PDF]({link(output, figure_base.with_suffix('.pdf'))}) · [PNG]({link(output, figure_base.with_suffix('.png'))})"]
    else:
        lines += ["", "A normalized figure requires validated observations with matching B1 references. None are available in this export."]
    lines += ["", "## Validation and limitations", "", *validation_summary(snapshot, output), ""]
    failed = [t for t in analysis["trials"] if t["status"] == "failed"]
    if failed:
        lines += ["| Failed trial | Completed native intervals | Recorded reason |", "| --- | ---: | --- |"]
        for trial in failed:
            timed = sum(a["elapsed_ns"] is not None for a in trial["agents"])
            lines.append(f"| `{trial['trial_id']}` | {timed} | {failure_reason(trial)} |")
        lines += [""]
    lines += ["The portable data retains each planned trial’s status, per-agent workload type, launch and finish "
              "timestamps where recorded, raw elapsed times, fixed B1 reference times and available normalized "
              "values. An invalid or incomplete trial cannot supply a timing reference. Sample sizes refer to "
              "observations on this host, and agents within a trial share CPU conditions. The design evaluates "
              "offline replay on the frozen recordings. The results cannot establish performance on arbitrary "
              "hosted workloads.",
              "", "## Reproduction", "",
              "To reproduce the published numerical results and figure, run these commands from a checkout "
              "as an ordinary user. The analysis reads the screened snapshot included in the repository.", "",
              "```sh", "python3 -m venv /tmp/cse506-followup08-figure-venv",
              "/tmp/cse506-followup08-figure-venv/bin/python -m pip install matplotlib==3.11.2",
              f"/tmp/cse506-followup08-figure-venv/bin/python scripts/report_benchmark_e2e.py {evidence}/snapshot.json", "```",
              "", "To collect measurements on the prepared Linux host with the private replay tapes, build the "
              "frozen scheduler and run the controller. It resumes the saved campaign and preserves completed "
              "trials. After copying the snapshot, rerun the reporting command above.", "",
              "```sh", "python3 scripts/benchmark_e2e_policy.py --build-frozen",
              'pkexec /usr/bin/python3 -I "$PWD/scripts/run_benchmark_e2e.py" ' + campaign_args + '--run',
              f"mkdir -p {evidence}", f"cp {private_snapshot} {evidence}/snapshot.json", "```",
              "", "The analysis JSON contains the `b1_individual_references` and `b1_makespan_references` arrays, "
              "including sample counts. The design and plotting scripts reproduce the numerical comparisons and figure. "
              f"[Analysis]({link(output, ROOT / 'scripts/benchmark_e2e_design.py')}) · "
              f"[Plotting]({link(output, ROOT / 'scripts/plot_benchmark_e2e.py')})"]
    return "\n".join(lines) + "\n"


def write_atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as out:
        temporary = Path(out.name)
        try:
            out.write(data)
            out.flush()
            os.fchmod(out.fileno(), 0o644)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--output", type=Path, default=DOCS / "END_TO_END_RESULTS.md")
    parser.add_argument("--analysis", type=Path)
    parser.add_argument("--figure-base", type=Path)
    parser.add_argument("--plot-python", type=Path, default=sys.executable)
    args = parser.parse_args()
    try:
        raw = args.snapshot.read_bytes()
        snapshot = json.loads(raw)
        evidence = HEAVY_EVIDENCE if "heavy" in snapshot else REVISED_EVIDENCE if "reliability" in snapshot else EVIDENCE
        args.analysis = args.analysis or evidence / "analysis.json"
        args.figure_base = args.figure_base or evidence / "normalized-times"
        result = build_analysis(snapshot)
        result["source_snapshot_sha256"] = hashlib.sha256(raw).hexdigest()
        targets = [args.snapshot, args.output, args.analysis, *(args.figure_base.with_suffix(ext) for ext in (".svg", ".pdf", ".png"))]
        if len({p.resolve() for p in targets}) != len(targets):
            raise ValueError("input and output paths must be distinct")
        if "reliability" in snapshot and any(p.resolve().is_relative_to(EVIDENCE) for p in targets[1:]):
            raise ValueError("the revised campaign must preserve original Follow-up 08 evidence")
        if "heavy" in snapshot and any(p.resolve().is_relative_to(previous) for previous in (EVIDENCE, REVISED_EVIDENCE)
                                       for p in targets[1:]):
            raise ValueError("the heavy campaign must preserve both earlier evidence directories")
        write_atomic(args.analysis, json.dumps(result, indent=2, allow_nan=False) + "\n")
        plot = None
        if any(row["normalized"] is not None for key in ("individuals", "makespans") for row in result[key]):
            args.figure_base.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run([str(args.plot_python), str(ROOT / "scripts/plot_benchmark_e2e.py"),
                            str(args.analysis), "--output", str(args.figure_base)], check=True)
            plot = args.figure_base
        write_atomic(args.output, render(snapshot, result, args.output, args.snapshot, args.analysis, plot))
    except (KeyError, OSError, TypeError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"cannot render Follow-up 08 results: {error}\n")


if __name__ == "__main__":
    main()
