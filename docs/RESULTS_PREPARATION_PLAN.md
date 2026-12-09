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
