#!/usr/bin/env python3
"""Render both single-column sensitivity panels from the published measurements."""
import argparse
import json
import math
from pathlib import Path
import tempfile

from plot_end_to_end_figure import COLORS, INK, STYLE, axes_inches, mpl, plt, save_pdf
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from matplotlib.ticker import MultipleLocator, PercentFormatter
from report_design_figure import BUDGETS, OUT, POLICIES, SCHEMA, SLICES, cell_key

RATIO_COLOR = "#67458b"
RATIO_STYLE = dict(color=RATIO_COLOR, linestyle="--", linewidth=.85, marker="s", markersize=3.1,
                   markerfacecolor="white", markeredgewidth=.8)
WIDTHS = {"response-budget": 1.81, "time-slice": 1.56}
PANEL_H, GAP, FOOTER = 1.62, .08, .34  # inches at final placement
WIDTH = sum(WIDTHS.values()) + GAP


def time_limits(cells):
    values = []
    for cell in cells.values():
        box = cell["individual_s"]
        values.extend((box["whislo"], box["whishi"], *box["fliers"], cell["median_makespan_s"]))
    return 10 * math.floor((min(values) - 3) / 10), 10 * math.ceil((max(values) + 3) / 10)


def draw_times(ax, x, policy, cell, width):
    fill, edge = COLORS[policy]
    ax.bxp([cell["individual_s"]], positions=[x - .095], widths=width, capwidths=width * .65,
           manage_ticks=False, showfliers=True, patch_artist=True, zorder=3,
           boxprops=dict(facecolor=fill, edgecolor=edge, linewidth=.65),
           whiskerprops=dict(color=edge, linewidth=.60), capprops=dict(color=edge, linewidth=.60),
           medianprops=dict(color=INK, linewidth=.78, solid_capstyle="butt"),
           flierprops=dict(marker="o", markersize=2.7, markerfacecolor="white",
                           markeredgecolor=edge, markeredgewidth=.6, linestyle="none"))
    ax.plot(x + .115, cell["median_makespan_s"], marker="D", linestyle="none", markersize=3.35,
            markerfacecolor=fill, markeredgecolor=edge, markeredgewidth=.65, zorder=4)


def draw_panel(fig, panel, cells, left=0, bottom=0):
    budget_panel = panel == "response-budget"
    right_margin = .45 if budget_panel else .04
    ax = axes_inches(fig, left + .39, bottom + .33, WIDTHS[panel] - .39 - right_margin, PANEL_H - .42)
    ax.set_xlim(-.48, 2.48)
    ax.set_ylim(*time_limits(cells))
    ax.yaxis.set_major_locator(MultipleLocator(20))
    ax.spines[["right", "top"]].set_visible(False)
    ax.grid(axis="y", color="#e2e5e7", linewidth=.45)
    ax.set_axisbelow(True)
    ax.tick_params(length=2.0, width=.5, pad=1.7, labelsize=6.6)
    ax.set_ylabel("Completion time (s)", fontsize=7, labelpad=1.8)
    ax.set_xlabel("Response admission budget" if budget_panel else "Time slice (ms)", fontsize=7, labelpad=2.5)
    if budget_panel:
        ax.set_xticks(range(len(BUDGETS)), BUDGETS)
        percentages = []
        for x, budget in enumerate(BUDGETS):
            cell = cells[cell_key("moderate", "both", budget, 2)]
            draw_times(ax, x, "B3", cell, .24)
            percentages.append(cell["pooled_admissions"]["percent"])
        right = ax.twinx()
        right.spines[["left", "top", "bottom"]].set_visible(False)
        right.spines["right"].set_color(RATIO_COLOR)
        right.set_ylim(0, 10 * math.ceil((max(percentages) + 1) / 10))
        right.yaxis.set_major_locator(MultipleLocator(10))
        right.yaxis.set_major_formatter(PercentFormatter(xmax=100, decimals=0))
        right.tick_params(axis="y", colors=RATIO_COLOR, length=2, width=.5, pad=1.6, labelsize=6.5)
        right.set_ylabel("Preferred admissions (%)", color=RATIO_COLOR, fontsize=6.8, labelpad=1.8)
        right.plot(range(len(BUDGETS)), percentages, **RATIO_STYLE)
    else:
        ax.set_xticks(range(len(SLICES)), SLICES)
        for x, ms in enumerate(SLICES):
            for (policy, pref), dx in zip(POLICIES.items(), (-.225, .225), strict=True):
                draw_times(ax, x + dx, policy, cells[cell_key("high", pref, 4, ms)], .17)
    return ax


def legend(fig, y):
    handles = [Patch(facecolor=COLORS[p][0], edgecolor=COLORS[p][1], linewidth=.65, label=label)
               for p, label in (("B2", "B2 Shared FIFO"), ("B3", "B3 Ours"))]
    handles.append(Line2D([], [], label="Preferred admissions", **RATIO_STYLE))
    fig.legend(handles=handles, loc="center", bbox_to_anchor=(.5, y / fig.get_figheight()),
               bbox_transform=fig.transFigure, ncols=3, frameon=False, fontsize=6.8,
               handlelength=1.55, handletextpad=.45, columnspacing=.95, borderpad=0, borderaxespad=0)


def render(data, destination):
    if data["schema"] != SCHEMA:
        raise ValueError("expected Preparation 03 observation data")
    cells = data["cells"]
    destination.mkdir(parents=True, exist_ok=True)
    with mpl.rc_context(STYLE), tempfile.TemporaryDirectory(dir=destination) as tmp:
        tmp = Path(tmp)
        preview = plt.figure(figsize=(WIDTH, PANEL_H + FOOTER))
        left = 0
        for (panel, width), label in zip(WIDTHS.items(), ("(a) Moderate contention", "(b) High contention"), strict=True):
            single = plt.figure(figsize=(width, PANEL_H))
            draw_panel(single, panel, cells)
            save_pdf(single, tmp / (panel + ".pdf"), label)
            draw_panel(preview, panel, cells, left, FOOTER)
            preview.text((left + width / 2) / WIDTH, .27 / preview.get_figheight(), label,
                         ha="center", va="center", fontsize=7)
            left += width + GAP
        legend(preview, .105)
        preview.savefig(tmp / "preview.png", dpi=300)
        save_pdf(preview, tmp / "combined.pdf", "Design sensitivity under moderate and high contention")
        key = plt.figure(figsize=(WIDTH, .20))
        legend(key, .10)
        save_pdf(key, tmp / "legend.pdf", "Scheduler and preferred-admission key")
        for path in tmp.iterdir():
            path.replace(destination / path.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=OUT / "data.json")
    parser.add_argument("--output", type=Path, default=OUT)
    args = parser.parse_args()
    render(json.loads(args.data.read_bytes()), args.output)


if __name__ == "__main__":
    main()
