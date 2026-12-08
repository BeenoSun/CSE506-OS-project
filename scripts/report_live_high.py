"""Pressure, reservation delays and paired results for the live high-contention extension."""
from collections import Counter
import json
from math import isclose

from benchmark_budget import _reservation
from benchmark_live_audit import summary


def validate_receipts(status):
    opening = status["design"]["opening_budget"]
    budget_fields = ("reserved_attempts", "settled_attempts", "unsettled_attempts", "lower_cost_nanousd", "upper_cost_nanousd")
    previous = {key: opening[key] for key in budget_fields}
    pressure_fields = {"elapsed_s", "busy_fraction", "waiting_per_cpu", "runqueue_delay_ms", "runnable_per_cpu", "sample_coverage"}
    for trial in status["attempts"]:
        pressure = trial["pressure"]
        if (set(pressure) != {"full", "per_cpu_busy", "windows", "workers", "continuous_workers_verified"}
                or not 0 <= pressure["continuous_workers_verified"] <= pressure["workers"] <= 4
                or not set(pressure["per_cpu_busy"]) <= {"2", "4"}):
            raise ValueError("invalid high-contention pressure receipt")
        for interval in [pressure["full"], *pressure["windows"]]:
            if (set(interval) != pressure_fields or interval["elapsed_s"] < 0 or
                    any(v is not None and (type(v) not in (int, float) or v < 0) for v in interval.values())
                    or (interval["busy_fraction"] or 0) > 1):
                raise ValueError("invalid high-contention pressure interval")
        if pressure["windows"] and not isclose(sum(w["elapsed_s"] for w in pressure["windows"]),
                                               pressure["full"]["elapsed_s"], abs_tol=1e-6):
            raise ValueError("high-contention pressure windows do not cover the trial")
        hold = trial["hold_wait"]
        if (set(hold) != {"affected", "measured", "total_s", "ended_without_dispatch"} or
                not 0 <= hold["ended_without_dispatch"] <= hold["affected"] <= hold["measured"] or hold["total_s"] < 0):
            raise ValueError("invalid outstanding-hold measurements")
        checkpoints = trial["budget_checkpoints"]
        if not checkpoints and trial["issue"]:
            previous = None
            continue
        if (set(checkpoints) != {"before", "after"} or any(set(c) != set(budget_fields) for c in checkpoints.values())
                or previous is not None and previous != checkpoints["before"]):
            raise ValueError("high-contention budget checkpoints do not join")
        before, after = checkpoints["before"], checkpoints["after"]
        if (not 0 <= after["lower_cost_nanousd"] <= after["upper_cost_nanousd"] <= 60_000_000_000 or
                after["reserved_attempts"] != after["settled_attempts"] + after["unsettled_attempts"] or
                after["settled_attempts"] - before["settled_attempts"] < trial["settled"] or
                after["reserved_attempts"] - before["reserved_attempts"] < trial["posts"]):
            raise ValueError("high trial exceeds the cumulative ledger")
        previous = after
    closing = {key: status["budget"][key] for key in budget_fields}
    if previous is not None and previous != closing:
        raise ValueError("high-contention ledger differs from last completed assignment")


def pressure_and_holds(rows, criteria):
    full = [r["pressure"]["full"] for r in rows]
    windows = [w for r in rows for w in r["pressure"]["windows"] if w["busy_fraction"] is not None and w["elapsed_s"] >= 5]
    full_metrics = {k: summary([p[k] for p in full if p[k] is not None]) for k in
                    ("busy_fraction", "waiting_per_cpu", "runqueue_delay_ms", "runnable_per_cpu", "sample_coverage")}
    qualified = sum(p["busy_fraction"] is not None and p["busy_fraction"] >= criteria["busy_fraction"]
                    and p["waiting_per_cpu"] is not None and p["waiting_per_cpu"] >= criteria["mean_waiting_per_cpu"]
                    and p["runqueue_delay_ms"] is not None and p["runqueue_delay_ms"] >= criteria["mean_runqueue_delay_ns"] / 1e6
                    for p in full)
    return dict(full=full_metrics, trials_meeting_frozen_criteria=qualified,
                windows=len(windows), windows_above_busy_threshold=sum(w["busy_fraction"] >= criteria["busy_fraction"] for w in windows),
                window_busy_fraction=summary([w["busy_fraction"] for w in windows]),
                window_seconds=sum(w["elapsed_s"] for w in windows), total_seconds=sum(p["elapsed_s"] for p in full),
                workers_verified=sum(r["pressure"]["continuous_workers_verified"] for r in rows),
                hold_wait={k: sum(r["hold_wait"][k] for r in rows)
                           for k in ("affected", "measured", "total_s", "ended_without_dispatch")})


