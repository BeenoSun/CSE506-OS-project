#!/usr/bin/env python3
"""Draw the Follow-up 08 results from the analyzer's validated, normalized observations."""
import argparse
from itertools import product
import json
import math
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory


COMPOSITIONS = {"tool_only": "Tool-intensive", "transition_only": "Transition-intensive", "mixed": "Mixed"}
POLICIES = {"B1": "EEVDF", "B2": "Preference off", "B3": "Refined preference"}
COLORS = {"B1": "#bfc8d3", "B2": "#75b4cf", "B3": "#e9a165"}
INK = "#263341"


def observations(analysis):
    if (sorted(analysis["compositions"]) != sorted(COMPOSITIONS)
            or sorted(analysis["policies"]) != sorted(POLICIES)):
        raise ValueError("unexpected compositions or policies in analysis")
    levels = analysis["contention_levels"]
    if (not isinstance(levels, list) or len(levels) not in (2, 3) or len(set(levels)) != len(levels)
            or not all(isinstance(level, str) and level for level in levels)):
        raise ValueError("expected two or three distinct contention levels")
    cells = {key: {"individuals": [], "makespans": []} for key in product(COMPOSITIONS, levels, POLICIES)}
    for metric in ("individuals", "makespans"):
        for row in analysis[metric]:
            key = (row["composition"], row["contention"], row["policy"])
            if key not in cells:
                raise ValueError("normalized observation belongs to an unknown trial setting")
            value = row["normalized"]
            if value is None:  # No matching B1 reference.
                continue
            if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                raise ValueError("expected a positive finite normalized time")
            cells[key][metric].append(value)
    if not any(cell["individuals"] or cell["makespans"] for cell in cells.values()):
        raise ValueError("no validated observations with a matched B1 reference")
    return levels, cells


