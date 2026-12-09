#!/usr/bin/env python3
"""Render B2/B3 wakeup-to-first-running latency from Follow-up 08's in-kernel observer."""
import argparse
import json
from pathlib import Path
import tempfile

from plot_queue_length import HISTORICAL, LOADS, MANIFEST_SHA, OUT, REPORT_SHA, ROOT, read
from report_scheduling_effectiveness import PHASES, event_evidence, wake_summary

DATA = "wake-latency-data.json"
POLICIES = ("B2", "B3")


def reduce_archive(archive):
    folder, snapshot_sha = HISTORICAL[0]
    snapshot, _ = read(ROOT / "docs/evidence" / folder / "snapshot.json", snapshot_sha)
    manifest, _ = read(archive / "manifest.json", MANIFEST_SHA)
    public, _ = read(ROOT / "docs/evidence/followup09/scheduling-aggregate.json", REPORT_SHA)
    if manifest["sources"]["reliability-v2"] != snapshot_sha:
        raise ValueError("archive refers to another Follow-up 08 checkpoint")
    entries = {x["session_id"]: x for x in manifest["trials"]}
    result = {}
    for load, original in LOADS.items():
        result[load] = {}
        for policy in POLICIES:
            trials = sorted((x for x in snapshot["trials"] if (x["contention"], x["policy"], x["composition"]) ==
                             (original, policy, "mixed")), key=lambda x: x["repetition"])
            if [t["repetition"] for t in trials] != [1, 2, 3]:
                raise ValueError("expected three original trial repetitions")
            rows, provenance = [], []
            for trial in trials:
                entry = entries[trial["session_id"]]
                export, file = event_evidence(archive / entry["file"], trial, load, "archive", entry["sha256"], snapshot_sha)
                if (not export or not trial["ok"] or len(trial["agents"]) != 5 or
                        not all(a["grade_ok"] and a["replay_ok"] for a in trial["agents"]) or
                        (export["stage"], export["repetition"], export["scheduler"]["status"],
                         export["scheduler"]["observations_per_window"]) != ("trials", trial["repetition"], "observed", 2048)):
                    raise ValueError("ineligible mixed-roster kernel archive")
                rows.append((trial, export))
                provenance.append(dict(file=entry["file"], sha256=file["sha256"],
                                       samples={p: export["scheduler"]["phase_counts"][p]["matched"] for p in PHASES}))
            kernel = wake_summary(rows, passive=False)
            ref, = (c for c in public["cells"] if (c["source"], c["composition"], c["contention"], c["policy"]) ==
                    ("F08 policy", "mixed", load, policy))
            pub = ref["wakes"]["kernel_wakes"]
            if (ref["whole_verified"] != 3 or kernel["sources"] != {"exported": 3} or
                    any(kernel["coverage"].get(k, 0) != v for k, v in pub["coverage"].items())):
                raise ValueError("historical trial eligibility or kernel coverage differs")
            phases = {}
            for p in PHASES:
                m, old = kernel["phases"][p], pub["latency_us"][p]
                if (m["trials"] != 3 or m["n"] != old["n"] or m["n"] != sum(r["samples"][p] for r in provenance)
                        or any(round(m[k] / 1000, 2) != old[k] for k in ("median", "p95"))
                        or any(m["counts"][k] != old[k] for k in ("classified", "preferred"))):
                    raise ValueError("exact wake quantiles or counts differ from the published summary")
                phases[p] = dict(n=m["n"], median_ns=m["median"], p95_ns=m["p95"], **m["counts"])
            result[load][policy] = dict(phases=phases, coverage=kernel["coverage"], archives=provenance)
    return dict(schema="cse506-kernel-wake-latency-v1", snapshot_sha256=snapshot_sha,
                manifest_sha256=MANIFEST_SHA, aggregate_sha256=REPORT_SHA, per_window_limit=2048, loads=result)


