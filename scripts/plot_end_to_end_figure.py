#!/usr/bin/env python3
"""Render Preparation 01 from the screened, observation-derived figure statistics."""
import argparse
import json
import math
from pathlib import Path
import tempfile

import matplotlib as mpl
mpl.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch, Rectangle
from matplotlib.ticker import FormatStrFormatter, MultipleLocator

OUT = Path(__file__).resolve().parents[1] / "docs/figures/end-to-end"
PANELS = {"replay-tool-heavy": "Replay, tool-heavy", "replay-tool-light": "Replay, tool-light",
          "replay-mixed": "Replay, mixed", "live-mixed": "Live, mixed"}
LOADS = ("low", "moderate", "high")
LOAD_LABELS = {"low": "Low", "moderate": "Mod.", "high": "High"}
MAIN_REPLAY_LIMITS = (.96, 1.03)
MAIN_REPLAY_STEP = .02
COLORS = {"B1": ("#dce0e3", "#49545c"), "B2": ("#76a8c6", "#235878"), "B3": ("#e5a65c", "#87480b")}
INK = "#202930"
PANEL_W, PANEL_H, ROW_W, LEGEND_H = 1.68, 1.60, 7.0, .46  # physical inches
MAIN_LEGEND_H = .18
STYLE = {"font.family": "DejaVu Sans", "font.size": 7, "pdf.fonttype": 42, "axes.linewidth": .55,
         "text.color": INK, "axes.labelcolor": INK, "axes.edgecolor": INK, "xtick.color": INK,
         "ytick.color": INK, "savefig.facecolor": "white"}


def plotted_extent(panels, *, makespan_ranges):
    values = [1.]
    for panel in panels:
        for group in panel.values():
            for cell in group["policies"].values():
                box, span = cell["individual"], cell["makespan"]
                values.extend([box["whislo"], box["whishi"], *box["fliers"], span["med"]])
                if makespan_ranges:
                    values.extend((span["min"], span["max"]))
    return min(values), max(values)


def bounds(panels, step, *, makespan_ranges=True):
    low, high = plotted_extent(panels, makespan_ranges=makespan_ranges)
    margin = max(step / 10, .07 * (high - low))
    unit = step / 10
    return math.floor((low - margin) / unit) * unit, math.ceil((high + margin) / unit) * unit


def axes_inches(fig, x, y, width, height):
    fw, fh = fig.get_size_inches()
    return fig.add_axes((x / fw, y / fh, width / fw, height / fh))


def draw_panel(fig, left, bottom, panel, limits, step, *, main_text=False):
    left_margin = .45 if main_text else .39
    ax = axes_inches(fig, left + left_margin, bottom + .365, PANEL_W - (left_margin + .05), PANEL_H - .445)
    ax.set_xlim(-.50, len(panel) - .50)
    ax.set_ylim(*limits)
    ax.spines[["top", "right"]].set_visible(False)
    ax.yaxis.set_major_locator(MultipleLocator(step))
    ax.yaxis.set_major_formatter(FormatStrFormatter("%.2f" if step < .1 else "%.1f"))
    for tick in ax.get_yticks():
        if limits[0] < tick < limits[1] and not math.isclose(tick, 1):
            ax.axhline(tick, color="#e3e6e7", linewidth=.4, zorder=0)
    ax.axhline(1, color="#59636a", linewidth=.65, linestyle=(0, (3, 2)), zorder=1)
    ax.set_xticks(range(len(panel)), [LOAD_LABELS[load] for load in panel])
    ax.tick_params(length=2.1, width=.5, pad=1.9, labelsize=6.9)
    ax.set_xlabel("CPU contention", fontsize=7.2, labelpad=2.5)
    ax.set_ylabel("Normalized time", fontsize=7.2, labelpad=2.1)

    # Keep the box and its diamond adjacent at print size as groups spread across the panel.
    glyph_scale = len(panel) / len(LOADS)
    dx = .067 * glyph_scale
    for group_x, group in enumerate(panel.values()):
        policies = group["policies"]
        offsets = (-.29, 0, .29) if "B2" in policies else (-.19, .19)
        for (policy, cell), offset in zip(sorted(policies.items()), offsets, strict=True):
            fill, edge = COLORS[policy]
            x = group_x + offset
            box = cell["individual"]
            ax.bxp([box], positions=[x - dx], widths=.115 * glyph_scale, showfliers=True, manage_ticks=False,
                   patch_artist=True, capwidths=.074 * glyph_scale, zorder=3,
                   boxprops=dict(facecolor=fill, edgecolor=edge, linewidth=.62),
                   medianprops=dict(color=INK, linewidth=.78, solid_capstyle="butt"),
                   whiskerprops=dict(color=edge, linewidth=.58), capprops=dict(color=edge, linewidth=.58),
                   flierprops=dict(marker="o", markersize=2.25, markerfacecolor="white", markeredgecolor=edge,
                                   markeredgewidth=.55, linestyle="none"))
            span = cell["makespan"]
            marker = dict(markersize=2.55, markerfacecolor=fill, markeredgecolor=edge, markeredgewidth=.6, zorder=4)
            if main_text:
                ax.plot(x + dx, span["med"], marker="D", linestyle="none", **marker)
            else:
                ax.errorbar(x + dx, span["med"], yerr=[[span["med"] - span["min"]], [span["max"] - span["med"]]],
                            fmt="D", ecolor=edge, elinewidth=.62, capsize=1.2, capthick=.62, **marker)
    return ax


