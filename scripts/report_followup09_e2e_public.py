"""Generate grouped Follow-up 09 end-to-end outcomes from local controller checkpoints."""
import argparse
from collections import Counter
import json
from pathlib import Path
from statistics import median

from followup09.campaign import gate_order, load_sources, validate_snapshot
from report_benchmark_e2e import DOCS, NAMES, fmt, write_atomic
from report_followup09_e2e import F08_REPORT, timing_analysis

DATA = DOCS / "evidence/followup09/end-to-end-aggregate.json"
MIN_REPETITIONS = 3


def stage_counts(rows):
    agents = [a for row in rows for a in row.get("agents", [])]
    posts = [a.get("relay", {}).get("outbound_post_attempts") for a in agents]
    audited = [a for a in agents if a.get("replay_ok") is True and
               all(type(a.get(k)) is int for k in ("verified_followup09_actions", "verified_followup09_exchanges"))]
    failures = Counter()
    for agent in agents:
        if agent.get("ok") is True:
            continue
        reasons = agent.get("relay", {}).get("categories", {}).get("reason", {})
        if reasons.get("request_signature_mismatch", 0) > 0:
            failures["request_signature_mismatch"] += 1
        elif reasons.get("stream_error", 0) > 0:
            failures["stream_error"] += 1
        elif agent.get("replay_ok") is not True:
            failures["other_or_unverified_replay"] += 1
        else:
            failures["other_acceptance_failure"] += 1
    return dict(attempted=len(rows), passed=sum(r.get("ok") is True for r in rows),
                agents=len(agents), verified_replays=sum(a.get("replay_ok") is True for a in agents),
                accepted_patches=sum(a.get("grade_ok") is True for a in agents),
                agent_failure_reasons=dict(sorted(failures.items())),
                verified_agents_with_correction_counters=len(audited),
                verified_corrected_actions=sum(a["verified_followup09_actions"] for a in audited),
                verified_corrected_exchanges=sum(a["verified_followup09_exchanges"] for a in audited),
                agents_with_outbound_counts=sum(type(n) is int for n in posts),
                outbound_posts=sum(n for n in posts if type(n) is int))


def gate_cells(state):
    result = []
    for desc in gate_order():
        rows = [r for r in state["validation"] if r["trial_id"] == desc["trial_id"]]
        interruptions = sum(r["trial_id"] == desc["trial_id"] for r in state["prior_attempts"])
        result.append(dict(composition=desc["composition"], policy=desc["policy"],
                           qualified=any(r["qualified"] for r in rows),
                           interruptions=interruptions, **stage_counts(rows)))
    return result


def timing_cells(analysis):
    rows = [r for r in analysis["summary"] if r["contention"] == "high"]
    baselines = {r["composition"]: r["trials_passed"] for r in rows if r["policy"] == "B1"}
    cells = []
    for row in rows:
        comp, policy = row["composition"], row["policy"]
        cell = dict(composition=comp, policy=policy,
                    passed=row["trials_passed"], failed=row["trials_failed"], unrun=row["trials_missing"],
                    normalized_agents=row["normalized_individual_n"], normalized_makespans=row["normalized_makespan_n"])
        if cell["passed"] >= MIN_REPETITIONS:
            for name, field in (("individual_s", "individuals"), ("makespan_s", "makespans")):
                values = [r["elapsed_ns"] for r in analysis[field]
                          if (r["contention"], r["composition"], r["policy"]) == ("high", comp, policy)]
                cell["median_" + name] = round(median(values) / 1e9, 3)
            if baselines[comp] >= MIN_REPETITIONS:
                cell.update(individual_geomean_ratio=round(row["normalized_individual_geomean"], 4),
                            median_makespan_ratio=round(row["normalized_median_makespan"], 4))
        cells.append(cell)
    return cells


def epoch(state):
    diagnostics = []
    for load in ("high", "moderate"):
        for policy in ("B1", "B2", "B3"):
            rows = [r for r in state["diagnostics"] if (r["contention"], r["policy"]) == (load, policy)]
            if rows:
                diagnostics.append(dict(contention=load, policy=policy, **stage_counts(rows)))
    return dict(state=state["state"], gate_passed=state["gate_ok"], qualification=gate_cells(state),
                clean_policy=stage_counts(state["trials"]), diagnostics=diagnostics,
                interruptions=dict(sorted(Counter(r["stage"] for r in state["prior_attempts"]).items())))


