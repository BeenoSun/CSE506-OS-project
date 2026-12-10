#!/usr/bin/env python3
"""Draw the two resource cost bars on a common absolute percentage scale."""
import argparse
import json
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from plot_end_to_end_figure import INK, STYLE, mpl, plt, save_pdf
from report_scheduler_overhead import KERNEL, OUT

COLORS = {"readiness": "#6da6c1", "enqueue": "#e9aa67", "dispatch": "#70ac91", "kernel_other": "#a198b4",
          "hooks": "#9fc4d5", "state": "#da9262", "other": "#91ab96"}
NAMES = {"readiness": "Readiness", "enqueue": "Enqueue", "dispatch": "Dispatch", "kernel_other": "Other",
         "hooks": "Lifecycle hooks", "state": "State", "other": "Other incl. stacks"}


def draw(pooled):
    pct = pooled["percent"]
    if pooled["missing_programs"] or any(pct[k] is None for k in (*KERNEL, "kernel", "userspace")):
        raise ValueError("complete program coverage required for the two full-cost bars")
    limit = 10 * math.ceil(max(pct["kernel"], pct["userspace"]) * 1.15 / 10)
    fig, ax = plt.subplots(figsize=(3.45, 1.85))
    fig.subplots_adjust(left=.205, right=.98, bottom=.23, top=.96)
    ax.set(xlim=(0, limit), ylim=(0, 2.35))
    ax.set_yticks([1.59, .62], ["Kernel", "User space"])
    ax.tick_params(axis="y", labelsize=7, length=0, pad=3)
    ax.tick_params(axis="x", labelsize=6.8, length=2.4, width=.55, pad=2)
    step = max(5, 5 * round(limit / 5 / 5))
    ax.set_xticks(range(0, limit + 1, step))
    ax.set_xlabel("CPU time / agent workload CPU (%)", fontsize=7.1, labelpad=3)
    ax.spines[["left", "right", "top"]].set_visible(False)
    ax.grid(axis="x", linewidth=.43, color="#e7e9ea")
    ax.set_axisbelow(True)
    height = .25

    def bar(y, values, total):
        left, centers = 0, {}
        for key, value in values:
            ax.barh(y, value, height, left=left, color=COLORS[key], edgecolor=INK, linewidth=.42)
            centers[key] = left + value / 2
            left += value
        if not math.isclose(left, total):
            raise ValueError("stack differs from measured total")
        ax.text(left + limit*.012, y, f"{total:.2f}%", ha="left", va="center", fontsize=7.15, fontweight="bold")
        return centers

    def label(key, x, bar_y, endpoint, text_y):
        edge = bar_y + math.copysign(height / 2, text_y - bar_y)
        direction = 1 if endpoint > x else -1
        ax.plot([x, x, endpoint], [edge, text_y, text_y], color=INK, lw=.5)
        ax.text(endpoint + direction * limit*.008, text_y, NAMES[key], ha="left" if direction > 0 else "right",
                va="center", fontsize=6.6)

    kernel_y, user_y = 1.59, .62
    centers = bar(kernel_y, [(k, pct[k]) for k in KERNEL], pct["kernel"])
    # Labels alternate sides so the small kernel segments remain identifiable at column width.
    x = centers["readiness"]
    ax.plot([x, x], [kernel_y + height/2, 2.08], color=INK, lw=.5)
    ax.text(x, 2.11, NAMES["readiness"], ha="center", va="bottom", fontsize=6.6)
    label("enqueue", centers["enqueue"], kernel_y, limit*.16, 1.96)
    label("dispatch", centers["dispatch"], kernel_y, limit*.105, 1.32)
    label("kernel_other", centers["kernel_other"], kernel_y, limit*.265, 1.13)
    users = bar(user_y, [("hooks", pct["hooks"]), ("state", pct["state"]),
                         ("other", pct["user_other"] + pct["stack"])], pct["userspace"])
    ax.text(users["hooks"], user_y, NAMES["hooks"], ha="center", va="center", fontsize=6.8)
    label("state", users["state"], user_y, users["state"] - limit*.055, 1.00)
    label("other", users["other"], user_y, users["other"] - limit*.025, .32)
    return fig, ax


def render(data, destination):
    if data["schema"] != "cse506-followup13-v1":
        raise ValueError("expected Follow-up 13 CPU measurements")
    destination.mkdir(parents=True, exist_ok=True)
    with mpl.rc_context(STYLE):
        fig, _ = draw(data["pooled"])
        fig.savefig(destination / "preview.png", dpi=300)
        save_pdf(fig, destination / "overhead.pdf", "B3 scheduler CPU cost relative to local agent CPU time")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=OUT / "data.json")
    parser.add_argument("--output", type=Path, default=OUT)
    args = parser.parse_args()
    render(json.loads(args.data.read_bytes()), args.output)
