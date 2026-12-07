# Follow-up 09 — Scheduling effectiveness

**The available measurements come from the earlier Follow-up 08 trials.** The aggregate contains zero Follow-up 09 high-load policy trials and zero new endpoint-timed diagnostic comparisons. The local hook results below describe the earlier runs.

The public evidence groups measurements by source, workload composition, CPU contention and scheduling policy. Each timing entry gives the event count and the median / nearest-rank p95. A timing distribution requires at least three contributing repetitions. [Grouped measurements](evidence/followup09/scheduling-aggregate.json)

| Source | Attempted trial sessions | Sessions in eligible cells | Verified sessions in eligible cells |
| --- | ---: | ---: | ---: |
| F08 policy | 81 | 81 | 51 |

Five agents share two workload CPUs. Low contention adds no workers, moderate adds four duty-cycled workers, and high adds four continuously runnable workers. B1 uses EEVDF. B2 disables preference on the custom scheduler and B3 enables refined preference. A trial may contribute measured events before a replay divergence.

## Response and tool transitions

The available measurements lack authenticated response-send and next-request receipt times. M1, M2 and M3 therefore have no publishable estimates.

### Local hook and CLI clocks

There are 3,976 intervals from the successful post-model hook to the first tool start and 3,904 from the last tool completion to the next pre-model hook. Grouping uses local hook intervals. These proxies do not identify the server response event or next request arrival. Values are in milliseconds.

| Source | Composition | Load | Policy | Post-model hook to tool start | Tool completion to next pre-model hook |
| --- | --- | --- | --- | ---: | ---: |
| F08 policy | tool_only | low | B1 | 174 · 165.58 / 263.05 | 174 · 106.28 / 152.75 |
| F08 policy | tool_only | low | B2 | 174 · 203.81 / 254.62 | 174 · 106.16 / 162.68 |
| F08 policy | tool_only | low | B3 | 174 · 207.37 / 272.87 | 174 · 105.82 / 158.27 |
| F08 policy | transition_only | low | B1 | 147 · 171.17 / 308.4 | 147 · 105.64 / 225.35 |
| F08 policy | transition_only | low | B2 | 147 · 169.35 / 295.35 | 147 · 106.49 / 203.6 |
| F08 policy | transition_only | low | B3 | 147 · 192.29 / 285.98 | 147 · 106.05 / 191.73 |
| F08 policy | mixed | low | B1 | 168 · 166.13 / 255.96 | 168 · 106.85 / 196.36 |
| F08 policy | mixed | low | B2 | 168 · 161.76 / 279.23 | 168 · 105.58 / 146.47 |
| F08 policy | mixed | low | B3 | 168 · 162.46 / 262.81 | 168 · 106.15 / 167.11 |
| F08 policy | tool_only | moderate | B1 | 174 · 209.57 / 304.18 | 174 · 127.08 / 231.1 |
| F08 policy | tool_only | moderate | B2 | 174 · 217.66 / 303.88 | 174 · 117.25 / 200.43 |
| F08 policy | tool_only | moderate | B3 | 174 · 204.34 / 304.58 | 174 · 117.27 / 190.79 |
| F08 policy | transition_only | moderate | B1 | 140 · 232.16 / 423.22 | 139 · 128.87 / 270.04 |
| F08 policy | transition_only | moderate | B2 | 146 · 226.94 / 385.41 | 145 · 116.68 / 251.14 |
| F08 policy | transition_only | moderate | B3 | 146 · 220.17 / 375.91 | 145 · 117.13 / 246.79 |
| F08 policy | mixed | moderate | B1 | 168 · 191.69 / 316.48 | 168 · 127.45 / 187.45 |
| F08 policy | mixed | moderate | B2 | 168 · 189.22 / 316.63 | 168 · 118.1 / 202.58 |
| F08 policy | mixed | moderate | B3 | 168 · 190.54 / 324.08 | 168 · 116.16 / 214.21 |
| F08 policy | tool_only | high | B1 | 105 · 397.63 / 581.22 | 95 · 345.63 / 584.2 |
| F08 policy | tool_only | high | B2 | 114 · 463.83 / 637.12 | 105 · 389.04 / 534.88 |
| F08 policy | tool_only | high | B3 | 114 · 467.68 / 680.25 | 105 · 366.92 / 566.69 |
| F08 policy | transition_only | high | B1 | 129 · 399.96 / 586.46 | 124 · 347.38 / 556.58 |
| F08 policy | transition_only | high | B2 | 129 · 481.57 / 719.25 | 124 · 384.98 / 580.79 |
| F08 policy | transition_only | high | B3 | 129 · 476.55 / 761.84 | 126 · 373.79 / 564.67 |
| F08 policy | mixed | high | B1 | 109 · 385.83 / 563.2 | 99 · 340.61 / 582.27 |
| F08 policy | mixed | high | B2 | 111 · 478 / 680.05 | 102 · 386.31 / 577.51 |
| F08 policy | mixed | high | B3 | 111 · 464 / 657.78 | 102 · 343.83 / 550.49 |

