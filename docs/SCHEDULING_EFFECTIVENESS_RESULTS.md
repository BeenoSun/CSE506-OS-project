# Follow-up 09 — Scheduling effectiveness

**Five-agent qualification failed at high contention.** The controller retained the failed attempts and ran the mixed-roster diagnostics at moderate contention. The high-load observations here come from Follow-up 08. [End-to-end outcomes](END_TO_END_RESULTS.md)

The public evidence groups measurements by source, workload composition, CPU contention and scheduling policy. Each timing entry gives the event count and the median / nearest-rank p95. A timing distribution requires at least three contributing repetitions. [Grouped measurements](evidence/followup09/scheduling-aggregate.json)

| Source | Attempted trial sessions | Sessions in eligible cells | Verified sessions in eligible cells |
| --- | ---: | ---: | ---: |
| F08 policy | 81 | 81 | 51 |
| F09 qualification | 10 | 0 | 0 |
| F09 diagnostic | 9 | 9 | 0 |

The Follow-up 09 rows use the latest replay and observation protocol. The first protocol’s retained measurements are available in a separate aggregate. [First protocol measurements](evidence/followup09/first-protocol/scheduling-aggregate.json)

Five agents share two workload CPUs. Low contention adds no workers, moderate adds four duty-cycled workers, and high adds four continuously runnable workers. B1 uses EEVDF. B2 disables preference on the custom scheduler and B3 enables refined preference. Each diagnostic uses the mixed roster and the same passive observer across all three policies. A trial may contribute measurements before a replay divergence. The five qualification assignments and any same-repetition retries supply no three-repetition timing estimates.

Follow-up 08 whole-trial passes were 27 of 27 at low load, 24 of 27 at moderate load, 0 of 27 at high load. The archived high-load transition and wake tables cover the portions that replayed before divergence.

## Response and tool transitions