def aggregate(snapshot):
    revised, heavy = load_sources()
    previous = sorted((snapshot.parent / "previous-epochs").glob("*.json"), key=lambda p: p.stat().st_mtime_ns)
    states = [json.loads(path.read_bytes()) for path in [*previous, snapshot]]
    for state in states:
        validate_snapshot(state, revised, heavy, state["protocol_sha256"])
    if len({s["protocol_sha256"] for s in states}) != len(states) or any(s["trials"] for s in states[:-1]):
        raise ValueError("invalid qualification history")
    state = states[-1]
    return dict(schema=1, **epoch(state), previous_epochs=[epoch(s) for s in states[:-1]],
                high_cells=timing_cells(timing_analysis(state, revised)),
                earlier_lower_loads=stage_counts(revised["trials"]), earlier_high=stage_counts(heavy["trials"]))


def report(data):
    clean, cells = data["clean_policy"], data["high_cells"]
    qualified = sum(c["qualified"] for c in data["qualification"])
    diagnostics = data["diagnostics"]
    lines = ["# Follow-up 09 — High-contention end-to-end evaluation", ""]
    if data["gate_passed"] is False:
        lines.append(f"**{qualified} of 5 qualification settings passed.** The controller withheld all 27 clean "
                     "high-contention comparisons. These data cannot establish a scheduler speedup under heavy load.")
    elif data["gate_passed"] is True:
        lines.append(f"**All five high-contention qualification settings passed.** {clean['passed']} of "
                     f"{clean['attempted']} clean policy trials passed full validation.")
    else:
        lines.append(f"Qualification is incomplete. The checkpoint records {qualified} of five required settings passing.")
    lines += ["", "[Grouped end-to-end data](evidence/followup09/end-to-end-aggregate.json) · "
              "[Scheduling and transition measurements](SCHEDULING_EFFECTIVENESS_RESULTS.md)", "",
              "## Concurrent replay qualification", "",
              "Five native agents shared two workload CPUs with four continuously runnable workers. A pass required "
              "a common five-agent execution interval, matching offline request histories, accepted patches, the "
              "assigned scheduler and successful cleanup. Each setting had up to two attempts.", "",
              "| Roster | Policy | Completed attempts | Interruptions | Attempts passed | Verified replays / agents | Accepted patches / agents |",
              "| --- | --- | ---: | ---: | ---: | ---: | ---: |"]
    for c in data["qualification"]:
        lines.append(f"| {NAMES[c['composition']]} | {c['policy']} | {c['attempted']} | {c['interruptions']} | "
                     f"{c['passed']} | {c['verified_replays']} / {c['agents']} | {c['accepted_patches']} / {c['agents']} |")
    earlier = data["previous_epochs"]
    if earlier:
        lines += ["", "### Prior qualification rounds", "",
                  "The table above uses the current replay protocol. Earlier rounds ended before any clean "
                  "high-contention comparison. The diagnostic counts below use each round’s own protocol.", "",
                  "| Round | Qualified settings / 5 | Completed gate attempts | Verified gate replays / agents | "
                  "Accepted gate patches / agents | Gate disposition |", "| --- | ---: | ---: | ---: | ---: | --- |"]
        for number, previous in enumerate(earlier, 1):
            gates = previous["qualification"]
            n = sum(c["agents"] for c in gates)
            disposition = {True: "Passed", False: "Withheld matrix", None: "Incomplete"}[previous["gate_passed"]]
            lines.append(f"| {number} | {sum(c['qualified'] for c in gates)} / 5 | {sum(c['attempted'] for c in gates)} | "
                         f"{sum(c['verified_replays'] for c in gates)} / {n} | "
                         f"{sum(c['accepted_patches'] for c in gates)} / {n} | {disposition} |")
        if any(s["diagnostics"] for s in earlier):
            lines += ["", "| Earlier round | Diagnostic load | Policy | Validated trials / completed | Verified replays / agents |",
                      "| --- | --- | --- | ---: | ---: |"]
            for number, previous in enumerate(earlier, 1):
                for c in previous["diagnostics"]:
                    lines.append(f"| {number} | {c['contention']} | {c['policy']} | {c['passed']} / {c['attempted']} | "
                                 f"{c['verified_replays']} / {c['agents']} |")
    gate_failures = Counter()
    for c in data["qualification"]:
        gate_failures.update(c["agent_failure_reasons"])
    if gate_failures:
        lines += ["", f"Agent runs failing acceptance across current-protocol qualification attempts total "
                  f"{sum(gate_failures.values())}. The relay classified {gate_failures['stream_error']} as stream "
                  f"errors and {gate_failures['request_signature_mismatch']} as request signature mismatches. "
                  "A completed patch alone cannot qualify a divergent replay."]
    receipts = [*data["qualification"], clean]
    n_audited = sum(r["verified_agents_with_correction_counters"] for r in receipts)
    if n_audited:
        actions = sum(r["verified_corrected_actions"] for r in receipts)
        exchanges = sum(r["verified_corrected_exchanges"] for r in receipts)
        lines += ["", f"Across qualification and clean policy trials, {n_audited} verified agent runs supplied "
                  f"correction counters. The independent verifier confirmed {actions} corrected local tool results "
                  f"across {exchanges} receiving requests. [Verification code](../scripts/benchmark_f09_fidelity.py)"]
    lines += ["", "## Clean high-contention comparisons", "",
              "The design assigned three rosters × three policies × three repetitions. B1 uses Linux EEVDF. "
              "B2 and B3 use the same custom scheduler, with preference disabled in B2 and enabled in B3. "
              "Qualification and diagnostic runs are excluded from every clean timing statistic.", "",
              "| Roster | Policy | Passed / failed / unrun | Median individual (s) | Individual geometric mean (× B1) | "
              "Median makespan (s) | Median makespan (× B1) |", "| --- | --- | ---: | ---: | ---: | ---: | ---: |"]
    for c in cells:
        lines.append(f"| {NAMES[c['composition']]} | {c['policy']} | {c['passed']} / {c['failed']} / {c['unrun']} | "
                     + " | ".join(fmt(c.get(k)) for k in ("median_individual_s", "individual_geomean_ratio",
                                                           "median_makespan_s", "median_makespan_ratio")) + " |")
    lines += ["", "Individual time spans launch to completion, including replayed model waits. Makespan spans the "
              "first launch to the last completion in a trial. A whole failed trial contributes zero timing samples. "
              "Grouped timings require three verified repetitions. Normalization uses each agent’s median B1 time "
              "and the roster’s median B1 makespan within this high-contention campaign. A dash indicates "
              "insufficient verified repetitions or an unavailable baseline."]
    effects = []
    for roster in NAMES:
        arms = {c["policy"]: c for c in cells if c["composition"] == roster}
        if all("individual_geomean_ratio" in arms.get(p, {}) for p in ("B2", "B3")):
            def change(k):
                return 100 * (arms["B3"][k] / arms["B2"][k] - 1)
            effects.append(f"| {NAMES[roster]} | {change('individual_geomean_ratio'):+.2f}% | "
                           f"{change('median_makespan_ratio'):+.2f}% |")
    if effects:
        lines += ["", "The following descriptive differences compare B3 with B2 at high contention. Negative "
                  "values indicate faster completion with preference enabled. The ratios use rounded group statistics.", "",
                  "| Roster | Change in individual geometric mean | Change in median makespan |",
                  "| --- | ---: | ---: |", *effects]
    lines += ["", "## Diagnostic runs", ""]
    if diagnostics:
        lines += ["The separate mixed-roster runs used passive wakeup tracing. Each cell had three assigned repetitions. "
                  "The scheduling report includes events captured before divergence.", "",
                  "| Load | Policy | Validated trials / completed | Verified replays / agents | Accepted patches / agents |",
                  "| --- | --- | ---: | ---: | ---: |"]
        for c in diagnostics:
            lines.append(f"| {c['contention']} | {c['policy']} | {c['passed']} / {c['attempted']} | "
                         f"{c['verified_replays']} / {c['agents']} | {c['accepted_patches']} / {c['agents']} |")
    else:
        lines.append("The checkpoint contains zero completed diagnostic runs.")
    lower, high = data["earlier_lower_loads"], data["earlier_high"]
    lines += ["", "## Comparability with Follow-up 08", "",
              f"The archived low and moderate campaign verified {lower['passed']} of {lower['attempted']} trials. "
              f"The earlier heavy campaign verified {high['passed']} of {high['attempted']}. Both rounds use the same "
              "ten recordings, five-agent rosters, two workload CPUs, worker definitions, scheduler policies and timing "
              "boundaries. The corrected verifier checks native output, process exit status and signed tool results "
              "when handling eligible date, duration and diagnostic ordering differences. The verifier and collection "
              "period differ between rounds. The earlier low and moderate within-load policy comparisons retain their "
              f"original B1 references. [Archived end-to-end results]({F08_REPORT}) · "
              "[Original timing data](evidence/followup08-heavy/analysis.json)", "",
              "## Reproduction", "",
              "On the benchmark host, the following command verifies the local checkpoint against the original design, "
              "then writes the grouped JSON and this report. The public data contains counts and grouped timing statistics.", "",
              "```sh", "python3 scripts/report_followup09_e2e_public.py /var/lib/cse506-followup09/status.json", "```"]
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--data", type=Path, default=DATA)
    parser.add_argument("--report", type=Path, default=DOCS / "END_TO_END_RESULTS.md")
    args = parser.parse_args()
    if len({path.resolve() for path in (args.snapshot, args.data, args.report)}) != 3:
        parser.error("snapshot and output paths must differ")
    data = aggregate(args.snapshot)
    write_atomic(args.data, json.dumps(data, indent=2, allow_nan=False) + "\n")
    write_atomic(args.report, report(data))


if __name__ == "__main__":
    main()