def make_figure(analysis):
    import matplotlib.pyplot as plt
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch
    from matplotlib.ticker import MaxNLocator, ScalarFormatter

    levels, cells = observations(analysis)
    sample_sizes = {(len(c["individuals"]), len(c["makespans"])) for c in cells.values()}
    equal_sizes = len(sample_sizes) == 1
    three_levels = len(levels) == 3
    figure, axes = plt.subplots(1, 3, sharey=True, figsize=(10.8 if three_levels else 10.2, 4.25))
    figure.subplots_adjust(left=0.074, right=0.987, top=0.85, bottom=0.34, wspace=0.12)
    centers = [i * 3.75 for i in range(len(levels))]
    ticks = [group + offset for group in centers for offset in (-1, 0, 1)]
    for letter, (composition, title), ax in zip("abc", COMPOSITIONS.items(), axes, strict=True):
        ax.set_title(f"({letter})  {title}", loc="left", fontsize=11, fontweight="bold", pad=9)
        ax.axhline(1, color="#575f68", linewidth=1, linestyle=(0, (4, 3)), zorder=1.5)
        ax.set_axisbelow(True)
        ax.grid(axis="y", color="#e2e5e8", linewidth=0.65)
        labels = []
        for level_index, (level, center) in enumerate(zip(levels, centers, strict=True)):
            if level_index:
                ax.axvline((centers[level_index - 1] + center) / 2, color="#dedfe2", linewidth=0.65)
            if three_levels and not any(any(cells[composition, level, p].values()) for p in POLICIES):
                ax.text(center, 0.72, "No normalized\ntimings", transform=ax.get_xaxis_transform(),
                        ha="center", va="center", fontsize=8, color="#465666",
                        bbox={"facecolor": "white", "edgecolor": "none", "pad": 1.5})
            for offset, policy in enumerate(POLICIES, -1):
                x = center + offset
                local = cells[composition, level, policy]
                agent, span = local["individuals"], local["makespans"]
                labels.append(policy if equal_sizes else f"{policy}\n{len(agent)}/{len(span)}")
                if agent:
                    ax.boxplot([agent], positions=[x - 0.13], widths=0.39, whis=1.5,
                               manage_ticks=False, patch_artist=True,
                               boxprops={"facecolor": COLORS[policy], "edgecolor": INK, "linewidth": 0.9},
                               medianprops={"color": INK, "linewidth": 1.6},
                               whiskerprops={"color": INK, "linewidth": 0.9},
                               capprops={"color": INK, "linewidth": 0.9},
                               flierprops={"marker": "o", "markersize": 3, "markerfacecolor": "white",
                                           "markeredgecolor": INK, "markeredgewidth": 0.65})
                if span:
                    middle = median(span)
                    ax.errorbar(x + 0.23, middle, yerr=[[middle - min(span)], [max(span) - middle]],
                                fmt="D", markersize=3.6, color=INK, markerfacecolor=INK,
                                linewidth=0.9, capsize=2, capthick=0.9, zorder=4)
            level_label = level.replace("_", " ").capitalize()
            if not three_levels:
                level_label += " contention"
            ax.text(center, -0.155 if equal_sizes else -0.245, level_label,
                    transform=ax.get_xaxis_transform(), ha="center", va="top", fontsize=9)
        ax.set_xticks(ticks, labels, fontsize=7.6)
        ax.tick_params(axis="x", length=0, pad=4)
        ax.tick_params(axis="y", length=3, color="#64707b", labelsize=8.5)
        ax.set_xlim(ticks[0] - 0.55, ticks[-1] + 0.55)
        ax.spines[["top", "right"]].set_visible(False)
        for spine in ("bottom", "left"):
            ax.spines[spine].set(color="#85909a", linewidth=0.65)
    axes[0].set_ylabel("Normalized time (× matched B1 median)", fontsize=9.5)
    tick_steps = [1, 2, 2.5, 5, 10] if three_levels else None
    axes[0].yaxis.set_major_locator(MaxNLocator(nbins=6, min_n_ticks=4, steps=tick_steps))
    axes[0].yaxis.set_major_formatter(ScalarFormatter(useOffset=False))
    axes[0].margins(y=0.12)

    policy_keys = [Patch(facecolor=COLORS[k], edgecolor=INK, linewidth=0.8, label=f"{k}  {v}")
                   for k, v in POLICIES.items()]
    span_key = Line2D([], [], color=INK, marker="D", markersize=4, linestyle="none",
                      label="Trial makespan (median diamond and min–max whiskers)")
    ref_key = Line2D([], [], color="#575f68", linewidth=1, linestyle=(0, (4, 3)),
                     label="Matched EEVDF median (1.0)")
    figure.legend(handles=policy_keys, loc="upper center", bbox_to_anchor=(0.53, 0.99),
                  ncol=3, frameon=False, fontsize=8.5, handlelength=1.45, columnspacing=2.2)
    box_key = Patch(facecolor="white", edgecolor=INK, linewidth=1, label="Individual completion time (Tukey box)")
    figure.legend(handles=[box_key, span_key, ref_key], loc="upper center", bbox_to_anchor=(0.51, 0.16),
                  ncol=3, frameon=False, fontsize=8, handlelength=1.6, columnspacing=1.3)
    if equal_sizes:
        agents, trials = next(iter(sample_sizes))
        counts = f"Each policy and contention level contributes {agents} individual times and {trials} makespans per panel."
    else:
        counts = "Counts beneath each policy give normalized individual times / trial makespans. Zero means no matched observation."
    if three_levels:
        counts = "Groups show CPU contention. " + counts
    figure.text(0.51, 0.075, counts, ha="center", fontsize=8, color=INK)
    return figure


def render(analysis, output):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    if output.suffix.lower() in (".svg", ".pdf", ".png"):
        raise ValueError("--output takes a filename stem, without a figure format extension")
    with matplotlib.rc_context({"font.family": "DejaVu Sans", "pdf.fonttype": 42, "svg.fonttype": "none",
                                "svg.hashsalt": "cse506-followup08", "text.color": INK,
                                "axes.labelcolor": INK, "xtick.color": INK, "ytick.color": INK}):
        figure = make_figure(analysis)
        try:
            output.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=output.parent) as directory:
                for suffix, metadata in ((".svg", {"Date": None}), (".pdf", {"CreationDate": None, "ModDate": None}),
                                         (".png", {})):
                    figure.savefig(Path(directory) / (output.name + suffix), dpi=300, facecolor="white", metadata=metadata)
                for path in Path(directory).iterdir():
                    path.replace(output.parent / path.name)
        finally:
            plt.close(figure)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("analysis", type=Path, help="JSON from analyze_benchmark_e2e.py")
    parser.add_argument("--output", required=True, type=Path, help="output stem for SVG, PDF and PNG")
    args = parser.parse_args()
    try:
        render(json.loads(args.analysis.read_bytes()), args.output)
    except (OSError, ValueError, KeyError, TypeError, ImportError) as exc:
        parser.exit(1, f"cannot plot end-to-end results: {exc}\n")


if __name__ == "__main__":
    main()
