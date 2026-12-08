#!/usr/bin/env python3
"""Reproduce the paired live results from grouped trial receipts, without provider requests."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
from random import Random
from statistics import mean

from benchmark_live_results import quantile
from benchmark_live_audit import receipt_digest

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "docs/evidence/followup10"
HIGH_EVIDENCE = ROOT / "docs/evidence/followup10-high"
REPLAY = ROOT / "docs/evidence/followup08-reliability/analysis.json"


def paired(rows, measure):
    blocks = {}
    for trial in rows:
        blocks.setdefault(trial["block"], {})[trial["policy"]] = measure(trial)
    differences = [pair["B3"] - pair["B1"] for pair in blocks.values()
                   if pair.get("B1") is not None and pair.get("B3") is not None]
    out = {"pairs": len(differences), "mean_difference": mean(differences) if differences else None,
           "interval95": None}
    if len(differences) >= 2:
        rng = Random(50610)
        means = [sum(rng.choices(differences, k=len(differences))) / len(differences) for _ in range(10000)]
        out["interval95"] = [quantile(means, p) for p in (.025, .975)]
    return out


def summarize(status):
    rows = [r for r in status["attempts"] if r["block"] > 0]
    result = {}
    high = status["design"].get("phase") == "high"
    for load in (("high",) if high else ("low", "moderate")):
        trials = [r for r in rows if r["load"] == load]
        cells = {}
        for policy in ("B1", "B3"):
            selected = [r for r in trials if r["policy"] == policy]
            spans = [r["makespan_s"] for r in selected if r["makespan_s"] is not None]
            complete = sum(r["completed_timing"]["n"] for r in selected)
            elapsed = sum(r["completed_timing"]["n"] * (r["completed_timing"]["mean_s"] or 0) for r in selected)
            grades = Counter()
            for r in selected:
                grades.update(r["grades"])
            cells[policy] = dict(trials=len(selected), assigned=sum(r["agents"] for r in selected),
                                 started=sum(r["measured"] for r in selected), grades=dict(grades),
                                 individual_completed_mean_s=elapsed / complete if complete else None,
                                 makespans=len(spans), median_makespan_s=quantile(spans, .5),
                                 p90_makespan_s=quantile(spans, .9),
                                 median_cpu_busy_pct=quantile([100*r["pressure_busy_fraction"] for r in selected
                                                               if r["pressure_busy_fraction"] is not None], .5),
                                 **{k: sum(r[k] or 0 for r in selected) for k in ("completed", "timeouts", "posts",
                                    "settled", "input_tokens", "output_tokens", "tool_calls", "tool_cpu_s",
                                    "tool_counts_available", "tool_cpu_available", "remote_total_s",
                                    "exact_settings_receipts", "enrollment_verified", "tcp_candidates",
                                    "exit_candidates", "admissions", "detached", "reservation_delay_s")})
        result[load] = dict(cells=cells, contrasts={
            "makespan_s": paired(trials, lambda r: r["makespan_s"]),
            "mean_time_to_exit_s": paired(trials, lambda r: r["timing"]["mean_s"] if r["measured"] == r["agents"] else None),
            "completed_mean_s": paired(trials, lambda r: r["completed_timing"]["mean_s"]),
            "reservation_wait_s": paired(trials, lambda r: r["reservation_delay_s"]),
            "completion_pp": paired(trials, lambda r: 100 * r["completed"] / r["agents"]),
            "correctness_pp": paired(trials, lambda r: 100 * r["grades"].get("accepted", 0) / r["agents"]
                                     if sum(r["grades"].get(g, 0) for g in ("accepted", "unresolved", "empty_patch")) == r["agents"]
                                     else None)})
        if high:
            from report_live_high import pressure_and_holds
            result[load]["pressure_and_holds"] = {p: pressure_and_holds(
                [r for r in trials if r["policy"] == p], status["design"]["pressure_criteria"]) for p in cells}
            result[load]["contrasts"]["outstanding_hold_wait_s"] = paired(trials, lambda r: r["hold_wait"]["total_s"])
    return result


def replay_differences():
    from followup09.campaign import REVISED_SHA256, load_sources
    snapshot, _ = load_sources()
    old = json.loads(REPLAY.read_text())
    if (old.get("source_snapshot_sha256") != REVISED_SHA256
            or snapshot["freeze"]["high"].get("worker_profile") != {"period_ms": 40, "busy_ms": 10}):
        raise ValueError("archived replay analysis or moderate worker setting differs")
    rows = [dict(block=t["repetition"], load={"low": "low", "high": "moderate"}[t["contention"]],
                 policy=t["policy"], s=t["makespan_ns"] / 1e9)
            for t in old["trials"] if t["composition"] == "mixed" and t["policy"] in ("B1", "B3")
            and t["status"] == "passed"]
    return {load: paired([r for r in rows if r["load"] == load], lambda r: r["s"])
            for load in ("low", "moderate")}


def fmt(x):
    return "—" if x is None else f"{x:,.2f}"


def rate(numerator, denominator):
    return (f"{numerator} / {denominator} ({100*numerator/denominator:.1f}%)"
            if denominator else f"{numerator} / 0")


def contrast(c):
    interval = c["interval95"]
    return f'{fmt(c["mean_difference"])} [{fmt(interval[0])}, {fmt(interval[1])}]' if interval else fmt(c["mean_difference"])


def validate(status):
    from run_live_evaluation import assignments, design

    if set(status) != {"design", "budget", "state", "attempts"}:
        raise ValueError("unrecognized live evidence fields")
    high = status["design"].get("phase") == "high"
    spec = design(high=high)
    if (any(status["design"].get(k) != v for k, v in spec.items())
            or set(status["design"]) - (set(spec) | {"codex_sha256", "loader_sha256", "commits"})):
        raise ValueError("live assignment differs from the frozen roster or design")
    planned = assignments(spec)
    from benchmark_live_results import trial_summary
    if len(status["attempts"]) > len(planned):
        raise ValueError("too many live attempts")
    for expected, trial in zip(planned, status["attempts"]):
        schema = trial_summary(expected, {"agents": []}).keys()
        if trial.keys() != schema or any(trial[k] != v for k, v in expected.items()):
            raise ValueError("unexpected live attempt or unscreened field")
        if not (0 <= trial["completed"] <= trial["agents"] and 0 <= trial["measured"] <= trial["agents"]
                and sum(trial["grades"].values()) == trial["agents"]
                and trial["timing"]["n"] == trial["measured"] and trial["settled"] <= trial["posts"]):
            raise ValueError("inconsistent live attempt denominators")
    budget = status["budget"]
    if not (budget["reserved_attempts"] == budget["settled_attempts"] + budget["unsettled_attempts"]
            and 0 <= budget["lower_cost_nanousd"] <= budget["upper_cost_nanousd"] <= 60_000_000_000):
        raise ValueError("invalid live budget or receipts")
    if high:
        from run_live_evaluation import original_receipt
        original = original_receipt(EVIDENCE / "status.json")["design"]
        if any(status["design"].get(k) != original[k] for k in ("commits", "codex_sha256", "loader_sha256")):
            raise ValueError("high-contention runtime or source commits differ from the original trial receipts")
        from report_live_high import validate_receipts
        validate_receipts(status)


def check_local_grades(status):
    """Read the ordinary user's official grade artifacts and reconcile grouped counts."""
    from benchmark_grader import MODEL, candidate_row, grading_pins, official_test_timeout
    from benchmark_trial_fidelity import verify_grade
    from run_live_evaluation import OUTPUT

    counts = {}
    official_runs = set()
    root = OUTPUT / "protocols/native-tools-v3-stable-home/tasks"
    for trial in status["attempts"]:
        observed = Counter()
        cell = "pilot" if trial["block"] == 0 else trial["load"] + "-" + trial["policy"]
        totals = counts.setdefault(cell, Counter())
        for instance in status["design"]["roster"][:trial["agents"]]:
            folder = root / instance / "work" / ("e2e-" + trial["id"] + "-grade")
            if not (folder / "result.json").is_file():
                totals["missing_grade_receipts"] += 1
                continue
            grade = json.loads((folder / "result.json").read_text())
            inventory, candidate = candidate_row(instance)
            image, grader = grading_pins(inventory, candidate)
            expected = (instance, candidate["base_commit"], image["platform_manifest_digest"], grader["commit"])
            if tuple(grade[k] for k in ("instance_id", "base_commit", "image_manifest", "grader_commit")) != expected:
                raise ValueError("official grade inputs differ from the pinned environment")
            patch = (folder / "model.patch").read_bytes()
            if grade["patch_sha256"] != hashlib.sha256(patch).hexdigest() or grade["patch_bytes"] != len(patch):
                raise ValueError("saved patch differs from the grade receipt")
            previous = list(folder.parent.glob(folder.name + "-failed-*/result.json"))
            for path in previous:
                first = json.loads(path.read_text())
                if (first.get("status") != "grader_error" or first.get("patch_sha256") != grade["patch_sha256"]
                        or (path.parent / "model.patch").read_bytes() != patch):
                    raise ValueError("recovered grade differs from the original patch")
            totals["failed_grader_attempts"] += len(previous)
            totals["recovered_same_patch"] += int(bool(previous))
            outcome = grade["status"]
            if patch:
                run_id = grade["official_run_id"]
                if run_id in official_runs:
                    raise ValueError("official grading run reused across live workspaces")
                official_runs.add(run_id)
                aggregate = json.loads((folder / f"{MODEL}.{run_id}.json").read_text())
                logs = folder / "logs/run_evaluation" / run_id / MODEL / instance
                if aggregate["submitted_ids"] != [instance] or (logs / "patch.diff").read_bytes() != patch:
                    raise ValueError("official grading submission differs")
                if grade.get("grade_reason") == "official_test_timeout":
                    if not official_test_timeout(aggregate, logs, instance, grade["timeout_seconds"]):
                        raise ValueError("missing official test timeout evidence")
                    totals["official_test_timeouts"] += 1
                else:
                    detail = json.loads((logs / "report.json").read_text())[instance]
                    if (aggregate["completed_ids"] != [instance] or (aggregate["resolved_ids"] == [instance])
                            != detail["resolved"] or detail["resolved"] != (outcome == "accepted")):
                        raise ValueError("official suite and acceptance status disagree")
                    if outcome == "accepted":
                        verify_grade(instance, grade)
                totals["official_harness_runs"] += 1
            elif outcome != "empty_patch":
                raise ValueError("empty patch and grade disagree")
            observed[outcome] += 1
        for category in ("accepted", "unresolved", "empty_patch"):
            if observed[category] != trial["grades"].get(category, 0):
                raise ValueError("grouped grades disagree with independent artifacts")
        totals.update(observed)
    return {k: dict(v) for k, v in counts.items()}


