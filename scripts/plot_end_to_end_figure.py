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
from matplotlib.patches import Rectangle
from matplotlib.ticker import FormatStrFormatter, MultipleLocator

OUT = Path(__file__).resolve().parents[1] / "docs/figures/end-to-end"
PANELS = {"replay-tool-heavy": "Replay, tool-heavy", "replay-tool-light": "Replay, tool-light",
          "replay-mixed": "Replay, mixed", "live-mixed": "Live, mixed"}
LOADS = ("low", "moderate", "high")
COLORS = {"B1": ("#dce0e3", "#49545c"), "B2": ("#76a8c6", "#235878"), "B3": ("#e5a65c", "#87480b")}
INK = "#202930"
PANEL_W, PANEL_H, ROW_W, LEGEND_H = 1.68, 1.60, 7.0, .46  # physical inches
STYLE = {"font.family": "DejaVu Sans", "font.size": 7, "pdf.fonttype": 42, "axes.linewidth": .55,
         "text.color": INK, "axes.labelcolor": INK, "axes.edgecolor": INK, "xtick.color": INK,
         "ytick.color": INK, "savefig.facecolor": "white"}


def bounds(panels, step):
    values = [1.]
    for panel in panels:
        for group in panel.values():
            for cell in group["policies"].values():
                box, span = cell["individual"], cell["makespan"]
                values.extend([box["whislo"], box["whishi"], *box["fliers"], span["min"], span["max"]])
    low, high = min(values), max(values)
    margin = max(step / 10, .07 * (high - low))
    unit = step / 10
    return math.floor((low - margin) / unit) * unit, math.ceil((high + margin) / unit) * unit


def axes_inches(fig, x, y, width, height):
    fw, fh = fig.get_size_inches()
    return fig.add_axes((x / fw, y / fh, width / fw, height / fh))


def draw_panel(fig, left, bottom, panel, limits, step):
    ax = axes_inches(fig, left + .39, bottom + .365, PANEL_W - .44, PANEL_H - .445)
    ax.set_xlim(-.50, 2.50)
    ax.set_ylim(*limits)
    ax.spines[["top", "right"]].set_visible(False)
    ax.yaxis.set_major_locator(MultipleLocator(step))
    ax.yaxis.set_major_formatter(FormatStrFormatter("%.1f"))
    for tick in ax.get_yticks():
        if limits[0] < tick < limits[1] and not math.isclose(tick, 1):
            ax.axhline(tick, color="#e3e6e7", linewidth=.4, zorder=0)
    ax.axhline(1, color="#59636a", linewidth=.65, linestyle=(0, (3, 2)), zorder=1)
    ax.set_xticks(range(3), ["Low", "Mod.", "High"])
    ax.tick_params(length=2.1, width=.5, pad=1.9, labelsize=6.9)
    ax.set_xlabel("CPU contention", fontsize=7.2, labelpad=2.5)
    ax.set_ylabel("Normalized time", fontsize=7.2, labelpad=2.1)

    for group_x, load in enumerate(LOADS):
        policies = panel[load]["policies"]
        offsets = (-.29, 0, .29) if "B2" in policies else (-.19, .19)
        for (policy, cell), offset in zip(sorted(policies.items()), offsets, strict=True):
            fill, edge = COLORS[policy]
            x = group_x + offset
            box = cell["individual"]
            ax.bxp([box], positions=[x - .067], widths=.115, showfliers=True, manage_ticks=False,
                   patch_artist=True, capwidths=.074, zorder=3,
                   boxprops=dict(facecolor=fill, edgecolor=edge, linewidth=.62),
                   medianprops=dict(color=INK, linewidth=.78, solid_capstyle="butt"),
                   whiskerprops=dict(color=edge, linewidth=.58), capprops=dict(color=edge, linewidth=.58),
                   flierprops=dict(marker="o", markersize=2.25, markerfacecolor="white", markeredgecolor=edge,
                                   markeredgewidth=.55, linestyle="none"))
            span = cell["makespan"]
            ax.errorbar(x + .067, span["med"], yerr=[[span["med"] - span["min"]], [span["max"] - span["med"]]],
                        fmt="D", markersize=2.55, markerfacecolor=fill, markeredgecolor=edge, markeredgewidth=.6,
                        ecolor=edge, elinewidth=.62, capsize=1.2, capthick=.62, zorder=4)
    return ax


def shared_legend(fig, bottom):
    """Draw the actual box, outlier, diamond and range glyphs at print size."""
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


def save_pdf(fig, path, title):
    fig.savefig(path, metadata={"Title": title, "Creator": "CSE506 results preparation",
                                "CreationDate": None, "ModDate": None})
    plt.close(fig)


def render(data, destination):
    if data["schema"] != "cse506-end-to-end-figure-v1" or set(data["panels"]) != set(PANELS):
        raise ValueError("expected the four Preparation 01 panels")
    panels = data["panels"]
    replay_range = bounds([panels[k] for k in PANELS if k.startswith("replay-")], .1)
    live_range = bounds([panels["live-mixed"]], .5)
    destination.mkdir(parents=True, exist_ok=True)
    with mpl.rc_context(STYLE), tempfile.TemporaryDirectory(dir=destination) as tmp:
        tmp = Path(tmp)
        bottom = LEGEND_H + .24
        preview = plt.figure(figsize=(ROW_W, bottom + PANEL_H))
        shared_legend(preview, 0)
        for i, (name, title) in enumerate(PANELS.items()):
            limits, step = (live_range, .5) if name == "live-mixed" else (replay_range, .1)
            single = plt.figure(figsize=(PANEL_W, PANEL_H))
            draw_panel(single, 0, 0, panels[name], limits, step)
            save_pdf(single, tmp / (name + ".pdf"), title)
            left = i * (ROW_W - PANEL_W) / 3
            draw_panel(preview, left, bottom, panels[name], limits, step)
            preview.text((left + PANEL_W / 2) / ROW_W, (LEGEND_H + .12) / (PANEL_H + bottom),
                         f"({chr(97 + i)})  {title}", ha="center", va="center", fontsize=7.25, fontweight="bold")
        preview.savefig(tmp / "preview.png", dpi=350, metadata={"Software": "CSE506 results preparation"})
        plt.close(preview)
        legend = plt.figure(figsize=(ROW_W, LEGEND_H))
        shared_legend(legend, 0)
        save_pdf(legend, tmp / "legend.pdf", "Shared end-to-end policy and timing legend")
        for path in tmp.iterdir():
            path.replace(destination / path.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=OUT / "plot-data.json")
    parser.add_argument("--output-dir", type=Path, default=OUT)
    args = parser.parse_args()
    render(json.loads(args.data.read_bytes()), args.output_dir)
