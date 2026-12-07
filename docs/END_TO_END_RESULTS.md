# Follow-up 09 — High-contention end-to-end evaluation

**All five high-contention qualification settings passed.** 27 of 27 clean policy trials passed full validation.

[Grouped end-to-end data](evidence/followup09/end-to-end-aggregate.json) · [Scheduling and transition measurements](SCHEDULING_EFFECTIVENESS_RESULTS.md)

## Fixed-trajectory pilot

Two native clients shared the high-contention CPUs with four continuously runnable workers under EEVDF. The pilot completed 1 attempt, verified 2 of 2 agent replays and accepted 2 final patches. The offline relays reported 0 outbound requests. The pilot contributes no policy timing samples.

The verifier checked 21 shell exits and 2 native patch actions. 4 distinct tool results had different ordinary output across 14 receiving requests.

## Concurrent replay qualification

Five native agents shared two workload CPUs with four continuously runnable workers. A pass required a common five-agent execution interval, matching offline request histories, accepted patches, the assigned scheduler and successful cleanup. Each setting had up to two attempts.

| Roster | Policy | Completed attempts | Interruptions | Attempts passed | Verified replays / agents | Accepted patches / agents |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Mixed | B1 | 1 | 0 | 1 | 5 / 5 | 5 / 5 |
| Tool-intensive | B1 | 1 | 0 | 1 | 5 / 5 | 5 / 5 |
| Transition-intensive | B1 | 1 | 0 | 1 | 5 / 5 | 5 / 5 |
| Mixed | B2 | 1 | 0 | 1 | 5 / 5 | 5 / 5 |
| Mixed | B3 | 1 | 0 | 1 | 5 / 5 | 5 / 5 |

### Prior qualification rounds

The table above uses the current replay protocol. Earlier rounds ended before any clean high-contention comparison. The diagnostic counts below use each round’s own protocol.

| Round | Qualified settings / 5 | Completed gate attempts | Verified gate replays / agents | Accepted gate patches / agents | Gate disposition |
| --- | ---: | ---: | ---: | ---: | --- |
| 1 | 1 / 5 | 10 | 36 / 50 | 41 / 50 | Withheld matrix |
| 2 | 1 / 5 | 10 | 37 / 50 | 37 / 50 | Withheld matrix |

| Earlier round | Diagnostic load | Policy | Validated trials / completed | Verified replays / agents |
| --- | --- | --- | ---: | ---: |
| 1 | moderate | B1 | 0 / 3 | 12 / 15 |
| 1 | moderate | B2 | 0 / 3 | 11 / 15 |
| 1 | moderate | B3 | 0 / 3 | 12 / 15 |
| 2 | moderate | B1 | 0 / 3 | 12 / 15 |
| 2 | moderate | B2 | 0 / 3 | 12 / 15 |
| 2 | moderate | B3 | 0 / 3 | 12 / 15 |

Verified qualification and clean replays matched 1506 shell exits and 236 patch actions. 383 distinct result instances varied in ordinary output across 1080 receiving requests, including repeated histories. [Replay verifier](../scripts/benchmark_native_fidelity.py)

## Clean high-contention comparisons

The design assigned three rosters × three policies × three repetitions. B1 uses Linux EEVDF. B2 and B3 use the same custom scheduler, with preference disabled in B2 and enabled in B3. Qualification and diagnostic runs are excluded from every clean timing statistic.

| Roster | Policy | Passed / failed / unrun | Median individual (s) | Individual geometric mean (× B1) | Median makespan (s) | Median makespan (× B1) |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Tool-intensive | B1 | 3 / 0 / 0 | 61.541 | 1.032 | 100.893 | 1.000 |
| Tool-intensive | B2 | 3 / 0 / 0 | 72.998 | 1.203 | 113.197 | 1.122 |
| Tool-intensive | B3 | 3 / 0 / 0 | 73.986 | 1.218 | 118.572 | 1.175 |
| Transition-intensive | B1 | 3 / 0 / 0 | 56.779 | 1.003 | 66.764 | 1.000 |
| Transition-intensive | B2 | 3 / 0 / 0 | 70.592 | 1.232 | 80.886 | 1.212 |
| Transition-intensive | B3 | 3 / 0 / 0 | 70.210 | 1.221 | 80.359 | 1.204 |
| Mixed | B1 | 3 / 0 / 0 | 62.142 | 1.006 | 98.583 | 1.000 |
| Mixed | B2 | 3 / 0 / 0 | 76.028 | 1.230 | 117.810 | 1.195 |
| Mixed | B3 | 3 / 0 / 0 | 75.147 | 1.226 | 117.753 | 1.194 |

