# Follow-up 09 — High-contention end-to-end evaluation

**1 of 5 qualification settings passed.** The controller withheld all 27 clean high-contention comparisons. These data cannot establish a scheduler speedup under heavy load.

[Grouped end-to-end data](evidence/followup09/end-to-end-aggregate.json) · [Scheduling and transition measurements](SCHEDULING_EFFECTIVENESS_RESULTS.md)

## Concurrent replay qualification

Five native agents shared two workload CPUs with four continuously runnable workers. A pass required a common five-agent execution interval, matching offline request histories, accepted patches, the assigned scheduler and successful cleanup. Each setting had up to two attempts.

| Roster | Policy | Completed attempts | Interruptions | Attempts passed | Verified replays / agents | Accepted patches / agents |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Mixed | B1 | 2 | 0 | 0 | 7 / 10 | 8 / 10 |
| Tool-intensive | B1 | 2 | 0 | 0 | 8 / 10 | 8 / 10 |
| Transition-intensive | B1 | 2 | 0 | 1 | 9 / 10 | 9 / 10 |
| Mixed | B2 | 2 | 0 | 0 | 6 / 10 | 8 / 10 |
| Mixed | B3 | 2 | 0 | 0 | 6 / 10 | 8 / 10 |

Agent runs failing acceptance across current-protocol qualification attempts total 14. The relay classified 14 as stream errors and 0 as request signature mismatches. A completed patch alone cannot qualify a divergent replay.

Across qualification and clean policy trials, 36 verified agent runs supplied correction counters. The independent verifier confirmed 15 corrected local tool results across 77 receiving requests. [Verification code](../scripts/benchmark_f09_fidelity.py)

## Clean high-contention comparisons

The design assigned three rosters × three policies × three repetitions. B1 uses Linux EEVDF. B2 and B3 use the same custom scheduler, with preference disabled in B2 and enabled in B3. Qualification and diagnostic runs are excluded from every clean timing statistic.

| Roster | Policy | Passed / failed / unrun | Median individual (s) | Individual geometric mean (× B1) | Median makespan (s) | Median makespan (× B1) |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Tool-intensive | B1 | 0 / 0 / 3 | — | — | — | — |
| Tool-intensive | B2 | 0 / 0 / 3 | — | — | — | — |
| Tool-intensive | B3 | 0 / 0 / 3 | — | — | — | — |
| Transition-intensive | B1 | 0 / 0 / 3 | — | — | — | — |
| Transition-intensive | B2 | 0 / 0 / 3 | — | — | — | — |
| Transition-intensive | B3 | 0 / 0 / 3 | — | — | — | — |
| Mixed | B1 | 0 / 0 / 3 | — | — | — | — |
| Mixed | B2 | 0 / 0 / 3 | — | — | — | — |
| Mixed | B3 | 0 / 0 / 3 | — | — | — | — |

Individual time spans launch to completion, including replayed model waits. Makespan spans the first launch to the last completion in a trial. A whole failed trial contributes zero timing samples. Grouped timings require three verified repetitions. Normalization uses each agent’s median B1 time and the roster’s median B1 makespan within this high-contention campaign. A dash indicates insufficient verified repetitions or an unavailable baseline.

## Diagnostic runs

The separate mixed-roster runs used passive wakeup tracing. Each cell had three assigned repetitions. The scheduling report includes events captured before divergence.

| Load | Policy | Validated trials / completed | Verified replays / agents | Accepted patches / agents |
| --- | --- | ---: | ---: | ---: |
| moderate | B1 | 0 / 3 | 12 / 15 | 12 / 15 |
| moderate | B2 | 0 / 3 | 11 / 15 | 12 / 15 |
| moderate | B3 | 0 / 3 | 12 / 15 | 12 / 15 |

## Comparability with Follow-up 08

The archived low and moderate campaign verified 51 of 54 trials. The earlier heavy campaign verified 0 of 27. Both rounds use the same ten recordings, five-agent rosters, two workload CPUs, worker definitions, scheduler policies and timing boundaries. The corrected verifier checks native output, process exit status and signed tool results when handling eligible date, duration and diagnostic ordering differences. The verifier and collection period differ between rounds. The earlier low and moderate within-load policy comparisons retain their original B1 references. [Archived end-to-end results](https://github.com/BeenoSun/CSE506-OS-project/blob/184eb77f2b94ca0d8407ca7375cc05246acdf820/docs/END_TO_END_RESULTS.md) · [Original timing data](evidence/followup08-heavy/analysis.json)

## Reproduction

On the benchmark host, the following command verifies the local checkpoint against the original design, then writes the grouped JSON and this report. The public data contains counts and grouped timing statistics.

```sh
python3 scripts/report_followup09_e2e_public.py /var/lib/cse506-followup09/status.json
```
