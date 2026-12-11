# Scheduling effectiveness

## Figure 4 with vertical keys

The queue scale sits immediately after panel (b), and the five-entry latency key follows panel (d). Both keys fit inside the height of the plots. A heatmap cell gives the percentage of B3 dispatch observations **among those with both queues nonempty** that had the indicated pair of queue lengths. The shared scale uses the original colormap and square-root normalization over 0–25%, with ticks at 0%, 1%, 4%, 9%, 16% and 25%. [Vector queue scale](panels/queue-scale-vertical.pdf) · [Vector latency key](panels/latency-key-vertical.pdf) · [Overleaf figure block](panels/figure4-vertical.tex)

![Figure 4 at seven-inch paper width, with the color scale between the heatmaps and latency panels, and the latency legend at the far right](panels/preview-vertical.png)

Load `graphicx` in the paper preamble and place this line where the double-column figure belongs. The block includes the subcaptions and paper caption. If the graphics live elsewhere on Overleaf, set `\PaperPanelDir` to their directory before including the block.

```tex
\input{docs/figures/scheduling-effectiveness/panels/figure4-vertical.tex}
```

At a seven-inch `\textwidth`, the inclusion widths from left to right are **1.298, 1.298, 0.308, 1.633, 1.633 and 0.772 inches**. The block scales the native PDFs and the five intervening gaps together. Before scaling, the gaps are 0, 1, 2, 0 and 2 PDF points (72 per inch). Relative to the panel bottoms, the color scale is raised by 25.13 native points so both ends coincide with the heatmap axes. The latency key is raised by 47.75 points to center it on the plotting area. The panel scale is 83.74%, with no trimming or change in aspect ratio.

| Height at seven-inch width | Horizontal keys | Vertical keys | Saved |
|---|---:|---:|---:|
| Panels, keys and subcaptions | 2.23 in | 1.45 in | 0.78 in |
| Including a one-line reference caption for the original and the revised two-line caption | 2.57 in | 1.90 in | **0.67 in** |
| Including the revised two-line caption in both layouts | 2.73 in | 1.90 in | 0.83 in |

