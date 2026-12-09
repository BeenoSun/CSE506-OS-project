#!/usr/bin/env python3
"""Prepare the Follow-up 12 paired queue-length heatmaps and conditional ordering statistics."""
import argparse
from collections import Counter
from hashlib import sha256
import json
import math
from pathlib import Path
import tempfile

from joint_queues import CAP, ORDER, checked, paired_counts
from run_joint_queues import assignments

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs/figures/scheduling-effectiveness"
DATA = "joint-queue-data.json"
LOADS = ("low", "moderate")


def read_with_digest(path):
    blob = path.read_bytes()
    return json.loads(blob), sha256(blob).hexdigest()


def receipt_digest(record):
    # Match the original screened JSON writer, including its final newline.
    return sha256((json.dumps(record, indent=2, allow_nan=False) + "\n").encode()).hexdigest()


def collect(host):
    design, design_sha = read_with_digest(host / "design.json")
    status, _ = read_with_digest(host / "status.json")
    smoke, _ = read_with_digest(host / "smoke.json")
    expected = assignments()
    checked(design["assignments"] == expected and status["state"] == "completed"
            and status["completed"] == [r["session_id"] for r in expected], "incomplete host campaign")
    checked(smoke["attached"] and smoke["detached"] and smoke["loader_sha256"] == design["loader_sha256"],
            "missing verifier and attachment evidence")
    trials = []
    for assignment in expected:
        row, digest = read_with_digest(host / "trials" / (assignment["session_id"] + ".json"))
        checked(all(row[k] == v for k, v in assignment.items()), "trial receipt differs from assignment")
        trials.append(dict(**row, receipt_sha256=digest))
    return dict(schema="cse506-joint-queues-v1", design=design, design_sha256=design_sha, trials=trials)


def aggregate(data):
    """Pool event counts across the three repetitions of each load."""
    checked(data["schema"] == "cse506-joint-queues-v1", "unexpected evidence format")
    design, trials = data["design"], data["trials"]
    expected = assignments()
    checked(design["assignments"] == expected and len(trials) == len(expected), "incomplete design")
    checked(receipt_digest(design) == data["design_sha256"], "design digest differs from the host receipt")
    pooled = {load: dict(samples=0, both_nonempty=0, cells=Counter(), ordering=Counter()) for load in LOADS}
    for row, assignment in zip(trials, expected, strict=True):
        load = assignment["contention"]
        checked(all(row[k] == v for k, v in assignment.items())
                and all(row[k] is True for k in ("native_valid", "enrollment", "cleanup"))
                and row["agents"] == row["accepted"] == 5 and row["outbound_requests"] == 0
                and row["loader_sha256"] == design["loader_sha256"]
                and row["workers"] == design["freeze"][load]["workers"], "unverified trial or placement")
        checked(receipt_digest({k: v for k, v in row.items() if k != "receipt_sha256"}) == row["receipt_sha256"],
                "trial digest differs from the host receipt")
        q = row["queue"]
        checked(q["read_errors"] == 0 and q["cpus_reconciled"] and type(q["samples"]) is int
                and 0 < q["both_nonempty"] <= q["samples"], "invalid dispatch counters")
        cells = paired_counts(q["joint"], q["both_nonempty"], q["both"])
        group = pooled[load]
        group["cells"].update(cells)
        group["ordering"].update({k: q["joint"][k] for k in ORDER})
        group["samples"] += q["samples"]
        group["both_nonempty"] += q["both_nonempty"]
    return pooled


def display_cap(groups):
    # Keep at least 99% of pairs exact in each setting when acquisition resolution allows.
    for cap in range(2, CAP):
        if all(100 * sum(n for xy, n in g["cells"].items() if max(xy) < cap) >= 99 * g["both_nonempty"]
               for g in groups.values()):
            return cap
    return CAP


def percent_grid(group, cap):
    import numpy as np

    grid = np.zeros((cap, cap), dtype=int)
    for (normal, preferred), count in group["cells"].items():
        grid[min(preferred, cap)-1, min(normal, cap)-1] += count
    checked(int(grid.sum()) == group["both_nonempty"], "lost samples while folding display tails")
    return grid * (100 / group["both_nonempty"])


def heatmap_style(groups):
    from matplotlib import colors

    cap = display_cap(groups)
    grids = {load: percent_grid(groups[load], cap) for load in LOADS}
    peak = max(float(grid.max()) for grid in grids.values())
    ticks = [i*i for i in range(math.ceil(math.sqrt(peak)) + 1)]
    scale = colors.PowerNorm(.5, vmin=0, vmax=ticks[-1])
    cmap = colors.LinearSegmentedColormap.from_list("conditional share", ["white", "#c6ddec", "#73a9c7", "#296688", "#123747"])
    return grids, scale, cmap, ticks


