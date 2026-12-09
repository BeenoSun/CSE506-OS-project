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

Prepare a consolidated figure connecting queue lengths, wakeup-to-running latency and workflow transition latency. Focus on mixed-workload replay under low and moderate contention. The latter two panels will be specified separately after discussion.

### Queue length panel

Use the B3 dispatch-sampled queue-depth histograms from the validated low/moderate mixed-workload Follow-up 08 trials, as summarized in [scheduling effectiveness results](SCHEDULING_EFFECTIVENESS_RESULTS.md). Retrieve retained original histograms; do not reconstruct distributions from medians or percentiles.

- Plot four empirical CDF step curves conditioned on both shared dispatch queues being nonempty: normal vs. preferred queue (two consistent colors), and low vs. moderate contention (dashed vs. solid lines).
- X-axis: Queue length (integer task counts). Y-axis: Cumulative fraction of observations. Keep the panel compact and readable; omit internal titles. Include a concise key for the curve encodings, with the legend separable if useful for LaTeX placement.
- Verify histogram counts against the reported 57,028 / 822,064 (6.94%) and 112,666 / 873,272 (12.90%) dispatch observations with both queues nonempty. Retain these counts and conditional median/p95 statistics for the main text. These are event-weighted dispatch observations, not elapsed-time fractions; the two queue reads are successive rather than atomic. Handle any overflow bin explicitly.
- Save an independent vector PDF, preview, reproducible plotting code and concise statistics with source provenance. Reuse archived data only; if original histograms are unavailable, report the blocker rather than invent curves or start new experiments.
