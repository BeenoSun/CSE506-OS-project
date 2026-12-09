#!/usr/bin/env python3
"""Recover Preparation 03 measurements from the completed Follow-up 11 archives."""
import argparse
import gzip
from hashlib import sha256
import json
from pathlib import Path
from statistics import median

from prepare_end_to_end_data import NS, clock_bounds, tukey
from report_design_sensitivity import EVIDENCE, PHASES, cell_key, need, summary, trial_metrics

OUT = EVIDENCE.parents[2] / "figures/design-sensitivity"
SPOOL = Path("/var/lib/cse506-followup11")
SCHEMA = "cse506-design-sensitivity-figure-v1"
PINS = {
    "analysis.json": "ae6b484eaa3d4c9d990652b0645919728163af71d3ff76a13381ac605ba773a7",
    "matched-moderate.json": "bba59006f0eb3b5732d08419b810daa9b3a7a253ae2d336f30bdda6fadda7b49",
    "design.json": "23bca0a539a42d406c868a090dc43614c0a5c8c31002d427ce414c69fe4f0bb3",
    "status.json": "09839f07647d13848b84c9b3e032bf5fd07b60e5fe5b5fcdb3856210f20465b7",
}
BUDGETS = (1, 4, 8)
SLICES = (1, 2, 4)
POLICIES = {"B2": "neither", "B3": "both"}
LATENCIES = ("response_wake_ms", "request_wake_ms", "m2_ms", "m3_ms")


def pinned(path):
    raw = path.read_bytes()
    need(sha256(raw).hexdigest() == PINS[path.name], f"source digest differs: {path}")
    return json.loads(raw)


def admission_counts(total, normal, response, request):
    need(all(type(n) is int and n >= 0 for n in (total, normal, response, request)),
         "admission counts must be nonnegative integers")
    preferred = total - normal
    need(total > 0 and preferred == response + request,
         "total minus normal differs from response plus request admissions, or no enqueues")
    return dict(total=total, normal=normal, preferred=preferred, response=response, request=request,
                percent=100 * preferred / total)


def terminal_admissions(receipt, debits):
    stats, accounting = receipt["stats"], receipt["accounting"]
    need(stats["init"] == stats["exit"] == 1 and receipt["cleanup"] is True,
         "missing full attachment or clean detach")
    need(stats["boost_response_ready"] == stats["boost_request_ready"] == 0, "legacy boost present")
    counts = admission_counts(stats["enqueue"], stats["normal_enqueue"],
                              *(debits["admissions"][phase] for phase in PHASES))
    need(accounting["complete"] is True and accounting["enqueues"] == accounting["accounted_enqueues"] == counts["total"]
         and accounting["traced_admissions"] == accounting["policy_admissions"] == stats["policy_admissions"]
         == counts["preferred"], "terminal accounting disagrees with policy admissions")
    return counts


def pool_admissions(rows):
    return admission_counts(*(sum(row[key] for row in rows) for key in ("total", "normal", "response", "request")))


def recover_trial(spool, item, stage, reference, roster):
    tag = item["session_id"]
    raw = (spool / "trials" / (tag + ".json")).read_bytes()
    receipt = json.loads(raw)
    need(all(receipt[k] == v for k, v in item.items()) and item["composition"] == "mixed"
         and stage["session_id"] == tag and stage["native_valid"] is True and stage["export_error"] is None,
         "invalid assignment or checkpoint")
    archive_bytes = (spool / "events" / (tag + ".json.gz")).read_bytes()
    digest = sha256(archive_bytes).hexdigest()
    need(digest == receipt["events_sha256"] == stage["events_sha256"] == reference["event_archive_sha256"],
         "event archive digest differs")
    archive = json.loads(gzip.decompress(archive_bytes))
    need(archive["session_id"] == tag and archive["settings"] == item["settings"], "event archive identity differs")
    validated, _, _ = trial_metrics(receipt, archive)
    need(validated == reference and all(validated["checks"].values()) and not validated["errors"]
         and validated["reason"] is None, "trial differs from validated Follow-up 11 measurements")
    agents = receipt["agents"]
    need(len(agents) == len(roster) == 5 and {a["instance_id"] for a in agents} == set(roster)
         and all(a["ok"] and a["grade"] == "accepted" and a["replay_outbound_requests"] == 0 for a in agents),
         "invalid replay roster, grade or outbound request count")
    durations, makespan = clock_bounds(agents)
    need(summary(n / NS for n in durations.values()) == reference["series"]["individual_s"]
         and makespan / NS == reference["observed_makespan_s"], "native clocks differ from published trial")
    return dict(session_id=tag, repetition=item["repetition"], order=item["order"],
                receipt_sha256=sha256(raw).hexdigest(), event_archive_sha256=digest,
                individual_ns={task: durations[task] for task in roster}, makespan_ns=makespan,
                admissions=terminal_admissions(receipt, validated["debits"]))


