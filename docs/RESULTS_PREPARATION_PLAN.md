# Results Preparation Plan

Prepare publication-ready figures, tables and supporting statistics for the final report using existing experimental evidence. Keep this plan separate from `IMPLEMENTATION_PLAN.md`. Add preparation tasks in the order in which their corresponding experiments are discussed for the report. Do not launch new experiments unless separately requested.

## Preparation 01 — End-to-end performance figure (2026-12-09)

### Data and measurements

Use the validated [low/moderate replay results](https://github.com/BeenoSun/CSE506-OS-project/blob/184eb77f2b94ca0d8407ca7375cc05246acdf820/docs/END_TO_END_RESULTS.md), [high-contention replay results](END_TO_END_RESULTS.md), and [live evaluation](LIVE_EVALUATION_RESULTS.md).

Produce four independent panels covering low, moderate and high contention:

- Replay: tool-heavy (B1/B2/B3).
- Replay: tool-light (B1/B2/B3).
- Replay: mixed (B1/B2/B3).
- Live: mixed (B1/B3).

Use the existing timing definitions and validation/exclusion rules. Normalize individual completion times by the median B1 completion time of the matching task within the same execution methodology, composition and contention setting. Normalize trial makespan separately by the corresponding median B1 makespan. Use actual individual and trial observations, not reconstructed distributions from aggregate medians. Preserve source provenance, report failures and sample counts, and retain the existing paired-block uncertainty estimates for live execution. Use local evidence where required; publish only permitted derived data.

### Figure requirements

- Narrow Tukey-style boxplots (1.5 IQR whiskers, visible outliers) for normalized individual completion times; adjacent diamond markers with min–max whiskers for normalized median makespan.
- X-axis: CPU contention (Low, Mod., High). Y-axis: Normalized time. Dashed reference at 1.0.
- Compact, consistently styled panels suitable for a single horizontal row spanning both columns of a USENIX paper (approximately 0.24 text width each). Keep labels readable at final placement size.
- No internal titles, repeated legends or unnecessary annotations. Provide one separate shared legend explaining policies and both graphical encodings.
- Use common y-axis limits for replay panels; the live panel may have a different clearly labeled scale if needed. Do not clip observations.

### Deliverables

Save four separate vector PDFs, a shared legend PDF, a combined preview, reproducible plotting code, and a concise data summary with normalization references, sample counts, descriptive comparisons, correctness outcomes and relevant limitations. Place outputs in a clearly documented directory. Use tool-heavy/tool-light terminology in all publication-facing outputs. Choose plotting and layout details freely. No new experiments or paid inference.

Completed December 9 using 390 replay and 299 live individual completion times, with 78 replay and 60 live makespans. [Figure, statistics and reproduction](figures/end-to-end/README.md)

### Revision — Main-text panels (2026-12-09)

Retain the existing four-panel horizontal layout, visual encodings and shared legend, but show only low and moderate contention in all four paper panels. The full-range replay axes obscure the small differences at these loads.

- Use a common replay y-axis of 0.96–1.03 with 0.02 tick spacing. Set a separate data-appropriate live y-axis. Preserve every observation and make the different axis scales clear.
- Redistribute the groups and policies across the available horizontal space; preserve narrow boxes, adjacent makespan diamonds, axis labels and the 1.0 reference. No internal titles or redundant annotations.
- In all four revised paper panels, show makespan as a standalone median diamond, without min–max whiskers or other error bars. Update the shared legend accordingly. Retain the individual-time Tukey boxplot whiskers and outliers. Preserve makespan ranges, per-trial measurements and live paired uncertainty estimates in the supporting statistics.
- Use concise, intuitive policy labels in the shared legend: `B1 EEVDF`, `B2 Shared FIFO`, and `B3 Ours`. Avoid the internal names `Preference off` and `Refined preference`. Retain only these three entries, arranged in one compact row; omit separate entries for boxplots, diamonds, and the reference line, which will be explained in the paper caption or main text. Crop excess legend whitespace.
- Regenerate the four vector PDFs, legend as needed, combined preview and reproduction code. Preserve the original full-range figures and complete statistics, with clear paths to both versions. Do not change normalization, eligibility rules or measurements.
- The final report will explicitly discuss high-contention replay and live outcomes in Discussion, including performance degradation relative to EEVDF and relevant uncertainty/limitations. Retain the supporting high-contention statistics for that purpose. This is a presentation revision, not an experimental exclusion. No new experiments.

Completed December 9. The paper panels show low and moderate contention with standalone median makespan diamonds and a single-row, three-policy legend. [Revised paper figure](figures/end-to-end/README.md#main-text-figure) · [Original full-range figure and Discussion statistics](figures/end-to-end/README.md#full-range-figure-and-supporting-statistics)

### Revision — Vertical shared legend for Figure 3 (2026-12-10)

Apply the same compact legend placement as the Figure 4 layout revision below to reduce the height of the main-text end-to-end figure. This is a layout-only revision.

- Generate a single-column vertical policy legend immediately to the right of panel (d). Keep all three original entries in order: B1 EEVDF, B2 Shared FIFO, B3 Ours. Preserve the exact existing colors, marker/patch styles, and readable font size; minimize padding and inter-entry spacing. Match the policy entries in the new Figure 4 legend. Do not add boxplot, makespan diamond, or reference-line entries; those encodings remain explained by the existing caption.
- Assemble the existing four main-text panel PDFs (replay tool-heavy, replay tool-light, replay mixed, live mixed), followed by the vertical legend, in a single row spanning both paper columns. Preserve the four panel PDFs, axes, observations, normalization, visual encodings, and existing subcaptions. Retain the current panel display widths where practical; if space is tight, first reduce excess horizontal gaps, then adjust inclusion widths proportionally while prioritizing legibility. The legend must not add to the total figure height.
- Reuse `scripts/plot_end_to_end_figure.py` to export a separately named, tightly cropped vector legend (e.g., `figures/end-to-end/main-text/legend-vertical.pdf`) and a combined preview of the actual panels and new legend at the intended paper width. Provide a reproducible command, recommended LaTeX widths, gaps and vertical alignment (or a ready-to-paste figure block), and the estimated vertical space savings compared with the current Overleaf assembly. Check for clipping, overlaps and readability. Preserve the horizontal legend, original preview, individual panel PDFs, full-range figure and supporting statistics.

No caption changes, new experiments, data processing or performance comparisons are required. Complete this small revision alongside the Figure 4 vertical-key revision.

Completed December 10. With the original four-line caption, the seven-inch Figure 3 saves 0.50 inches by moving its policy key to the right of panel (d). [Figure 3 assembly and measurements](figures/end-to-end/README.md#figure-3-with-a-vertical-legend) · [Typeset preview](figures/end-to-end/main-text/preview-vertical.png)

## Preparation 02 — Scheduling effectiveness figure (2026-12-09)

Prepare a consolidated figure connecting queue lengths, wakeup-to-running latency and workflow transition latency. Focus on mixed-workload replay under low and moderate contention. Prepare four individual panels: two queue occupancy heatmaps, one wakeup-latency plot, and one transition-latency plot.

### Joint queue length panel

Use the new joint occupancy measurements from [Follow-up 12](IMPLEMENTATION_PLAN.md#follow-up-12--joint-queue-occupancy-2026-12-09), replacing the previously proposed marginal CDF. Plot two compact heatmaps (low and moderate contention) for B3 mixed-workload replay, conditioned on both queues being nonempty.

- X-axis: Normal queue length; Y-axis: Preferred queue length. Each cell shows the fraction (or percentage) of both-nonempty dispatch observations with that queue-length pair. Use integer bins, identical axes and a common color scale across the two heatmaps. Mark the equal-length diagonal; handle rare large values with explicit overflow bins rather than clipping them. Do not infer the ordering of two overflowed lengths from their displayed bins.
- Choose the displayed range based on the measured distribution and readability. Keep labels and a shared color scale compact; omit redundant internal titles.
- Report exact fractions with preferred length shorter than, equal to, or longer than normal length, along with both-nonempty fractions and sample counts for each load. Use the raw ordering counts before binning. Retain the archived Follow-up 08 marginal statistics separately; do not require new trials to reproduce the old counts exactly.
- Save independent vector PDFs (or one combined queue panel), preview, plotting code and supporting statistics with source provenance. No additional experiments beyond Follow-up 12.

Completed December 9 using six validated Follow-up 12 trials. The preferred queue was shorter in 70.44% of both-nonempty dispatch observations at low contention and 78.22% at moderate contention. [Queue heatmaps](figures/scheduling-effectiveness/joint-queues.pdf) · [Counts and reproduction](figures/scheduling-effectiveness/joint-statistics.md)

### Wakeup-to-running latency panel

Use the validated Follow-up 08 mixed-workload replay measurements for B2 and B3 under low and moderate contention. Compare the same in-kernel observation method across policies; do not mix the separate passive-observer measurements. For each readiness type, measure the latency from a classified wakeup at `sched_waking` to that thread's first execution. Include all captured qualifying wakeups regardless of admission; the observation unit is a wakeup event, not a unique thread, all process-level preference admissions, or all queue entries.

- One compact grouped point plot: contention (Low, Mod.) grouped within RESPONSE_READY and REQUEST_READY; P50 and P95 latency in milliseconds on a logarithmic y-axis. Use consistent B2/B3 policy colors and distinct marker shapes for P50/P95 (open circle and diamond). No error bars or internal title.
- Use a compact percentile key, and reuse the shared scheduler color key where feasible. Preserve the sample counts, exact percentile values, measurement boundaries, observation limits and relevant comparisons in the supporting statistics. Do not claim a direct comparison with EEVDF in this panel.
- Save an independent vector PDF, preview and reproducible plotting code. No new experiments for this panel.

Completed December 9 from 116,483 archived kernel wakeup pairs across 12 validated Follow-up 08 trials. [Wakeup latency panel](figures/scheduling-effectiveness/wake-latency.pdf) · [Exact statistics and reproduction](figures/scheduling-effectiveness/wake-statistics.md)

The standalone and Overleaf wakeup panels label each decade from 0.01 to 10 ms. [Overleaf wakeup panel](figures/scheduling-effectiveness/panels/wake-latency.pdf)

### Workflow transition latency panel

Use existing Follow-up 08 mixed-workload replay measurements under low and moderate contention for B1, B2 and B3, with the same application-level observation method and matching rules. Report both P50 and P95 of M2 and M3 in milliseconds.

- M2 (LLM-to-tool): elapsed time from the replay endpoint's flush of the `response.completed` event to the observed start of the first local tool requested by that response.
- M3 (tool-to-LLM): elapsed time from the observed completion of the last local tool in the response's tool batch to receipt of the next LLM request at the replay endpoint.
- Use one compact grouped point plot, with Low/Mod. contention groups within each transition type. Use a linear y-axis, the same B1/B2/B3 colors as Preparation 01, and open circles for P50 and diamonds for P95, consistent with the wakeup-latency panel. No error bars or internal title. Choose spacing and axis ticks for legibility; do not clip or selectively omit values.
- Retain exact percentile values, sample counts, timing boundaries, matching/exclusion rules and relative changes in the supporting statistics. Preserve the distinction between application-level transition latency (including lifecycle observation costs) and pure scheduling delay. M2 does not capture the full streaming interval. Report mixed P95 outcomes as well as median improvements.
- Save a separate vector PDF, preview and reproducible plotting code. Use archived measurements only; no new experiments.

Completed December 9 from 18 verified mixed-workload trials, with 1,008 matched batches contributing to each metric. [Workflow transition panel](figures/scheduling-effectiveness/panels/transition-latency.pdf) · [Exact statistics and comparisons](figures/scheduling-effectiveness/panels/transition-statistics.md)

### Consolidated figure deliverables

Provide four actual panels as independent vector PDFs for assembly in Overleaf: (a) joint queue occupancy, low contention; (b) joint queue occupancy, moderate contention; (c) wakeup-to-running latency; (d) workflow transition latency. Keep the existing combined queue heatmap PDF as well; export its two heatmaps separately from the same data with identical axes and a common color scale. Supply a shared color-scale/legend asset as needed, a combined preview, and supporting statistics. Keep the panels compact, omit internal panel titles (captions will be supplied in LaTeX), and share scheduler and percentile keys between the latency panels where practical. Preserve existing completed outputs and statistics.

Completed December 9. [Four independent PDFs, shared keys and reproduction](figures/scheduling-effectiveness/README.md#overleaf-panels) · [Combined preview](figures/scheduling-effectiveness/panels/preview.png)

### Revision — Vertical shared legends for Figure 4 (2026-12-10)

To reduce the height of Figure 4 in the five-page final report, move its two shared keys from the top of the figure into the horizontal space alongside the existing four panels. This is a layout-only revision; retain the completed measurements, four panel PDFs and original horizontal keys.

- **Queue color scale:** Generate a narrow vertical colorbar immediately after panel (b), between the heatmaps and the latency plots. Preserve the exact original colormap, nonlinear normalization, range and tick locations (0, 1, 4, 9, 16, 25). Label the ticks as 0%, 1%, 4%, 9%, 16% and 25%, without a separate percent symbol, title or extra vertical space above the bar. Align the colorbar with the heatmap plotting area as closely as possible. Preserve the original statistical meaning: the percentage of dispatch observations with both queues nonempty that have the corresponding pair of queue lengths; the paper caption will explain this denominator.
- **Latency legend:** Place a single-column vertical legend at the far right of the entire figure, immediately after panel (d), not between (b) and (c). Retain all five original entries, in order: B1 EEVDF, B2 Shared FIFO, B3 Ours, P50, P95. Keep the existing policy colors and percentile marker styles. Do not abbreviate the policy names to B1/B2/B3 alone. Minimize padding and inter-entry spacing without compromising readability.
- **Assembly:** Keep the order (a), (b), vertical color scale, (c), (d), vertical latency legend in one row spanning both paper columns. Use the existing four independent panel PDFs unchanged. Preserve their displayed size, aspect ratios, axis labels and font readability as much as the available width permits; if needed, adjust LaTeX inclusion widths proportionally and remove excess horizontal spacing rather than change the panel contents. Prefer readable text to preserving exact previous inclusion widths. Neither legend should increase the total figure height or require a dedicated legend row.
- **Deliverables:** Reuse `scripts/plot_scheduling_panels.py` and the existing plotted data/style to produce two separately named, tightly cropped vector PDFs (e.g., `figures/scheduling-effectiveness/panels/queue-scale-vertical.pdf` and `latency-key-vertical.pdf`), a combined preview of the actual four panels with the new keys and subcaptions at the intended full-paper width, and a reproducible plotting command. Provide the precise recommended LaTeX inclusion widths, gaps and vertical-alignment settings (or a ready-to-paste `figure*` block) so the assembly fits within `\textwidth`. Estimate the vertical space saved at that placement size, including any change in caption length. Check the preview for overlaps, clipping and readable labels. Keep the existing horizontal assets, original preview, panel PDFs and statistics unchanged.

Matplotlib's [colorbar API](https://matplotlib.org/stable/api/colorbar_api.html) supports vertical orientation and explicit tick positions and labels. Choose the exact geometry freely. No new experiments, data extraction or changes to the measured results are needed.

Completed December 10. At seven inches wide, the vertical layout with its two-line caption measures 1.90 inches high. It saves 0.67 inches against the original layout with a one-line reference caption. [Figure 4 assembly and measurements](figures/scheduling-effectiveness/README.md#figure-4-with-vertical-keys) · [Typeset preview](figures/scheduling-effectiveness/panels/preview-vertical.png)

## Preparation 03 — Design sensitivity figure (2026-12-09)

Use the validated [Follow-up 11 results](DESIGN_SENSITIVITY_RESULTS.md) and [numeric evidence](evidence/followup11/analysis.json) to prepare one compact, single-column figure containing two side-by-side panels. Report readiness-signal ablation in text only. This is a results-preparation task, not a new experiment.

### Readiness-signal ablation — text only

Retain the existing results and supporting statistics; no dedicated panel. For the moderate-contention signal comparison, prioritize the supplemental matched-classifier results over the original ablation, since the supplemental comparison keeps classifier work active after the recording cap in every arm. Report relevant wakeup/transition latency and end-to-end observations concisely, including mixed outcomes; do not overstate the expected signal-specific latency reductions or treat the small number of repetitions as conclusive.

### Panel (a) — Response admission-budget sensitivity

Use the original FU11 moderate-contention mixed-workload replay trials with both readiness preferences enabled (B3), response budgets 1, 4 (default), and 8, and a fixed 2 ms slice. Keep the same validated trial selection for all metrics. The varied budget is the response admission budget, not a cap on request continuations.

- X-axis: Response admission budget (1, 4, 8). Left y-axis: absolute completion time (s). Show actual individual agent times as narrow Tukey-style boxplots (1.5 IQR whiskers and visible outliers), with adjacent standalone diamonds for the median trial makespan, without makespan whiskers or error bars, matching the revised Preparation 01 / Figure 3 convention. Use the existing B3 color.
- Right y-axis: Preferred admissions (%). Overlay a contrasting dashed line with square markers showing the preferred admission ratio for each budget. Use clearly labeled percentage ticks and a compact key. Keep both metrics in this one panel rather than using a separate admission-count panel.
- Define the preferred admission ratio as total preferred-queue admission events divided by the sum of preferred- and normal-queue admission events. Recover the full-trial terminal counter values from the original retained trial receipts under `/var/lib/cse506-followup11`. In the enqueue implementation (`src/scx_agent.bpf.c`), `STAT_ENQUEUE` counts insertions into either custom queue and `STAT_NORMAL_ENQUEUE` counts normal insertions; derive preferred admissions as their difference. Verify the counter mapping, scope and reset/delta semantics against the acquisition code, reconcile preferred counts with the validated policy admission totals (response plus request), and investigate any discrepancy rather than silently assuming equivalence.
- Pool the numerator and denominator across the three validated repetitions at each budget: 100 × sum(preferred admissions) / sum(total custom-queue admissions). Preserve per-trial and pooled total, normal and preferred counts and ratios in the supporting statistics. Repeated admissions of the same thread count as separate events. The denominator covers entries into the two custom queues, not unique threads, classified wakeups, capped runtime observations, dispatch samples or all Linux scheduling events. Do not substitute any of those other denominators. If receipts are missing or inconsistent, document the blocker rather than inventing a ratio or rerunning trials.
- Recover all actual individual completion times and per-trial makespans from the archived trial evidence. Do not reconstruct boxplot quartiles or whiskers from published aggregate summaries.
- Assess whether the admission ratio changes substantially while end-to-end performance remains broadly stable; do not assume the ratio trend before recovering the denominator or claim that budget 4 is optimal.

### Panel (b) — Time-slice sensitivity

Use the original FU11 high-contention mixed-workload replay trials comparing B2 (both preferences disabled) and B3 (both enabled) at configured slices 1, 2 (default), and 4 ms, holding the response budget at 4 and other workload/configuration parameters fixed.

- X-axis: Time slice (ms), grouped by 1, 2, 4. Y-axis: absolute completion time (s). Use side-by-side B2/B3 Tukey-style individual-time boxplots and adjacent standalone median makespan diamonds without makespan whiskers, using the same policy colors and visual conventions as Preparation 01. Use measured observations only.
- Do not add wakeup latency, transition latency, queue admissions or effective time-slice measurements to the panel. Retain those values in supporting statistics when relevant.
- Convey the shared sensitivity of B2 and B3 to scheduling granularity under high contention, rather than claiming that the observed trend is specific to our preference mechanism or establishes a causal explanation. Clearly distinguish this high-contention experiment from panel (a)'s moderate-contention experiment.

### Deliverables

- Two independent publication-ready vector PDFs and a combined side-by-side preview suitable for one column of the paper. Omit internal titles; use concise axis labels and readable ticks at final placement size. Reuse the existing scheduler color key where practical (B2 Shared FIFO, B3 Ours), with a compact admission-ratio key as needed. Explain the boxplot and diamond encodings and explicitly identify each panel's contention level in the paper caption.
- Reproducible extraction and plotting code, plus a concise data summary with per-trial and pooled admission accounting, actual timing observations or permitted derived data, sample counts, validation status, source provenance and descriptive comparisons. Record any data-recovery limitations and retain the signal-ablation results for the text.
- Place outputs under a clearly documented directory (e.g., `docs/figures/design-sensitivity/`). Use archived evidence only; no new trials, scheduler changes, or paid inference. Do not modify completed Preparation 01 or 02 outputs.

Completed December 9 using 27 archived trials and the 12-trial matched-classifier supplement. [Paper caption, panels and ablation text](figures/design-sensitivity/README.md) · [Single-column PDF](figures/design-sensitivity/combined.pdf) · [Per-trial and pooled measurements](figures/design-sensitivity/data.json)