def paper_policy_handles(linewidth=.65):
    labels = {"B1": "B1 EEVDF", "B2": "B2 Shared FIFO", "B3": "B3 Ours"}
    return [Patch(facecolor=COLORS[p][0], edgecolor=COLORS[p][1], linewidth=linewidth, label=label)
            for p, label in labels.items()]


def vertical_legend(fig, handles):
    return fig.legend(handles=handles, loc="center", ncols=1, frameon=False, fontsize=6.9,
                      handlelength=1.05, handletextpad=.35, labelspacing=.22, borderpad=0)


def shared_legend(fig, bottom, *, main_text=False):
    """Use a policy-only key in the paper and the original two-row key for the full-range figure."""
    if main_text:
        center = (.5, (bottom + MAIN_LEGEND_H / 2) / fig.get_figheight())
        fig.legend(handles=paper_policy_handles(), ncols=3, loc="center", bbox_to_anchor=center, bbox_transform=fig.transFigure,
                   handlelength=1.25, handletextpad=.45, columnspacing=1.45, borderpad=0, borderaxespad=0,
                   fontsize=7.3, frameon=False)
        return
    ax = axes_inches(fig, 0, bottom, ROW_W, LEGEND_H)
    ax.set(xlim=(0, ROW_W), ylim=(0, LEGEND_H))
    ax.axis("off")
    for x, (policy, title) in zip((.62, 2.56, 4.66), (("B1", "Linux EEVDF"), ("B2", "Preference off"),
                                                         ("B3", "Refined preference")), strict=True):
        fill, edge = COLORS[policy]
        ax.add_patch(Rectangle((x - .083, .286), .135, .095, facecolor=fill, edgecolor=edge, linewidth=.65))
        ax.text(x + .1, .332, f"{policy}  {title}", va="center", fontsize=7.3)
    x, y = .32, .115
    ax.plot([x, x], [y - .073, y + .069], c=INK, lw=.62)
    ax.hlines([y - .073, y + .069], x - .030, x + .030, colors=INK, lw=.62)
    ax.add_patch(Rectangle((x - .045, y - .035), .09, .072, facecolor="white", edgecolor=INK, lw=.65, zorder=3))
    ax.plot([x - .045, x + .045], [y, y], c=INK, lw=.7, zorder=4)
    ax.plot(x, y + .11, "o", ms=2, mfc="white", mec=INK, mew=.55)
    ax.text(.45, y, "Individual time (Tukey box and outliers)", va="center", fontsize=7.1)
    x = 3.02
    ax.errorbar(x, y, yerr=.069, fmt="D", mfc="white", mec=INK, mew=.65, ms=3.2, ecolor=INK, elinewidth=.65, capsize=2.3)
    ax.text(x + .13, y, "Makespan (median and min–max)", va="center", fontsize=7.1)
    ax.plot([5.37, 5.61], [y, y], c="#59636a", lw=.7, linestyle=(0, (3, 2)))
    ax.text(5.68, y, "B1 reference (1.0)", va="center", fontsize=7.1)