## Wakeup to first execution

No phase-specific wake-to-run distribution has publishable observations across three repetitions.

## CPU contention and scheduler queues

CPU busy and waiting tasks per CPU are medians across trials. Queue samples count dispatch observations, including samples with both preferred and normal queues occupied. The grouped data also contain trial percentiles for worker CPU service and progress.

| Source | Composition | Load | Policy | Repetitions | CPU busy (%) | Waiting per CPU | Dispatch samples | Both nonempty | Preferred admissions |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| F08 policy | tool_only | low | B1 | 3 | 20.0 | 0.15 | — | — | — |
| F08 policy | tool_only | low | B2 | 3 | 20.0 | 0.23 | 798,252 | 0 | 0 |
| F08 policy | tool_only | low | B3 | 3 | 20.0 | 0.22 | 800,794 | 57,469 | 70,347 |
| F08 policy | transition_only | low | B1 | 3 | 24.1 | 0.22 | — | — | — |
| F08 policy | transition_only | low | B2 | 3 | 23.3 | 0.33 | 625,441 | 0 | 0 |
| F08 policy | transition_only | low | B3 | 3 | 23.7 | 0.3 | 621,713 | 50,790 | 58,691 |
| F08 policy | mixed | low | B1 | 3 | 19.6 | 0.14 | — | — | — |
| F08 policy | mixed | low | B2 | 3 | 18.8 | 0.2 | 819,057 | 0 | 0 |
| F08 policy | mixed | low | B3 | 3 | 18.9 | 0.2 | 822,064 | 57,028 | 71,288 |
| F08 policy | tool_only | moderate | B1 | 3 | 40.9 | 0.53 | — | — | — |
| F08 policy | tool_only | moderate | B2 | 3 | 40.9 | 0.66 | 851,460 | 0 | 0 |
| F08 policy | tool_only | moderate | B3 | 3 | 40.6 | 0.62 | 852,974 | 111,661 | 68,840 |
| F08 policy | transition_only | moderate | B1 | 3 | 44.5 | 0.64 | — | — | — |
| F08 policy | transition_only | moderate | B2 | 3 | 44.0 | 0.81 | 659,150 | 0 | 0 |
| F08 policy | transition_only | moderate | B3 | 3 | 44.0 | 0.79 | 658,201 | 91,565 | 56,593 |
| F08 policy | mixed | moderate | B1 | 3 | 40.8 | 0.54 | — | — | — |
| F08 policy | mixed | moderate | B2 | 3 | 40.3 | 0.63 | 874,906 | 0 | 0 |
| F08 policy | mixed | moderate | B3 | 3 | 40.1 | 0.6 | 873,272 | 112,666 | 70,231 |
| F08 policy | tool_only | high | B1 | 3 | 100.0 | 1.75 | — | — | — |
| F08 policy | tool_only | high | B2 | 3 | 100.0 | 2.76 | 704,911 | 0 | 0 |
| F08 policy | tool_only | high | B3 | 3 | 100.0 | 2.62 | 714,739 | 145,111 | 29,116 |
| F08 policy | transition_only | high | B1 | 3 | 100.0 | 1.82 | — | — | — |
| F08 policy | transition_only | high | B2 | 3 | 100.0 | 3.12 | 762,041 | 0 | 0 |
| F08 policy | transition_only | high | B3 | 3 | 100.0 | 2.93 | 785,572 | 206,649 | 42,524 |
| F08 policy | mixed | high | B1 | 3 | 100.0 | 1.72 | — | — | — |
| F08 policy | mixed | high | B2 | 3 | 100.0 | 2.73 | 711,784 | 0 | 0 |
| F08 policy | mixed | high | B3 | 3 | 100.0 | 2.57 | 702,651 | 144,019 | 28,967 |

## Reproduction

Run the following command from the repository root to regenerate the Markdown from the grouped JSON.

```sh
python3 scripts/report_followup09_public.py render --aggregate docs/evidence/followup09/scheduling-aggregate.json --output docs/SCHEDULING_EFFECTIVENESS_RESULTS.md
```

On the measurement host, the `reduce` subcommand reads the local full scheduling analysis and its source archives. It emits only aggregate cells and source totals. Individual observations and event identifiers stay on the measurement host.

```sh
python3 scripts/report_followup09_public.py reduce --local docs/evidence/followup09 --output /tmp/scheduling-aggregate.json
```