M1 starts at the replay endpoint’s first sent response event. M2 starts at its completed event. Both end at initiation of the response’s first local tool. A negative M2 appears separately as lead time. M3 runs from completion of the last tool to receipt of the next request. The CLI’s item lifecycle observations provide the tool boundaries and include the cost of event delivery. Counts and pooled median / p95 values are shown in milliseconds. [Responses streaming events](https://developers.openai.com/api/reference/resources/responses/streaming-events)

| Source | Composition | Load | Policy | M2 | Early lead | M3 | M1 |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: |
| F08 policy | tool_only | low | B1 | 174 · 224.03 / 352.26 | 0 · — | 174 · 124.52 / 189.44 | 174 · 2156.22 / 11195 |
| F08 policy | tool_only | low | B2 | 174 · 261.26 / 310.3 | 0 · — | 174 · 125.76 / 197.04 | 174 · 2127.74 / 11195.2 |
| F08 policy | tool_only | low | B3 | 174 · 258.79 / 338.25 | 0 · — | 174 · 125.94 / 190.24 | 174 · 2138.24 / 11196.7 |
| F08 policy | transition_only | low | B1 | 147 · 235.83 / 419.08 | 0 · — | 147 · 124.05 / 265.79 | 147 · 2280.06 / 9186.02 |
| F08 policy | transition_only | low | B2 | 147 · 220.15 / 366.52 | 0 · — | 147 · 126.41 / 231.48 | 147 · 2281.78 / 9098.36 |
| F08 policy | transition_only | low | B3 | 147 · 242.61 / 364.83 | 0 · — | 147 · 125.44 / 223.83 | 147 · 2284.78 / 9166.5 |
| F08 policy | mixed | low | B1 | 168 · 219.05 / 345.05 | 0 · — | 168 · 125.31 / 215.4 | 168 · 2278 / 11193.2 |
| F08 policy | mixed | low | B2 | 168 · 213.32 / 330.83 | 0 · — | 168 · 125.18 / 172.94 | 168 · 2280.94 / 11196.2 |
| F08 policy | mixed | low | B3 | 168 · 212.24 / 317.78 | 0 · — | 168 · 125.76 / 201.01 | 168 · 2281.53 / 11196.1 |
| F08 policy | tool_only | moderate | B1 | 174 · 283.87 / 396.63 | 0 · — | 174 · 149.06 / 261.36 | 174 · 2254.94 / 11211.6 |
| F08 policy | tool_only | moderate | B2 | 174 · 267.15 / 395.51 | 0 · — | 174 · 141.43 / 238.58 | 174 · 2186.84 / 11205.3 |
| F08 policy | tool_only | moderate | B3 | 174 · 276.96 / 396.92 | 0 · — | 174 · 140.76 / 226.33 | 174 · 2193.14 / 11208.1 |
| F08 policy | transition_only | moderate | B1 | 140 · 288.9 / 554.62 | 0 · — | 139 · 150.78 / 315.08 | 140 · 2391.04 / 9126.41 |
| F08 policy | transition_only | moderate | B2 | 146 · 279.5 / 497.76 | 0 · — | 145 · 140.08 / 300.21 | 146 · 2353.03 / 9208.56 |
| F08 policy | transition_only | moderate | B3 | 146 · 275.61 / 475.82 | 0 · — | 145 · 140.13 / 316.5 | 146 · 2347.86 / 9107.35 |
| F08 policy | mixed | moderate | B1 | 168 · 252.79 / 404.93 | 0 · — | 168 · 148.92 / 228.46 | 168 · 2303.68 / 11214.6 |
| F08 policy | mixed | moderate | B2 | 168 · 243.56 / 363.74 | 0 · — | 168 · 141.91 / 245.07 | 168 · 2298.62 / 11201.6 |
| F08 policy | mixed | moderate | B3 | 168 · 241.69 / 413.57 | 0 · — | 168 · 138.72 / 260.65 | 168 · 2291.4 / 11206.4 |
| F08 policy | tool_only | high | B1 | 105 · 550.4 / 795.5 | 0 · — | 95 · 397.69 / 646.84 | 105 · 2320.29 / 6495.49 |
| F08 policy | tool_only | high | B2 | 114 · 627.69 / 847.15 | 0 · — | 105 · 487.48 / 655.04 | 114 · 2416.48 / 6981.69 |
| F08 policy | tool_only | high | B3 | 114 · 619.77 / 893.18 | 0 · — | 105 · 465.98 / 694.53 | 114 · 2435.27 / 6995.7 |
| F08 policy | transition_only | high | B1 | 129 · 554.38 / 830.22 | 0 · — | 124 · 407.64 / 637.83 | 129 · 2602.43 / 9329.15 |
| F08 policy | transition_only | high | B2 | 129 · 644.69 / 919.18 | 0 · — | 124 · 478.79 / 717.12 | 129 · 2688.16 / 9384.38 |
| F08 policy | transition_only | high | B3 | 129 · 635 / 931.32 | 0 · — | 126 · 465.3 / 706.33 | 129 · 2715.15 / 9398.37 |
| F08 policy | mixed | high | B1 | 109 · 535.42 / 773.15 | 0 · — | 99 · 397.43 / 702.78 | 109 · 2393.2 / 6841.23 |
| F08 policy | mixed | high | B2 | 111 · 635.51 / 927.47 | 0 · — | 102 · 475.25 / 725.41 | 111 · 2480.36 / 7269.49 |
| F08 policy | mixed | high | B3 | 111 · 626.23 / 868.48 | 0 · — | 102 · 430.25 / 668.3 | 111 · 2456.4 / 7105.36 |
| F09 diagnostic | mixed | moderate | B1 | 144 · 248.15 / 370.32 | 0 · — | 141 · 148.63 / 270.77 | 144 · 2152.21 / 8152.11 |
| F09 diagnostic | mixed | moderate | B2 | 144 · 242.97 / 348 | 0 · — | 141 · 139.53 / 212.36 | 144 · 2139.2 / 8113.58 |
| F09 diagnostic | mixed | moderate | B3 | 144 · 238.14 / 328.77 | 0 · — | 141 · 138.75 / 198.23 | 144 · 2129.94 / 8114.22 |

### Effect of preference in the mixed roster

The percent change compares the pooled B3 median with B2 under the same protocol and load. Negative values indicate shorter observed intervals. The archived and new protocols are reported separately. Events from one run share scheduling conditions. With three repetitions, these differences describe this host and workload, and replay failures can change which tools contribute.

| Source | Load | Wake observer | M2 median change | M3 median change | RESPONSE_READY median change | REQUEST_READY median change |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| F08 policy | low | custom | -0.5% | +0.5% | +3.0% | +15.3% |
| F08 policy | moderate | custom | -0.8% | -2.2% | +5.3% | -25.8% |
| F08 policy | high | custom | -1.5% | -9.5% | -75.5% | -99.0% |
| F09 diagnostic | moderate | passive | -2.0% | -0.6% | +2.1% | +81.0% |

### Matching and exclusions

Counts cover the policy or diagnostic cells with three independent repetitions. An exchange enters M1 and M2 when the recorded response frames and observed native tool batch match. M3 also requires an authenticated next request. Runs that diverge can still contribute their earlier matched transitions.

| Source | Expected / delivered exchanges | Tool-issuing exchanges / matched batches | Matched / unmatched native actions | Early M2 | Missing / unverified next request | Negative M3 excluded |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| F08 policy | 4,806 / 4,309 | 3,976 / 3,976 | 3,976 / 0 | 0 | 72 / 0 | 0 |
| F09 diagnostic | 549 / 468 | 432 / 432 | 432 / 0 | 0 | 9 / 0 | 0 |

F08 policy had 333 complete, 72 partial, 0 excluded and 0 unavailable agent extractions.

F09 diagnostic had 36 complete, 9 partial, 0 excluded and 0 unavailable agent extractions.

## Wakeup to first execution

The passive-observer preflight failed with `unexpected_passive_record`. Diagnostic trace coverage below reports what the trial observers captured.

The passive observer pairs a successful `sched_wakeup` with the first `sched_switch` selecting that thread. The custom observer pairs `sched_waking` with the first running callback. Both series include every captured qualifying pair, regardless of admission. RESPONSE_READY requires a TCP readiness stack inside the model-wait window. REQUEST_READY requires an exit/pipe wake from the matching post-tool hook opener. The passive trace uses hook clock boundaries and the custom loader uses its in-kernel window. Custom observations have a budget of 2,048 per window. Latencies are in microseconds. [Linux wakeup latency measurement](https://docs.kernel.org/trace/histogram.html)

| Source | Composition | Load | Policy | Observer | Phase | Wake latency | Preferred / classified |
| --- | --- | --- | --- | --- | --- | ---: | ---: |
| F08 policy | tool_only | low | B2 | kernel_wakes | RESPONSE_READY | 28,629 · 52.29 / 283.45 | 0 / 28,629 |
| F08 policy | tool_only | low | B2 | kernel_wakes | REQUEST_READY | 169 · 33.56 / 1493.87 | 0 / 169 |
| F08 policy | tool_only | low | B3 | kernel_wakes | RESPONSE_READY | 28,809 · 52.48 / 244.96 | 28,809 / 28,809 |
| F08 policy | tool_only | low | B3 | kernel_wakes | REQUEST_READY | 169 · 32.72 / 207.04 | 169 / 169 |
| F08 policy | transition_only | low | B2 | kernel_wakes | RESPONSE_READY | 22,262 · 46.89 / 233.04 | 0 / 22,262 |
| F08 policy | transition_only | low | B2 | kernel_wakes | REQUEST_READY | 144 · 31.24 / 2111.14 | 0 / 144 |
| F08 policy | transition_only | low | B3 | kernel_wakes | RESPONSE_READY | 22,350 · 45.84 / 253.74 | 22,350 / 22,350 |
| F08 policy | transition_only | low | B3 | kernel_wakes | REQUEST_READY | 138 · 29.27 / 150.4 | 138 / 138 |
| F08 policy | mixed | low | B2 | kernel_wakes | RESPONSE_READY | 29,178 · 48.99 / 212.17 | 0 / 29,178 |
| F08 policy | mixed | low | B2 | kernel_wakes | REQUEST_READY | 165 · 26.74 / 1082.12 | 0 / 165 |
| F08 policy | mixed | low | B3 | kernel_wakes | RESPONSE_READY | 29,229 · 50.47 / 214.26 | 29,229 / 29,229 |
| F08 policy | mixed | low | B3 | kernel_wakes | REQUEST_READY | 161 · 30.84 / 235.04 | 161 / 161 |
| F08 policy | tool_only | moderate | B2 | kernel_wakes | RESPONSE_READY | 28,300 · 72.08 / 5157.52 | 0 / 28,300 |
| F08 policy | tool_only | moderate | B2 | kernel_wakes | REQUEST_READY | 167 · 63.3 / 5756.75 | 0 / 167 |
| F08 policy | tool_only | moderate | B3 | kernel_wakes | RESPONSE_READY | 28,689 · 78.49 / 2563.24 | 28,689 / 28,689 |
| F08 policy | tool_only | moderate | B3 | kernel_wakes | REQUEST_READY | 163 · 43.51 / 1581.97 | 163 / 163 |
| F08 policy | transition_only | moderate | B2 | kernel_wakes | RESPONSE_READY | 20,938 · 57.84 / 5035.06 | 0 / 20,938 |
| F08 policy | transition_only | moderate | B2 | kernel_wakes | REQUEST_READY | 138 · 49.24 / 5857.33 | 0 / 138 |
| F08 policy | transition_only | moderate | B3 | kernel_wakes | RESPONSE_READY | 21,608 · 66.06 / 2560.65 | 21,608 / 21,608 |
| F08 policy | transition_only | moderate | B3 | kernel_wakes | REQUEST_READY | 138 · 47.82 / 339.19 | 138 / 138 |
| F08 policy | mixed | moderate | B2 | kernel_wakes | RESPONSE_READY | 28,422 · 69.33 / 5186.56 | 0 / 28,422 |
| F08 policy | mixed | moderate | B2 | kernel_wakes | REQUEST_READY | 158 · 51.78 / 5901.96 | 0 / 158 |
| F08 policy | mixed | moderate | B3 | kernel_wakes | RESPONSE_READY | 29,008 · 72.98 / 2524.54 | 29,008 / 29,008 |
| F08 policy | mixed | moderate | B3 | kernel_wakes | REQUEST_READY | 162 · 38.44 / 182.64 | 162 / 162 |
| F08 policy | tool_only | high | B2 | kernel_wakes | RESPONSE_READY | 9,608 · 4537.45 / 6856.95 | 0 / 9,608 |
| F08 policy | tool_only | high | B2 | kernel_wakes | REQUEST_READY | 95 · 5358.31 / 8371.47 | 0 / 95 |
| F08 policy | tool_only | high | B3 | kernel_wakes | RESPONSE_READY | 11,855 · 1124.85 / 3495.93 | 11,855 / 11,855 |
| F08 policy | tool_only | high | B3 | kernel_wakes | REQUEST_READY | 96 · 54.45 / 2896.09 | 96 / 96 |
| F08 policy | transition_only | high | B2 | kernel_wakes | RESPONSE_READY | 14,439 · 4576.44 / 6439.73 | 0 / 14,439 |
| F08 policy | transition_only | high | B2 | kernel_wakes | REQUEST_READY | 102 · 5482.65 / 8618.69 | 0 / 102 |
| F08 policy | transition_only | high | B3 | kernel_wakes | RESPONSE_READY | 17,749 · 1263.24 / 4621.94 | 17,749 / 17,749 |
| F08 policy | transition_only | high | B3 | kernel_wakes | REQUEST_READY | 105 · 53.82 / 2977.37 | 105 / 105 |
| F08 policy | mixed | high | B2 | kernel_wakes | RESPONSE_READY | 9,768 · 4380.85 / 6889.8 | 0 / 9,768 |
| F08 policy | mixed | high | B2 | kernel_wakes | REQUEST_READY | 96 · 5424 / 9646.88 | 0 / 96 |
| F08 policy | mixed | high | B3 | kernel_wakes | RESPONSE_READY | 11,906 · 1073.51 / 3477.01 | 11,906 / 11,906 |
| F08 policy | mixed | high | B3 | kernel_wakes | REQUEST_READY | 91 · 53.47 / 2621.12 | 91 / 91 |
| F09 diagnostic | mixed | moderate | B1 | passive_wakes | RESPONSE_READY | 20,969 · 8.79 / 3476.4 | — |
| F09 diagnostic | mixed | moderate | B1 | passive_wakes | REQUEST_READY | 144 · 7 / 3092.02 | — |
| F09 diagnostic | mixed | moderate | B2 | kernel_wakes | RESPONSE_READY | 19,453 · 54.46 / 5243.82 | 0 / 19,453 |
| F09 diagnostic | mixed | moderate | B2 | kernel_wakes | REQUEST_READY | 140 · 42.84 / 5354.27 | 0 / 140 |
| F09 diagnostic | mixed | moderate | B2 | passive_wakes | RESPONSE_READY | 20,178 · 28.92 / 5204.82 | — |
| F09 diagnostic | mixed | moderate | B2 | passive_wakes | REQUEST_READY | 140 · 22.11 / 5333.54 | — |
| F09 diagnostic | mixed | moderate | B3 | kernel_wakes | RESPONSE_READY | 19,968 · 58.37 / 2553.46 | 19,968 / 19,968 |
| F09 diagnostic | mixed | moderate | B3 | kernel_wakes | REQUEST_READY | 139 · 57.1 / 446.63 | 139 / 139 |
| F09 diagnostic | mixed | moderate | B3 | passive_wakes | RESPONSE_READY | 20,733 · 29.53 / 2517.04 | — |
| F09 diagnostic | mixed | moderate | B3 | passive_wakes | REQUEST_READY | 139 · 40.01 / 423.05 | — |

F08 policy, custom scheduler trace. Of 54 trials, 54 passed trace extraction, 0 had a partial trace and 0 lacked this observer. Across released cells there were 395,204 classified enqueues, 0 missing runs and 0 invalid pairs. The runtime trace dropped 8 records and its per-window observation cap omitted 73,022 observations. The stack classifier recognized 152 additional candidates after enqueue. They lack matching classified pairs.

F09 diagnostic, passive trace. Of 9 trials, 9 passed trace extraction, 0 had a partial trace and 0 lacked this observer. Across released cells, 560,859 waking events included 168,134 outside the hook windows, 0 with an unknown stack and 330,422 with a different path or opener. 62,303 qualified and 62,303 paired. Missing wakeup and switch edges among classified wakes numbered 0 and 0. Across all wakings, missing switches totaled 143. The observer counted 143 pending wakes overwritten by a new wake for the same thread before its first switch. Reported transport losses totaled 0.

F09 diagnostic, custom scheduler trace. Of 6 trials, 6 passed trace extraction, 0 had a partial trace and 0 lacked this observer. Across released cells there were 39,700 classified enqueues, 0 missing runs and 0 invalid pairs. The runtime trace dropped 1 records and its per-window observation cap omitted 3,698 observations. The stack classifier recognized 20 additional candidates after enqueue. They lack matching classified pairs.

| Passive diagnostic | Policy | All waking events | All missing first switch | Classified missing first switch | Pending wakes overwritten | Transport loss |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| moderate | B1 | 196,415 | 16 | 0 | 16 | 0 |
| moderate | B2 | 182,958 | 69 | 0 | 69 | 0 |
| moderate | B3 | 181,486 | 58 | 0 | 58 | 0 |

## CPU contention and scheduler queues

CPU busy and waiting tasks per CPU are medians across trials. Queue samples count dispatch observations, including samples with both preferred and normal queues occupied. Preferred admissions count all preferred enqueues. The phase-specific ratios above use only classified wakeups. The grouped JSON also gives trial medians and p95s for runqueue delay and the four workers’ summed CPU time and iteration count. Earlier replay divergence can shorten the workers’ opportunity to accumulate service. EEVDF has no custom-queue or preferred-admission counters.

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
| F09 diagnostic | mixed | moderate | B1 | 3 | 46.1 | 0.65 | — | — | — |
| F09 diagnostic | mixed | moderate | B2 | 3 | 45.1 | 0.76 | 749,827 | 0 | 0 |
| F09 diagnostic | mixed | moderate | B3 | 3 | 45.3 | 0.74 | 739,854 | 95,481 | 50,824 |

### Queue depth in the mixed roster

Each entry gives the pooled median / p95 number of tasks. Both-nonempty samples contribute to the conditional depth columns. A dash means fewer than three repetitions supplied the relevant histogram. Depths of 64 or greater share the final bin.

| Source | Load | Policy | Both nonempty (%) | Normal | Preferred | Normal when both nonempty | Preferred when both nonempty |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |
| F08 policy | low | B2 | 0.00 | 0 / 9 | 0 / 0 | — | — |
| F08 policy | low | B3 | 6.94 | 0 / 8 | 0 / 1 | 3 / 7 | 2 / 4 |
| F08 policy | moderate | B2 | 0.00 | 1 / 10 | 0 / 0 | — | — |
| F08 policy | moderate | B3 | 12.90 | 1 / 9 | 0 / 2 | 3 / 8 | 1 / 4 |
| F08 policy | high | B2 | 0.00 | 5 / 15 | 0 / 0 | — | — |
| F08 policy | high | B3 | 20.50 | 4 / 14 | 0 / 2 | 3 / 11 | 1 / 4 |
| F09 diagnostic | moderate | B2 | 0.00 | 1 / 10 | 0 / 0 | — | — |
| F09 diagnostic | moderate | B3 | 12.91 | 1 / 10 | 0 / 2 | 3 / 7 | 1 / 4 |

## Reproduction

Run the following command from the repository root to regenerate the Markdown from the grouped JSON.

```sh
python3 scripts/report_followup09_public.py render --aggregate docs/evidence/followup09/scheduling-aggregate.json --output docs/SCHEDULING_EFFECTIVENESS_RESULTS.md
```

On the measurement host, the `reduce` subcommand reads the local full scheduling analysis and its source archives. It emits only aggregate cells and source totals. Individual observations and event identifiers stay on the measurement host.

```sh
python3 scripts/report_scheduling_effectiveness.py --evidence ../followup09-local-evidence --output ../followup09-local-evidence/local-scheduling-report.md --analysis ../followup09-local-evidence/scheduling-analysis.json
python3 scripts/report_followup09_public.py reduce --local ../followup09-local-evidence --output /tmp/scheduling-aggregate.json
```