def save_pdf(fig, path, title, *, tight=False):
    crop = dict(bbox_inches="tight", pad_inches=.025) if tight else {}
    fig.savefig(path, metadata={"Title": title, "Creator": "CSE506 results preparation",
                                "CreationDate": None, "ModDate": None}, **crop)
    plt.close(fig)


def render_vertical_layout(destination):
    from figure_preview import render_panel_preview

    destination.mkdir(parents=True, exist_ok=True)
    with mpl.rc_context(STYLE), tempfile.TemporaryDirectory(dir=destination) as stage:
        tmp = Path(stage)
        fig = plt.figure(figsize=(1, 1))
        vertical_legend(fig, paper_policy_handles())
        save_pdf(fig, tmp / "legend-vertical.pdf", "Scheduler policies", tight=True)
        render_panel_preview(tmp, OUT / "main-text", PANELS, 3)
        for name in ("legend-vertical.pdf", "preview-vertical.png"):
            (tmp / name).replace(destination / name)


def render(data, destination, *, main_text=False):
    if data["schema"] != "cse506-end-to-end-figure-v1" or set(data["panels"]) != set(PANELS):
        raise ValueError("expected the four Preparation 01 panels")
    loads = LOADS[:2] if main_text else LOADS
    panels = {name: {load: data["panels"][name][load] for load in loads} for name in PANELS}
    replays = [panels[k] for k in PANELS if k.startswith("replay-")]
    if main_text:
        low, high = plotted_extent(replays, makespan_ranges=False)
        if low < MAIN_REPLAY_LIMITS[0] or high > MAIN_REPLAY_LIMITS[1]:
            raise ValueError(f"replay observations {low:g}–{high:g} exceed the main-text axis")
        replay_scale = MAIN_REPLAY_LIMITS, MAIN_REPLAY_STEP
    else:
        replay_scale = bounds(replays, .1), .1
    live_scale = bounds([panels["live-mixed"]], .5, makespan_ranges=not main_text), .5
    destination.mkdir(parents=True, exist_ok=True)
    with mpl.rc_context(STYLE), tempfile.TemporaryDirectory(dir=destination) as tmp:
        tmp = Path(tmp)
        legend_height = MAIN_LEGEND_H if main_text else LEGEND_H
        bottom = legend_height + .24
        preview = plt.figure(figsize=(ROW_W, bottom + PANEL_H))
        shared_legend(preview, 0, main_text=main_text)
        for i, (name, title) in enumerate(PANELS.items()):
            limits, step = live_scale if name == "live-mixed" else replay_scale
            single = plt.figure(figsize=(PANEL_W, PANEL_H))
            draw_panel(single, 0, 0, panels[name], limits, step, main_text=main_text)
            save_pdf(single, tmp / (name + ".pdf"), title)
            left = i * (ROW_W - PANEL_W) / 3
            draw_panel(preview, left, bottom, panels[name], limits, step, main_text=main_text)
            preview.text((left + PANEL_W / 2) / ROW_W, (legend_height + .12) / (PANEL_H + bottom),
                         f"({chr(97 + i)})  {title}", ha="center", va="center", fontsize=7.25, fontweight="bold")
        preview.savefig(tmp / "preview.png", dpi=350, metadata={"Software": "CSE506 results preparation"})
        plt.close(preview)
        legend = plt.figure(figsize=(ROW_W, legend_height))
        shared_legend(legend, 0, main_text=main_text)
        title = "Scheduler policies" if main_text else "Shared end-to-end policy and timing legend"
        save_pdf(legend, tmp / "legend.pdf", title, tight=main_text)
        for path in tmp.iterdir():
            path.replace(destination / path.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=OUT / "plot-data.json")
    parser.add_argument("--main-text", action="store_true", help="render the low/moderate paper panels with median makespan diamonds")
    parser.add_argument("--vertical-layout", action="store_true", help="assemble the existing main-text panel PDFs with a vertical policy legend")
    parser.add_argument("--output-dir", type=Path, help="defaults to the version's publication directory")
    args = parser.parse_args()
    if args.vertical_layout:
        render_vertical_layout(args.output_dir or OUT / "main-text")
    else:
        destination = args.output_dir or (OUT / "main-text" if args.main_text else OUT)
        render(json.loads(args.data.read_bytes()), destination, main_text=args.main_text)