def draw_heatmap(ax, grid, scale, cmap):
    import numpy as np

    cap = len(grid)
    edges = np.arange(.5, cap + 1)
    tick_step = max(1, math.ceil(cap / 6))
    positions = [i for i in range(1, cap, tick_step) if cap - i >= .75*tick_step] + [cap]
    labels = [str(i) if i < cap else f"≥{cap}" for i in positions]
    mesh = ax.pcolormesh(edges, edges, grid, norm=scale, cmap=cmap, rasterized=False, linewidth=0)
    # Equality is known for the exact bins through cap - 1. The pooled corner has unknown order.
    ax.plot([.62, cap-.5], [.62, cap-.5], color="#45606d", linewidth=.7, linestyle=(0, (2.1, 1.4)))
    ax.axvline(cap-.5, color="#8797a0", linewidth=.5)
    ax.axhline(cap-.5, color="#8797a0", linewidth=.5)
    ax.set(xlim=(.5, cap+.5), ylim=(.5, cap+.5), aspect="equal")
    ax.set_xticks(positions, labels)
    ax.set_yticks(positions, labels)
    ax.tick_params(length=2, width=.5, pad=1.6, labelsize=6.75)
    return mesh


def heatmaps(groups):
    from plot_end_to_end_figure import INK, axes_inches, plt

    grids, scale, cmap, ticks = heatmap_style(groups)
    fig = plt.figure(figsize=(3.45, 1.77))
    axes = [axes_inches(fig, left, .36, 1.14, 1.14) for left in (.455, 1.77)]
    for ax, load in zip(axes, LOADS, strict=True):
        mesh = draw_heatmap(ax, grids[load], scale, cmap)
        ax.set_title(load.capitalize(), pad=3, fontsize=7.35)
    axes[0].set_ylabel("Preferred queue length", labelpad=2, fontsize=7.2)
    axes[1].tick_params(axis="y", labelleft=False)
    fig.text(1.68/3.45, .046, "Normal queue length", ha="center", fontsize=7.2)
    bar = fig.colorbar(mesh, cax=axes_inches(fig, 3.05, .36, .085, 1.14), ticks=ticks)
    bar.solids.set_rasterized(False)
    bar.ax.tick_params(length=2, width=.5, labelsize=6.6, pad=1.5, colors=INK)
    bar.ax.set_title("Share (%)", fontsize=7.0, pad=3)
    return fig


def share(count, total):
    return f"{100 * count / total:.2f}%"


