#!/usr/bin/env python3
"""Render the Follow-up 07 characterization from public screening receipts."""
import argparse
from collections import Counter
from decimal import Decimal
from fractions import Fraction
import json
from pathlib import Path
import re

from benchmark_protocol import CURRENT_PROFILE, LEGACY_PROFILE, PROFILES, report_scopes
from benchmark_recording_inventory import recording_inventory_lines
from select_benchmark_trajectories import REPLAY, SCREENING, rank_candidates


DOCS = Path(__file__).resolve().parents[1] / "docs"
BEGIN = "<!-- BEGIN measured benchmark results -->"
END = "<!-- END measured benchmark results -->"


def number(measure):
    if measure is None:
        return "—"
    ratio = Fraction(measure)
    formatted = f"{Decimal(ratio.numerator) / Decimal(ratio.denominator):.3f}"
    return "<0.001" if ratio > 0 and formatted == "0.000" else formatted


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
            f"{settled} native reservations have terminal usage receipts and {unsettled} remain unsettled. "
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
            elapsed = receipt.get("execution_elapsed_ns", row.get("wall_ns"))
            wall = number(Fraction(elapsed, 10**9)) if type(elapsed) is int and elapsed >= 0 else "—"
            replay = result_label(row, "replay") if row["screening"] == "accepted" else "—"
            counts = " | ".join(counter(usage, field) for field in
                                ("outbound_post_attempts", "settled_receipts", "input_tokens", "output_tokens"))
            grade = receipt.get("independent_grade")
            if grade not in ("accepted", "unresolved", "empty_patch"):
                grade = "accepted" if row["screening"] == "accepted" else "—"
            lines.append(f"| {label} | `{instance}` | {result_label(row, 'screening')} | {replay} | {wall} | "
                         f"{counts} | {counter(receipt, 'tool_calls')} | {grade} |")
    return lines


def earlier_profiles(ids, attempts):
    """Historical protocol rows deliberately omit ranking metrics."""
    grouped = {}
    for row in attempts:
        instance, attempt = row["instance_id"], row["attempt"]
        if (instance not in ids or row["protocol_profile"] != LEGACY_PROFILE or
                type(attempt) is not int or attempt < 1 or row["screening"] not in SCREENING or
                row.get("replay", "pending") not in REPLAY):
            raise ValueError("invalid historical protocol attempt")
        for key in ("reason", "replay_reason"):
            if key in row and (not isinstance(row[key], str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", row[key])):
                raise ValueError("invalid historical reason code")
        batch = grouped.setdefault(attempt, {})
        if instance in batch:
            raise ValueError("repeated historical protocol attempt")
        batch[instance] = {**row, "replay": row.get("replay", "pending")}
    return [(f"`{LEGACY_PROFILE}` {n}", batch, batch) for n, batch in sorted(grouped.items())]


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
        if profile == CURRENT_PROFILE:
            additional_batches = earlier_profiles(ids, snapshot["previous_profile_attempts"])
    elif "previous_profile_attempts" in snapshot:
        raise ValueError("missing current protocol identity")
    return render_results(inventory, active, budget=snapshot.get("budget"), previous=prior,
                          concurrent=snapshot.get("concurrent"), profile=profile, historical=additional_batches)


def render_results(inventory, statuses, *, budget=None, previous=(), concurrent=None, profile=None, historical=()):
    ids, current, ranking = ranked_rows(inventory, statuses)
    rows = {row["instance_id"]: row for row in ranking["candidates"]}
    counts = Counter(row["screening"] for row in rows.values())
    replay = Counter(row["replay"] for row in rows.values() if row["screening"] == "accepted")
    lines = [
        f"Of {len(ids)} sampled instances, {len(current)} have a screening status receipt. "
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
                     f"{number(row['C'])} | {number(row['F'])} |")

    lines += ["", "### Selection and validation", "",
              f"Pool status is **{ranking['status']}**. {ranking['eligible_count']} recordings meet both the "
              f"independent grade and workflow requirements. Their replay outcomes are "
              f"{counts_text(replay, ('passed', 'failed', 'pending'))}."]
    for metric, distribution in ranking["distributions"].items():
        if distribution:
            lines.append(f"{metric} among accepted recordings ranges from {number(distribution['min'])} to "
                         f"{number(distribution['max'])}, with median {number(distribution['median'])}.")
        else:
            lines.append(f"{metric} has no eligible observations.")
    lines += ["", "| Category | Ranked trajectories | Shortfall against five |", "| --- | --- | ---: |"]
    for category, label in (("tool_intensive", "Tool-intensive"), ("transition_intensive", "Transition-intensive")):
        selected = ", ".join(f"`{item}`" for item in ranking[category]) or "—"
        lines.append(f"| {label} | {selected} | {ranking['shortfall'][category]} |")
    lines.append("")
    if concurrent is None:
        lines.append("Concurrent native replay and its kernel wake counts have no verified receipt in this export.")
    else:
        agents = concurrent["agents"]
        winners = set(ranking["tool_intensive"] + ranking["transition_intensive"])
        pair = {agent["instance_id"] for agent in agents}
        if (ranking["status"] != "frozen" or concurrent.get("ok") is not True or
                type(concurrent["lost_events"]) is not int or concurrent["lost_events"] != 0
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
        lines += [f"The EEVDF observer measured {durations[0]} s of task overlap and {durations[1]} s of "
                  "overlap between stream spans. It reported zero lost events.", "",
                  "| Concurrent instance | TCP-readable wakes | Post-tool wakes | TCP during overlap | Post-tool during overlap |",
                  "| --- | ---: | ---: | ---: | ---: |"]
        for agent in agents:
            fields = ("tcp_readable_wakes", "post_tool_wakes", "tcp_readable_wakes_during_overlap",
                      "post_tool_wakes_during_overlap")
            if any(type(agent[k]) is not int or agent[k] < (1 if i < 2 else 0) for i, k in enumerate(fields)):
                raise ValueError("invalid concurrent wake count")
            if any(agent[k + "_during_overlap"] > agent[k] for k in fields[:2]):
                raise ValueError("overlap wake count exceeds the whole-task count")
            lines.append(f"| `{agent['instance_id']}` | " + " | ".join(str(agent[k]) for k in fields) + " |")
    lines.extend(recording_inventory_lines(statuses))
    lines += ["", *budget_lines(budget)]

    if current or previous or historical:
        batches = list(historical)
        for number_, earlier in enumerate(previous, 1):
            _, supplied, historical = ranked_rows(inventory, earlier)
            batches.append((f"Earlier {number_}", supplied,
                            {row["instance_id"]: row for row in historical["candidates"]}))
        batches.append(("Current", current, rows))
        lines.extend(trial_table(ids, batches))
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path, help="screened aggregate JSON from the cohort status command")
    parser.add_argument("--inventory", type=Path, default=DOCS / "evidence/followup07-candidates.json")
    parser.add_argument("--update", type=Path, help="replace only the marked results section in an existing report")
    args = parser.parse_args()
    def read(path):
        return json.loads(path.read_text(encoding="utf-8"))
    try:
        rendered = render_snapshot(read(args.inventory), read(args.snapshot))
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
