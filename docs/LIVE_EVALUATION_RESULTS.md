# Live end-to-end performance evaluation

## High-contention live evaluation

The high-contention extension recorded **20 of 20 trials** and **100 of 100 planned native intervals**. Codex completed 100 / 100 (100.0%) executions. SWE-bench accepted 95 / 100 (95.0%) graded submissions. The controller state is `completed`.

The mean paired makespan difference for B3 minus EEVDF was **15.82 s** across 10 blocks. The 95% paired bootstrap interval was 2.74 to 31.15 s. The interval favors EEVDF on this laptop.

| Scheduler | Trials | Completed / assigned | Accepted / graded | Native timeouts | Individual completion median / p90 (s) | Makespan median / p90 (s) |
|---|---:|---:|---:|---:|---:|---:|
| B1 | 10 | 50 / 50 (100.0%) | 50 / 50 (100.0%) | 0 | 108.45 / 142.08 | 135.37 / 157.69 |
| B3 | 10 | 50 / 50 (100.0%) | 45 / 50 (90.0%) | 0 | 124.77 / 153.60 | 152.94 / 182.28 |

| Paired outcome | Blocks | Mean B3 minus B1 [95% interval] |
|---|---:|---:|
| Makespan (s) | 10 | 15.82 [2.74, 31.15] |
| Mean time to exit, all five agents (s) | 10 | 11.19 [4.86, 19.16] |
| Mean completed-agent time (s) | 10 | 11.19 [4.86, 19.16] |
| Native completion (percentage points) | 10 | 0.00 [0.00, 0.00] |
| SWE-bench acceptance (percentage points) | 10 | -10.00 [-16.00, -4.00] |
| Total admission delay per trial (s) | 10 | -12.89 [-29.42, 12.85] |
| Time waiting after a reservation denial per trial (s) | 10 | -12.88 [-29.40, 12.81] |

B1 uses Linux EEVDF and B3 uses the refined sched_ext policy. Five native Codex agents run the mixed SWE-bench roster with genuine gpt-6.2-sol inference, medium effort and standard reasoning. Each scheduler runs first in five of the ten blocks. The intervals resample whole B1/B3 pairs 10,000 times with the original seed 50610. Both arms contribute their observed process lifetimes to makespan, including failed or timed-out turns. Independent correctness comes from the saved workspace. [Paired estimates](evidence/followup10-high/analysis.json)

### CPU contention

| Scheduler | Full-trial CPU busy, min / median (%) | Five-second windows ≥90% busy | Median waiting threads per CPU | Median runqueue delay (ms) | Median sampled runnable threads per CPU | Trials meeting all frozen pressure criteria | Verified continuous workers |
|---|---:|---:|---:|---:|---:|---:|---:|
| B1 | 99.75 / 100.00 | 266 / 266 | 1.54 | 2.09 | 2.50 | 10 / 10 | 40 / 40 |
| B3 | 100.00 / 100.00 | 297 / 297 | 2.44 | 4.01 | 3.45 | 10 / 10 | 40 / 40 |

The counted windows covered 98.3% of the observed native time. The lowest utilization in a counted window was 94.21%.

Four continuously runnable workers shared CPUs 2 and 4 with the five agents. The common observer read per-CPU busy ticks and Linux scheduler counters on a service CPU. The window counts use intervals lasting at least five seconds. Each trial receipt also includes its final partial interval. Full-trial verification uses the frozen thresholds of 90% busy, one waiting thread per CPU and 1 ms mean runqueue delay. The sampled runnable count covers registered workload trees. [Pressure windows and worker checks](evidence/followup10-high/status.json)

### Inference, tool use and budget

| Scheduler | Requests / settled | Input / output tokens | Tool calls | Tool CPU (s) / meters | Remote time (s) | Admission delay (s) | Requests delayed by a hold / measured | Hold wait (s) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| B1 | 615 / 615 | 8,328,417 / 149,979 | 565 | 123.98 / 50 | 2,752.17 | 2,010.16 | 510 / 615 | 1,994.78 |
| B3 | 597 / 597 | 7,976,609 / 153,643 | 546 | 127.45 / 50 | 2,781.04 | 1,881.28 | 468 / 597 | 1,865.94 |

| Scheduler | Peak in-flight requests per trial, min / max | Wait after a hold denial, median / p90 (s) | Remote duration, median / p90 (s) |
|---|---:|---:|---:|
| B1 | 2 / 3 | 2.50 / 9.55 | 3.10 / 9.33 |
| B3 | 2 / 3 | 2.52 / 8.89 | 3.18 / 9.41 |

