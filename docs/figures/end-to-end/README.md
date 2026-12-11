# End-to-end performance under CPU contention

## Main-text figure

Five concurrent agents shared two workload CPUs. At low and moderate contention, every replay policy’s median makespan was within 1.3% of its B1 reference. For the live mixed roster, B3’s median makespan was 1.163× B1 at low contention and 0.880× at moderate. Both live paired makespan intervals include zero. [Paired estimates](#live-paired-uncertainty)

![Low- and moderate-contention normalized completion times with standalone median makespan diamonds](main-text/preview.png)

**Paper caption.** Boxes show normalized individual completion times. The center line marks the median, whiskers extend to the most extreme observations within 1.5 interquartile ranges of the quartiles, and circles mark outliers. Adjacent diamonds show median five-agent makespan. The dashed line at 1.0 marks the matching EEVDF baseline. Replay axes span **0.96–1.03** with major ticks every 0.02, and the live axis spans **0.45–2.30**.

The panels include 255 replay completions from 51 trials and 199 live completions from 40 trials. Each vector panel is 1.68 × 1.60 inches. The preview places the four in a seven-inch row with a single policy key labeled B1 EEVDF, B2 Shared FIFO and B3 Ours. [Replay, tool-heavy](main-text/replay-tool-heavy.pdf) · [Replay, tool-light](main-text/replay-tool-light.pdf) · [Replay, mixed](main-text/replay-mixed.pdf) · [Live, mixed](main-text/live-mixed.pdf) · [Main-text legend](main-text/legend.pdf)

### Figure 3 with a vertical legend

The two-column version places the three policy swatches beside panel (d). It uses the four main-text PDFs and their original subcaptions. The paper caption above explains the boxes, diamonds and reference line. [Seven-inch preview](main-text/preview-vertical.png) · [Vertical vector legend](main-text/legend-vertical.pdf) · [Overleaf figure block](main-text/figure3-vertical.tex)

Load `graphicx` in the paper preamble and insert `\input{docs/figures/end-to-end/main-text/figure3-vertical.tex}` where Figure 3 belongs. The block scales one row to `\textwidth`. At seven inches each panel is 1.525 inches wide and the legend is 0.837 inches wide. The three panel gaps are 0.91 PDF points each, followed by 1.82 points before the legend. The legend is centered vertically against the plotting area. All four panels retain their native aspect ratios.

In a seven-inch, 10-point two-column article, the original layout and caption measured 205.16 PDF points high. The vertical version measured 168.94 points, saving **36.23 points (0.50 in, 12.8 mm)**. The same caption occupied four lines in both. The compiled figure fit the text width without overfull boxes. A different paper class can change the caption height.

From the repository root, rebuild with Matplotlib 3.11.2. The preview uses pdfLaTeX with `graphicx` and `preview` to assemble the five PDFs, then Poppler’s `pdftocairo` to render them at 320 dpi.

```sh
python3 scripts/plot_end_to_end_figure.py --vertical-layout
```

## Full-range figure and supporting statistics

The original figure includes low, moderate and high contention. Its replay axes span 0.92–1.34 and its live axis spans 0.45–2.30. Its diamonds carry the observed makespan ranges. [Full-range preview](preview.png) · [Replay, tool-heavy](replay-tool-heavy.pdf) · [Replay, tool-light](replay-tool-light.pdf) · [Replay, mixed](replay-mixed.pdf) · [Live, mixed](live-mixed.pdf) · [Full-range legend](legend.pdf)

**High contention for Discussion.** Relative to Linux EEVDF (B1), B3’s median replay makespan was 17.5% longer for tool-heavy, 20.4% longer for tool-light and 19.4% longer for mixed, with three trials per policy and roster. For the live mixed roster, B3’s median makespan was 13.0% longer. Its mean paired difference was +15.82 seconds (95% interval +2.74 to +31.15) across ten blocks on this laptop. Live trajectories include remote latency and budget admission waits. [High replay measurements](../../END_TO_END_RESULTS.md#clean-high-contention-comparisons) · [High live measurements and limitations](../../LIVE_EVALUATION_RESULTS.md#high-contention-live-evaluation)

The figure data gives each policy’s normalized makespan minimum, median and maximum under `panels → roster → load → policies → policy → makespan`. The 51 eligible low/moderate replay trial measurements are in the archived analysis’s `makespans` table. The 40 low/moderate and 20 high live measurements are in the non-pilot trial receipts’ `makespan_s` fields. The 27 clean high replay trial rows remain on the measurement host in `../followup09-local-evidence/fixed-trajectory/end-to-end-analysis.json`, under `makespans` with `contention` equal to `high`. [Normalized ranges](plot-data.json) · [Replay trial measurements](../../evidence/followup08-heavy/analysis.json) · [Low/moderate live receipts](../../evidence/followup10/status.json) · [High live receipts](../../evidence/followup10-high/status.json)

## Timing and sample counts

Each agent’s native elapsed time is divided by the B1 median for that same task, method, roster and contention level. The boxes pool these ratios across tasks and eligible repetitions. Their center line is the median. Whiskers reach the most extreme observations within 1.5 interquartile ranges of the quartiles. Circles show all observations outside those fences. Each diamond is the median five-agent trial makespan divided by its own matching B1 median. Makespan runs from the first native launch to the last exit.

Replay columns read **B1 / B2 / B3**. Live columns read **B1 / B3**. B1 is Linux EEVDF. B2 and B3 use the custom scheduler with preference off and on, respectively.

| Panel | Contention | Individual samples | Trial makespans | Median individual (× B1) | Median makespan (× B1) |
|---|---|---:|---:|---:|---:|
| Replay, tool-heavy | low | 15 / 15 / 15 | 3 / 3 / 3 | 1.000 / 1.000 / 1.003 | 1.000 / 1.001 / 1.002 |
| Replay, tool-heavy | moderate | 15 / 15 / 15 | 3 / 3 / 3 | 1.000 / 0.993 / 0.993 | 1.000 / 1.012 / 0.993 |
| Replay, tool-heavy | high | 15 / 15 / 15 | 3 / 3 / 3 | 1.000 / 1.207 / 1.228 | 1.000 / 1.122 / 1.175 |
| Replay, tool-light | low | 15 / 15 / 15 | 3 / 3 / 3 | 1.000 / 0.999 / 0.998 | 1.000 / 0.996 / 0.999 |
| Replay, tool-light | moderate | 10 / 10 / 10 | 2 / 2 / 2 | 1.000 / 0.996 / 0.997 | 1.000 / 0.997 / 0.995 |
| Replay, tool-light | high | 15 / 15 / 15 | 3 / 3 / 3 | 1.000 / 1.235 / 1.218 | 1.000 / 1.212 / 1.204 |
| Replay, mixed | low | 15 / 15 / 15 | 3 / 3 / 3 | 1.000 / 0.998 / 0.999 | 1.000 / 0.998 / 0.999 |
| Replay, mixed | moderate | 15 / 15 / 15 | 3 / 3 / 3 | 1.000 / 0.997 / 0.996 | 1.000 / 0.996 / 0.995 |
| Replay, mixed | high | 15 / 15 / 15 | 3 / 3 / 3 | 1.000 / 1.223 / 1.214 | 1.000 / 1.195 / 1.194 |
| Live, mixed | low | 50 / 50 | 10 / 10 | 1.000 / 1.031 | 1.000 / 1.163 |
| Live, mixed | moderate | 50 / 49 | 10 / 10 | 1.000 / 0.945 | 1.000 / 0.880 |
| Live, mixed | high | 50 / 50 | 10 / 10 | 1.000 / 1.121 | 1.000 / 1.130 |

**Replay.** Across 81 assigned comparisons, 402 of 405 agent histories verified and 404 patches matched their accepted references. The 78 fully verified trials contributed 390 individual timings. Three moderate tool-light trials failed a request-signature check, one per policy. B2 and B3 each had a pytest-9359 divergence in repetition 2. B1 had a sphinx-8713 divergence in repetition 3. All five agents from each failed trial were excluded from timing. The separate earlier high-load protocol had 0 of 27 valid trials. The full-range figure uses the 27 clean fixed-trajectory comparisons for high contention. Calibration, pilot, qualification, diagnostic and sensitivity runs are outside the figure. [Low and moderate replay](https://github.com/BeenoSun/CSE506-OS-project/blob/184eb77f2b94ca0d8407ca7375cc05246acdf820/docs/END_TO_END_RESULTS.md) · [High replay](../../END_TO_END_RESULTS.md#clean-high-contention-comparisons)

**Live.** All 60 comparative trials had five timed native processes. Across all three loads, 299 turns completed and contributed individual times, including turns with unresolved patches. One moderate B3 turn failed after a provider-stream error. Its process exit contributes to its trial makespan. There were zero native timeouts. SWE-bench accepted 287 of 300 submissions. Low B1/B3 solved 49/50 and 49/50, moderate solved 46/50 and 48/50, and high solved 50/50 and 45/50. Twelve patches were unresolved and one was empty. The one-agent pilot is excluded. [Live evaluation and grading](../../LIVE_EVALUATION_RESULTS.md)

## B1 normalization references

Task medians below are in seconds, in the following roster order. Task labels give the repository and SWE-bench issue number. The numeric evidence supplies the full instance identifiers and unrounded denominators. [Figure data](plot-data.json)

- **Tool-heavy** — matplotlib-23987, pytest-5495, astropy-6938, astropy-14995, sympy-18189.
- **Tool-light** — scikit-learn-13779, pytest-5692, sphinx-8713, pytest-9359, scikit-learn-15535.
- **Mixed** — matplotlib-23987, pytest-5692, astropy-6938, pytest-9359, sympy-18189.

| Panel | Contention | B1 samples per task and per makespan | Five task medians (s), roster order | Makespan median (s) |
|---|---|---:|---|---:|
| Replay, tool-heavy | low | 3 | 86.327 / 42.605 / 40.772 / 47.700 / 52.223 | 86.327 |
| Replay, tool-heavy | moderate | 3 | 86.595 / 43.840 / 41.980 / 49.263 / 53.702 | 86.595 |
| Replay, tool-heavy | high | 3 | 100.889 / 55.298 / 51.299 / 60.989 / 65.855 | 100.893 |
| Replay, tool-light | low | 3 | 41.620 / 46.931 / 54.772 / 50.999 / 46.936 | 54.774 |
| Replay, tool-light | moderate | 2 | 42.889 / 48.050 / 56.068 / 52.412 / 48.338 | 56.069 |
| Replay, tool-light | high | 3 | 51.408 / 56.779 / 66.756 / 61.709 / 56.065 | 66.764 |
| Replay, mixed | low | 3 | 86.560 / 46.660 / 40.968 / 51.159 / 52.266 | 86.560 |
| Replay, mixed | moderate | 3 | 88.140 / 47.813 / 41.790 / 52.101 / 53.541 | 88.140 |
| Replay, mixed | high | 3 | 98.583 / 57.569 / 50.044 / 62.142 / 66.614 | 98.583 |
| Live, mixed | low | 10 | 103.773 / 67.587 / 69.728 / 86.022 / 69.317 | 105.788 |
| Live, mixed | moderate | 10 | 114.202 / 79.803 / 74.956 / 86.924 / 72.759 | 119.916 |
| Live, mixed | high | 10 | 128.944 / 99.666 / 97.932 / 113.390 / 110.440 | 135.375 |

## Live paired uncertainty

Each entry gives the mean B3 minus B1 difference and its published 95% bootstrap interval. Each load has ten paired blocks. The original analysis resampled whole blocks 10,000 times with seed 50610, keeping the five concurrent agents together. These estimates are in seconds or percentage points. The figure’s diamonds show normalized medians. Only the high-load makespan interval lies entirely above zero. [Low and moderate estimates](../../evidence/followup10/analysis.json) · [High estimates](../../evidence/followup10-high/analysis.json)

| Outcome | Low | Moderate | High |
|---|---:|---:|---:|
| Makespan (s) | 12.80 [−0.41, 25.82] | −8.48 [−25.71, 16.33] | 15.82 [2.74, 31.15] |
| Mean time to exit, all five agents (s) | 2.90 [−1.54, 7.53] | −4.68 [−11.03, 1.83] | 11.19 [4.86, 19.16] |
| Mean completed-agent time (s) | 2.90 [−1.54, 7.53] | −3.55 [−8.45, 2.10] | 11.19 [4.86, 19.16] |
| Native completion (percentage points) | 0.00 [0.00, 0.00] | −2.00 [−6.00, 0.00] | 0.00 [0.00, 0.00] |
| SWE-bench acceptance (percentage points) | 0.00 [−6.00, 6.00] | 4.00 [−6.00, 12.00] | −10.00 [−16.00, −4.00] |
| Total relay admission delay (s) | 4.30 [−2.75, 12.36] | −6.32 [−20.16, 4.90] | −12.89 [−29.42, 12.85] |
| Wait after a reservation refusal (s) | — | — | −12.88 [−29.40, 12.81] |

The measurements cover one laptop and a selected roster. Low load used no workers, moderate used four workers active for 10 of every 40 ms, and high used four continuously runnable workers. The high replay protocol permits differences in ordinary tool output while verifying actual tool execution, exit outcomes and accepted patches. Earlier replay checked output signatures more strictly. Each load uses its own references. Cross-load comparisons span acquisition periods and replay protocols. Live trajectories also include adaptive tool use, remote latency and admission delay from shared budget reservations. The high live phase inherited an outstanding reservation. [Replay comparability](../../END_TO_END_RESULTS.md#comparability-with-follow-up-08) · [Live acquisition conditions](../../LIVE_EVALUATION_RESULTS.md#inference-tool-use-and-budget)

## Reproduction

From the repository root, the first command renders the paper panels in `main-text/`. The second renders the full-range set in the parent figure directory. Both use the same published JSON and run offline with Matplotlib 3.11.2 and NumPy 2.5.5.

```sh
/tmp/cse506-followup08-figure-venv/bin/python scripts/plot_end_to_end_figure.py --main-text
/tmp/cse506-followup08-figure-venv/bin/python scripts/plot_end_to_end_figure.py
```

To verify the reduction on the measurement host, the first Python command reads the two protected live receipt directories and emits grouped statistics. The second combines that output with the original replay clocks. Both are offline and read-only. The public JSON holds the source fingerprints, B1 references, counts, quartiles, whisker endpoints, unattributed outlier ratios, makespan ranges and the original live paired estimates.

```sh
work=$(mktemp -d)
pkexec --disable-internal-agent /usr/bin/python3 -I -B "$PWD/scripts/prepare_end_to_end_data.py" --live > "$work/live.json"
python3 -B scripts/prepare_end_to_end_data.py --assemble "$work/live.json" > "$work/plot-data.json"
cmp "$work/plot-data.json" docs/figures/end-to-end/plot-data.json
```

The reducer checks each live trial against its published completion counts, grade counts, elapsed-time distribution and makespan. It checks the replay ratios and sample counts against their published analyses. The high replay source is the final host checkpoint at `/var/lib/cse506-followup09/status.json`. The `--high-replay` option accepts a local copy with the same SHA-256. [Data reducer](../../../scripts/prepare_end_to_end_data.py) · [Plotting code](../../../scripts/plot_end_to_end_figure.py)