The heights come from cropped pdfLaTeX output using a two-column, 10-point `article` at seven inches. The original reference uses the archived preview and a short caption identifying the policies. The revised caption also defines the denominator. The final paper class and its float spacing can change the saving. The compiled preview embeds the four original panel PDFs directly. Both keys are vector graphics, all labels fit, and the colorbar endpoints align with both heatmaps. [Original horizontal layout](#overleaf-panels)

From the repository root, use Matplotlib 3.11.2, pdfLaTeX with `graphicx` and `preview`, and Poppler’s `pdftocairo` to rebuild the two vertical keys and the 320-dpi preview from the published assets.

```sh
python3 scripts/plot_scheduling_panels.py --vertical-layout
```

## Overleaf panels

The four PDFs below form a seven-inch row at native size. The two heatmaps use identical axes and the same percentage scale. The two latency panels share scheduler colors and percentile shapes. [Queue color scale](panels/queue-scale.pdf) · [Scheduler and percentile key](panels/latency-key.pdf)

| Panel | Independent vector PDF | Native width | Supporting statistics |
|---|---|---:|---|
| (a) | [Queue occupancy, low](panels/queue-low.pdf) | 1.55 in | [Joint counts](joint-statistics.md) |
| (b) | [Queue occupancy, moderate](panels/queue-moderate.pdf) | 1.55 in | [Joint counts](joint-statistics.md) |
| (c) | [Wakeup to first execution](panels/wake-latency.pdf) | 1.95 in | [Event counts and percentiles](wake-statistics.md) |
| (d) | [Workflow transition latency](panels/transition-latency.pdf) | 1.95 in | [Timing boundaries, counts and policy comparisons](panels/transition-statistics.md) |

![Four-panel preview showing queue occupancy, wakeup latency and workflow transition latency](panels/preview.png)

In Overleaf, include the PDFs in the order above and supply the subcaptions in LaTeX. Panel (c) uses a logarithmic scale labeled at 0.01, 0.1, 1 and 10 ms. Panel (d) uses a linear millisecond scale. At moderate contention, B3 shortened both application-level medians relative to B2, while M2 P95 rose from 363.74 to 413.57 ms and M3 P95 rose from 245.07 to 260.65 ms. [Standalone wakeup preview](panels/wake-latency.png) · [Standalone transition preview](panels/transition-latency.png)

From the repository root, the first command rebuilds the four panels, both keys, the preview and the transition report from the published grouped data. The second also reconstructs the transition data from the 18 checksum-verified archives on the measurement laptop. Use Python with Matplotlib 3.11.2 to reproduce the published files byte for byte. [Renderer](../../../scripts/plot_scheduling_panels.py) · [Archived data reducer](../../../scripts/report_transition_latency.py)

```sh
python3 scripts/plot_scheduling_panels.py
python3 scripts/plot_scheduling_panels.py --from-archive /var/lib/cse506-followup09/archive --output-dir /tmp/cse506-workflow-figure
```

## Joint queue occupancy at dispatch

The paper panel compares the normal and preferred queue lengths observed in the same B3 dispatch callback. The horizontal axis gives normal length and the vertical axis gives preferred length. Both panels use the same color scale. The dispatches below the dashed diagonal had a shorter preferred queue in the exact-length bins. [Paper PDF](joint-queues.pdf) · [Per-trial and pooled statistics](joint-statistics.md) · [Paired counts](joint-queue-data.json)

![Joint dispatch queue lengths under low and moderate contention, shown on a shared percentage scale](joint-queues.png)

## Wakeup to first execution

The archived Follow-up 08 kernel observer captured 116,483 qualifying wakeups across B2 and B3. At moderate contention, REQUEST_READY P95 was 5.902 ms under B2 and 0.183 ms under B3. RESPONSE_READY P95 was 5.187 ms and 2.525 ms, respectively. [Paper PDF](wake-latency.pdf) · [Exact statistics, coverage and reproduction](wake-statistics.md) · [Shared scheduler color key](../end-to-end/main-text/legend.pdf)

![Wakeup-to-running P50 and P95 in milliseconds for B2 and B3, grouped by readiness signal and contention](wake-latency.png)

## Archived Follow-up 08 marginal statistics

The six earlier Follow-up 08 trials recorded each queue’s length distribution separately. When B3 observed both shared dispatch queues occupied, the normal queue’s median length was **3 tasks** at both loads. The preferred queue’s median was **2 tasks** at low contention and **1 task** at moderate contention. Its 95th percentile was **4 tasks** at both loads. [Supplemental CDF](queue-length.pdf) · [Pooled marginal histogram counts](queue-length-data.json)

![Four empirical queue-length CDFs for the normal and preferred queues at low and moderate contention](queue-length.png)

At each integer length, a step gives the fraction of qualifying dispatch observations with at most that many tasks in the indicated queue. Blue denotes normal and orange denotes preferred. Dashed curves show low contention and solid curves show moderate contention.

| CPU contention | Verified trials | All dispatch samples | Both queues nonempty | Share of samples | Normal median / p95 / max (tasks) | Preferred median / p95 / max (tasks) |
|---|---:|---:|---:|---:|---:|---:|
| Low | 3 | 822,064 | 57,028 | 6.94% | 3 / 7 / 18 | 2 / 4 / 8 |
| Moderate | 3 | 873,272 | 112,666 | 12.90% | 3 / 8 / 21 | 1 / 4 / 10 |

Each qualifying dispatch contributes once to each queue’s histogram. The curves pool integer bin counts across the three repetitions before dividing by the number of qualifying dispatches. The median and p95 are nearest-rank order statistics. The percentages weight dispatch events equally, so periods with more dispatches contribute more samples per second. The kernel reads the normal queue first and the preferred queue immediately afterward, so queue membership can change between the reads. All six trials reported zero read errors. The final bin covers lengths of **64 or more**. All four conditional histograms had zero observations in that bin. [Kernel sampler](../../../src/scx_agent.bpf.c) · [Published queue results](../../SCHEDULING_EFFECTIVENESS_RESULTS.md#queue-depth-in-the-mixed-roster)

### Sources and reproduction

The histogram counts come from the original scheduler’s `queue_depths.both.normal` and `queue_depths.both.preferred` arrays, retained in six checksum-verified Follow-up 09 archive files for validated Follow-up 08 mixed-roster policy trials. The Follow-up 08 checkpoint calls the duty-cycled setting `high`; the scheduling report labels those same three trials *moderate*. The later continuous-worker campaign is a separate collection. The reducer checks each archive against the checkpoint, then checks the pooled denominators and conditional percentiles against the published scheduling aggregate. The figure data records the archive digests in repetition order and retains all 65 bins per curve. [Trial checkpoint](../../evidence/followup08-reliability/snapshot.json) · [Scheduling aggregate](../../evidence/followup09/scheduling-aggregate.json) · [Reducer and renderer](../../../scripts/plot_queue_length.py)

From the repository root, render the PDF and PNG offline from the published counts with Matplotlib 3.11.2. On the measurement laptop the plotting environment is available at `/tmp/cse506-followup08-figure-venv/bin/python`.

```sh
python scripts/plot_queue_length.py
```

To reproduce the counts on the laptop, rebuild from the retained archives in a temporary directory and compare the outputs.

```sh
queue_output=$(mktemp -d)
/tmp/cse506-followup08-figure-venv/bin/python scripts/plot_queue_length.py \
  --from-archive /var/lib/cse506-followup09/archive --output-dir "$queue_output"
for artifact in queue-length-data.json queue-length.pdf queue-length.png; do
  cmp "$queue_output/$artifact" "docs/figures/scheduling-effectiveness/$artifact" || exit 1
done
```
