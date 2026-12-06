#!/usr/bin/env python3
"""Render the Follow-up 07 characterization from public screening receipts."""
import argparse
from collections import Counter
from decimal import Decimal
from fractions import Fraction
import json
from pathlib import Path
import re
from statistics import median

from benchmark_concurrent_replay import matches_frozen_pool
from benchmark_protocol import (NATIVE_PROFILE, PROFILES, STABLE_HOME_PROFILE, STABLE_NATIVE_HOME_LAYOUT,
                                previous_profiles, report_scopes, workflow_profile)
from benchmark_recording_inventory import recording_inventory_lines
from benchmark_reserve import HASHES, INITIAL, RESERVE, digest, draw, encoded
from select_benchmark_trajectories import REPLAY, SCREENING, TARGET, rank_candidates


DOCS = Path(__file__).resolve().parents[1] / "docs"
BEGIN = "<!-- BEGIN measured benchmark results -->"
END = "<!-- END measured benchmark results -->"
CATEGORIES = (("tool_intensive", "Tool-intensive"), ("transition_intensive", "Transition-intensive"))


def number(measure, digits=3):
    if measure is None:
        return "—"
    ratio = Fraction(measure)
    formatted = f"{Decimal(ratio.numerator) / Decimal(ratio.denominator):.{digits}f}"
    if ratio > 0 and not Decimal(formatted):
        return f"<{Decimal(1).scaleb(-digits):f}"
    return formatted


def money(nanousd):
    return f"${Decimal(nanousd) / 10**9:.9f}".rstrip("0").rstrip(".") if nanousd else "$0"


def budget_lines(budget):
    if budget is None:
        return ["The round ledger was unavailable for this export. The direct probe receipt is reported separately above."]
    fields = ("capability_probe_attempts", "capability_probe_cost_nanousd", "total_provider_attempts",
              "reserved_attempts", "settled_attempts", "unsettled_attempts", "lower_cost_nanousd", "upper_cost_nanousd")
    if any(type(budget.get(key)) is not int or budget[key] < 0 for key in fields):
        raise ValueError("invalid public budget counters")
    probe, known_probe_cost, total, reserved, settled, unsettled, low, high = (budget[key] for key in fields)
    if (probe != 1 or known_probe_cost != 70_000 or total != probe + reserved
            or settled + unsettled != reserved or not known_probe_cost <= low <= high):
        raise ValueError("inconsistent public budget counters")
    cost = money(low) if low == high else f"{money(low)} to {money(high)}"
    return [f"The round ledger includes {probe} direct probe and {reserved} native request reservations. "
            f"Terminal usage receipts cover {settled} native reservations. Unsettled reservations total {unsettled}. "
            f"The combined cost at published rates is {cost}, including the {money(known_probe_cost)} probe once."
            + (" The upper bound retains the full reservation for each missing receipt." if unsettled else "")]


def ranked_rows(inventory, statuses):
    draws = inventory["candidates"]
    if [row["position"] for row in draws] != list(range(1, len(draws) + 1)):
        raise ValueError("candidate inventory order is inconsistent")
    ids = [row["instance_id"] for row in draws]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate instance in candidate inventory")
    if not isinstance(statuses, list):
        raise ValueError("expected a public status array")
    received = {}
    for row in statuses:
        instance = row["instance_id"]
        if instance not in ids or instance in received:
            raise ValueError("duplicate or unknown instance in status receipts")
        received[instance] = row
    full = [received.get(i, {"instance_id": i, "screening": "pending"}) for i in ids]
    ranking = rank_candidates(full)
    return ids, received, ranking


def counts_text(counts, keys):
    return ", ".join(f"{counts[key]} {key}" for key in keys)


def result_label(row, key):
    label = row[key]
    reason = row.get("reason" if key == "screening" else "replay_reason")
    return f"{label} (`{reason}`)" if reason else label


def counter(row, field):
    value = row.get(field)
    if value is None:
        return "—"
    if type(value) is not int or value < 0:
        raise ValueError("invalid public trial counter")
    return str(value)