def render(status, analysis, grading=None, distributions=None):
    rows = status["attempts"]
    pilots = [r for r in rows if r["block"] == 0]
    trials = [r for r in rows if r["block"] > 0]
    money = status["budget"]
    outcomes = Counter()
    for trial in trials:
        outcomes.update(trial["grades"])
    graded = sum(outcomes[k] for k in ("accepted", "unresolved", "empty_patch"))
    lines = ["# Live end-to-end performance evaluation", "",
             f'The controller recorded **{len(trials)} of 40 comparative trials** and '
             f'**{sum(r["measured"] for r in trials)} of 200 planned native intervals**. '
             f'The recorded state is `{status["state"]}`.']
    if graded:
        lines += ["", f'Native Codex completed {sum(r["completed"] for r in trials)} of '
                  f'{sum(r["agents"] for r in trials)} assigned executions. SWE-bench accepted '
                  f'**{outcomes["accepted"]} of {graded} graded submissions**. Of the remaining graded cases, '
                  f'{outcomes["unresolved"]} were unresolved and {outcomes["empty_patch"]} produced an empty patch.']
    low, moderate = (analysis[k]["contrasts"]["makespan_s"] for k in ("low", "moderate"))
    if low["pairs"] == moderate["pairs"] == 10:
        lines += ["", f'B3 changed mean paired makespan by **{fmt(low["mean_difference"])} s under low contention** '
                  f'and **{fmt(moderate["mean_difference"])} s under moderate contention** relative to EEVDF. '
                  f'The respective 95% paired intervals were {fmt(low["interval95"][0])} to {fmt(low["interval95"][1])} s '
                  f'and {fmt(moderate["interval95"][0])} to {fmt(moderate["interval95"][1])} s.']
    if pilots:
        p = pilots[0]
        lines += ["", f'The separate one-agent B3 pilot sent {p["posts"]} public API requests. '
                   f'{p["exact_settings_receipts"]} terminal receipts confirmed medium reasoning, standard mode '
                   f'and the default service tier. The returned model IDs were '
                   f'{", ".join(p["returned_models"]) or "unavailable"}. '
                   f'Observed TCP and helper-exit readiness candidates were {p["tcp_candidates"]} and {p["exit_candidates"]}.']
        if status["state"] == "pilot_blocked":
            lines += ["", f'The pilot recorded `{p["issue"] or p["relay_failures"] or p["client_failures"] or "configuration verification failed"}`. '
                       "The paired campaign has no measured effect estimate."]
    lines += ["", "## Timing and correctness", "",
              "An agent completes when native Codex reports a completed turn and exits successfully within the limit. "
              "SWE-bench independently grades each saved working tree, including work from a failed or timed-out execution. "
              "Individual times below cover completed turns with observed clocks. Makespan spans the first launch through "
              "the last process exit when all five intervals are available, including failed runs.", "",
              "| Load | Policy | Trials | Completed / assigned | Correct / graded | Timeouts | Mean completed agent (s) | Makespan median / p90 (s) |",
              "|---|---|---:|---:|---:|---:|---:|---:|"]
    for load, group in analysis.items():
        for policy, c in group["cells"].items():
            graded = sum(c["grades"].get(k, 0) for k in ("accepted", "unresolved", "empty_patch"))
            lines.append(f'| {load} | {policy} | {c["trials"]} | {rate(c["completed"], c["assigned"])} | '
                         f'{rate(c["grades"].get("accepted",0), graded)} | {c["timeouts"]} | '
                         f'{fmt(c["individual_completed_mean_s"])} | {fmt(c["median_makespan_s"])} / {fmt(c["p90_makespan_s"])} |')
    if distributions is not None:
        lines += ["", "The following percentiles pool recorded intervals within each load and policy. "
                  "The paired uncertainty estimates below still use whole blocks.", "",
                  "| Load | Policy | Completed agent p10 / median / p90 (s) | Remote request median / p90 (s) | Verified native CPU placements | Verified background workers |",
                  "|---|---|---:|---:|---:|---:|"]
        for load, group in analysis.items():
            for policy, c in group["cells"].items():
                d = distributions["groups"].get(load + "-" + policy, {})
                checks, series = d.get("checks", {}), d.get("distributions", {})
                agent, remote = series.get("individual_completion_s", {}), series.get("remote_response_s", {})
                lines.append(f'| {load} | {policy} | {" / ".join(fmt(agent.get(k)) for k in ("p10","median","p90"))} | '
                             f'{fmt(remote.get("median"))} / {fmt(remote.get("p90"))} | '
                             f'{checks.get("native_affinity_and_class",0)} / {c["assigned"]} | '
                             f'{checks.get("workers_verified",0)} / {4*c["trials"] if load == "moderate" else 0} |')
        lines += ["", f'The raw-receipt audit reproduced {distributions["trials_reconstructed_including_pilot"]} '
                  'grouped trial receipts, including the pilot. Across comparative trials, native hooks counted '
                  f'{sum(v["checks"].get("native_request_hooks",0) for v in distributions["groups"].values()):,} model requests. '
                  'The inference table counts requests dispatched to the provider. '
                  '[Pooled timing and placement checks](evidence/followup10/distributions.json)']
        outcomes = sum((Counter(v["checks"]) for v in distributions["groups"].values()), Counter())
        lines += ["", f'Of the independently accepted patches, {outcomes["completed_and_accepted"]} came from '
                  f'completed turns and {outcomes["incomplete_and_accepted"]} from incomplete turns. '
                  f'Incomplete turns accounted for {outcomes["incomplete_and_empty"]} of the empty submissions.']
    reasons = {}
    for key in ("client_failures", "relay_failures"):
        total = Counter()
        for r in trials:
            total.update(r[key])
        reasons[key] = ", ".join(f"`{name}` × {n}" for name, n in sorted(total.items())) or "none"
    lines += ["", f'The client recorded {reasons["client_failures"]}. The relay recorded {reasons["relay_failures"]}. '
              f'The client verified the tool workflow for {sum(r["verified_workflows"] for r in trials)} '
              'executions. Native completion uses the turn and exit status independently of this tool check. '
              'Each assignment appears once in the trial evidence. Grader errors '
              'and missing grades are excluded from the graded denominator.']
    lines += ["", "### Paired policy differences", "",
              "Differences subtract B1 from B3 within the same load and block. Negative timings favor B3. "
              "Each bracket is a percentile 95% interval from 10,000 resamples of entire paired blocks with replacement "
              "(seed 50610). A cell with fewer than two pairs has no interval. Correctness contrasts require grades for "
              "every assigned agent on both sides. Tool decisions, remote latency and patch difficulty may differ across runs.", "",
              "| Load | Metric | Pairs | B3 minus B1 [95% interval] |", "|---|---|---:|---:|"]
    labels = {"makespan_s":"Makespan (s)", "mean_time_to_exit_s":"Mean time to exit, all five (s)",
              "completed_mean_s":"Mean completed-agent time (s)", "completion_pp":"Execution completion (percentage points)",
              "correctness_pp":"SWE-bench acceptance (percentage points)", "reservation_wait_s":"Aggregate relay admission delay (s)"}
    for load, group in analysis.items():
        for metric, c in group["contrasts"].items():
            lines.append(f'| {load} | {labels[metric]} | {c["pairs"]} | {contrast(c)} |')
    lines += ["", "The five agents in a trial share CPUs and API conditions. The paired block is the unit of uncertainty. "
              "The completed-agent mean can also move when the set of successful agents changes. "
              "These intervals describe this laptop and acquisition period. The five cases came from a previously solved "
              "and qualified replay roster, which limits how far its acceptance rates generalize across SWE-bench.", "",
              "## Inference, tools and scheduling", "",
              "| Load | Policy | Requests / receipts | Input / output tokens | Tool calls | Tool CPU (s) / agents measured | Remote total (s) |",
              "|---|---|---:|---:|---:|---:|---:|"]
    for load, group in analysis.items():
        for policy, c in group["cells"].items():
            lines.append(f'| {load} | {policy} | {c["posts"]:,} / {c["settled"]:,} | {c["input_tokens"]:,} / {c["output_tokens"]:,} | '
                         f'{c["tool_calls"]:,} | {fmt(c["tool_cpu_s"])} / {c["tool_cpu_available"]} | {fmt(c["remote_total_s"])} |')
    lines += ["", "| Load | Policy | Placement checks | Median CPU busy (%) | TCP / helper-exit candidates | Admissions |",
              "|---|---|---:|---:|---:|---:|"]
    for load, group in analysis.items():
        for policy, c in group["cells"].items():
            signals = f'{c["tcp_candidates"]:,} / {c["exit_candidates"]:,}' if policy == "B3" else "—"
            admissions = f'{c["admissions"]:,}' if policy == "B3" else "—"
            lines.append(f'| {load} | {policy} | {c["enrollment_verified"]} / {c["trials"]} | '
                         f'{fmt(c["median_cpu_busy_pct"])} | {signals} | {admissions} |')
    custom = [r for r in trials if r["policy"] == "B3"]
    natural = sum(all((r.get(k) or 0) > 0 for k in ("tcp_candidates", "exit_candidates", "admissions")) for r in custom)
    baseline = [r for r in trials if r["policy"] == "B1"]
    lines += ["", f'Both readiness classes and actual admissions were observed in {natural} of {len(custom)} B3 trials. '
              f'{sum(r["design_hooks"] is False for r in baseline)} of {len(baseline)} B1 trials ran with design-specific hooks disabled.']
    lines += ["", "Remote duration runs from relay dispatch to the terminal provider event, including network transfer and "
              "stream delivery. The total sums overlapping requests from concurrently running agents. The native tool CPU "
              "meter covers verified shell and patch phases. Missing meters are reported separately from measured zeros.", "",
              "## Comparison with controlled replay", ""]
    replay = replay_differences()
    for load in ("low", "moderate"):
        old, live = replay[load], analysis[load]["contrasts"]["makespan_s"]
        lines.append(f'The {load}-contention replay had a mean paired makespan difference of {fmt(old["mean_difference"])} s '
                     f'across {old["pairs"]} mixed-roster blocks. The live estimate is {contrast(live)} s '
                     f'across {live["pairs"]} pairs.')
        if live["interval95"]:
            lower, upper = live["interval95"]
            if lower <= 0 <= upper:
                lines[-1] += " The live interval includes both a B3 speedup and a slowdown."
            else:
                lines[-1] += " The live interval favors " + ("B3." if upper < 0 else "B1.")
        lines.append("")
    lines += ["The archived replay used fixed model streams. Live episodes use fresh inference and can choose different commands and repairs. "
              "[Follow-up 08 analysis](evidence/followup08-reliability/analysis.json)", "",
              "## Cost and evidence", "",
              f'The pilot and comparative runs share one ledger. It contains {money["reserved_attempts"]:,} reservations '
              f'and {money["settled_attempts"]:,} verified terminal receipts. Published rates put usage between '
              f'${money["lower_cost_nanousd"] / 1e9:.6f} and ${money["upper_cost_nanousd"] / 1e9:.6f}. '
              f'The upper bound includes the maximum charge for each outstanding reservation '
              f'({money["unsettled_attempts"]} outstanding). The target was $40 and the hard ceiling was $60. '
              '[OpenAI model pricing](https://developers.openai.com/api/docs/models/gpt-6.2-sol)', "",
              f'The relays spent {fmt(sum(r["reservation_delay_s"] for r in trials))} aggregate seconds between receiving a native '
              'request and dispatching it upstream. This includes waiting for simultaneous budget reservations to settle. '
              'It contributes to native elapsed time and is excluded from the remote-duration column. Overlapping waits '
              'cannot be subtracted directly from makespan. A retained hold can reduce how many requests run at once '
              'in later trials, so live differences include any imbalance in that delay.', "",
              "Each comparative attempt has a grouped receipt with its load, block, policy, outcome counts, timing distribution, "
              "grades, placement and usage. Raw agent clocks, hooks, requests' configuration and usage receipts, scheduler logs and "
              "official grading artifacts are retained locally under `/var/lib/cse506-followup10/`. "
              "[Trial and cost evidence](evidence/followup10/status.json) · [Paired estimates](evidence/followup10/analysis.json)", "",
              "## Reproduction", "",
              "Run the following from the project root on the prepared laptop. The first command prints the assignments. "
              "The controller uses the existing isolated project credential and resumes from its durable ledger and intents. "
              "It also reconstructs group distributions from private clocks. The last command checks official "
              "grade artifacts and imports the grouped evidence.", "",
              "```sh", "python3 -I scripts/run_live_evaluation.py --plan", "scripts/start_benchmark_docker.sh",
              'pkexec --disable-internal-agent /usr/bin/python3 -I -B "$PWD/scripts/run_live_evaluation.py" --run --uid "$(id -u)"',
              "python3 scripts/report_live_evaluation.py /var/lib/cse506-followup10/status.json \\",
              "  --distributions /var/lib/cse506-followup10/distributions.json --check-local-grades", "```", "",
              "On another machine, `python3 scripts/report_live_evaluation.py docs/evidence/followup10/status.json` "
              "regenerates the report from the published aggregate files offline. On the laptop, the controller's "
              "`--summarize` action can independently rebuild its aggregate distributions without starting agents.", "",
              "The five mixed-roster instances share CPUs 2 and 4. The coordinator and relays use CPUs 0, 6, 8 and 10. "
              "Low contention has zero workers. Moderate contention has four synchronized workers with a 10 ms busy phase per 40 ms. "
              "Each episode has 360 seconds, 48 model requests and 16,384 output tokens per request. Preparation and grading run "
              "outside the native timing interval. [Implementation details](IMPLEMENTATION_DETAILS.md#follow-up-10--live-evaluation)"]
    if grading is not None:
        totals = sum((Counter(v) for k, v in grading.items() if k != "pilot"), Counter())
        lines.extend(["", f'An independent local audit reconciled the comparative grades against saved patch digests '
                      f'and pinned environments. Of these grades, {totals["official_harness_runs"]} came from official '
                      f'harness runs and {totals["empty_patch"]} from empty submissions. The official tests timed out in '
                      f'{totals["official_test_timeouts"]} runs. The number of workspaces regraded after an infrastructure '
                      f'error was {totals["recovered_same_patch"]}. The audit verified identical patch bytes at both attempts. '
                      '[Grade audit](evidence/followup10/grading.json)'])
    return "\n".join(lines) + "\n"