The extension added $9.204027 in settled usage. Cumulative settled usage was $27.424715. The conservative cumulative upper bound was **$36.890475**, including 1 outstanding reservation. The opening balance had $18.220688 settled and $27.686448 including holds. The shared target was $40 and the ceiling was $60.

Admission delay covers arrival through dispatch. Hold wait starts when a reservation is first refused for outstanding exposure and ends at admission or terminal refusal. It also includes intervening retries of the ledger lock. These per-request times overlap across clients and contribute to elapsed native time. The prior run recorded total admission delay. The extension additionally measured the hold-specific interval and sampled CPU counters every five seconds on both policies. The later collection period and inherited reservation can affect remote latency and usable API concurrency.

The ledger balance at trial entry determined how many of the five agents could reserve the maximum request cost simultaneously (2 slots in 11 trials, 3 slots in 9 trials). Each reservation held up to $9.46576 pending terminal usage. The two arms began with different capacity in 1 of 10 complete paired blocks.

Reconstructing the ledger after each reservation and settlement put peak high-phase exposure at $59.996888, including up to 4 simultaneous holds. Across both phases the highest exposure was $59.996888. Settled usage releases each unused reservation amount.

Grading outcomes were accepted (95), unresolved (5). Client diagnostics were none. Relay diagnostics were none. Trial infrastructure issues were none. The returned model identifiers were gpt-6.2-sol. Of 1,212 settled responses, 1,212 confirmed medium effort, standard reasoning and the default service tier. [Trial and cost receipts](evidence/followup10-high/status.json)

Placement checks passed in 20 of 20 trials. B1 disabled design-specific hooks in 10 of 10 trials. B3 observed both natural readiness classes and admitted work in 10 of 10 trials. TCP and helper-exit candidates totaled 78,542 and 470, with 183,532 policy admissions.

The local audit reconstructed 20 trials and checked 100 clean base checkouts. Per-request accounting reconciled after including the opening balance and outstanding holds. [Timing, ledger and placement audit](evidence/followup10-high/distributions.json)

The independent patch audit reconciled 100 official harness runs. Empty submissions accounted for 0 grades. The official tests timed out in 0 cases. The audit recorded 0 failed grader attempts and verified 0 same-patch recoveries. [Grade audit](evidence/followup10-high/grading.json)

### Comparison with high-contention replay

In the fixed-trajectory Follow-up 09 experiment, median mixed-roster makespan was 98.58 s for EEVDF and 117.75 s for B3 (3 verified trials per policy). Live medians were 135.37 and 152.94 s. Both median comparisons favor EEVDF for this roster. Live Codex selected its tools adaptively, remote requests incurred real latency, and the cumulative budget affected admission. The paired live estimate above uses only high-contention live blocks. [Controlled replay results](END_TO_END_RESULTS.md)

### Reproduction

From the project root, regenerate both phases offline with `python3 scripts/report_live_evaluation.py docs/evidence/followup10-high/status.json`. On the prepared laptop, the following commands run or resume the high-contention assignment and check its official grading artifacts. Previously measured assignments retain their original receipts.

```sh
python3 -I scripts/run_live_evaluation.py --plan --high
scripts/start_benchmark_docker.sh
pkexec --disable-internal-agent /usr/bin/python3 -I -B "$PWD/scripts/run_live_evaluation.py" --run --high --uid "$(id -u)"
python3 scripts/report_live_evaluation.py /var/lib/cse506-followup10/high/status.json \
  --distributions /var/lib/cse506-followup10/high/distributions.json --check-local-grades
```

## Original low- and moderate-contention evaluation

The controller recorded **40 of 40 comparative trials** and **200 of 200 planned native intervals**. The recorded state is `completed`.

Native Codex completed 199 of 200 assigned executions. SWE-bench accepted **192 of 200 graded submissions**. Of the remaining graded cases, 7 were unresolved and 1 produced an empty patch.

B3 changed mean paired makespan by **12.80 s under low contention** and **-8.48 s under moderate contention** relative to EEVDF. The respective 95% paired intervals were -0.41 to 25.82 s and -25.71 to 16.33 s.

The separate one-agent B3 pilot sent 12 public API requests. 12 terminal receipts confirmed medium reasoning, standard mode and the default service tier. The returned model IDs were gpt-6.2-sol. Observed TCP and helper-exit readiness candidates were 1956 and 11.

### Timing and correctness

An agent completes when native Codex reports a completed turn and exits successfully within the limit. SWE-bench independently grades each saved working tree, including work from a failed or timed-out execution. Individual times below cover completed turns with observed clocks. Makespan spans the first launch through the last process exit when all five intervals are available, including failed runs.