Individual time spans launch to completion, including replayed model waits. Makespan spans the first launch to the last completion in a trial. A whole failed trial contributes zero timing samples. Grouped timings require three verified repetitions. Normalization uses each agent’s median B1 time and the roster’s median B1 makespan within this high-contention campaign. A dash indicates insufficient verified repetitions or an unavailable baseline.

The following descriptive differences compare B3 with B2 at high contention. Negative values indicate faster completion with preference enabled. The ratios use rounded group statistics.

| Roster | Change in individual geometric mean | Change in median makespan |
| --- | ---: | ---: |
| Tool-intensive | +1.26% | +4.74% |
| Transition-intensive | -0.91% | -0.65% |
| Mixed | -0.36% | -0.04% |

### Tool CPU service

Each trial sums native tool CPU service across five clients and divides it by the sum for their frozen recordings. The table gives the median of three verified repetitions per cell. CPU service is a workload sanity measurement. Tool identity, arguments, outcomes and final patches determine acceptance.

| Roster | Policy | Repetitions | Replay / recording tool CPU |
| --- | --- | ---: | ---: |
| Tool-intensive | B1 | 3 | 1.081 |
| Tool-intensive | B2 | 3 | 1.031 |
| Tool-intensive | B3 | 3 | 1.204 |
| Transition-intensive | B1 | 3 | 1.254 |
| Transition-intensive | B2 | 3 | 1.222 |
| Transition-intensive | B3 | 3 | 1.256 |
| Mixed | B1 | 3 | 1.049 |
| Mixed | B2 | 3 | 1.239 |
| Mixed | B3 | 3 | 1.234 |

## Diagnostic runs

1 diagnostic attempt was interrupted before completion. The table and timing statistics count completed runs.

The separate mixed-roster runs used passive wakeup tracing. Each cell had three assigned repetitions. The scheduling report includes events captured before divergence.

| Load | Policy | Validated trials / completed | Verified replays / agents | Accepted patches / agents |
| --- | --- | ---: | ---: | ---: |
| high | B1 | 3 / 3 | 15 / 15 | 15 / 15 |
| high | B2 | 3 / 3 | 15 / 15 | 15 / 15 |
| high | B3 | 3 / 3 | 15 / 15 | 15 / 15 |
| moderate | B1 | 3 / 3 | 15 / 15 | 15 / 15 |
| moderate | B2 | 3 / 3 | 15 / 15 | 15 / 15 |
| moderate | B3 | 3 / 3 | 15 / 15 | 15 / 15 |

## Comparability with Follow-up 08

The archived low and moderate campaign verified 51 of 54 trials. The earlier heavy campaign verified 0 of 27. Both rounds use the same ten recordings, five-agent rosters, two workload CPUs, worker definitions, scheduler policies and timing boundaries. The fixed-trajectory verifier allows ordinary tool output to vary while checking the ordered requests and tool decisions, real shell exits, native patch effects and accepted final diff. Previously verified low and moderate trials already met those native workload checks. Their original exclusions remain, so absolute comparisons across loads also reflect which trials qualified. The verifier and collection period differ between rounds. The earlier low and moderate within-load policy comparisons retain their original B1 references. [Archived end-to-end results](https://github.com/BeenoSun/CSE506-OS-project/blob/184eb77f2b94ca0d8407ca7375cc05246acdf820/docs/END_TO_END_RESULTS.md) · [Original timing data](evidence/followup08-heavy/analysis.json)

## Reproduction

On the benchmark host, the following command verifies the local checkpoint against the original design, then writes the grouped JSON and this report. The public data contains counts and grouped timing statistics.

```sh
python3 scripts/report_followup09_e2e_public.py /var/lib/cse506-followup09/status.json
```
