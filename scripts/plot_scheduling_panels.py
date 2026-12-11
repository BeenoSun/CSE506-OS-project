#!/usr/bin/env python3
"""Render the four paper panels for scheduling effectiveness and their shared keys."""
import argparse
import json
import math
from pathlib import Path
import tempfile

from figure_preview import render_panel_preview
from plot_joint_queues import DATA as JOINT_DATA, aggregate, draw_heatmap, heatmap_style
from plot_queue_length import OUT as SOURCE
from plot_wake_latency import (CENTERS, DATA as WAKE_DATA, draw_wake_axis, group_axis, group_label,
                               percentile_handles, percentile_points)
from report_transition_latency import DATA, LOADS, METRICS, POLICIES, reduce_archive, report

OUT = SOURCE / "panels"
PANEL_WIDTHS = {"queue-low": 1.55, "queue-moderate": 1.55, "wake-latency": 1.95, "transition-latency": 1.95}
HEIGHT = 1.60
CAPTIONS = ("(a) Queue occupancy, low", "(b) Queue occupancy, moderate",
            "(c) Wakeup to running", "(d) Workflow transitions")


def draw_transitions(ax, data):
    from matplotlib.ticker import MaxNLocator
    if data["schema"] != "cse506-workflow-transitions-v1":
        raise ValueError("unexpected application latency evidence")
    group_axis(ax, "Transition latency (ms)")
    peak = 0
    for i, (metric, label) in enumerate(zip(METRICS, ("LLM→tool", "tool→LLM"), strict=True)):
        group_label(ax, i, label)
        for j, load in enumerate(LOADS):
            for policy, offset in zip(POLICIES, (-.22, 0, .22), strict=True):
                entry = data["loads"][load][policy]["metrics"][metric]
                median, p95 = entry["median_ns"]/1e6, entry["p95_ns"]/1e6
                if not 0 <= median <= p95 or not math.isfinite(p95) or entry["n"] < 1:
                    raise ValueError("invalid transition latency series")
                peak = max(peak, p95)
                percentile_points(ax, CENTERS[2*i+j] + offset, (median, p95), policy)
    ax.set_ylim(0, max(25, 25 * math.ceil(peak * 1.04 / 25)))
    ax.yaxis.set_major_locator(MaxNLocator(nbins=5, steps=[1, 2, 2.5, 5, 10]))


def panel(fig, name, left, bottom, heat, wake, transitions):
    from plot_end_to_end_figure import axes_inches
    width = PANEL_WIDTHS[name]
    if name.startswith("queue-"):
        grids, scale, cmap, _ = heat
        ax = axes_inches(fig, left+.43, bottom+.43, 1.08, 1.08)
        draw_heatmap(ax, grids[name.removeprefix("queue-")], scale, cmap)
        ax.get_xticklabels()[-1].set_horizontalalignment("right")
        ax.set_xlabel("Normal queue length", fontsize=7.2, labelpad=3)
        ax.set_ylabel("Preferred queue length", fontsize=7.2, labelpad=2)
    else:
        ax = axes_inches(fig, left+.425, bottom+.43, width-.48, 1.08)
        if name == "wake-latency":
            draw_wake_axis(ax, wake, group_fontsize=6.0)
        else:
            draw_transitions(ax, transitions)
    return ax


def queue_colorbar(fig, ax, heat, orientation):
    from matplotlib.cm import ScalarMappable
    _, scale, cmap, ticks = heat
    bar = fig.colorbar(ScalarMappable(norm=scale, cmap=cmap), cax=ax, orientation=orientation, ticks=ticks)
    bar.solids.set_rasterized(False)
    bar.ax.tick_params(length=2, width=.5, labelsize=6.5, pad=1)
    return bar


def queue_key(fig, left, bottom, width, heat):
    from plot_end_to_end_figure import axes_inches
    ax = axes_inches(fig, left+.12, bottom+.19, width-.24, .085)
    bar = queue_colorbar(fig, ax, heat, "horizontal")
    bar.ax.set_title("Share of both-nonempty dispatches (%)", fontsize=6.8, pad=2)


def latency_handles():
    from plot_end_to_end_figure import paper_policy_handles
    return paper_policy_handles(linewidth=.7) + percentile_handles()


def latency_key(fig, left, bottom, width):
    from plot_end_to_end_figure import axes_inches
    handles = latency_handles()
    ax = axes_inches(fig, left, bottom, width, .22)
    ax.set_axis_off()
    ax.legend(handles=handles, loc="center", ncols=len(handles), frameon=False, handlelength=1.05,
              handletextpad=.35, columnspacing=.85, borderpad=0, fontsize=6.9)