def draw(data):
    from matplotlib.lines import Line2D
    from matplotlib.ticker import FixedLocator, NullFormatter
    from plot_end_to_end_figure import COLORS, INK, plt

    if data["schema"] != "cse506-kernel-wake-latency-v1" or data["per_window_limit"] != 2048:
        raise ValueError("unexpected kernel wake evidence")
    fig, ax = plt.subplots(figsize=(2.72, 1.9))
    fig.subplots_adjust(left=.182, bottom=.30, right=.97, top=.87)
    ax.set_yscale("log")
    ax.set_xlim(-.51, 3.79)
    ax.set_ylim(.016, 10)
    ticks = [.02, .1, 1, 10]
    ax.set_yticks(ticks, [str(x) for x in ticks])
    ax.yaxis.set_minor_locator(FixedLocator([.03, .04, .05, .06, .07, .08, .09, .2, .3, .4, .5, .6, .7, .8, .9, 2, 3, 4, 5, 6, 7, 8, 9]))
    ax.yaxis.set_minor_formatter(NullFormatter())
    ax.tick_params(axis="y", which="minor", length=1.1, width=.4)
    ax.tick_params(length=2, width=.5, pad=2)
    ax.spines[["top", "right"]].set_visible(False)
    ax.grid(axis="y", which="major", color="#dce1e4", linewidth=.5)
    ax.set_axisbelow(True)
    ax.set_ylabel("Wakeup latency (ms)", fontsize=7.2, labelpad=2)
    centers = [0, 1, 2.28, 3.28]
    ax.set_xticks(centers, ["Low", "Mod.", "Low", "Mod."])
    for i, phase in enumerate(PHASES):
        ax.text((centers[2*i] + centers[2*i+1])/2, -.255, phase, ha="center", va="top",
                transform=ax.get_xaxis_transform(), fontsize=6.5, clip_on=False)
        for j, load in enumerate(LOADS):
            for policy, dx in zip(POLICIES, (-.115, .115), strict=True):
                row = data["loads"][load][policy]["phases"][phase]
                y = [row["median_ns"]/1e6, row["p95_ns"]/1e6]
                if not (.016 < y[0] <= y[1] < 10) or row["n"] != row["matched"] or row["n"] < 1:
                    raise ValueError("invalid percentiles or data outside the displayed log axis")
                fill, edge = COLORS[policy]
                for value, mark in zip(y, ("o", "D"), strict=True):
                    ax.plot(centers[2*i+j]+dx, value, marker=mark, linestyle="none",
                            markersize=3.5, markerfacecolor="white" if mark == "o" else fill,
                            markeredgecolor=edge, markeredgewidth=.8, zorder=3)
    handles = [Line2D([], [], marker=m, linestyle="none", markeredgewidth=.75, markeredgecolor=INK,
                      markerfacecolor=f, markersize=3.5, label=k) for m, f, k in (("o", "white", "P50"), ("D", "#87949c", "P95"))]
    fig.legend(handles=handles, loc="upper center", bbox_to_anchor=(.56,.986), ncols=2, frameon=False,
               fontsize=6.8, handlelength=1.0, handletextpad=.35, columnspacing=1.0, borderpad=0, borderaxespad=0)
    return fig


def ms(value):
    return f"{value / 1e6:.7f}".rstrip("0").rstrip(".")


