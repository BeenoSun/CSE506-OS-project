#!/usr/bin/env python3
"""Render the isolated Follow-up 13 kernel and user-space costs at single-column size."""
import argparse
from pathlib import Path
import sys

OUT = Path(__file__).resolve().parent
ROOT = OUT.parents[3]
sys.path.insert(0, str(ROOT / "experiments/followup13_isolated"))
from report_isolated import verify_release
sys.path.insert(0, str(OUT.parent))
from plot_scheduler_overhead import STYLE, draw, mpl, save_pdf


def render(data_path, output):
    data = verify_release(data_path)
    # The release verifier requires measurements for every steady-state BPF program.
    pooled = dict(data["pooled"], missing_programs=[])
    output.mkdir(parents=True, exist_ok=True)
    with mpl.rc_context(STYLE):
        figure, _ = draw(pooled)
        figure.savefig(output / "preview.png", dpi=300)
        save_pdf(figure, output / "overhead.pdf", "Scheduler CPU cost of the isolated B3 measurement variant")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=OUT / "data.json")
    parser.add_argument("--output", type=Path, default=OUT)
    args = parser.parse_args()
    render(args.data, args.output)
