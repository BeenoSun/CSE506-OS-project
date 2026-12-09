# Wakeup-to-running latency

The panel compares B2 Shared FIFO and B3 Ours using the same in-kernel observer in 12 validated Follow-up 08 mixed-roster replay trials. An open circle shows P50 and a diamond shows P95. The vertical axis uses decade ticks from 0.01 to 10 ms. Blue identifies B2 and orange identifies B3. [Vector PDF](wake-latency.pdf) · [Preview](wake-latency.png) · [Shared scheduler key](../end-to-end/main-text/legend.pdf) · [Exact statistics and archive hashes](wake-latency-data.json)

| Wake class | CPU contention | Policy | Wake events | Preferred at enqueue | P50 (ms) | P95 (ms) |
|---|---|---|---:|---:|---:|---:|
| RESPONSE_READY | Low | B2 | 29,178 | 0 | 0.0489925 | 0.212171 |
| RESPONSE_READY | Low | B3 | 29,229 | 29,229 | 0.050465 | 0.214265 |
| RESPONSE_READY | Moderate | B2 | 28,422 | 0 | 0.069326 | 5.186555 |
| RESPONSE_READY | Moderate | B3 | 29,008 | 29,008 | 0.072978 | 2.524538 |
| REQUEST_READY | Low | B2 | 165 | 0 | 0.02674 | 1.082123 |
| REQUEST_READY | Low | B3 | 161 | 161 | 0.030838 | 0.235043 |
| REQUEST_READY | Moderate | B2 | 158 | 0 | 0.051778 | 5.901962 |
| REQUEST_READY | Moderate | B3 | 162 | 162 | 0.038443 | 0.182636 |

The 116,483 observations are classified wakeup events. Each duration runs from the kernel’s `sched_waking` timestamp to that same thread’s first running callback. A thread can contribute multiple events. The filter includes every matched classified event, including normal-queue admissions. RESPONSE_READY requires a TCP readiness stack in the model-wait window. REQUEST_READY requires the matched post-tool hook opener’s exit/pipe wake. The reducer pools individual delays from three repetitions per policy and load. P50 is the ordinary median and P95 is the nearest-rank 95th percentile. The data preserves nanoseconds and any half-nanosecond median from an even sample.

## Comparisons

- RESPONSE_READY P95, B3 relative to B2 (low +0.99%, moderate -51.33%).
- REQUEST_READY P95, B3 relative to B2 (low -78.28%, moderate -96.91%).

## Observation coverage

Each kernel window records up to 2,048 wake enqueues. The budget counter includes attempts beyond that limit. The runtime drop counter includes unavailable wake metadata and delivery failures. Cold or unclassified stacks can also fall outside the measured classes. Each statistic describes the captured events.

| CPU contention | Policy | Classified | Missing first run | Orphan run | Invalid pair | Window budget exhausted | Runtime drops |
|---|---|---:|---:|---:|---:|---:|
| Low | B2 | 29,343 | 0 | 0 | 0 | 7,671 | 2 |
| Low | B3 | 29,390 | 0 | 0 | 0 | 6,587 | 0 |
| Moderate | B2 | 28,580 | 0 | 0 | 0 | 4,600 | 1 |
| Moderate | B3 | 29,170 | 0 | 0 | 0 | 5,673 | 1 |

## Sources and reproduction

The reducer verifies the archive manifest, per-trial checksums, roster and Follow-up 08 snapshot. Each observed delay must equal its paired timestamp difference. Event counts, admissions, coverage and percentiles reconcile with the published kernel results at their reported precision. [Trial checkpoint](../../evidence/followup08-reliability/snapshot.json) · [Published scheduling results](../../SCHEDULING_EFFECTIVENESS_RESULTS.md#wakeup-to-first-execution) · [Reducer and renderer](../../../scripts/plot_wake_latency.py)

From the repository root, reproduce the figure from the published statistics or independently regenerate them from the retained trial archives on the measurement laptop.

```sh
python3 scripts/plot_wake_latency.py
python3 scripts/plot_wake_latency.py --from-archive /var/lib/cse506-followup09/archive --output-dir /tmp/cse506-wake-figure
```