def extract(spool):
    analysis, matched = pinned(EVIDENCE), pinned(EVIDENCE.with_name("matched-moderate.json"))
    design, status = pinned(spool / "design.json"), pinned(spool / "status.json")
    roster = design["roster"]
    need(status["state"] == analysis["state"] == "completed" and status["protocol_sha256"] == design["protocol_sha256"]
         and analysis["design"] == {k: v for k, v in design.items() if k != "assignments"}, "campaign mismatch")
    assignments = {item["order"]: item for item in design["assignments"]}
    stages = {row["order"]: row for row in status["trials"]}
    need(len(assignments) == len(stages) == analysis["attempted"] == analysis["planned"] == 48, "incomplete campaign")
    selected = [cell_key("moderate", "both", b, 2) for b in BUDGETS]
    selected += [cell_key("high", pref, 4, ms) for ms in SLICES for pref in POLICIES.values()]
    cells = {}
    for key in selected:
        published = analysis["cells"][key]
        rows = []
        for trial in published["trials"]:
            order = trial["order"]
            item = assignments[order]
            need(cell_key(item["contention"], **item["settings"]) == key, "wrong trial configuration")
            try:
                rows.append(recover_trial(spool, item, stages[order], trial, roster))
            except (KeyError, ValueError) as exc:
                raise ValueError(f"{item['session_id']}: {exc}") from exc
        need([r["repetition"] for r in rows] == [1, 2, 3], "missing or repeated block")
        times = [n / NS for r in rows for n in r["individual_ns"].values()]
        spans = [r["makespan_ns"] / NS for r in rows]
        series = published["series"]
        need(summary(times) == series["individual_s"] and summary(spans) == series["makespan_s"],
             "pooled timings disagree with original analysis")
        cells[key] = dict(trials=rows, individual_s=tukey(times), median_makespan_s=median(spans),
                          pooled_admissions=pool_admissions([r["admissions"] for r in rows]),
                          worker_ms_per_execution=median(t["granularity"]["worker_ms_per_slice"] for t in published["trials"]),
                          latency_ms={k: series[k] for k in LATENCIES})

    need(matched["state"] == "completed" and matched["attempted"] == matched["planned"] == 12
         and all(t["checks"]["postcap_witness"] for c in matched["cells"].values() for t in c["trials"]),
         "missing supplemental classifier evidence")
    ablation = {}
    for pref in ("neither", "response", "request", "both"):
        cell = matched["cells"][cell_key("moderate", pref)]
        row = dict(series=cell["series"])
        if pref != "neither":
            contrast = matched["contrasts"][f"moderate/{pref} minus neither"]
            row.update(paired_makespan_differences_s=contrast["by_repetition_s"],
                       mean_paired_makespan_difference_s=contrast["mean_s"])
        ablation[pref] = row
    return dict(schema=SCHEMA, acquisition_commit="270a6ab8eaec83a5563bee70b930513e4c43cfc5",
                source_sha256=PINS, original_loader_sha256=design["loader_sha256"],
                protocol_sha256=design["protocol_sha256"], roster=roster, cells=cells, matched_ablation=ablation)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spool", type=Path, default=SPOOL)
    parser.add_argument("--output", type=Path, default=OUT / "data.json")
    args = parser.parse_args()
    data = extract(args.spool)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
