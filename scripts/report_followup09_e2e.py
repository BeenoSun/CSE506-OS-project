#!/usr/bin/env python3
"""Reproduce the Follow-up 09 qualification record and clean end-to-end timing comparison."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import shlex
import subprocess
import sys

from report_benchmark_e2e import (
    ABSENT, DOCS, HEAVY_EVIDENCE, NAMES, REVISED_EVIDENCE, ROOT, failure_reason,
    label, link, passed, policy_mode_table, result_table, upstream_count, write_atomic,
)
from report_benchmark_e2e_heavy import ROW_SETS, combine_measurements, heavy_order, high_effect


EVIDENCE = DOCS / "evidence/followup09"
F08_REPORT = ("https://github.com/BeenoSun/CSE506-OS-project/blob/"
              "184eb77f2b94ca0d8407ca7375cc05246acdf820/docs/END_TO_END_RESULTS.md")


def timing_analysis(state, revised):
    """Use the published analysis and its exact matched B1 denominator in each campaign."""
    previous = heavy_order()
    order = state["design"]["order"]
    slots = {}
    new_ids = {}
    if len(order) != len(previous):
        raise ValueError("the high campaign does not contain all 27 assignments")
    for current, old in zip(order, previous, strict=True):
        if any(current[k] != old[k] for k in ("composition", "policy", "repetition", "contention", "order")):
            raise ValueError("new trial differs from the frozen high comparison")
        slots[current["trial_id"]] = old
        new_ids[old["trial_id"]] = current["trial_id"]
    if len(slots) != len(order):
        raise ValueError("duplicate Follow-up 09 assignment")
    projected = []
    for row in state["trials"]:
        slot = slots[row["trial_id"]]
        if any(row[k] != slot[k] for k in ("composition", "policy", "repetition", "contention", "order")):
            raise ValueError("trial receipt differs from the frozen high assignment")
        projected.append({**row, **slot})
    result = combine_measurements(revised, projected)
    for name in ROW_SETS:
        for row in result[name]:
            if row["contention"] == "high" and "trial_id" in row:
                row["trial_id"] = new_ids[row["trial_id"]]
    result["high_contention_prior_snapshot_sha256"] = state["source_sha256"]
    result["high_contention_protocol_sha256"] = state["protocol_sha256"]
    return result


def gate_receipts(state):
    """Keep completed attempts and genuine interruptions visible without counting them as timings."""
    return [*state["validation"], *(row for row in state["prior_attempts"] if row["stage"] == "validation")]


def qualification_table(states):
    from followup09.campaign import full_validation
    lines = ["## Concurrent high-contention qualification", "",
             "Each attempt launches the five agents assigned to its composition on CPUs 2 and 4 with four "
             "continuous workers. The admission check uses simultaneous enrollment, verified offline replay, "
             "accepted patches and scheduler cleanup. An interrupted attempt can have no terminal receipt.", "",
             "| Protocol | Attempt | Composition | Policy | Native overlap (s) | Replay passed | Accepted patches | "
             "Outbound POSTs | Qualified |", "| --- | --- | --- | --- | ---: | ---: | ---: | ---: | --- |"]
    for state in states:
        for row in gate_receipts(state):
            agents = row.get("agents", [])
            overlap = ABSENT
            if len(agents) == 5 and all(type(a.get(k)) is int for a in agents for k in ("started_ns", "finished_ns")):
                elapsed = min(a["finished_ns"] for a in agents) - max(a["started_ns"] for a in agents)
                overlap = f"{max(0, elapsed)/1e9:.3f}"
            result = "Yes" if full_validation(state, row) else "Interrupted" if row.get("reason") == "interrupted" else "No"
            lines.append(f"| `{state['protocol_sha256'][:12]}` | `{label(row['session_id'])}` | "
                         f"{NAMES[row['composition']]} | {row['policy']} | {overlap} | {passed(agents, 'replay_ok')} | "
                         f"{passed(agents, 'grade_ok')} | {upstream_count(agents)} | {result} |")
    if not any(gate_receipts(s) for s in states):
        lines += ["", "The checkpoint contains no completed qualification attempt."]
    return lines


def failed_actions(states):
    lines = []
    for state in states:
        rows = [*gate_receipts(state), *state["trials"],
                *(r for r in state["prior_attempts"] if r["stage"] == "trials")]
        for row in rows:
            if row.get("ok"):
                continue
            failed = [a for a in row.get("agents", []) if a.get("ok") is not True]
            for a in failed or [{}]:
                relay = a.get("relay") or {}
                counts = (relay.get("categories") or {}).get("reason", {})
                reason = ", ".join(label(k) for k in sorted(counts)) or label(a.get("reason")) or ABSENT
                if reason == ABSENT:
                    reason = failure_reason(row)
                lines.append(f"| `{label(row['session_id'])}` | {label(a.get('instance_id'))} | "
                             f"{relay.get('exchange_count', ABSENT)} | {reason} | "
                             f"{ {True: 'Yes', False: 'No'}.get(a.get('grade_ok'), ABSENT)} |")
    if not lines:
        return []
    return ["", "### Failed qualification and policy attempts", "",
            "Each agent listed below stopped short of full acceptance. The screened snapshot retains all five "
            "agent outcomes and the timing boundaries for each finished trial.", "",
            "| Session | Affected workload | Exchanges delivered | Recorded reason | Accepted patch |",
            "| --- | --- | ---: | --- | --- |", *lines]


def report(states, analysis, output, source, data, figure=None, history=()):
    from followup09.campaign import full_validation
    state = states[-1]
    trials = state["trials"]
    gates = state["validation"]
    n_ok = sum(r.get("ok") is True for r in trials)
    n_raw = sum(r["contention"] == "high" for r in analysis["individuals"])
    n_individual = sum(r["contention"] == "high" and r["normalized"] is not None for r in analysis["individuals"])
    n_span = sum(r["contention"] == "high" and r["normalized"] is not None for r in analysis["makespans"])
    lines = ["# Follow-up 09 — High-contention end-to-end evaluation", ""]
    if trials:
        lines.append(f"**{n_ok} of {len(trials)} attempted high-contention policy trials passed.** "
                     f"Verified trials supplied {n_raw} individual completion times. Matched B1 references "
                     f"were available for {n_individual} individual times and {n_span} makespans.")
    elif state["gate_ok"] is False:
        lines.append("**The corrected replay did not pass concurrent high-contention qualification.** "
                     "The controller ran zero of the 27 planned policy comparisons. High-contention scheduler "
                     "speedup therefore remains unmeasured.")
    else:
        lines.append("The checkpoint contains zero of the 27 planned high-contention policy comparisons. "
                     f"Controller state is `{label(state['state'])}`.")
    lines += ["", f"[Screened checkpoint]({link(output, source)}) · [Timing data and B1 references]({link(output, data)}) "
              f"· [Scheduling and transition measurements]({link(output, DOCS/'SCHEDULING_EFFECTIVENESS_RESULTS.md')})",
              "", "The earlier heavy campaign found that directory timestamps and printed execution durations could "
              "change a signed tool result. The corrected replay reconstructs eligible displayed fields and verified "
              "diagnostic text ordering on a frozen shell call, checks the full native output and exit status, and "
              "verifies the signed model-visible result. The agents still execute their tools locally and must "
              "produce the independently accepted patch. "
              f"[Earlier failure diagnostics]({link(output, HEAVY_EVIDENCE/'failure-diagnostics.json')}) · "
              f"[Corrected tool-result comparison]({link(output, ROOT/'scripts/benchmark_f09_result.py')})",
              "", *qualification_table(states), ""]
    if state["gate_ok"] is True:
        lines.append(f"The controller accepted the qualification gate using the current protocol. "
                     f"{sum(full_validation(state, r) for r in gates)} of {len(gates)} completed qualification trials passed. "
                     "Qualification timings are excluded from the policy analysis.")
    elif state["gate_ok"] is False:
        lines.append("The high-contention gate closed without authorizing the comparative matrix. "
                     "The diagnostic results describe the separate measurements possible under that condition.")
    native = [row for s in states for row in gate_receipts(s)] + list(trials)
    verified = [a for row in native for a in row.get("agents", []) if a.get("replay_ok") is True]
    if verified:
        witnessed = [a for a in verified if type(a.get("verified_followup09_actions")) is int
                     and type(a.get("verified_followup09_exchanges")) is int]
        if witnessed:
            actions = sum(a["verified_followup09_actions"] for a in witnessed)
            exchanges = sum(a["verified_followup09_exchanges"] for a in witnessed)
            lines += ["", f"Across qualification and clean policy trials, {len(witnessed)} of {len(verified)} "
                      f"verified agent sessions supplied the new comparison counters. The independent verifier "
                      f"confirmed {actions} changed tool results across {exchanges} receiving model requests. "
                      f"[Comparison verifier]({link(output, ROOT/'scripts/benchmark_f09_fidelity.py')})"]
    lines += ["", "## Comparability with Follow-up 08", "",
              "The same ten tapes, five-agent rosters, two workload CPUs and scheduler policies define the three "
              "load levels. Low uses no background workers. Moderate uses four workers, each busy for 10 ms in "
              "every 40 ms. High uses four continuously runnable workers. The original EEVDF high calibration "
              "measured 100% utilization in both the full run and its 12-second active window. Of 27 previous "
              f"heavy trials, zero met the five-agent replay requirement. [Original heavy evaluation]({F08_REPORT})",
              "",
              "Low and moderate retain the original 54 corrected trials, including three failures. Their "
              "scheduling comparisons use their own 51 verified trials and published B1 references. The "
              "new high series has its own sessions and B1 references. Launch-to-completion and first-launch-to-"
              "last-completion boundaries are shared across campaigns. The replay verifier and collection dates "
              "differ, limiting comparisons of absolute time across load levels. The archived comparisons between "
              "policies at each lower load remain usable without repeating them. "
              f"[Lower-load data]({link(output, REVISED_EVIDENCE/'snapshot.json')}) · "
              f"[Earlier heavy snapshot]({link(output, HEAVY_EVIDENCE/'snapshot.json')}) · "
              f"[Archived three-load figure]({link(output, HEAVY_EVIDENCE/'normalized-times.svg')})",
              "",
              "B1 uses EEVDF without design-specific hooks. B2 and B3 use the same frozen scheduler with preference "
              "disabled and enabled, respectively. Only clean policy trials supply the timing table. Additional "
              "instrumented diagnostic runs and all gate attempts have separate records. Each workload category is "
              "relative to this cohort, whose transition frequency ranges overlap.",
              "", *result_table(analysis)]
    if trials:
        lines += ["", *high_effect(analysis), "", *policy_mode_table(trials)]
        agents = [agent for r in trials for agent in r.get("agents", [])]
        lines += ["", f"Among {len(agents)} agent receipts from the new policy matrix, verified replays were "
                  f"{passed(agents, 'replay_ok')} and accepted patches were {passed(agents, 'grade_ok')}. "
                  f"The relay journals recorded {upstream_count(agents)} outbound POST attempts."]
    if figure is not None:
        lines += ["", f"![Matched B1 completion time and makespan by load and policy]({link(output, figure.with_suffix('.svg'))})",
                  "", "Boxes show individual completion times. Diamonds and whiskers show median and range of "
                  f"trial makespan. [PDF]({link(output, figure.with_suffix('.pdf'))}) · "
                  f"[PNG]({link(output, figure.with_suffix('.png'))})"]
    command = ["python3", "scripts/report_followup09_e2e.py", str(source.resolve().relative_to(ROOT)
                                                               if source.resolve().is_relative_to(ROOT) else source)]
    for path in history:
        command.extend(("--history", str(path.resolve().relative_to(ROOT) if path.resolve().is_relative_to(ROOT) else path)))
    lines += [*failed_actions(states), "", "## Reproduction", "",
              "From the checkout, regenerate the timing analysis and report using the archived Follow-up 08 "
              "data and the screened Follow-up 09 checkpoint. A high series with normalized times uses the "
              "existing plotting program and Matplotlib 3.11.2.", "",
              "```sh", shlex.join(command), "```", "",
              f"On the benchmark host, `python3 -I scripts/followup09/run.py --plan` prints the frozen design. "
              f"[Campaign code]({link(output, ROOT/'scripts/followup09/campaign.py')})", "",
              f"The checkpoint SHA-256 is `{analysis['source_snapshot_sha256']}`. The measured replay protocol "
              f"fingerprint is `{state['protocol_sha256']}`."]
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--history", type=Path, action="append", default=[], help="earlier screened qualification round")
    parser.add_argument("--output", type=Path, default=DOCS / "END_TO_END_RESULTS.md")
    parser.add_argument("--analysis", type=Path, default=EVIDENCE / "end-to-end-analysis.json")
    parser.add_argument("--plot-python", default=sys.executable)
    args = parser.parse_args()
    from followup09.campaign import load_sources, validate_snapshot
    revised, heavy = load_sources()
    states, digests = [], []
    history = args.history or sorted((args.snapshot.parent / "previous-epochs").glob("*.json"))
    for path in [*history, args.snapshot]:
        raw = path.read_bytes()
        state = json.loads(raw)
        validate_snapshot(state, revised, heavy, state["protocol_sha256"])
        states.append(state)
        digests.append(sha256(raw).hexdigest())
    if any(s["trials"] for s in states[:-1]) or len({s["protocol_sha256"] for s in states}) != len(states):
        parser.error("prior inputs must be distinct qualification checkpoints")
    analysis = timing_analysis(states[-1], revised)
    analysis.update(source_snapshot_sha256=digests[-1], previous_qualification_snapshot_sha256=digests[:-1])
    sources = {p.resolve() for p in [*history, args.snapshot]}
    figure = args.analysis.parent / "normalized-times"
    targets = [args.output, args.analysis, *(figure.with_suffix(ext) for ext in (".pdf", ".png", ".svg"))]
    archives = [DOCS / "evidence/followup08", REVISED_EVIDENCE, HEAVY_EVIDENCE]
    if (len({path.resolve() for path in targets}) != len(targets)
            or any(path.resolve() in sources or any(path.resolve().is_relative_to(old) for old in archives)
                   for path in targets)):
        parser.error("inputs, outputs and prior evidence must have distinct paths")
    write_atomic(args.analysis, json.dumps(analysis, indent=2, allow_nan=False) + "\n")
    if any(r["contention"] == "high" and r["normalized"] is not None for r in analysis["individuals"]):
        subprocess.run([args.plot_python, str(ROOT / "scripts/plot_benchmark_e2e.py"),
                        str(args.analysis), "--output", str(figure)], check=True)
    else:
        figure = None
    write_atomic(args.output, report(states, analysis, args.output, args.snapshot, args.analysis, figure, args.history))


if __name__ == "__main__":
    main()
