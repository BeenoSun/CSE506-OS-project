#!/usr/bin/env python3
"""Render Preparation 02's dispatch-sampled queue-length CDFs from retained histogram counts."""
import argparse
from itertools import accumulate
import json
from math import ceil
from pathlib import Path
import tempfile

from followup09.scheduler_archive import queue_histogram
from queue_depths import LAST_BIN, QUEUES
from report_scheduling_effectiveness import HISTORICAL, histogram_stats, read

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs/figures/scheduling-effectiveness"
DATA = "queue-length-data.json"
LOADS = {"low": "low", "moderate": "high"}  # original Follow-up 08 checkpoint labels
MANIFEST_SHA = "aa7bc211df8eb0a02b97b1579f78809d502ed30a1c5da46979cf7d916d05a44c"
REPORT_SHA = "81deac921e8124a40349d86476e7168c401375f69377a08b75ea0ce817007a61"


def pooled_queue(rows, lane):
    """Add integer bin counts before normalizing so every qualifying dispatch has equal weight."""
    bins = [sum(column) for column in zip(*(q["both"][lane] for q in rows), strict=True)]
    stats = histogram_stats([bins])
    maximum = max(q["max"]["both"][lane] for q in rows)
    if bins[0] or not stats["n"] or max(i for i, n in enumerate(bins) if n) != min(maximum, LAST_BIN):
        raise ValueError("conditional bin counts disagree with nonempty queues or observed maximum")
    return dict(counts=bins, median_bin=stats["median_bin"], p95_bin=stats["p95_bin"],
                maximum_tasks=maximum, overflow_samples=bins[LAST_BIN])


def reduce_archive(archive):
    folder, snapshot_sha = HISTORICAL[0]
    snapshot, _ = read(ROOT / "docs/evidence" / folder / "snapshot.json", snapshot_sha)
    manifest, _ = read(archive / "manifest.json", MANIFEST_SHA)
    reported, _ = read(ROOT / "docs/evidence/followup09/scheduling-aggregate.json", REPORT_SHA)
    if manifest["sources"]["reliability-v2"] != snapshot_sha:
        raise ValueError("archive manifest refers to a different Follow-up 08 checkpoint")
    entries = {r["session_id"]: r for r in manifest["trials"]}
    published = {r["contention"]: r for r in reported["cells"]
                 if (r["source"], r["composition"], r["policy"]) == ("F08 policy", "mixed", "B3")}
    loads = {}
    for load, original in LOADS.items():
        trials = sorted((r for r in snapshot["trials"] if
                         (r["contention"], r["composition"], r["policy"]) == (original, "mixed", "B3")),
                        key=lambda r: r["repetition"])
        if [r["repetition"] for r in trials] != [1, 2, 3]:
            raise ValueError("expected three distinct assigned repetitions")
        rows, digests = [], []
        for trial in trials:
            entry = entries[trial["session_id"]]
            body, digest = read(archive / entry["file"], entry["sha256"])
            if (not trial["ok"] or not body["ok"] or len(trial["agents"]) != 5 or
                    not all(a["replay_ok"] and a["grade_ok"] for a in trial["agents"]) or
                    any(body[k] != trial[k] for k in ("trial_id", "session_id", "policy", "composition", "repetition")) or
                    (body["source_snapshot_sha256"], body["contention"], body["stage"], body["scheduler"]["status"]) !=
                    (snapshot_sha, load, "trials", "observed")):
                raise ValueError("archive does not match the validated B3 mixed-roster trial")
            q = queue_histogram(body["scheduler"]["queue_depths"])
            checkpoint = trial["policy_evidence"]["queue_depths"]
            if (any(q[k] != checkpoint[k] for k in ("samples", "both_nonempty", "read_errors", "max")) or
                    q["last_bin"] != LAST_BIN or q["read_errors"] or not 0 < q["both_nonempty"] <= q["samples"]):
                raise ValueError("original histogram disagrees with the dispatch receipt")
            for lane in QUEUES:
                if q["both"][lane][0] or any(b > a for b, a in zip(q["both"][lane], q["all"][lane], strict=True)):
                    raise ValueError("conditional counts must be a subset of the dispatch samples")
            rows.append(q)
            digests.append(digest)
        samples = sum(q["samples"] for q in rows)
        both = sum(q["both_nonempty"] for q in rows)
        ref = published[load]
        if (len(rows), samples, both) != (ref["whole_verified"], ref["queues"]["samples"], ref["queues"]["both_nonempty"]):
            raise ValueError("dispatch counts differ from the published scheduling results")
        queues = {lane: pooled_queue(rows, lane) for lane in QUEUES}
        for lane, stats in queues.items():
            expected = ref["queues"]["both_" + lane]
            if (sum(stats["counts"]) != both or expected["overflow_bin"] != LAST_BIN or
                    any(stats[key] != expected[key] for key in ("median_bin", "p95_bin"))):
                raise ValueError("conditional distribution differs from the published scheduling results")
        loads[load] = dict(trials=len(rows), archive_sha256_by_repetition=digests, dispatch_samples=samples,
                           both_nonempty=both, both_nonempty_percent=100 * both / samples, read_errors=0, queues=queues)
    return dict(schema="cse506-conditional-queue-length-v1", snapshot_sha256=snapshot_sha,
                archive_manifest_sha256=MANIFEST_SHA, scheduling_aggregate_sha256=REPORT_SHA,
                overflow_bin=LAST_BIN, loads=loads)