def render_high(status, analysis, grading, audit):
    from report_live_evaluation import ROOT, contrast, fmt, rate
    rows = status["attempts"]
    cells, contrasts, load = (analysis["high"][k] for k in ("cells", "contrasts", "pressure_and_holds"))
    grades = Counter()
    for row in rows:
        grades.update(row["grades"])
    count = sum(r["agents"] for r in rows)
    graded = sum(grades[k] for k in ("accepted", "unresolved", "empty_patch"))
    span = contrasts["makespan_s"]
    lines = ["## High-contention live evaluation", "",
             f'The high-contention extension recorded **{len(rows)} of 20 trials** and '
             f'**{sum(r["measured"] for r in rows)} of 100 planned native intervals**. '
             f'Codex completed {rate(sum(r["completed"] for r in rows), count)} executions. '
             f'SWE-bench accepted {rate(grades["accepted"], graded)} graded submissions. '
             f'The controller state is `{status["state"]}`.', "",
             f'The mean paired makespan difference for B3 minus EEVDF was **{fmt(span["mean_difference"])} s** '
             f'across {span["pairs"]} blocks.']
    if span["interval95"] is not None:
        lower, upper = span["interval95"]
        finding = ("The interval includes both a speedup and a slowdown." if lower <= 0 <= upper else
                   "The interval favors B3 on this laptop." if upper < 0 else "The interval favors EEVDF on this laptop.")
        lines[-1] += f' The 95% paired bootstrap interval was {fmt(lower)} to {fmt(upper)} s. {finding}'
    lines += ["", "| Scheduler | Trials | Completed / assigned | Accepted / graded | Native timeouts | Individual completion median / p90 (s) | Makespan median / p90 (s) |",
              "|---|---:|---:|---:|---:|---:|---:|"]
    for policy, c in cells.items():
        series = (audit or {}).get("groups", {}).get("high-" + policy, {}).get("distributions", {})
        individual = series.get("individual_completion_s", {})
        denom = sum(c["grades"].get(k, 0) for k in ("accepted", "unresolved", "empty_patch"))
        lines.append(f'| {policy} | {c["trials"]} | {rate(c["completed"], c["assigned"])} | '
                     f'{rate(c["grades"].get("accepted", 0), denom)} | {c["timeouts"]} | '
                     f'{fmt(individual.get("median"))} / {fmt(individual.get("p90"))} | '
                     f'{fmt(c["median_makespan_s"])} / {fmt(c["p90_makespan_s"])} |')
    lines += ["", "| Paired outcome | Blocks | Mean B3 minus B1 [95% interval] |", "|---|---:|---:|"]
    for key, label in (("makespan_s", "Makespan (s)"), ("mean_time_to_exit_s", "Mean time to exit, all five agents (s)"),
                       ("completed_mean_s", "Mean completed-agent time (s)"), ("completion_pp", "Native completion (percentage points)"),
                       ("correctness_pp", "SWE-bench acceptance (percentage points)"),
                       ("reservation_wait_s", "Total admission delay per trial (s)"),
                       ("outstanding_hold_wait_s", "Time waiting after a reservation denial per trial (s)")):
        c = contrasts[key]
        lines.append(f'| {label} | {c["pairs"]} | {contrast(c)} |')
    lines += ["", "B1 uses Linux EEVDF and B3 uses the refined sched_ext policy. Five native Codex agents run "
              "the mixed SWE-bench roster with genuine gpt-6.2-sol inference, medium effort and standard reasoning. "
              "Each scheduler runs first in five of the ten blocks. The intervals resample whole B1/B3 pairs "
              "10,000 times with the original seed 50610. Both arms contribute their observed process lifetimes to "
              "makespan, including failed or timed-out turns. Independent correctness comes from the saved workspace. "
              "[Paired estimates](evidence/followup10-high/analysis.json)", "",
              "### CPU contention", "",
              "| Scheduler | Full-trial CPU busy, min / median (%) | Five-second windows ≥90% busy | Median waiting threads per CPU | Median runqueue delay (ms) | Median sampled runnable threads per CPU | Trials meeting all frozen pressure criteria | Verified continuous workers |",
              "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for policy, info in load.items():
        f = info["full"]
        busy = [fmt(100 * f["busy_fraction"][k]) if k in f["busy_fraction"] else "—" for k in ("min", "median")]
        lines.append(f'| {policy} | {" / ".join(busy)} | {info["windows_above_busy_threshold"]} / {info["windows"]} | '
                     f'{fmt(f["waiting_per_cpu"].get("median"))} | {fmt(f["runqueue_delay_ms"].get("median"))} | '
                     f'{fmt(f["runnable_per_cpu"].get("median"))} | {info["trials_meeting_frozen_criteria"]} / {cells[policy]["trials"]} | '
                     f'{info["workers_verified"]} / {4 * cells[policy]["trials"]} |')
    counted_seconds = sum(info["window_seconds"] for info in load.values())
    observed_seconds = sum(info["total_seconds"] for info in load.values())
    if counted_seconds and observed_seconds:
        minimum = min(info["window_busy_fraction"]["min"] for info in load.values() if info["windows"])
        lines += ["", f'The counted windows covered {100*counted_seconds/observed_seconds:.1f}% of the observed native '
                  f'time. The lowest utilization in a counted window was {100*minimum:.2f}%.']
    lines += ["", "Four continuously runnable workers shared CPUs 2 and 4 with the five agents. "
              "The common observer read per-CPU busy ticks and Linux scheduler counters on a service CPU. "
              "The window counts use intervals lasting at least five seconds. Each trial receipt also includes its final "
              "partial interval. Full-trial verification uses the frozen thresholds of 90% busy, one waiting thread per CPU "
              "and 1 ms mean runqueue delay. The sampled runnable count covers registered workload trees. "
              "[Pressure windows and worker checks](evidence/followup10-high/status.json)", "",
              "### Inference, tool use and budget", "",
              "| Scheduler | Requests / settled | Input / output tokens | Tool calls | Tool CPU (s) / meters | Remote time (s) | Admission delay (s) | Requests delayed by a hold / measured | Hold wait (s) |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for policy, c in cells.items():
        wait = load[policy]["hold_wait"]
        lines.append(f'| {policy} | {c["posts"]:,} / {c["settled"]:,} | {c["input_tokens"]:,} / {c["output_tokens"]:,} | '
                     f'{c["tool_calls"]:,} | {fmt(c["tool_cpu_s"])} / {c["tool_cpu_available"]} | {fmt(c["remote_total_s"])} | '
                     f'{fmt(c["reservation_delay_s"])} | {wait["affected"]} / {wait["measured"]} | {fmt(wait["total_s"])} |')
    money, opening = status["budget"], status["design"]["opening_budget"]
    if audit is not None:
        lines += ["", "| Scheduler | Peak in-flight requests per trial, min / max | Wait after a hold denial, median / p90 (s) | Remote duration, median / p90 (s) |",
                  "|---|---:|---:|---:|"]
        for policy in cells:
            series = audit["groups"].get("high-" + policy, {}).get("distributions", {})
            peak = series.get("peak_inflight_requests", {})
            blocked = series.get("blocked_hold_wait_s", {})
            remote = series.get("remote_response_s", {})
            lines.append(f'| {policy} | {peak.get("min", "—")} / {peak.get("max", "—")} | '
                         f'{fmt(blocked.get("median"))} / {fmt(blocked.get("p90"))} | '
                         f'{fmt(remote.get("median"))} / {fmt(remote.get("p90"))} |')
    new_cost = (money["lower_cost_nanousd"] - opening["lower_cost_nanousd"]) / 1e9
    lines += ["", f'The extension added ${new_cost:.6f} in settled usage. Cumulative settled usage was '
              f'${money["lower_cost_nanousd"]/1e9:.6f}. The conservative cumulative upper bound was '
              f'**${money["upper_cost_nanousd"]/1e9:.6f}**, including {money["unsettled_attempts"]} outstanding '
              f'reservation{"s" if money["unsettled_attempts"] != 1 else ""}. The opening balance had '
              f'${opening["lower_cost_nanousd"]/1e9:.6f} settled and '
              f'${opening["upper_cost_nanousd"]/1e9:.6f} including holds. The shared target was $40 and the ceiling was $60.', "",
              "Admission delay covers arrival through dispatch. Hold wait starts when a reservation is first refused for "
              "outstanding exposure and ends at admission or terminal refusal. It also includes intervening retries of the "
              "ledger lock. These per-request times overlap across clients and contribute to elapsed native time. "
              "The prior run recorded total admission delay. The extension additionally measured the hold-specific interval "
              "and sampled CPU counters every five seconds on both policies. The later collection period and inherited "
              "reservation can affect remote latency and usable API concurrency.", ""]
    capacity = Counter()
    capacity_by_block = {}
    reservation = _reservation(status["design"]["max_output_tokens"])
    for r in rows:
        before = r["budget_checkpoints"].get("before")
        if before is not None:
            slots = min(r["agents"], (money["authorized_max_nanousd"] - before["upper_cost_nanousd"]) // reservation)
            capacity[slots] += 1
            capacity_by_block.setdefault(r["block"], []).append(slots)
    if capacity:
        details = ", ".join(f'{slots} slots in {n} trials' for slots, n in sorted(capacity.items()))
        complete = [slots for slots in capacity_by_block.values() if len(slots) == 2]
        different = sum(slots[0] != slots[1] for slots in complete)
        lines += [f'The ledger balance at trial entry determined how many of the five agents could reserve the '
                  f'maximum request cost simultaneously ({details}). Each reservation held up to '
                  f'${reservation/1e9:.5f} pending terminal usage. The two arms began with different capacity in '
                  f'{different} of {len(complete)} complete paired blocks.', ""]
    if audit is not None:
        exposure = audit["ordered_ledger"]
        lines += [f'Reconstructing the ledger after each reservation and settlement put peak high-phase exposure '
                  f'at ${exposure["high_peak_upper_nanousd"]/1e9:.6f}, including up to '
                  f'{exposure["high_peak_simultaneous_holds"]} simultaneous holds. Across both phases the highest '
                  f'exposure was ${exposure["campaign_peak_upper_nanousd"]/1e9:.6f}. Settled usage releases each '
                  'unused reservation amount.', ""]
    failures = Counter()
    for r in rows:
        failures.update(r["client_failures"])
    relay = sum((Counter(r["relay_failures"]) for r in rows), Counter())
    infrastructure = Counter(r["issue"] for r in rows if r["issue"])
    models = ", ".join(sorted({model for r in rows for model in r["returned_models"]})) or "unavailable"
    def events(counts):
        return ", ".join(f'{k} ({v})' for k, v in sorted(counts.items())) or "none"
    lines += [f'Grading outcomes were {events(grades)}. Client diagnostics were {events(failures)}. '
              f'Relay diagnostics were {events(relay)}. Trial infrastructure issues were {events(infrastructure)}. '
              f'The returned model identifiers were {models}. Of {sum(r["settled"] for r in rows):,} settled responses, '
              f'{sum(r["exact_settings_receipts"] for r in rows):,} confirmed medium effort, standard reasoning and '
              'the default service tier. [Trial and cost receipts](evidence/followup10-high/status.json)']
    baseline = [r for r in rows if r["policy"] == "B1"]
    custom = [r for r in rows if r["policy"] == "B3"]
    signals = sum(all((r[k] or 0) > 0 for k in ("tcp_candidates", "exit_candidates", "admissions")) for r in custom)
    lines += ["", f'Placement checks passed in {sum(r["enrollment_verified"] for r in rows)} of {len(rows)} trials. '
              f'B1 disabled design-specific hooks in {sum(r["design_hooks"] is False for r in baseline)} of {len(baseline)} trials. '
              f'B3 observed both natural readiness classes and admitted work in {signals} of {len(custom)} trials. '
              f'TCP and helper-exit candidates totaled {cells["B3"]["tcp_candidates"]:,} and {cells["B3"]["exit_candidates"]:,}, '
              f'with {cells["B3"]["admissions"]:,} policy admissions.']
    if audit is not None:
        lines += ["", f'The local audit reconstructed {audit["high_trials_reconstructed"]} trials and checked '
                  f'{audit["clean_pinned_checkouts"]} clean base checkouts. Per-request accounting '
                  + ("reconciled" if audit["ledger_reconciled_including_holds"] else "differed from the cumulative ledger")
                  + " after including the opening balance and outstanding holds. "
                  "[Timing, ledger and placement audit](evidence/followup10-high/distributions.json)"]
    if grading is not None:
        counts = sum((Counter(g) for g in grading.values()), Counter())
        lines += ["", f'The independent patch audit reconciled {counts["official_harness_runs"]} official harness runs. '
                  f'Empty submissions accounted for {counts["empty_patch"]} grades. The official tests timed out in '
                  f'{counts["official_test_timeouts"]} cases. The audit recorded {counts["failed_grader_attempts"]} failed '
                  f'grader attempts and verified {counts["recovered_same_patch"]} same-patch recoveries. '
                  '[Grade audit](evidence/followup10-high/grading.json)']
    replay = json.loads((ROOT / "docs/evidence/followup09/end-to-end-aggregate.json").read_text())
    previous = {c["policy"]: c for c in replay["high_cells"] if c["composition"] == "mixed"}
    replay_delta = previous["B3"]["median_makespan_s"] - previous["B1"]["median_makespan_s"]
    agreement = ""
    if all(cells[p]["median_makespan_s"] is not None for p in ("B1", "B3")):
        live_delta = cells["B3"]["median_makespan_s"] - cells["B1"]["median_makespan_s"]
        if replay_delta * live_delta > 0:
            faster = "EEVDF" if live_delta > 0 else "B3"
            agreement = f'Both median comparisons favor {faster} for this roster. '
        elif replay_delta * live_delta < 0:
            agreement = 'The two experiments favor different schedulers on median makespan. '
    lines += ["", "### Comparison with high-contention replay", "",
              f'In the fixed-trajectory Follow-up 09 experiment, median mixed-roster makespan was '
              f'{fmt(previous["B1"]["median_makespan_s"])} s for EEVDF and {fmt(previous["B3"]["median_makespan_s"])} s for B3 '
              f'({previous["B1"]["passed"]} verified trials per policy). Live medians were '
              f'{fmt(cells["B1"]["median_makespan_s"])} and {fmt(cells["B3"]["median_makespan_s"])} s. {agreement}'
              'Live Codex selected its tools adaptively, remote requests incurred real latency, and the cumulative '
              'budget affected admission. The paired live estimate above uses only high-contention live blocks. '
              '[Controlled replay results](END_TO_END_RESULTS.md)', "",
              "### Reproduction", "",
              "From the project root, regenerate both phases offline with "
              "`python3 scripts/report_live_evaluation.py docs/evidence/followup10-high/status.json`. "
              "On the prepared laptop, the following commands run or resume the high-contention assignment and check "
              "its official grading artifacts. Previously measured assignments retain their original receipts.", "",
              "```sh", "python3 -I scripts/run_live_evaluation.py --plan --high", "scripts/start_benchmark_docker.sh",
              'pkexec --disable-internal-agent /usr/bin/python3 -I -B "$PWD/scripts/run_live_evaluation.py" --run --high --uid "$(id -u)"',
              "python3 scripts/report_live_evaluation.py /var/lib/cse506-followup10/high/status.json \\",
              "  --distributions /var/lib/cse506-followup10/high/distributions.json --check-local-grades", "```"]
    return "\n".join(lines)
