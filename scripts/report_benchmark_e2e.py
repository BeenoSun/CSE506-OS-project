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

from benchmark_e2e_admission import reduced_rosters
from benchmark_e2e_design import COMPOSITIONS, POLICIES, analyze, compositions, freeze_contention, trial_order


ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
EVIDENCE = DOCS / "evidence/followup08"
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
        lines += ["| Candidate | Workload CPUs | Workers | Outcome | Samples | Busy (%) | Waiting per CPU | "
                  "Sampled excess runnable per CPU | Mean runqueue delay (µs) |",
                  "| --- | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |"]
        for obs in observations:
            name = obs["setting"]
            setting = settings.get(name, {})
            pressure = obs.get("pressure", {})
            success = "Passed" if obs["ok"] else "Failed"
            if not obs["ok"] and failure_reason(obs) != ABSENT:
                success += f" ({failure_reason(obs)})"
            busy = pressure.get("busy_fraction")
            lines.append(f"| {label(name)} (attempt {obs.get('attempt', 1)}) | {cpu_list(setting.get('workload_cpus'))} | "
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
    """Compare B3 with both controls only in cells with every planned repetition."""
    cells = {(r["composition"], r["contention"], r["policy"]): r for r in analysis["summary"]}
    contrasts = []
    for group in COMPOSITIONS:
        for level in analysis["contention_levels"]:
            rows = [cells[group, level, policy] for policy in POLICIES]
            if any(r["trials_passed"] != 3 or r["normalized_makespan_n"] != 3 or
                   r["normalized_individual_n"] != 3 * len(groups[group]) for r in rows):
                continue
            for control in rows[:2]:
                individual = rows[2]["normalized_individual_geomean"] / control["normalized_individual_geomean"]
                span = rows[2]["normalized_median_makespan"] / control["normalized_median_makespan"]
                contrasts.append((group, level, control["policy"], individual, span))
    if not contrasts:
        return []
    lines = ["", "### Effect of refined preference", "",
             "Each difference compares the B3 time with the named control in the same fully measured "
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
    return lines


def build_analysis(snapshot):
    design = snapshot["design"]
    expected = compositions()
    if design.get("original_compositions", expected) != expected or design.get("order") != trial_order():
        raise ValueError("controller design differs from the frozen workloads or trial order")
    decision = snapshot.get("admission", {}).get("decision")
    if decision:
        original = dict(design, compositions=expected)
        mixed_ids = set(expected["mixed"])
        previous = [r for r in snapshot.get("prior_attempts", [])
                    if r.get("trial_id") == "cal-natural_two" and r.get("ok") is False
                    and not r.get("infrastructure_error") and any(a.get("ok") is False for a in r.get("agents", [])) and
                    {a["instance_id"] for a in r.get("agents", [])} == mixed_ids]
        ordinals = [r.get("attempt") for r in previous]
        if (len(ordinals) < 2 or any(type(n) is not int or n < 1 for n in ordinals)
                or ordinals != sorted(set(ordinals)) or
                decision != reduced_rosters(original, previous[-1], snapshot["admission"]["complement"])):
            raise ValueError("admission decision differs from baseline qualification receipts")
        if decision["ok"] and (decision["compositions"] != design["compositions"]
                               or decision["concurrency"] != len(design["compositions"]["mixed"])):
            raise ValueError("active workload roster differs from admission decision")
        if not decision["ok"] and (snapshot.get("freeze") or snapshot.get("trials")):
            raise ValueError("policy comparison requires a successful roster admission")
    if snapshot.get("freeze") is not None:
        frozen = freeze_contention(design["settings"], snapshot["characterization"])
        if frozen != snapshot["freeze"]:
            raise ValueError("frozen contention differs from the recorded baseline characterization")
        for receipt in snapshot.get("trials", []):
            setting = frozen[receipt["contention"]]
            if (receipt.get("setting") != setting["name"] or receipt.get("workers") != setting["workers"]
                    or receipt.get("workload_cpus") != setting["workload_cpus"]):
                raise ValueError("trial configuration differs from frozen contention")
    elif snapshot.get("trials"):
        raise ValueError("policy trials require a preceding frozen contention pair")
    return analyze(snapshot.get("trials", []), groups=design["compositions"])


def admission_summary(admission):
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
        lines += ["", f"The admitted design uses {decision['concurrency']} agents per composition. "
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


def render(snapshot, analysis, output, source, analyses, figure_base=None):
    counts = Counter(t["status"] for t in analysis["trials"])
    attempted = counts["passed"] + counts["failed"]
    planned = len(analysis["trials"])
    host = snapshot.get("host", {})
    state = label(snapshot.get("state"))
    groups = snapshot["design"]["compositions"]
    concurrency = len(groups["mixed"])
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
    else:
        lines.append(f"**Partial evaluation.** Of {planned} planned policy trials, {counts['passed']} passed, "
                     f"{counts['failed']} failed and {counts['not_run']} have no receipt. Only whole validated "
                     "trials enter the timing comparison.")
    reason = label(snapshot.get("reason") or snapshot.get("error_type"))
    lines += ["", f"The controller recorded state `{state}`." + (f" The recorded stop reason is `{reason}`." if reason != ABSENT else "") +
              f" [Screened controller snapshot]({link(output, source)}) · [Portable trial data and references]({link(output, analyses)})",
              "", "## Experimental settings", "",
              f"The Linux host ran kernel `{label(host.get('kernel'))}` on `{label(host.get('machine'))}`. "
              f"CPUs {cpu_list(host.get('physical_core_representatives'))} represent distinct physical cores. "
              f"The controller allocated CPUs {cpu_list(host.get('workload_cpus'))} to the workload and "
              f"CPUs {cpu_list(host.get('service_cpus'))} to services.",
              "", "B1 uses default EEVDF without preference hooks. B2 runs the custom scheduler with preference "
              "disabled. B3 runs the same scheduler with refined preference enabled. The design rotates policy "
              "order so each policy occupies each of the three positions once per composition and load. "
              f"The policy trials use {concurrency} concurrent agents. "
              "Set-up and independent grading fall outside the timed interval.", "",
              "The workload names are relative to the Follow-up 07 cohort. Its tool-intensive trajectories used "
              "3.576–5.515% of agent wall time as local tool CPU and had 18.431–33.290 transitions/min. The "
              "transition-intensive group used 2.463–3.228% and had 23.929–27.125 transitions/min. "
              "The transition rates overlap. [Frozen workload characterization](" + link(output, DOCS / "BENCHMARK_WORKLOAD_RESULTS.md") + ")",
              "", "| Composition | Concurrent instances in each repetition |", "| --- | --- |"]
    for group in COMPOSITIONS:
        lines.append(f"| {NAMES[group]} | " + ", ".join(f"`{instance}`" for instance in groups[group]) + " |")
    provenance = snapshot["design"]
    if provenance.get("scheduler_revision") and provenance.get("codex_sha256") and provenance.get("snapshot_sha256"):
        lines += ["", f"The controller pinned scheduler revision `{label(provenance['scheduler_revision'])}`, "
                  f"Codex binary SHA-256 `{label(provenance['codex_sha256'])}` and "
                  f"Follow-up 07 inventory SHA-256 `{label(provenance['snapshot_sha256'])}`."]
    lines += [*admission_summary(snapshot.get("admission")), "", *contention_table(snapshot),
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
              "From the repository root on the prepared Linux host, run the controller and copy its screened "
              "snapshot. Rebuilding the report and figures from the snapshot requires Python and "
              "Matplotlib 3.11.2. "
              "Offline plot generation can be done without scheduler privileges.", "",
              "```sh", "python3 scripts/benchmark_e2e_policy.py --build-frozen",
              'pkexec /usr/bin/python3 -I "$PWD/scripts/run_benchmark_e2e.py" --run',
              "mkdir -p docs/evidence/followup08",
              "cp /var/lib/cse506-followup08/status.json docs/evidence/followup08/snapshot.json",
              "python3 -m venv /tmp/cse506-followup08-figure-venv",
              "/tmp/cse506-followup08-figure-venv/bin/python -m pip install matplotlib==3.11.2",
              "/tmp/cse506-followup08-figure-venv/bin/python scripts/report_benchmark_e2e.py docs/evidence/followup08/snapshot.json", "```",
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
    parser.add_argument("--analysis", type=Path, default=EVIDENCE / "analysis.json")
    parser.add_argument("--figure-base", type=Path, default=EVIDENCE / "normalized-times")
    parser.add_argument("--plot-python", type=Path, default=sys.executable)
    args = parser.parse_args()
    try:
        raw = args.snapshot.read_bytes()
        snapshot = json.loads(raw)
        result = build_analysis(snapshot)
        result["source_snapshot_sha256"] = hashlib.sha256(raw).hexdigest()
        targets = [args.snapshot, args.output, args.analysis, *(args.figure_base.with_suffix(ext) for ext in (".svg", ".pdf", ".png"))]
        if len({p.resolve() for p in targets}) != len(targets):
            raise ValueError("input and output paths must be distinct")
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