def render_vertical_layout(joint, output):
    from plot_end_to_end_figure import STYLE, axes_inches, mpl, plt, save_pdf, vertical_legend
    heat = heatmap_style(aggregate(joint))
    output.mkdir(parents=True, exist_ok=True)
    with mpl.rc_context(STYLE), tempfile.TemporaryDirectory(dir=output) as stage:
        tmp = Path(stage)
        fig = plt.figure(figsize=(.45, 1.30))
        # Match the physical height of the two unchanged heatmap axes.
        ax = axes_inches(fig, .04, .11, .075, 1.08)
        bar = queue_colorbar(fig, ax, heat, "vertical")
        # Overlap adjacent vector patches to avoid hairline gaps in PDF viewers.
        bar.solids.set_edgecolor("face")
        ticks = heat[3]
        bar.set_ticks(ticks, labels=[f"{value}%" for value in ticks])
        save_pdf(fig, tmp / "queue-scale-vertical.pdf", "Shared queue occupancy scale", tight=True)

        fig = plt.figure(figsize=(1, 1))
        vertical_legend(fig, latency_handles())
        save_pdf(fig, tmp / "latency-key-vertical.pdf", "Shared policy and percentile key", tight=True)
        render_panel_preview(tmp, OUT, PANEL_WIDTHS, 4)
        for name in ("queue-scale-vertical.pdf", "latency-key-vertical.pdf", "preview-vertical.png"):
            (tmp / name).replace(output / name)


def render(joint, wake, transitions, output, *, save_data=False):
    from plot_end_to_end_figure import STYLE, mpl, plt, save_pdf
    output.mkdir(parents=True, exist_ok=True)
    with mpl.rc_context(STYLE), tempfile.TemporaryDirectory(dir=output) as stage:
        tmp = Path(stage)
        heat = heatmap_style(aggregate(joint))
        inputs = (heat, wake, transitions)
        total_width = sum(PANEL_WIDTHS.values())
        preview = plt.figure(figsize=(total_width, 2.23))
        left = 0
        try:
            for (name, width), caption in zip(PANEL_WIDTHS.items(), CAPTIONS, strict=True):
                fig = plt.figure(figsize=(width, HEIGHT))
                panel(fig, name, 0, 0, *inputs)
                if name.endswith("latency"):
                    fig.savefig(tmp / (name+".png"), dpi=360, metadata={"Software": "CSE506 results preparation"})
                save_pdf(fig, tmp / (name+".pdf"), caption[4:])
                panel(preview, name, left, .20, *inputs)
                preview.text((left+width/2)/total_width, .055, caption, ha="center", va="center", fontsize=6.85)
                left += width
            queue_key(preview, .54, 1.81, 2.02, heat)
            latency_key(preview, 3.10, 1.90, 3.90)
            preview.savefig(tmp / "preview.png", dpi=320, metadata={"Software": "CSE506 results preparation"})
        finally:
            plt.close(preview)

        fig = plt.figure(figsize=(2.02, .41))
        queue_key(fig, 0, 0, 2.02, heat)
        save_pdf(fig, tmp / "queue-scale.pdf", "Shared queue occupancy scale")
        fig = plt.figure(figsize=(3.9, .22))
        latency_key(fig, 0, 0, 3.9)
        save_pdf(fig, tmp / "latency-key.pdf", "Shared policy and percentile key", tight=True)
        (tmp / "transition-statistics.md").write_text(report(transitions))
        if save_data:
            (tmp / DATA).write_text(json.dumps(transitions, indent=2, allow_nan=False) + "\n")
        for artifact in tmp.iterdir():
            artifact.replace(output / artifact.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--from-archive", type=Path, help="verify the 18 original trials and export grouped transition counts and quantiles")
    source.add_argument("--data", type=Path, default=OUT/DATA, help="published workflow transition data")
    source.add_argument("--vertical-layout", action="store_true",
                        help="render the vertical keys and compile the seven-inch Figure 4 preview")
    parser.add_argument("--output-dir", type=Path, default=OUT)
    args = parser.parse_args()
    joint = json.loads((SOURCE/JOINT_DATA).read_bytes())
    if args.vertical_layout:
        render_vertical_layout(joint, args.output_dir)
    else:
        transitions = reduce_archive(args.from_archive) if args.from_archive else json.loads(args.data.read_bytes())
        render(joint, json.loads((SOURCE/WAKE_DATA).read_bytes()), transitions, args.output_dir,
               save_data=args.from_archive is not None)