| Load | Policy | Trials | Completed / assigned | Correct / graded | Timeouts | Mean completed agent (s) | Makespan median / p90 (s) |
|---|---|---:|---:|---:|---:|---:|---:|
| low | B1 | 10 | 50 / 50 (100.0%) | 49 / 50 (98.0%) | 0 | 82.61 | 105.79 / 133.94 |
| low | B3 | 10 | 50 / 50 (100.0%) | 49 / 50 (98.0%) | 0 | 85.52 | 123.07 / 149.62 |
| moderate | B1 | 10 | 50 / 50 (100.0%) | 46 / 50 (92.0%) | 0 | 85.82 | 119.92 / 144.85 |
| moderate | B3 | 10 | 49 / 50 (98.0%) | 48 / 50 (96.0%) | 0 | 82.43 | 105.57 / 129.99 |

The following percentiles pool recorded intervals within each load and policy. The paired uncertainty estimates below still use whole blocks.

| Load | Policy | Completed agent p10 / median / p90 (s) | Remote request median / p90 (s) | Verified native CPU placements | Verified background workers |
|---|---|---:|---:|---:|---:|
| low | B1 | 61.20 / 79.59 / 105.27 | 3.82 / 10.66 | 50 / 50 | 0 / 0 |
| low | B3 | 59.11 / 76.59 / 122.13 | 3.98 / 10.86 | 50 / 50 | 0 / 0 |
| moderate | B1 | 63.76 / 80.18 / 116.07 | 3.79 / 11.27 | 50 / 50 | 40 / 40 |
| moderate | B3 | 57.16 / 79.18 / 105.44 | 3.73 / 10.16 | 50 / 50 | 40 / 40 |

The raw-receipt audit reproduced 41 grouped trial receipts, including the pilot. Across comparative trials, native hooks counted 2,375 model requests. The inference table counts requests dispatched to the provider. [Pooled timing and placement checks](evidence/followup10/distributions.json)

Of the independently accepted patches, 192 came from completed turns and 0 from incomplete turns. Incomplete turns accounted for 1 of the empty submissions.

The client recorded `invalid_native_workflow` × 3, `native_model_request_failed` × 1. The relay recorded `provider_error` × 1. The client verified the tool workflow for 196 executions. Native completion uses the turn and exit status independently of this tool check. Each assignment appears once in the trial evidence. Grader errors and missing grades are excluded from the graded denominator.

#### Paired policy differences

Differences subtract B1 from B3 within the same load and block. Negative timings favor B3. Each bracket is a percentile 95% interval from 10,000 resamples of entire paired blocks with replacement (seed 50610). A cell with fewer than two pairs has no interval. Correctness contrasts require grades for every assigned agent on both sides. Tool decisions, remote latency and patch difficulty may differ across runs.

| Load | Metric | Pairs | B3 minus B1 [95% interval] |
|---|---|---:|---:|
| low | Makespan (s) | 10 | 12.80 [-0.41, 25.82] |
| low | Mean time to exit, all five (s) | 10 | 2.90 [-1.54, 7.53] |
| low | Mean completed-agent time (s) | 10 | 2.90 [-1.54, 7.53] |
| low | Aggregate relay admission delay (s) | 10 | 4.30 [-2.75, 12.36] |
| low | Execution completion (percentage points) | 10 | 0.00 [0.00, 0.00] |
| low | SWE-bench acceptance (percentage points) | 10 | 0.00 [-6.00, 6.00] |
| moderate | Makespan (s) | 10 | -8.48 [-25.71, 16.33] |
| moderate | Mean time to exit, all five (s) | 10 | -4.68 [-11.03, 1.83] |
| moderate | Mean completed-agent time (s) | 10 | -3.55 [-8.45, 2.10] |
| moderate | Aggregate relay admission delay (s) | 10 | -6.32 [-20.16, 4.90] |
| moderate | Execution completion (percentage points) | 10 | -2.00 [-6.00, 0.00] |
| moderate | SWE-bench acceptance (percentage points) | 10 | 4.00 [-6.00, 12.00] |

The five agents in a trial share CPUs and API conditions. The paired block is the unit of uncertainty. The completed-agent mean can also move when the set of successful agents changes. These intervals describe this laptop and acquisition period. The five cases came from a previously solved and qualified replay roster, which limits how far its acceptance rates generalize across SWE-bench.

### Inference, tools and scheduling

| Load | Policy | Requests / receipts | Input / output tokens | Tool calls | Tool CPU (s) / agents measured | Remote total (s) |
|---|---|---:|---:|---:|---:|---:|
| low | B1 | 595 / 595 | 7,926,416 / 147,609 | 545 | 106.29 / 50 | 3,223.34 |
| low | B3 | 597 / 597 | 7,932,240 / 153,363 | 544 | 100.62 / 47 | 3,324.92 |
| moderate | B1 | 597 / 597 | 7,978,181 / 154,372 | 546 | 106.55 / 50 | 3,281.93 |
| moderate | B3 | 586 / 585 | 7,734,596 / 144,202 | 536 | 107.91 / 49 | 3,119.10 |