def trial_table(ids, batches):
    lines = ["", "### Trial receipts", "",
             "Each row reports one attempt. A replay-only retry can reuse an earlier recording. "
             "The round total comes from the shared ledger. Token columns cover only settled recording "
             "receipts. A dash marks unavailable data.", "",
             "| Batch | Instance | Screening | Replay | Agent seconds | Provider POSTs | "
             "Settled receipts | Input tokens | Output tokens | Tool calls | Official patch grade |",
             "| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |"]
    for label, current, rows in batches:
        for instance in ids:
            if instance not in current:
                continue
            receipt, row = current[instance], rows[instance]
            usage = receipt.get("recorded_usage", {})
            offline = receipt.get("attempt_scope") == "offline_replay"
            attempt_label = label + " (offline replay)" if offline else label
            if offline:
                transport = receipt.get("replay_transport", {})
                posts = transport.get("outbound_post_attempts")
                if posts is not None and (type(posts) is not int or posts != 0):
                    raise ValueError("offline replay reported an upstream request")
                usage = {"outbound_post_attempts": posts}
            elapsed = receipt.get("execution_elapsed_ns", row.get("wall_ns"))
            wall = number(Fraction(elapsed, 10**9)) if type(elapsed) is int and elapsed >= 0 else "—"
            replay = result_label(row, "replay") if row["screening"] == "accepted" else "—"
            counts = " | ".join(counter(usage, field) for field in
                                ("outbound_post_attempts", "settled_receipts", "input_tokens", "output_tokens"))
            grade = receipt.get("independent_replay_grade" if offline else "independent_grade")
            if grade not in ("accepted", "unresolved", "empty_patch"):
                grade = "accepted" if row["screening"] == "accepted" and not offline else "—"
            for prefix in ("", "replay_"):
                if receipt.get(prefix + "grade_reason") == "official_test_timeout":
                    limit = receipt.get(prefix + "grade_timeout_seconds")
                    if type(limit) is not int or limit < 1:
                        raise ValueError("missing official grader timeout")
                    subject = "replay suite" if prefix else "recording suite"
                    grade += f" ({subject} timed out at {limit} s)"
            lines.append(f"| {attempt_label} | `{instance}` | {result_label(row, 'screening')} | {replay} | {wall} | "
                         f"{counts} | {counter(receipt, 'tool_calls')} | {grade} |")
    return lines


def native_cpu_table(ids, current):
    rows = []
    for instance in ids:
        row = current.get(instance, {})
        if row.get("method") != "native_tree_phase_cpu_v1":
            continue
        fields = ("shell_actions", "patch_actions", "measured_actions", "shell_cpu_ns", "patch_cpu_ns",
                  "cpu_resolution_ns", "tool_cpu_ns", "tool_calls")
        if any(type(row.get(k)) is not int or row[k] < 0 for k in fields):
            raise ValueError("invalid measured native CPU fields")
        if (row["shell_actions"] + row["patch_actions"] != row["measured_actions"] or
                row["measured_actions"] != row["tool_calls"] or row["cpu_resolution_ns"] == 0 or
                row["tool_cpu_ns"] != row["shell_cpu_ns"] + row["patch_cpu_ns"]):
            raise ValueError("inconsistent measured native CPU coverage")
        ns = 1_000_000_000
        rows.append(f"| `{instance}` | {row['shell_actions']} | {row['patch_actions']} | "
                    f"{number(Fraction(row['shell_cpu_ns'], ns), 6)} | {number(Fraction(row['patch_cpu_ns'], ns), 6)} | "
                    f"{number(Fraction(row['cpu_resolution_ns'], 1_000_000))} |")
    if not rows:
        return []
    return ["", "### Native CPU coverage", "",
            "Every completed local action in these rows had a measured phase. The two CPU columns use the same "
            "process-tree estimator. The last column is the resolution of waited-child CPU accounting.", "",
            "| Instance | Measured shell actions | Measured patch actions | Shell CPU (s) | Patch CPU (s) | Tick (ms) |",
            "| --- | ---: | ---: | ---: | ---: | ---: |", *rows]


