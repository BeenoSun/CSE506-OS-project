# Follow-up 03 — transition-specific preference

**Refreshing the admission budget reduced late-stream queue waits. It did not consistently finish the coding tasks sooner than the previous process policy.** The refined policy preferred all 469 classified TCP wakes, including 228 in the later half of their streams. The previous policy preferred 42 of 405, including zero of 199 in the later half. Competing workers received slightly less CPU in both refined trials. [Six-trial comparison](evidence/followup03-comparison.json)

## Task completion and wait for CPU

Each trial ran the same two independent coding tasks and two ordinary workers on CPU 0. We ran off, previous process, and refined in one block and reversed the order in the second. All modes used the same classifier, queue instrumentation, alternating FIFO dispatch and 2 ms requested slice. The previous policy allowed 16 admissions per transition. The refined policy reset four credits at each classified TCP wake and allowed uncapped service after the authenticated post-tool helper wake. Both refined rules had a one-second expiry. All 12 tasks passed independent acceptance. [Budget and deadline selection](evidence/followup03-design-baseline.json) · [Implementation](IMPLEMENTATION_DETAILS.md) · [Integrity checks](evidence/followup03-integrity.json)

| Mode | Pair completion, blocks 1 / 2 (s) | Combined worker CPU, blocks 1 / 2 | First TCP verdict to tool, median (s) | Helper verdict to next request, median (ms) |
| --- | ---: | ---: | ---: | ---: |
| Off | 46.64 / 43.85 | 91.4% / 91.5% | 1.780 | 210.2 |
| Previous process | 37.64 / 38.69 | 90.8% / 91.4% | 1.988 | 184.1 |
| Refined | 37.43 / 41.23 | 90.2% / 90.2% | 2.002 | 180.7 |

Pair completion spans both tasks. Worker share divides their summed CPU time by the wall interval that contains both worker loops. The transition proxies end at the next relevant hook and include remote streaming and runtime work. The tool proxy excludes terminal responses. The refined pair finished 0.21 s sooner and 2.53 s later than the previous policy in the respective blocks. Worker shares fell 0.60 and 1.24 percentage points. Each run used fresh model decisions, and there were two runs per mode. [Per-task and per-worker measurements](evidence/followup03-comparison.json)

| Mode | Classified TCP wakes | All waits (ms) | First wait per window (ms) | Subsequent waits (ms) |
| --- | ---: | ---: | ---: | ---: |
| Off | 413 | 4.61 / 7.18 | 4.53 / 6.28 | 4.62 / 7.18 |
| Previous process | 405 | 4.35 / 6.37 | 1.45 / 2.99 | 4.42 / 6.44 |
| Refined | 469 | 1.52 / 3.76 | 1.65 / 2.86 | 1.51 / 3.76 |

Waits are median / p95 from each matched enqueue to its next running callback. They include normal and preferred admissions and terminal responses. The offline stack audit identified seven additional matching TCP wakes under refinement. Six had a cold stack ID and one awaited publication. Two of those seven received preference using existing credits. Across all 476 matching wakes, 471 entered the preferred queue. [Timing and classifier replay](evidence/followup03-comparison.json)

## Which threads received preference?

The 469 classified TCP wakes opened 23 model epochs and refreshed the budget 446 times. Of those refreshes, 288 restored an exhausted budget and 158 replaced a positive balance, discarding 314 unused credits. All 288 wakes that restored an exhausted budget used the new grant. All 363 classified TCP wakes that arrived after exhaustion under the previous policy entered the normal queue. [Transition accounting](evidence/followup03-comparison.json)

| Preferred admissions | Previous response | Refined response | Previous post-tool | Refined post-tool |
| --- | ---: | ---: | ---: | ---: |
| Windows served / eligible | 20 / 20 | 23 / 23 | 14 / 16 | 16 / 19 |
| Admissions | 320 | 1,562 | 224 | 427 |
| To a TID served earlier in that window | 263 | 1,472 | 162 | 353 |
| To a sibling of the TID that triggered the grant | 143 | 688 | 106 | 206 |
| After the first 16 admissions in the window | 0 | 1,194 | 0 | 171 |

Repeat and sibling counts overlap. All 16 detected refined post-tool continuations received 20–40 admissions. All 19 post-tool epochs closed at the next model request. All refined admissions in this workload were wake enqueues. Live epochs ended at normal boundaries. The host tests exercised expiry, abnormal cleanup, re-enqueues and concurrency. [First refined trace verification](evidence/followup03/trial-3-refined/verification.json) · [Second refined trace verification](evidence/followup03/trial-4-refined/verification.json) · [Host tests](evidence/followup03-tests.log)

The final four credits ran out before successful PostModelRequest in all 23 model epochs. Across the 19 epochs leading to a tool, the traces recorded 201 subsequent ordinary coordinator wake enqueues while model observation was still active. The median interval from final exhaustion to PreToolUse was 385 ms. Four terminal model epochs also used 162 admissions before Stop. The traces establish where coverage ends, but cannot identify how many of those wakes were critical to completing a task. [First refined raw trace](evidence/followup03/trial-3-refined/scheduler.jsonl) · [Second refined raw trace](evidence/followup03/trial-4-refined/scheduler.jsonl)

## Queue occupancy and instrumentation cost

The kernel read both shared queue depths in succession before each dispatch decision. The table pools the two trials per mode. Depths are median / p95 / maximum in tasks. “Both” includes only samples where both reads were positive. CPU 0 hosted the workload. Every CPU could observe these shared queues. Sampling weights dispatch opportunities and excludes running tasks and CPU-local queues. [Method and kernel sampler](IMPLEMENTATION_DETAILS.md) · [Linux queue counter](https://github.com/gregkh/linux/blob/v7.0.14/kernel/sched/ext.c)

| Mode | Dispatch CPU | Samples | Normal | Preferred | Both positive | Normal when both | Preferred when both |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Off | All | 267,717 | 3/6/14 | 0/0/0 | 0 | — | — |
| Off | CPU 0 | 45,480 | 3/6/14 | 0/0/0 | 0 | — | — |
| Previous process | All | 256,773 | 3/6/15 | 0/0/4 | 2.20% | 2/5/8 | 1/3/4 |
| Previous process | CPU 0 | 39,546 | 3/6/15 | 0/0/4 | 2.18% | 2/5/8 | 1/2/4 |
| Refined | All | 247,942 | 3/6/13 | 0/1/4 | 8.77% | 2/4/9 | 1/2/4 |
| Refined | CPU 0 | 41,177 | 3/6/13 | 0/1/4 | 7.20% | 2/5/9 | 1/2/4 |

Refinement put work in both queues more often. On CPU 0 the preferred queue's unconditional p95 rose from zero to one task. Its conditional p95 stayed at two and its maximum stayed at four. Normal-queue median and p95 stayed at three and six. Every dispatch contributed a valid sample, and the per-CPU histograms reconciled with all 772,432 global observations. [Queue measurements](evidence/followup03-comparison.json) · [Independent audit](evidence/followup03-integrity.json)

The first and every 64th dispatch per CPU timed the queue reads and histogram updates. Mean spans on CPU 0 were 163, 170 and 163 ns for off, previous and refined. Host-wide means were 234, 238 and 240 ns. Median wake-instrumentation spans were 3.45, 3.35 and 3.38 µs respectively. The dispatch timer excludes its initial map lookup and final timing bookkeeping. All six trials used instrumentation, so these spans measure specific operations rather than total benchmark overhead. [Timing samples](evidence/followup03-comparison.json)
