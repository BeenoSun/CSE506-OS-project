"""Combine the frozen corrected matrix with the separate high-contention extension."""
from collections import Counter
import json
from pathlib import Path
from statistics import median
import sys

# The native extension lives outside the directory fingerprinted by the corrected replay.
sys.path.insert(0, str(Path(__file__).resolve().parent / "heavy"))

from benchmark_e2e_design import COMPOSITIONS, POLICIES, analyze, trial_order
from benchmark_e2e_heavy_design import REVISED, REVISED_SHA256, heavy_order, load_revised
from report_benchmark_e2e import (ABSENT, DOCS, NAMES, NS, ROOT, build_analysis, fmt, label, link,
                                  member_list, passed, policy_comparisons, result_table, scaled,
                                  upstream_count, validation_summary)


LEVELS = ("low", "moderate", "high")
PREVIOUS_REPORT = ("https://github.com/BeenoSun/CSE506-OS-project/blob/"
                   "c8eb6a738661245067cd48a66234409376a43f16/docs/END_TO_END_RESULTS.md")
ROW_SETS = ("trials", "individuals", "makespans", "summary", "b1_individual_references",
            "b1_makespan_references")


def combined_analysis(snapshot):
    """Apply the original analysis separately to each campaign, restoring the native IDs and orders."""
    from benchmark_e2e_heavy import validate_snapshot
    prior = load_revised()
    validate_snapshot(snapshot, prior, snapshot["heavy"]["protocol_sha256"])
    return combine_measurements(prior, snapshot["trials"])


def combine_measurements(prior, heavy_trials):
    result = build_analysis(prior)
    result.pop("replay_reliability")
    # The analysis accepts the original 54 design slots. High has exactly the same 27
    # Latin-square slots as the historical higher-load arm. Map only receipt identifiers
    # and order into those slots, then immediately restore the heavy campaign identifiers.
    previous_slots = {r["trial_id"]: r for r in trial_order() if r["contention"] == "high"}
    slots = {r["trial_id"]: r for r in heavy_order()}
    forward = {}
    backward = {}
    for row in slots.values():
        prior_id = row["trial_id"].removeprefix("heavy-")
        old = previous_slots[prior_id]
        if any(row[k] != old[k] for k in ("composition", "contention", "policy", "repetition")):
            raise ValueError("new and historical analysis slots disagree")
        forward[row["trial_id"]] = old
        backward[prior_id] = row
    projected = [{**r, **forward[r["trial_id"]]} for r in heavy_trials]
    high = analyze(projected, groups=prior["design"]["compositions"])
    for key in ROW_SETS:
        for row in result[key]:
            if row["contention"] == "high":
                row["contention"] = "moderate"
        for row in high[key]:
            if row["contention"] == "high":
                if "trial_id" in row:
                    row.update(backward[row["trial_id"]])
                result[key].append(row)
    result["contention_levels"] = list(LEVELS)
    result["summary"].sort(key=lambda r: (COMPOSITIONS.index(r["composition"]), LEVELS.index(r["contention"]),
                                         POLICIES.index(r["policy"])))
    result["prior_snapshot_sha256"] = REVISED_SHA256
    return result


