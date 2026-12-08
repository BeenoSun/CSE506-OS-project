# Live end-to-end performance evaluation

The controller recorded **40 of 40 comparative trials** and **200 of 200 planned native intervals**. The recorded state is `completed`.

Native Codex completed 199 of 200 assigned executions. SWE-bench accepted **192 of 200 graded submissions**. Of the remaining graded cases, 7 were unresolved and 1 produced an empty patch.

B3 changed mean paired makespan by **12.80 s under low contention** and **-8.48 s under moderate contention** relative to EEVDF. The respective 95% paired intervals were -0.41 to 25.82 s and -25.71 to 16.33 s.

The separate one-agent B3 pilot sent 12 public API requests. 12 terminal receipts confirmed medium reasoning, standard mode and the default service tier. The returned model IDs were gpt-6.2-sol. Observed TCP and helper-exit readiness candidates were 1956 and 11.

## Timing and correctness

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

### Paired policy differences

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

## Inference, tools and scheduling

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

## Comparison with controlled replay

The low-contention replay had a mean paired makespan difference of -0.14 s across 3 mixed-roster blocks. The live estimate is 12.80 [-0.41, 25.82] s across 10 pairs. The live interval includes both a B3 speedup and a slowdown.

The moderate-contention replay had a mean paired makespan difference of -0.97 s across 3 mixed-roster blocks. The live estimate is -8.48 [-25.71, 16.33] s across 10 pairs. The live interval includes both a B3 speedup and a slowdown.

The archived replay used fixed model streams. Live episodes use fresh inference and can choose different commands and repairs. [Follow-up 08 analysis](evidence/followup08-reliability/analysis.json)

## Cost and evidence

The pilot and comparative runs share one ledger. It contains 2,387 reservations and 2,386 verified terminal receipts. Published rates put usage between $18.220688 and $27.686448. The upper bound includes the maximum charge for each outstanding reservation (1 outstanding). The target was $40 and the hard ceiling was $60. [OpenAI model pricing](https://developers.openai.com/api/docs/models/gpt-6.2-sol)

The relays spent 2,386.03 aggregate seconds between receiving a native request and dispatching it upstream. This includes waiting for simultaneous budget reservations to settle. It contributes to native elapsed time and is excluded from the remote-duration column. Overlapping waits cannot be subtracted directly from makespan. A retained hold can reduce how many requests run at once in later trials, so live differences include any imbalance in that delay.

Each comparative attempt has a grouped receipt with its load, block, policy, outcome counts, timing distribution, grades, placement and usage. Raw agent clocks, hooks, requests' configuration and usage receipts, scheduler logs and official grading artifacts are retained locally under `/var/lib/cse506-followup10/`. [Trial and cost evidence](evidence/followup10/status.json) · [Paired estimates](evidence/followup10/analysis.json)

## Reproduction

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
