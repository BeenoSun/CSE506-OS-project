# Workflow transition latency

The panel pools application-level intervals from the same five-agent mixed-workload replay under all three policies. Each of the six policy/load cells contains three validated repetitions. Open circles show P50 and diamonds show P95 on a linear millisecond axis. [Vector PDF](transition-latency.pdf) · [Preview](transition-latency.png) · [Exact values, coverage and archive digests](transition-latency-data.json)

| Load | Policy | M2 batches | M2 P50 (ms) | M2 P95 (ms) | M3 batches | M3 P50 (ms) | M3 P95 (ms) |
|---|---|---:|---:|---:|---:|---:|---:|
| Low | B1 | 168 | 219.050149 | 345.052747 | 168 | 125.308775 | 215.395347 |
| Low | B2 | 168 | 213.320864 | 330.83114 | 168 | 125.1800595 | 172.943476 |
| Low | B3 | 168 | 212.2394935 | 317.781625 | 168 | 125.755065 | 201.011242 |
| Moderate | B1 | 168 | 252.7881765 | 404.930878 | 168 | 148.924736 | 228.462391 |
| Moderate | B2 | 168 | 243.562316 | 363.741452 | 168 | 141.911367 | 245.067536 |
| Moderate | B3 | 168 | 241.688076 | 413.571738 | 168 | 138.7192175 | 260.650291 |

## Relative changes

Each entry is 100 × (comparison / reference − 1) for the indicated pooled percentile. A negative change means a shorter interval. The three repetitions share one host, and batches within a trial share its runtime conditions.

| Load | Comparison / reference | M2 P50 | M2 P95 | M3 P50 | M3 P95 |
|---|---|---:|---:|---:|---:|
| Low | B2 / B1 | -2.62% | -4.12% | -0.10% | -19.71% |
| Low | B3 / B1 | -3.11% | -7.90% | +0.36% | -6.68% |
| Low | B3 / B2 | -0.51% | -3.94% | +0.46% | +16.23% |
| Moderate | B2 / B1 | -3.65% | -10.17% | -4.71% | +7.27% |
| Moderate | B3 / B1 | -4.39% | +2.13% | -6.85% | +14.09% |
| Moderate | B3 / B2 | -0.77% | +13.70% | -2.25% | +6.36% |

At moderate contention B3 shortened both medians relative to B1 and B2, while both P95s increased relative to both policies. At low contention B3 had the shortest M2 median and P95. Its M3 median was slightly longer than both baselines, and its M3 P95 fell between B1 and B2.

## Timing and eligibility

- **M2, LLM to tool.** The replay endpoint timestamps the flush that completes the SSE `response.completed` event. M2 ends at the native CLI’s observed start of the first local tool requested by that response. Streaming before the terminal flush precedes this interval. A tool that starts before the terminal flush contributes to the separate early-start lead-time series.
- **M3, tool to LLM.** The start is the observed completion of the last local tool in the matched response batch. The end is the replay endpoint’s receipt of the immediately following authenticated LLM request. Missing or unverified next requests and negative intervals are excluded from M3.
- **Matching.** The original extractor verifies response frame bytes, flush order and request identity, matches model tool calls to native actions and their outcomes, and requires an executed tool in the batch. Responses without tools supply no transition. The reducer rechecks the stored durations against the relay and CLI clocks and pools eligible batches before calculating the ordinary median and nearest-rank P95. Application handling, delivery of CLI lifecycle observations and scheduling can all contribute to an interval.

All 1,098 expected exchanges were delivered. 90 had no tools. All 1,008 tool-issuing batches matched, covering 1,008 native actions. The selected trials recorded 0 unmatched native actions, 0 early M2 starts, 0 missing next requests, 0 unverified next requests and 0 negative M3 intervals.

The grouped data includes counts and checksums for each trial. The original Follow-up 08 checkpoint uses `high` for the duty-cycled worker setting labeled moderate here. The 18 compressed archives are pinned by the manifest. Both percentile series and all matching counters reconcile with the published scheduling aggregate. [Checkpoint](../../../evidence/followup08-reliability/snapshot.json) · [Scheduling aggregate](../../../evidence/followup09/scheduling-aggregate.json) · [Original matcher](../../../../scripts/followup09/transitions.py) · [Data reducer](../../../../scripts/report_transition_latency.py) · [Reproduction](../README.md#overleaf-panels)