def characterization(snapshot, prior):
    lines = ["## EEVDF contention characterization", "",
             "All three settings use the same five-agent mixed roster on CPUs 2 and 4. Full-run measurements "
             "cover the observer’s complete interval. The active window covers 12 seconds with all five native "
             "agents present. Each agent must receive a verified initial offline response by the end of the window. "
             "The kernel’s per-CPU counters supply busy "
             "time, mean waiting tasks per CPU and mean runqueue delay per timeslice. Sampled excess runnable "
             "tasks provide a separate pressure measure.", "",
             "The earlier higher-load setting is now labeled **moderate**. Its four synchronized workers each "
             "run for 10 ms of every 40 ms. The low setting uses no workers. High uses ordinary CPU-bound "
             "workers with continuous demand. Before any new B2 or B3 trial, the EEVDF selection rule required "
             "at least 90% busy time, one waiting task per CPU and 1 ms mean runqueue delay in **both** "
             "measurement intervals. Candidates were tested in their predeclared order.", "",
             "| Load | Candidate | Workers | Interval | Duration (s) | CPU busy (%) | Waiting per CPU | "
             "Sampled excess per CPU | Mean queue delay (ms) | Full trial replay / patch |",
             "| --- | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | --- |"]
    rows = [(level, r) for level, old in (("low", "low"), ("moderate", "high"))
            for r in prior["characterization"] if r["setting"] == prior["freeze"][old]["name"]]
    rows.extend(("high", r) for r in snapshot["characterization"])
    for level, row in rows:
        agents = row.get("agents", [])
        outcome = f"{passed(agents, 'replay_ok')} · {passed(agents, 'grade_ok')}"
        for interval, pressure in (("full", row.get("pressure") or row.get("observer", {}).get("pressure")),
                                   ("active", row.get("calibration_window", {}).get("pressure"))):
            p = pressure or {}
            busy = p.get("busy_fraction")
            lines.append(f"| {level} | {label(row['setting'])} | {row['workers']} | {interval} | "
                         f"{scaled(p.get('elapsed_ns'), NS)} | {fmt(100*busy if busy is not None else None, 1)} | "
                         f"{fmt(p.get('mean_waiting_per_cpu'))} | {fmt(p.get('sampled_excess_runnable_per_cpu'))} | "
                         f"{scaled(p.get('mean_runqueue_delay_ns'), 1_000_000)} | {outcome} |")
    freeze = snapshot.get("freeze")
    if freeze:
        setting = freeze["high"]
        lines += ["", f"The EEVDF pressure measurements qualified **{label(setting['name'])}** with {setting['workers']} continuous workers. "
                  "This configuration was frozen for all 27 additional policy assignments. Calibration trials "
                  "are excluded from policy timings and B1 references. The pressure gate checks all five native "
                  "agents throughout the active interval and their initial offline responses by its end. Full replay success "
                  "is recorded separately in the last column."]
    else:
        lines += ["", "The snapshot contains no frozen high-contention setting."]
    measured = [r for r in snapshot["trials"] if r["policy"] == "B1" and r.get("pressure")]
    if measured:
        lines += ["", "Whole-run pressure during the subsequent high-contention B1 comparisons provides a check "
                  "across the three rosters. Values include failed as well as verified trials with available counters.", "",
                  "| Composition | Trials measured | CPU busy range (%) | Median waiting per CPU | Median queue delay (ms) |",
                  "| --- | ---: | ---: | ---: | ---: |"]
        for composition in COMPOSITIONS:
            pressures = [r["pressure"] for r in measured if r["composition"] == composition and
                         all(r["pressure"].get(k) is not None for k in
                             ("busy_fraction", "mean_waiting_per_cpu", "mean_runqueue_delay_ns"))]
            if not pressures:
                continue
            busy = [float(p["busy_fraction"]) * 100 for p in pressures]
            waiting = median(p["mean_waiting_per_cpu"] for p in pressures)
            delay = median(p["mean_runqueue_delay_ns"] for p in pressures)
            lines.append(f"| {NAMES[composition]} | {len(pressures)} | {min(busy):.1f}–{max(busy):.1f} | "
                         f"{fmt(waiting)} | {scaled(delay, 1_000_000)} |")
    return lines


def high_effect(analysis):
    cells = {(r["composition"], r["policy"]): r for r in analysis["summary"] if r["contention"] == "high"}
    rows, effects = [], []
    for composition in COMPOSITIONS:
        control, preferred = [cells[composition, policy] for policy in ("B2", "B3")]
        changes = []
        observed = []
        for key in ("normalized_individual_geomean", "normalized_median_makespan"):
            if control[key] is not None and preferred[key] is not None:
                difference = 100 * (preferred[key] / control[key] - 1)
                changes.append(f"{difference:+.2f}%")
                observed.append(difference)
            else:
                changes.append(ABSENT)
        if len(observed) == 2:
            effects.append(observed)
        rows.append(f"| {NAMES[composition]} | {control['trials_passed']} / {preferred['trials_passed']} | "
                    f"{changes[0]} | {changes[1]} |")
    lines = ["## High-contention outcomes", "",
            "These descriptive B3-to-B2 differences use whole verified trials with matching high-contention "
            "B1 references. Negative values indicate faster completion with preference enabled. "
            "Unequal pass counts can change which repetitions enter a comparison.", "",
            "| Composition | B2 / B3 trials passed | Individual geometric mean change | Median makespan change |",
            "| --- | ---: | ---: | ---: |", *rows]
    if len(effects) == len(COMPOSITIONS):
        individual, span = zip(*effects)
        lines += ["", f"Across the three high-contention rosters, enabling preference changed the observed "
                  f"geometric mean individual time by {min(individual):+.2f}% to {max(individual):+.2f}% and "
                  f"the median makespan by {min(span):+.2f}% to {max(span):+.2f}%. "
                  f"Individual time fell in {sum(value < 0 for value in individual)} of three rosters and "
                  f"makespan fell in {sum(value < 0 for value in span)} of three."]
    elif not effects and not any(r["trials_passed"] for r in analysis["summary"] if r["contention"] == "high"):
        lines += ["", "**No high-contention performance estimate is available.** No high-contention trial passed "
                  "all five agents’ checks. The experiment therefore supplies no valid completion-time or "
                  "makespan baseline for comparing scheduler policies under heavy load. The calibration "
                  "pressure measurements remain available."]
    elif not effects:
        lines += ["", "No high-contention roster currently has both normalized B3 and B2 timing endpoints. "
                  "The available receipts cannot establish how preference affected completion time under high contention."]
    else:
        lines += ["", f"{len(effects)} of three high-contention rosters supplied both normalized B3 and B2 "
                  "timing endpoints. Across-roster conclusions are limited by missing verified comparisons."]
    return lines