def report(data, pooled):
    design = data["design"]
    cap = display_cap(pooled)
    shorter = {load: share(g["ordering"]["preferred_shorter"], g["both_nonempty"]) for load, g in pooled.items()}
    lines = [
        "# Follow-up 12 — Joint queue occupancy", "",
        "The B3 scheduler sampled the normal and preferred dispatch queues in six fixed-trajectory mixed-workload "
        "replays. Each heatmap cell gives the share of both-nonempty dispatch observations with that pair of lengths. "
        "[Vector PDF](joint-queues.pdf) · [Preview](joint-queues.png) · [Recorded counts](joint-queue-data.json)", "",
        f"When both queues contained work, the preferred queue was shorter in **{shorter['low']}** of dispatch observations "
        f"at low contention and **{shorter['moderate']}** at moderate contention.", "",
        "| CPU contention | Repetition | Valid dispatch samples | Both nonempty (% of valid) | Preferred shorter (% of both) | Equal (% of both) | Preferred longer (% of both) |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for load in LOADS:
        rows = [(str(row["repetition"]), row["queue"], row["queue"]["joint"]) for row in data["trials"]
                if row["contention"] == load]
        rows.append(("**Pooled**", pooled[load], pooled[load]["ordering"]))
        for rep, group, order in rows:
            both, total = group["both_nonempty"], group["samples"]
            values = [f"{n:,} ({share(n, both)})" for n in (order[k] for k in ORDER)]
            lines.append(f"| {load.capitalize()} | {rep} | {total:,} | {both:,} ({share(both, total)}) | "
                         + " | ".join(values) + " |")
    lines += ["", "## Figure and sampling", "",
              f"Normal queue length runs horizontally and preferred queue length vertically. The panels share integer bins, "
              f"a square-root percentage color scale, and a final **≥{cap}** bin on each axis. The plotted range keeps at "
              "least 99% of qualifying pairs in exact integer bins where the acquisition resolution permits. "
              "The dashed diagonal marks equal lengths in the exact bins. The corner where both axes overflow can contain "
              "all three orderings. The table uses the kernel's comparisons of the original lengths before either was capped.", ""]
    for load, group in pooled.items():
        tail = sum(n for pair, n in group["cells"].items() if max(pair) >= cap)
        corner = sum(n for pair, n in group["cells"].items() if min(pair) >= cap)
        lines.append(f"- {load.capitalize()} contention contributed {tail:,} observations ({share(tail, group['both_nonempty'])}) "
                     f"to the displayed overflow row or column, including {corner:,} in their shared corner. "
                     f"Both measured lengths reached the kernel's ≥{CAP} bin in {group['cells'][CAP, CAP]:,} observations.")
    lines += ["", "The sampler reads normal depth followed immediately by preferred depth in each dispatch callback. "
              "The queues can change between the reads. Each qualifying callback contributes one paired observation. "
              "Periods with more dispatches carry greater weight per second. The percentages use pooled integer counts across "
              "the three repetitions at each load. The comparison describes queue lengths when both queues contain work.", "",
              "## Acquisition and validation", "",
              "All 30 native clients ran the frozen five-agent mixed roster on workload CPUs 2 and 4. Low contention used zero "
              "background workers. Moderate contention used four synchronized workers active for 10 ms in every 40 ms. "
              "Load order alternated across repetition blocks. B3 used its default four response admissions, 2 ms time slice "
              "and the original dispatch policy. The loader adds 256 paired counters (lengths 1–15 and ≥16 in each dimension) "
              "and three exact-order counters per CPU. All updates use the existing queue reads. "
              "[Measurement patch](../../../src/followup12-joint-depths.patch)", "",
              "Every client passed the fixed-trajectory, offline relay and reference-patch checks. The verifier checked scheduler "
              "enrollment, CPU affinity, worker coverage and clean detachment in all six trials. Each trial reported zero queue "
              "read errors and zero outbound inference requests. Each joint histogram sums to its both-nonempty count. Row and column "
              "projections reproduce both recorded marginal histograms after capping. Per-CPU records reconcile to the final aggregate. "
              "The exact-order counters partition every conditional observation. "
              "[Acquisition](../../../scripts/run_joint_queues.py) · [Count checks](../../../scripts/joint_queues.py)", "",
              f"The acquisition used frozen B3 source `{design['scheduler_commit']}`, measurement loader SHA-256 "
              f"`{design['loader_sha256']}` and acquisition protocol SHA-256 `{design['protocol_sha256']}`. "
              f"The screened design file has SHA-256 `{data['design_sha256']}`. The data file records all six receipt digests, "
              "per-trial sparse joint counts, the original conditional marginals and maxima. The earlier Follow-up 08 marginal "
              "distributions are a separate measurement. "
              "[Exact acquisition code](https://github.com/BeenoSun/CSE506-OS-project/commit/45b4f58b014b62e4bfb2cb9bf84a2875fb234bd9) · "
              "[Archived marginal statistics](README.md#archived-follow-up-08-marginal-statistics)", "",
              "## Reproduction", "",
              "From the repository root, render the panel and regenerate this report from the published counts with Matplotlib. "
              "The second command independently imports the six screened receipts on the measurement laptop.", "",
              "```sh", "python3 scripts/plot_joint_queues.py",
              "python3 scripts/plot_joint_queues.py --from-host /var/lib/cse506-followup12 --output-dir /tmp/cse506-queue-figure",
              "```", "",
              "To reproduce the acquisition on the prepared laptop, build the separate observer from the pinned B3 revision, "
              "inspect the assignments and run the six-trial controller. The controller reuses completed receipts on restart.", "",
              "```sh", "python3 scripts/build_sensitivity_control.py --joint-queues",
              "python3 -I scripts/run_joint_queues.py --plan",
              'pkexec --disable-internal-agent /usr/bin/python3 -I -B "$PWD/scripts/run_joint_queues.py" --run --uid "$(id -u)"',
              "```", ""]
    return "\n".join(lines)


def render(data, output, *, save_data=False):
    from plot_end_to_end_figure import STYLE, mpl, plt
    pooled = aggregate(data)
    output.mkdir(parents=True, exist_ok=True)
    with mpl.rc_context(STYLE), tempfile.TemporaryDirectory(dir=output) as stage:
        temp = Path(stage)
        fig = heatmaps(pooled)
        try:
            fig.savefig(temp / "joint-queues.pdf", metadata={"Title": "Joint dispatch queue occupancy",
                        "Creator": "CSE506 results preparation", "CreationDate": None, "ModDate": None})
            fig.savefig(temp / "joint-queues.png", dpi=360, metadata={"Software": "CSE506 results preparation"})
        finally:
            plt.close(fig)
        (temp / "joint-statistics.md").write_text(report(data, pooled))
        if save_data:
            (temp / DATA).write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")
        for artifact in temp.iterdir():
            artifact.replace(output / artifact.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--from-host", type=Path, help="import the six verified paired measurement receipts")
    source.add_argument("--data", type=Path, default=OUT / DATA)
    parser.add_argument("--output-dir", type=Path, default=OUT)
    args = parser.parse_args()
    data = collect(args.from_host) if args.from_host else json.loads(args.data.read_bytes())
    render(data, args.output_dir, save_data=args.from_host is not None)