def published_bundle(folder):
    status, analysis, grading, distributions = [json.loads((folder / (name + ".json")).read_text())
                                               for name in ("status", "analysis", "grading", "distributions")]
    validate(status)
    if summarize(status) != analysis:
        raise ValueError("published analysis differs from its trial receipts")
    if status["design"].get("phase") == "high" and distributions.get("status_sha256") != receipt_digest(status):
        raise ValueError("published high-load audit belongs to a different snapshot")
    return status, analysis, grading, distributions


def combined_report(original, extension):
    from report_live_high import render_high
    from run_live_evaluation import BASELINE_SHA256

    status, *_ = original
    checksum = receipt_digest(status)
    if checksum != BASELINE_SHA256 or extension[0]["design"]["original_status_sha256"] != checksum:
        raise ValueError("the high-contention extension references a different baseline")
    title, body = render(*original).split("\n", 1)
    earlier = "\n".join("#" + line if line.startswith("##") else line for line in body.strip().splitlines())
    return f"{title}\n\n{render_high(*extension)}\n\n## Original low- and moderate-contention evaluation\n\n{earlier}\n"


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("status", type=Path)
    p.add_argument("--output", type=Path, default=ROOT / "docs/LIVE_EVALUATION_RESULTS.md")
    p.add_argument("--evidence", type=Path, help="output directory for the selected phase's grouped evidence")
    p.add_argument("--check-local-grades", action="store_true",
                   help="verify pinned local grading artifacts and export grouped grade counts")
    p.add_argument("--distributions", type=Path, help="import the local grouped raw-receipt audit")
    args = p.parse_args()
    status = json.loads(args.status.read_text())
    validate(status)
    high = status["design"].get("phase") == "high"
    if args.evidence is None:
        args.evidence = HIGH_EVIDENCE if high else EVIDENCE
    if args.evidence.resolve() == (EVIDENCE if high else HIGH_EVIDENCE).resolve():
        raise ValueError("the two phases must keep distinct evidence directories")
    analysis = summarize(status)
    args.evidence.mkdir(exist_ok=True, parents=True)
    grade_path = args.evidence / "grading.json"
    grading = None
    if args.check_local_grades:
        grading = check_local_grades(status)
        grade_path.write_text(json.dumps(grading, indent=2) + "\n")
    elif grade_path.is_file():
        grading = json.loads(grade_path.read_text())
    distributions = None
    exported = args.evidence / "distributions.json"
    if args.distributions or exported.is_file():
        distributions = json.loads((args.distributions or exported).read_text())
        count_key = "high_trials_reconstructed" if high else "trials_reconstructed_including_pilot"
        if distributions[count_key] != len(status["attempts"]):
            raise ValueError("raw-receipt audit and public snapshot cover different attempts")
        if high and distributions.get("status_sha256") != receipt_digest(status):
            raise ValueError("high-load audit belongs to a different snapshot")
        if args.distributions:
            exported.write_text(json.dumps(distributions, indent=2) + "\n")
    for name, value in (("status", status), ("analysis", analysis)):
        (args.evidence / (name + ".json")).write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")
    selected = status, analysis, grading, distributions
    if high:
        report = combined_report(published_bundle(EVIDENCE), selected)
    elif (HIGH_EVIDENCE / "distributions.json").is_file():
        report = combined_report(selected, published_bundle(HIGH_EVIDENCE))
    else:
        report = render(*selected)
    args.output.write_text(report)


if __name__ == "__main__":
    main()