def failures(snapshot, prior):
    rows = [("moderate" if t["contention"] == "high" else "low", t) for t in prior["trials"] if not t["ok"]]
    rows.extend(("high", t) for t in snapshot["trials"] if not t["ok"])
    if not rows:
        return []
    lines = ["", "### Divergent trials", "",
             "Each failed assignment remains in the trial inventory. A whole failed trial contributes "
             "zero timing samples, even when other agents in that trial completed successfully.", "",
             "| Load | Source trial ID | Affected instance | Recorded reason | Served exchanges | Accepted patch |",
             "| --- | --- | --- | --- | ---: | --- |"]
    for level, row in rows:
        agents = [a for a in row.get("agents", []) if a.get("ok") is not True]
        for agent in agents or [{}]:
            relay = agent.get("relay") or {}
            categories = (relay.get("categories") or {}).get("reason") or {}
            reason = ", ".join(label(k) for k in sorted(categories)) or label(agent.get("reason") or row.get("reason"))
            patch = {True: "Yes", False: "No", None: ABSENT}[agent.get("grade_ok")]
            lines.append(f"| {level} | `{label(row['trial_id'])}` | {label(agent.get('instance_id'))} | "
                         f"{reason} | {relay.get('exchange_count', ABSENT)} | {patch} |")
    return lines


def diagnostic_findings(snapshot, source_sha256, output, evidence):
    """Describe independently reconstructed differences only for the specific screened snapshot."""
    if not source_sha256 or not evidence.is_file():
        return []
    diagnosis = json.loads(evidence.read_bytes())
    if diagnosis.get("snapshot_sha256") != source_sha256:
        return []
    records = {name: {(r["session_id"], a["instance_id"]): a["relay"]["exchange_count"]
                      for r in snapshot[key] for a in r.get("agents", []) if not a["ok"]}
               for name, key in (("calibration", "characterization"), ("measured", "trials"))}
    failed = {key: count for by_phase in records.values() for key, count in by_phase.items()}
    rows = {(r["session_id"], r["instance_id"]): r for r in diagnosis["rows"]}
    if len(rows) != len(diagnosis["rows"]) or rows.keys() != failed.keys() or any(
            r["delivered"] != failed[key] for key, r in rows.items()):
        raise ValueError("failure diagnostics disagree with the screened agent sessions")
    phases = diagnosis["summary"]
    fields = set()
    for name, cases in records.items():
        phase = phases[name]
        tallies = [*phase["native_and_signed"].values(), *phase["native_only"].values(), phase["unresolved"]]
        if (any(type(n) is not int or n < 0 for n in tallies)
                or sum(tallies) != len(cases) or phase["failed_agent_sessions"] != len(cases)):
            raise ValueError("diagnostic categories disagree with the screened failure count")
        fields.update(phase["native_and_signed"], phase["native_only"])
    descriptions = {"ls_directory_display_timestamp": "Directory timestamps printed by GNU ls",
                    "printed_elapsed_seconds": "Elapsed seconds printed by the command"}
    lines = ["", "### Post-run investigation of replay failures", "",
             "The diagnostic compares the original and failed full native output digests for the same shell "
             "command. The first evidence column for each phase also requires matching both the original and "
             "failed signed model-visible tool results. The other column counts cases where only the native "
             "output reconstruction was verified. Each failed agent session appears in one category, using "
             "the strongest verified reconstruction of an affected shell result.", "",
             "| Reconstructed difference | Calibration, native and signed | Calibration, native only | "
             "Policy trials, native and signed | Policy trials, native only |",
             "| --- | ---: | ---: | ---: | ---: |"]
    for field in sorted(fields):
        counts = [str(phases[name][tier].get(field, 0)) for name in ("calibration", "measured")
                  for tier in ("native_and_signed", "native_only")]
        lines.append(f"| {descriptions.get(field, label(field).replace('_', ' '))} | {' | '.join(counts)} |")
    cal, measured = phases["calibration"], phases["measured"]
    lines += ["", f"Of {cal['failed_agent_sessions']} failed agent sessions during calibration and "
              f"{measured['failed_agent_sessions']} during policy trials, {cal['unresolved']} and "
              f"{measured['unresolved']}, respectively, have no verified native reconstruction. "
              "A reconstructed shell result can explain one divergent input in a request containing several. "
              f"[Screened per-session diagnostics]({link(output, evidence)})"]
    day_changes = {}
    for name, cases in records.items():
        day_changes[name] = sum(any(a.get("verified_native_reconstruction", {}).get("changed_calendar_day") is True
                                    for a in rows[key].get("signed_last_shell_actions", [])) for key in cases)
    if any(day_changes.values()):
        lines += ["", "The heavy campaign ran after local midnight, later than the low and moderate campaign. "
                  "The directory reconstructions vary the displayed date and minute. Counting each failed agent "
                  f"session once, {day_changes['measured']} showed a calendar-day change during the policy trials "
                  f"and {day_changes['calibration']} during calibration. The time of collection therefore differs systematically by load. "
                  "The design cannot isolate how much of the change in replay reliability came from CPU demand. "
                  "These post-run checks leave all recorded trial verdicts intact."]
    return lines