| Load | Policy | Placement checks | Median CPU busy (%) | TCP / helper-exit candidates | Admissions |
|---|---|---:|---:|---:|---:|
| low | B1 | 10 / 10 | 16.05 | — | — |
| low | B3 | 10 / 10 | 14.27 | 93,462 / 537 | 226,036 |
| moderate | B1 | 10 / 10 | 36.33 | — | — |
| moderate | B3 | 10 / 10 | 38.02 | 83,674 / 527 | 208,738 |

Both readiness classes and actual admissions were observed in 20 of 20 B3 trials. 20 of 20 B1 trials ran with design-specific hooks disabled.

Remote duration runs from relay dispatch to the terminal provider event, including network transfer and stream delivery. The total sums overlapping requests from concurrently running agents. The native tool CPU meter covers verified shell and patch phases. Missing meters are reported separately from measured zeros.

### Comparison with controlled replay

The low-contention replay had a mean paired makespan difference of -0.14 s across 3 mixed-roster blocks. The live estimate is 12.80 [-0.41, 25.82] s across 10 pairs. The live interval includes both a B3 speedup and a slowdown.

The moderate-contention replay had a mean paired makespan difference of -0.97 s across 3 mixed-roster blocks. The live estimate is -8.48 [-25.71, 16.33] s across 10 pairs. The live interval includes both a B3 speedup and a slowdown.

The archived replay used fixed model streams. Live episodes use fresh inference and can choose different commands and repairs. [Follow-up 08 analysis](evidence/followup08-reliability/analysis.json)

### Cost and evidence

The pilot and comparative runs share one ledger. It contains 2,387 reservations and 2,386 verified terminal receipts. Published rates put usage between $18.220688 and $27.686448. The upper bound includes the maximum charge for each outstanding reservation (1 outstanding). The target was $40 and the hard ceiling was $60. [OpenAI model pricing](https://developers.openai.com/api/docs/models/gpt-6.2-sol)

The relays spent 2,386.03 aggregate seconds between receiving a native request and dispatching it upstream. This includes waiting for simultaneous budget reservations to settle. It contributes to native elapsed time and is excluded from the remote-duration column. Overlapping waits cannot be subtracted directly from makespan. A retained hold can reduce how many requests run at once in later trials, so live differences include any imbalance in that delay.

Each comparative attempt has a grouped receipt with its load, block, policy, outcome counts, timing distribution, grades, placement and usage. Raw agent clocks, hooks, requests' configuration and usage receipts, scheduler logs and official grading artifacts are retained locally under `/var/lib/cse506-followup10/`. [Trial and cost evidence](evidence/followup10/status.json) · [Paired estimates](evidence/followup10/analysis.json)

### Reproduction

Run the following from the project root on the prepared laptop. The first command prints the assignments. The controller uses the existing isolated project credential and resumes from its durable ledger and intents. It also reconstructs group distributions from private clocks. The last command checks official grade artifacts and imports the grouped evidence.

```sh
python3 -I scripts/run_live_evaluation.py --plan
scripts/start_benchmark_docker.sh
pkexec --disable-internal-agent /usr/bin/python3 -I -B "$PWD/scripts/run_live_evaluation.py" --run --uid "$(id -u)"
python3 scripts/report_live_evaluation.py /var/lib/cse506-followup10/status.json \
  --distributions /var/lib/cse506-followup10/distributions.json --check-local-grades
```

On another machine, `python3 scripts/report_live_evaluation.py docs/evidence/followup10/status.json` regenerates the report from the published aggregate files offline. On the laptop, the controller's `--summarize` action can independently rebuild its aggregate distributions without starting agents.

The five mixed-roster instances share CPUs 2 and 4. The coordinator and relays use CPUs 0, 6, 8 and 10. Low contention has zero workers. Moderate contention has four synchronized workers with a 10 ms busy phase per 40 ms. Each episode has 360 seconds, 48 model requests and 16,384 output tokens per request. Preparation and grading run outside the native timing interval. [Implementation details](IMPLEMENTATION_DETAILS.md#follow-up-10--live-evaluation)

An independent local audit reconciled the comparative grades against saved patch digests and pinned environments. Of these grades, 199 came from official harness runs and 1 from empty submissions. The official tests timed out in 0 runs. The number of workspaces regraded after an infrastructure error was 1. The audit verified identical patch bytes at both attempts. [Grade audit](evidence/followup10/grading.json)