def add_history_row(ids, batch, row):
    instance = row["instance_id"]
    if (instance not in ids or instance in batch or row["screening"] not in SCREENING
            or row.get("replay", "pending") not in REPLAY):
        raise ValueError("invalid or repeated historical attempt")
    for key in ("reason", "replay_reason"):
        if key in row and (not isinstance(row[key], str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", row[key])):
            raise ValueError("invalid historical reason code")
    batch[instance] = {**row, "replay": row.get("replay", "pending")}


def earlier_profiles(ids, attempts, active_profile):
    """Historical protocol rows deliberately omit ranking metrics."""
    order = previous_profiles(active_profile)
    grouped = {}
    for row in attempts:
        attempt = row["attempt"]
        profile = row["protocol_profile"]
        if profile not in order or type(attempt) is not int or attempt < 1:
            raise ValueError("invalid historical protocol attempt")
        batch = grouped.setdefault((order.index(profile), attempt), {})
        add_history_row(ids, batch, row)
    return [(f"`{order[index]}` {n}", batch, batch)
            for (index, n), batch in sorted(grouped.items())]


def reserve_lines(inventory, snapshot):
    admissions = snapshot.get("reserve_admissions", [])
    size = len(inventory["candidates"])
    if not admissions and size <= 30:
        return []
    evidence = DOCS / "evidence"
    if size not in (40, 50) or not admissions or inventory != draw(evidence, size):
        raise ValueError("reserve draw or admission missing")
    lines = ["### Reserve admission", "",
             "| Prior draw | Expanded draw | Prior median C | Prior tool-intensive shortfall | Prior transition-intensive shortfall |",
             "| ---: | ---: | ---: | ---: | ---: |"]
    prior = 30
    for receipt in admissions:
        through = receipt["through_count"]
        shortfall = receipt["prior_shortfall"]
        values = [shortfall[k] for k in ("tool_intensive", "transition_intensive")]
        median = receipt["prior_median_C"]
        if (type(through) is not int or not prior < through <= size or through not in (40, 50)
                or receipt["from_count"] != prior or receipt["schema"] != 1
                or receipt["protocol_profile"] != snapshot.get("protocol_profile")
                or receipt["workflow_profile"] != NATIVE_PROFILE
                or receipt["initial_inventory_sha256"] != HASHES[INITIAL] or receipt["reserve_draw_sha256"] != HASHES[RESERVE]
                or receipt["prior_inventory_sha256"] != digest(encoded(draw(evidence, prior)))
                or receipt["inventory_sha256"] != digest(encoded(draw(evidence, through)))
                or any(type(v) is not int or not 0 <= v <= TARGET for v in values) or not any(values)
                or not isinstance(median, str) or Fraction(median) < 0):
            raise ValueError("inconsistent reserve admission receipt")
        lines.append(f"| {prior} | {through} | {number(median, 6)} | {values[0]} | {values[1]} |")
        prior = through
    if prior != size:
        raise ValueError("admissions do not reach the active draw")
    return lines + [""]


def render_snapshot(inventory, snapshot):
    """Read the exact screened aggregate emitted by PhaseRunner.publish."""
    candidates = snapshot["candidates"]
    ids = [row["instance_id"] for row in inventory["candidates"]]
    if not isinstance(candidates, list) or [row["instance_id"] for row in candidates] != ids:
        raise ValueError("snapshot and inventory have different candidate identities or order")
    active, prior = [], []
    for row in candidates:
        # status_report synthesizes precisely this row for a task that has never run.
        if row != {"instance_id": row["instance_id"], "screening": "pending", "replay": "pending"}:
            active.append(row)
        for position, entry in enumerate(row.get("previous_attempts", [])):
            if entry["instance_id"] != row["instance_id"]:
                raise ValueError("prior attempt belongs to a different instance")
            if position == len(prior):
                prior.append([])
            prior[position].append(entry)
    profile = snapshot.get("protocol_profile")
    additional_batches = []
    if profile is not None:
        if profile not in PROFILES or any(snapshot.get(k) != v for k, v in report_scopes(profile).items()):
            raise ValueError("invalid accounting or characterization scope")
        wire = workflow_profile(profile)
        if any(row.get("workflow_profile", wire) != wire for row in active):
            raise ValueError("candidate execution belongs to a different protocol")
        if profile == STABLE_HOME_PROFILE and any(
                row.get("native_home_layout") != STABLE_NATIVE_HOME_LAYOUT
                for row in active if row.get("method") == "native_tree_phase_cpu_v1"):
            raise ValueError("measurement belongs to a different home layout")
        if previous_profiles(profile) or "previous_profile_attempts" in snapshot:
            additional_batches = earlier_profiles(ids, snapshot["previous_profile_attempts"], profile)
    elif "previous_profile_attempts" in snapshot:
        raise ValueError("missing current protocol identity")
    results = render_results(inventory, active, budget=snapshot.get("budget"), previous=prior,
                             concurrent=snapshot.get("concurrent"), profile=profile, historical=additional_batches)
    return "\n".join([*reserve_lines(inventory, snapshot), results])


def concurrent_lines(concurrent, ranking, profile):
    if concurrent is None:
        return ["Concurrent native replay and its kernel wake counts have no verified receipt in this export."]
    agents = concurrent["agents"]
    winners = set(ranking["tool_intensive"] + ranking["transition_intensive"])
    pair = {agent["instance_id"] for agent in agents}
    partial = (profile == NATIVE_PROFILE and concurrent.get("ok") is False
               and concurrent.get("reason") == "missing_readiness_signal")
    if (ranking["status"] != "frozen" or (concurrent.get("ok") is not True and not partial)
            or type(concurrent["lost_events"]) is not int or concurrent["lost_events"] != 0
            or len(agents) != 2 or len(pair) != 2 or not pair <= winners):
        raise ValueError("concurrent receipt does not match two selected validated recordings")
    durations = []
    for key in ("concurrent_task_overlap_ns", "concurrent_stream_span_overlap_ns"):
        value = concurrent[key]
        if type(value) is not int or value <= 0:
            raise ValueError("invalid concurrent overlap")
        durations.append(number(Fraction(value, 10**9)))
    if concurrent["concurrent_stream_span_overlap_ns"] > concurrent["concurrent_task_overlap_ns"]:
        raise ValueError("stream overlap exceeds the task overlap")
    lines = [f"The EEVDF observer measured {durations[0]} s of task overlap and {durations[1]} s of "
             "overlap between stream spans. It reported zero lost events.", ""]
    fields = ["tcp_readable_wakes", "post_tool_wakes", "tcp_readable_wakes_during_overlap",
              "post_tool_wakes_during_overlap"]
    labels = ["TCP-readable wakes", "Post-tool wakes", "TCP during overlap", "Post-tool during overlap"]
    if profile == NATIVE_PROFILE:
        fields += ["post_tool_opportunities", "post_tool_helper_windows", "native_patch_actions"]
        labels += ["Post-tool opportunities", "Observed helper windows", "Native patches"]
    lines += ["| Concurrent instance | " + " | ".join(labels) + " |", "| --- |" + " ---: |" * len(fields)]
    missing_signal = False
    for agent in agents:
        if any(type(agent.get(k)) is not int or agent[k] < 0 for k in fields):
            raise ValueError("invalid concurrent wake or opportunity count")
        if any(agent[k + "_during_overlap"] > agent[k] for k in fields[:2]):
            raise ValueError("overlap wake count exceeds the whole-task count")
        if profile == NATIVE_PROFILE and agent["post_tool_helper_windows"] > agent["post_tool_opportunities"]:
            raise ValueError("more post-tool helper windows than opportunities")
        missing_signal |= any(agent[k] == 0 for k in fields[:2])
        lines.append(f"| `{agent['instance_id']}` | " + " | ".join(str(agent[k]) for k in fields) + " |")
    if missing_signal != partial:
        raise ValueError("classifier result differs from observed wake counts")
    if partial:
        lines += ["", "At least one replay lacked a classified TCP-readable or post-tool wake. "
                  "The observation therefore leaves the two-classifier demonstration incomplete."]
    return lines


def render_results(inventory, statuses, *, budget=None, previous=(), concurrent=None, profile=None, historical=()):
    wire = workflow_profile(profile) if profile is not None else None
    ids, current, ranking = ranked_rows(inventory, statuses)
    if concurrent is not None and "selected_recordings" in concurrent and not matches_frozen_pool(
            concurrent, ranking, statuses):
        raise ValueError("concurrent proof belongs to a different frozen pool")
    rows = {row["instance_id"]: row for row in ranking["candidates"]}
    counts = Counter(row["screening"] for row in rows.values())
    replay = Counter(row["replay"] for row in rows.values() if row["screening"] == "accepted")
    receipt_count = len(current)
    verb = "has" if receipt_count == 1 else "have"
    lines = [
        f"Of {len(ids)} sampled instances, {receipt_count} {verb} a screening status receipt. "
        f"Screening outcomes are {counts_text(counts, ('accepted', 'rejected', 'failed', 'skipped', 'pending'))}.",
        "",
        "| Draw | SWE-bench Lite instance | Screening | Replay | C | F |",
        "| ---: | --- | --- | --- | ---: | ---: |",
    ]
    if profile is not None:
        lines[:0] = [f"The current characterization uses `{profile}`. The candidate table and distributions "
                     "use only this profile. Trial receipts below include earlier protocols, and the shared "
                     "round ledger covers all requests, including the direct probe.", ""]
    for index, instance in enumerate(ids, 1):
        row = rows[instance]
        screening = result_label(row, "screening") if instance in current else "Awaiting screening"
        if row["screening"] == "pending":
            stage = current.get(instance, {}).get("stage")
            screening = {"recording": "Recording", "recorded": "Awaiting grade"}.get(stage, screening)
        replay_status = result_label(row, "replay") if row["screening"] == "accepted" else "—"
        lines.append(f"| {index} | `{instance}` | {screening} | {replay_status} | "
                     f"{number(row['C'], 6 if wire == NATIVE_PROFILE else 3)} | {number(row['F'])} |")

    eligible = ranking["eligible_count"]
    subject = "1 recording meets" if eligible == 1 else f"{eligible} recordings meet"
    lines += ["", "### Selection and validation", "",
              f"Pool status is **{ranking['status']}**. {subject} both the "
              f"independent grade and workflow requirements. Replay outcomes are "
              f"{counts_text(replay, ('passed', 'failed', 'pending'))}."]
    for metric, distribution in ranking["distributions"].items():
        if distribution:
            digits = 6 if metric == "C" and wire == NATIVE_PROFILE else 3
            if eligible == 1:
                lines.append(f"The single accepted recording has {metric} = {number(distribution['median'], digits)}.")
            else:
                lines.append(f"{metric} among accepted recordings ranges from {number(distribution['min'], digits)} to "
                             f"{number(distribution['max'], digits)}, with median {number(distribution['median'], digits)}.")
        else:
            lines.append(f"{metric} has no eligible observations.")
    lines += ["", "| Category | Ranked trajectories | Shortfall against five |", "| --- | --- | ---: |"]
    for category, label in CATEGORIES:
        selected = ", ".join(f"`{item}`" for item in ranking[category]) or "—"
        lines.append(f"| {label} | {selected} | {ranking['shortfall'][category]} |")
    if ranking["status"] == "frozen":
        lines += ["", "| Category | Selected | Median C (% of agent wall time) | C range (%) | "
                  "Median F (transitions/min) | F range (transitions/min) |", "| --- | ---: | ---: | ---: | ---: | ---: |"]
        for category, label in CATEGORIES:
            instances = ranking[category]
            cells = [label, str(len(instances))]
            for metric, scale in (("C", 100), ("F", 1)):
                values = [Fraction(rows[item][metric]) * scale for item in instances]
                if values:
                    cells.extend([number(median(values)), f"{number(min(values))} – {number(max(values))}"])
                else:
                    cells.extend(["—", "—"])
            lines.append("| " + " | ".join(cells) + " |")
    lines.append("")
    lines.extend(concurrent_lines(concurrent, ranking, wire))
    if wire == NATIVE_PROFILE:
        lines.extend(native_cpu_table(ids, current))
    lines.extend(recording_inventory_lines(statuses, profile))
    lines += ["", *budget_lines(budget)]

    if current or previous or historical:
        batches = list(historical)
        for number_, earlier in enumerate(previous, 1):
            batch = {}
            for row in earlier:
                add_history_row(ids, batch, row)
            batches.append((f"Earlier {number_}", batch, batch))
        batches.append(("Current", current, rows))
        lines.extend(trial_table(ids, batches))
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("snapshot", nargs="?", type=Path, help="screened cohort status JSON")
    source.add_argument("--snapshot", dest="snapshot_file", type=Path, help="screened cohort status JSON")
    parser.add_argument("--inventory", type=Path, help="candidate manifest (defaults to the committed active draw)")
    parser.add_argument("--update", type=Path, help="replace only the marked results section in an existing report")
    args = parser.parse_args()
    def read(path):
        return json.loads(path.read_text(encoding="utf-8"))
    try:
        snapshot = read(args.snapshot_file or args.snapshot)
        inventory = read(args.inventory) if args.inventory else draw(DOCS / "evidence", len(snapshot["candidates"]))
        rendered = render_snapshot(inventory, snapshot)
        if args.update:
            original = args.update.read_text(encoding="utf-8")
            if original.count(BEGIN) != 1 or original.count(END) != 1:
                raise ValueError("missing or duplicate report markers")
            prefix, remainder = original.split(BEGIN)
            _, suffix = remainder.split(END)
            args.update.write_text(f"{prefix}{BEGIN}\n\n{rendered}\n\n{END}{suffix}", encoding="utf-8")
        else:
            print(rendered)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"cannot render screened results: {exc}\n")


if __name__ == "__main__":
    main()