def heavy_report(snapshot, analysis, output, source, analyses, figure_base):
    prior = load_revised()
    design = snapshot["design"]
    counts = Counter(t["status"] for t in analysis["trials"])
    measured = snapshot["trials"]
    n = sum(r["ok"] for r in measured)
    old_passed = sum(r["ok"] for r in prior["trials"])
    n_individual = sum(r["normalized"] is not None for r in analysis["individuals"])
    n_spans = sum(r["normalized"] is not None for r in analysis["makespans"])
    final = len(measured) == len(heavy_order())
    host = snapshot["host"]
    campaign_dir = "docs/evidence/followup08-heavy"
    lines = ["# Follow-up 08 — End-to-end performance under CPU contention", "",
             f"**{n} of {len(measured)} attempted high-contention trials passed** across three workload "
             "compositions and three scheduler policies. " +
             ("All 27 additional assignments ran." if final else f"{27-len(measured)} of 27 assignments remain unmeasured.") +
             f" Counting the {old_passed} verified low and moderate trials, {counts['passed']} of "
             f"{counts['passed']+counts['failed']} attempted trials passed. The combined timing analysis has "
             f"{n_individual} normalized agent completions and {n_spans} normalized makespans.", "",
             f"[High-contention snapshot]({link(output, source)}) · "
             f"[Earlier low and moderate snapshot]({link(output, REVISED)}) · "
             f"[Combined raw times, normalized times and B1 references]({link(output, analyses)})", "",
             *high_effect(analysis), "", "## Experimental settings", "",
             f"Linux `{label(host['kernel'])}` ran on `{label(host['machine'])}`. Five offline native agents "
             f"shared workload CPUs {', '.join(map(str, host['workload_cpus']))}. The replay services and "
             f"observer ran on the separate service CPU allocation ({', '.join(map(str, host['service_cpus']))}). "
             "Set-up and independent grading fall outside the timing interval.", "",
             "B1 runs default EEVDF without design hooks. B2 runs the frozen Follow-up 03 scheduler with "
             "preference disabled. B3 enables refined preference in that scheduler. Within each composition "
             "and contention setting, the three repetitions rotate policy position. Each agent has a fresh "
             "workspace, process and offline replay session. All arms use the same ten frozen recordings "
             "and the same corrected replay checks.", "",
             "| Composition | Five concurrent workload instances |", "| --- | --- |"]
    for comp in COMPOSITIONS:
        lines.append(f"| {NAMES[comp]} | {member_list(design['compositions'][comp])} |")
    lines += ["", "The workload categories are relative to this cohort. Local tools used 3.576–5.515% of "
              "wall time in the tool-intensive group and 2.463–3.228% in the transition-intensive group. "
              "Transition frequencies overlap at 18.431–33.290 and 23.929–27.125 per minute, respectively. "
              f"[Follow-up 07 workload characterization]({link(output, DOCS/'BENCHMARK_WORKLOAD_RESULTS.md')})", "",
              f"The corrected replay protocol has SHA-256 `{snapshot['heavy']['replay_protocol_sha256']}`. "
              f"The scheduler revision is `{label(design['scheduler_revision'])}`. "
              f"The portable analysis authenticates the earlier snapshot against `{REVISED_SHA256}`. Earlier "
              "trial identifiers and measurements are preserved, including the original word `high` in "
              "identifiers for the setting now called moderate. Each campaign retains its native trial order. "
              f"[Earlier report and reliability investigation]({PREVIOUS_REPORT})", "",
              *characterization(snapshot, prior), "", *result_table(analysis),
              *policy_comparisons(analysis, design["compositions"])]
    if figure_base:
        lines += ["", f"![Normalized agent completion times and makespans under low, moderate and high contention]"
                  f"({link(output, figure_base.with_suffix('.svg'))})", "",
                  "Boxes show the interquartile range of individual normalized times with Tukey whiskers. "
                  "The adjacent diamonds show the median normalized makespan with the minimum and maximum "
                  "verified repetitions. All panels share a vertical scale and the EEVDF reference at 1.0. "
                  f"[PDF]({link(output, figure_base.with_suffix('.pdf'))}) · "
                  f"[PNG]({link(output, figure_base.with_suffix('.png'))})"]
    lines += ["", "## Validation and limitations", "",
              "| Policy | Low passed / attempted | Moderate passed / attempted | High passed / attempted |",
              "| --- | ---: | ---: | ---: |"]
    for policy in POLICIES:
        fields = []
        for level in LEVELS:
            rows = [t for t in analysis["trials"] if t["policy"] == policy and t["contention"] == level
                    and t["status"] != "not_run"]
            fields.append(f"{sum(t['status']=='passed' for t in rows)} / {len(rows)}")
        lines.append(f"| {policy} | {' | '.join(fields)} |")
    lines += ["", "The checks and kernel counts below cover the additional high-contention campaign. "
              f"The [earlier report]({PREVIOUS_REPORT}) contains corresponding receipts for low and moderate.",
              "", *validation_summary(snapshot, output),
              *diagnostic_findings(snapshot, analysis.get("source_snapshot_sha256"), output,
                                   source.with_name("failure-diagnostics.json")),
              *failures(snapshot, prior), "",
              "A timing observation requires a complete five-agent trial that passes replay, exact patch "
              "acceptance, scheduling-class enrollment and cleanup. Agents in a trial share CPU conditions. "
              "Three planned repetitions per policy and a single host limit precision. A B1 reference uses "
              "only verified repetitions of the same instance, composition and load. A missing matched "
              "reference leaves its normalized endpoint unavailable. Cross-load differences also compare "
              "campaigns collected at different times. The scheduling effects describe these offline replays.", "",
              "## Reproduction", "",
              "From a checkout, regenerate the combined analysis and figure from the two screened snapshots. "
              "The reporter loads the pinned earlier snapshot from its original path.", "",
              "```sh", "python3 -m venv /tmp/cse506-followup08-figure-venv",
              "/tmp/cse506-followup08-figure-venv/bin/python -m pip install matplotlib==3.11.2",
              f"/tmp/cse506-followup08-figure-venv/bin/python scripts/report_benchmark_e2e.py {campaign_dir}/snapshot.json",
              "```", "", "On the prepared Linux machine with the frozen tapes, the following commands resume the "
              "high-contention campaign and export the screened snapshot. The controller stores its measurements "
              "separately from both earlier campaigns.", "", "```sh", "python3 scripts/benchmark_e2e_policy.py --build-frozen",
              'pkexec /usr/bin/python3 -I -B "$PWD/scripts/heavy/run.py" --run --uid "$(id -u)"',
              f"mkdir -p {campaign_dir}", f"cp /var/lib/cse506-followup08/heavy/status.json {campaign_dir}/snapshot.json",
              "```", "", f"[Combined analysis and reporting]({link(output, ROOT/'scripts/report_benchmark_e2e_heavy.py')}) "
              f"· [Plotting]({link(output, ROOT/'scripts/plot_benchmark_e2e.py')})"]
    return "\n".join(lines) + "\n"
