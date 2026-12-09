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