def report(data):
    lines = ["# Wakeup-to-running latency", "",
             "The panel compares B2 Shared FIFO and B3 Ours using the same in-kernel observer in 12 validated "
             "Follow-up 08 mixed-roster replay trials. An open circle shows P50 and a diamond shows P95. The vertical "
             "axis is logarithmic. Blue identifies B2 and orange identifies B3. [Vector PDF](wake-latency.pdf) · "
             "[Preview](wake-latency.png) · [Shared scheduler key](../end-to-end/main-text/legend.pdf) · "
             "[Exact statistics and archive hashes](wake-latency-data.json)", "",
             "| Wake class | CPU contention | Policy | Wake events | Preferred at enqueue | P50 (ms) | P95 (ms) |",
             "|---|---|---|---:|---:|---:|---:|"]
    total = 0
    for p in PHASES:
        for load in LOADS:
            for policy in POLICIES:
                m = data["loads"][load][policy]["phases"][p]
                total += m["n"]
                lines.append(f"| {p} | {load.capitalize()} | {policy} | {m['n']:,} | {m['preferred']:,} | "
                             f"{ms(m['median_ns'])} | {ms(m['p95_ns'])} |")
    lines += ["", f"The {total:,} observations are classified wakeup events. Each duration runs from the kernel’s "
              "`sched_waking` timestamp to that same thread’s first running callback. A thread can contribute multiple "
              "events. The filter includes every matched classified event, including normal-queue admissions. RESPONSE_READY "
              "requires a TCP readiness stack in the model-wait window. REQUEST_READY requires the matched post-tool hook "
              "opener’s exit/pipe wake. The reducer pools individual delays from three repetitions per policy and load. "
              "P50 is the ordinary median and P95 is the nearest-rank 95th percentile. The data preserves nanoseconds and "
              "any half-nanosecond median from an even sample.", "", "## Comparisons", ""]
    for p in PHASES:
        changes = []
        for load in LOADS:
            a, b = (data["loads"][load][k]["phases"][p] for k in POLICIES)
            changes.append(f"{load} {100*(b['p95_ns']/a['p95_ns']-1):+.2f}%")
        lines.append(f"- {p} P95, B3 relative to B2 ({', '.join(changes)}).")
    lines += ["", "## Observation coverage", "",
              "Each kernel window records up to 2,048 wake enqueues. The budget counter includes attempts beyond that "
              "limit. The runtime drop counter includes unavailable wake metadata and delivery failures. Cold or "
              "unclassified stacks can also fall outside the measured classes. Each statistic describes the captured events.", "",
              "| CPU contention | Policy | Classified | Missing first run | Orphan run | Invalid pair | Window budget exhausted | Runtime drops |",
              "|---|---|---:|---:|---:|---:|---:|"]
    for load in LOADS:
        for policy in POLICIES:
            coverage=data["loads"][load][policy]["coverage"]
            values=[coverage[k] for k in ("classified_enqueues", "unmatched_running", "orphan_running", "invalid",
                                           "runtime_budget_exhausted", "runtime_trace_dropped")]
            lines.append(f"| {load.capitalize()} | {policy} | " + " | ".join(f"{v:,}" for v in values) + " |")
    lines += ["", "## Sources and reproduction", "",
              "The reducer verifies the archive manifest, per-trial checksums, roster and Follow-up 08 snapshot. "
              "Each observed delay must equal its paired timestamp difference. Event counts, admissions, coverage and "
              "percentiles reconcile with the published kernel results at their reported precision. "
              "[Trial checkpoint](../../evidence/followup08-reliability/snapshot.json) · "
              "[Published scheduling results](../../SCHEDULING_EFFECTIVENESS_RESULTS.md#wakeup-to-first-execution) · "
              "[Reducer and renderer](../../../scripts/plot_wake_latency.py)", "",
              "From the repository root, reproduce the figure from the published statistics or independently regenerate "
              "them from the retained trial archives on the measurement laptop.", "", "```sh",
              "python3 scripts/plot_wake_latency.py",
              "python3 scripts/plot_wake_latency.py --from-archive /var/lib/cse506-followup09/archive --output-dir /tmp/cse506-wake-figure",
              "```", ""]
    return "\n".join(lines)


def render(data, output, export=False):
    from plot_end_to_end_figure import STYLE, mpl, plt
    output.mkdir(parents=True, exist_ok=True)
    with mpl.rc_context(STYLE), tempfile.TemporaryDirectory(dir=output) as stage:
        tmp = Path(stage)
        fig = draw(data)
        try:
            fig.savefig(tmp/"wake-latency.pdf", metadata={"Title":"Wakeup-to-running latency", "CreationDate":None, "ModDate":None})
            fig.savefig(tmp/"wake-latency.png", dpi=360, metadata={"Software":"CSE506 results preparation"})
        finally:
            plt.close(fig)
        (tmp/"wake-statistics.md").write_text(report(data))
        if export:
            (tmp/DATA).write_text(json.dumps(data, indent=2, allow_nan=False)+"\n")
        for file in tmp.iterdir():
            file.replace(output/file.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--from-archive", type=Path)
    source.add_argument("--data", type=Path, default=OUT/DATA)
    parser.add_argument("--output-dir", type=Path, default=OUT)
    args = parser.parse_args()
    render(reduce_archive(args.from_archive) if args.from_archive else json.loads(args.data.read_bytes()),
           args.output_dir, args.from_archive is not None)