def cdf(counts, denominator):
    if (len(counts) != LAST_BIN + 1 or any(type(n) is not int or n < 0 for n in counts) or counts[0] or
            denominator <= 0 or sum(counts) != denominator):
        raise ValueError("invalid conditional distribution or denominator")
    return [n / denominator for n in accumulate(counts)]


def draw(data):
    # Use the same embedded font and physical line weights as the performance panels.
    from plot_end_to_end_figure import INK, plt
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch

    if data["schema"] != "cse506-conditional-queue-length-v1" or data["overflow_bin"] != LAST_BIN:
        raise ValueError("unsupported queue histogram format")
    colors = {"normal": "#235878", "preferred": "#a45213"}
    styles = {"low": (0, (3.2, 1.8)), "moderate": "-"}
    series = {}
    for load in LOADS:
        group = data["loads"][load]
        for lane in QUEUES:
            series[load, lane] = cdf(group["queues"][lane]["counts"], group["both_nonempty"])
    last = max(values.index(1.0) for values in series.values())
    fig, ax = plt.subplots(figsize=(2.28, 1.94))
    fig.subplots_adjust(left=.229, right=.976, bottom=.225, top=.96)
    ax.set(xlim=(0, last + .4), ylim=(0, 1.035))
    ax.spines[["top", "right"]].set_visible(False)
    ax.set_axisbelow(True)
    ax.grid(axis="y", color="#e1e5e7", linewidth=.45)
    # A tick at the capped bin denotes the entire tail, including any depths greater than 64.
    interval = max(1, ceil(last / 7))
    ticks = [x for x in range(0, last, interval) if last - x >= .75 * interval] + [last]
    ax.set_xticks(ticks, [f"≥{LAST_BIN}" if x == LAST_BIN else str(x) for x in ticks])
    ax.set_yticks([0, .25, .5, .75, 1], ["0", "0.25", "0.50", "0.75", "1.00"])
    ax.tick_params(labelsize=7, length=2.3, width=.55, pad=2.0)
    ax.set_xlabel("Queue length (tasks)", fontsize=7.4, labelpad=3)
    ax.set_ylabel("Cumulative fraction of observations", fontsize=7.15, labelpad=2.3)
    ax.yaxis.set_label_coords(.085, .5, transform=fig.transFigure)
    x = [*range(last + 1), last + .4]
    # Draw dashed curves last so the solid curves can still be seen through their gaps.
    for load in ("moderate", "low"):
        for lane in QUEUES:
            values = series[load, lane]
            ax.step(x, values[:last + 1] + [1.0], where="post", color=colors[lane], linestyle=styles[load],
                    linewidth=1.12, solid_capstyle="butt", dash_capstyle="butt")
    handles = [Patch(facecolor=colors[q], edgecolor="none", label=q.capitalize()) for q in QUEUES]
    handles.extend(Line2D([], [], color=INK, linestyle=styles[l], linewidth=1.12, label=l.capitalize())
                   for l in LOADS)
    ax.legend(handles=handles, loc="lower right", ncols=2, fontsize=6.6, frameon=False, handlelength=1.65,
              handletextpad=.4, columnspacing=.8, borderaxespad=.35, labelspacing=.45)
    return fig


def render(data, output, *, export_data=False):
    from plot_end_to_end_figure import STYLE, mpl, plt

    output.mkdir(parents=True, exist_ok=True)
    with mpl.rc_context(STYLE), tempfile.TemporaryDirectory(dir=output) as tmp:
        tmp = Path(tmp)
        fig = draw(data)
        try:
            fig.savefig(tmp / "queue-length.pdf", metadata={"Title": "Conditional dispatch queue lengths",
                        "Creator": "CSE506 results preparation", "CreationDate": None, "ModDate": None})
            fig.savefig(tmp / "queue-length.png", dpi=350, metadata={"Software": "CSE506 results preparation"})
        finally:
            plt.close(fig)
        if export_data:
            (tmp / DATA).write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")
        for artifact in tmp.iterdir():
            artifact.replace(output / artifact.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    inp = parser.add_mutually_exclusive_group()
    inp.add_argument("--from-archive", type=Path, help="rebuild the pooled bins from the pinned host archive")
    inp.add_argument("--data", type=Path, default=OUT / DATA, help="published pooled counts for offline rendering")
    parser.add_argument("--output-dir", type=Path, default=OUT)
    args = parser.parse_args()
    data = reduce_archive(args.from_archive) if args.from_archive else json.loads(args.data.read_bytes())
    render(data, args.output_dir, export_data=args.from_archive is not None)
