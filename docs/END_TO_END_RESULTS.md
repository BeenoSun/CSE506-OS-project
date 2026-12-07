# Follow-up 08 — End-to-end performance under CPU contention

Follow-up 09 preserves the measurements below. Its new high-load policy comparison requires all three five-agent compositions to pass concurrent EEVDF replay and the mixed roster to pass both custom scheduler modes. No Follow-up 09 policy timings have been collected for this checkpoint. [Scheduling diagnostics](SCHEDULING_EFFECTIVENESS_RESULTS.md)

**0 of 27 attempted high-contention trials passed** across three workload compositions and three scheduler policies. All 27 additional assignments ran. Counting the 51 verified low and moderate trials, 51 of 81 attempted trials passed. The combined timing analysis has 255 normalized agent completions and 51 normalized makespans.

[High-contention snapshot](evidence/followup08-heavy/snapshot.json) · [Earlier low and moderate snapshot](evidence/followup08-reliability/snapshot.json) · [Combined raw times, normalized times and B1 references](evidence/followup08-heavy/analysis.json)

## High-contention outcomes

These descriptive B3-to-B2 differences use whole verified trials with matching high-contention B1 references. Negative values indicate faster completion with preference enabled. Unequal pass counts can change which repetitions enter a comparison.

| Composition | B2 / B3 trials passed | Individual geometric mean change | Median makespan change |
| --- | ---: | ---: | ---: |
| Tool-intensive | 0 / 0 | — | — |
| Transition-intensive | 0 / 0 | — | — |
| Mixed | 0 / 0 | — | — |

**No high-contention performance estimate is available.** No high-contention trial passed all five agents’ checks. The experiment therefore supplies no valid completion-time or makespan baseline for comparing scheduler policies under heavy load. The calibration pressure measurements remain available.

## Experimental settings

Linux `7.0.0-43-generic` ran on `x86_64`. Five offline native agents shared workload CPUs 2, 4. The replay services and observer ran on the separate service CPU allocation (0, 6, 8, 10). Set-up and independent grading fall outside the timing interval.

B1 runs default EEVDF without design hooks. B2 runs the frozen Follow-up 03 scheduler with preference disabled. B3 enables refined preference in that scheduler. Within each composition and contention setting, the three repetitions rotate policy position. Each agent has a fresh workspace, process and offline replay session. All arms use the same ten frozen recordings and the same corrected replay checks.

| Composition | Five concurrent workload instances |
| --- | --- |
| Tool-intensive | `matplotlib__matplotlib-23987`, `pytest-dev__pytest-5495`, `astropy__astropy-6938`, `astropy__astropy-14995`, `sympy__sympy-18189` |
| Transition-intensive | `scikit-learn__scikit-learn-13779`, `pytest-dev__pytest-5692`, `sphinx-doc__sphinx-8713`, `pytest-dev__pytest-9359`, `scikit-learn__scikit-learn-15535` |
| Mixed | `matplotlib__matplotlib-23987`, `pytest-dev__pytest-5692`, `astropy__astropy-6938`, `pytest-dev__pytest-9359`, `sympy__sympy-18189` |

The workload categories are relative to this cohort. Local tools used 3.576–5.515% of wall time in the tool-intensive group and 2.463–3.228% in the transition-intensive group. Transition frequencies overlap at 18.431–33.290 and 23.929–27.125 per minute, respectively. [Follow-up 07 workload characterization](BENCHMARK_WORKLOAD_RESULTS.md)

The corrected replay protocol has SHA-256 `a8d0b5753bea4575c17ea81784f25b078445c1215657a7b475e735c7ee25b903`. The scheduler revision is `9d2bd66b0773977395d56948ef1464b68d4b0d29`. The portable analysis authenticates the earlier snapshot against `13f02a52b302ba734857e9ded69467cec831062c886a1987a6f9e6d215814345`. Earlier trial identifiers and measurements are preserved, including the original word `high` in identifiers for the setting now called moderate. Each campaign retains its native trial order. [Earlier report and reliability investigation](https://github.com/BeenoSun/CSE506-OS-project/blob/c8eb6a738661245067cd48a66234409376a43f16/docs/END_TO_END_RESULTS.md)

## EEVDF contention characterization

All three settings use the same five-agent mixed roster on CPUs 2 and 4. Full-run measurements cover the observer’s complete interval. The active window covers 12 seconds with all five native agents present. Each agent must receive a verified initial offline response by the end of the window. The kernel’s per-CPU counters supply busy time, mean waiting tasks per CPU and mean runqueue delay per timeslice. Sampled excess runnable tasks provide a separate pressure measure.

The earlier higher-load setting is now labeled **moderate**. Its four synchronized workers each run for 10 ms of every 40 ms. The low setting uses no workers. High uses ordinary CPU-bound workers with continuous demand. Before any new B2 or B3 trial, the EEVDF selection rule required at least 90% busy time, one waiting task per CPU and 1 ms mean runqueue delay in **both** measurement intervals. Candidates were tested in their predeclared order.

| Load | Candidate | Workers | Interval | Duration (s) | CPU busy (%) | Waiting per CPU | Sampled excess per CPU | Mean queue delay (ms) | Full trial replay / patch |
| --- | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | --- |
| low | shared_natural | 0 | full | 86.596 | 19.8 | 0.154 | 0.114 | 0.180 | 5 / 5 · 5 / 5 |
| low | shared_natural | 0 | active | 12.001 | 44.5 | 0.867 | 0.723 | 0.404 | 5 / 5 · 5 / 5 |
| moderate | shared_10 | 4 | full | 87.966 | 40.4 | 0.537 | 0.459 | 0.648 | 5 / 5 · 5 / 5 |
| moderate | shared_10 | 4 | active | 12.001 | 60.4 | 1.325 | 1.105 | 0.686 | 5 / 5 · 5 / 5 |
| high | heavy_continuous_4 | 4 | full | 61.054 | 100.0 | 1.670 | 1.649 | 2.145 | 1 / 5 · 2 / 5 |
| high | heavy_continuous_4 | 4 | active | 12.001 | 100.0 | 3.088 | 3.025 | 1.970 | 1 / 5 · 2 / 5 |

The EEVDF pressure measurements qualified **heavy_continuous_4** with 4 continuous workers. This configuration was frozen for all 27 additional policy assignments. Calibration trials are excluded from policy timings and B1 references. The pressure gate checks all five native agents throughout the active interval and their initial offline responses by its end. Full replay success is recorded separately in the last column.

Whole-run pressure during the subsequent high-contention B1 comparisons provides a check across the three rosters. Values include failed as well as verified trials with available counters.

| Composition | Trials measured | CPU busy range (%) | Median waiting per CPU | Median queue delay (ms) |
| --- | ---: | ---: | ---: | ---: |
| Tool-intensive | 3 | 99.4–100.0 | 1.754 | 2.274 |
| Transition-intensive | 3 | 100.0–100.0 | 1.822 | 1.962 |
| Mixed | 3 | 100.0–100.0 | 1.724 | 2.237 |

## Completion time and makespan

Individual time runs from native agent launch to completion and includes replayed model waits. Makespan runs from the first launch to the last completion in the same trial. Times below use seconds. Individual ratios use each instance’s B1 median within its composition and contention level. Makespan ratios use the corresponding B1 trial median. Lower ratios indicate faster completion. A dash denotes a missing measurement or baseline.

| Composition | Load | Policy | Trials passed / failed / missing | Agents with B1 reference | Median individual (s) | Individual geometric mean (× B1) | Median makespan (s) | Median makespan (× B1) |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Tool-intensive | low | B1 | 3 / 0 / 0 | 15 | 47.700 | 0.999 | 86.327 | 1.000 |
| Tool-intensive | low | B2 | 3 / 0 / 0 | 15 | 47.620 | 1.000 | 86.434 | 1.001 |
| Tool-intensive | low | B3 | 3 / 0 / 0 | 15 | 47.845 | 1.002 | 86.530 | 1.002 |
| Tool-intensive | moderate | B1 | 3 / 0 / 0 | 15 | 49.263 | 1.001 | 86.595 | 1.000 |
| Tool-intensive | moderate | B2 | 3 / 0 / 0 | 15 | 48.918 | 0.995 | 87.656 | 1.012 |
| Tool-intensive | moderate | B3 | 3 / 0 / 0 | 15 | 48.876 | 0.994 | 86.002 | 0.993 |
| Tool-intensive | high | B1 | 0 / 3 / 0 | 0 | — | — | — | — |
| Tool-intensive | high | B2 | 0 / 3 / 0 | 0 | — | — | — | — |
| Tool-intensive | high | B3 | 0 / 3 / 0 | 0 | — | — | — | — |
| Transition-intensive | low | B1 | 3 / 0 / 0 | 15 | 47.021 | 1.000 | 54.774 | 1.000 |
| Transition-intensive | low | B2 | 3 / 0 / 0 | 15 | 46.999 | 0.998 | 54.558 | 0.996 |
| Transition-intensive | low | B3 | 3 / 0 / 0 | 15 | 46.903 | 0.998 | 54.714 | 0.999 |
| Transition-intensive | moderate | B1 | 2 / 1 / 0 | 10 | 48.338 | 1.000 | 56.069 | 1.000 |
| Transition-intensive | moderate | B2 | 2 / 1 / 0 | 10 | 48.142 | 0.995 | 55.928 | 0.997 |
| Transition-intensive | moderate | B3 | 2 / 1 / 0 | 10 | 48.111 | 0.996 | 55.814 | 0.995 |
| Transition-intensive | high | B1 | 0 / 3 / 0 | 0 | — | — | — | — |
| Transition-intensive | high | B2 | 0 / 3 / 0 | 0 | — | — | — | — |
| Transition-intensive | high | B3 | 0 / 3 / 0 | 0 | — | — | — | — |
| Mixed | low | B1 | 3 / 0 / 0 | 15 | 51.159 | 1.001 | 86.560 | 1.000 |
| Mixed | low | B2 | 3 / 0 / 0 | 15 | 51.104 | 0.997 | 86.369 | 0.998 |
| Mixed | low | B3 | 3 / 0 / 0 | 15 | 50.926 | 0.998 | 86.450 | 0.999 |
| Mixed | moderate | B1 | 3 / 0 / 0 | 15 | 52.101 | 1.001 | 88.140 | 1.000 |
| Mixed | moderate | B2 | 3 / 0 / 0 | 15 | 52.331 | 0.998 | 87.772 | 0.996 |
| Mixed | moderate | B3 | 3 / 0 / 0 | 15 | 52.084 | 0.995 | 87.676 | 0.995 |
| Mixed | high | B1 | 0 / 3 / 0 | 0 | — | — | — | — |
| Mixed | high | B2 | 0 / 3 / 0 | 0 | — | — | — | — |
| Mixed | high | B3 | 0 / 3 / 0 | 0 | — | — | — | — |

### Effect of refined preference

Each difference compares the B3 time with the named control in the same fully measured composition and load. Negative values indicate faster completion. The B3-to-B2 comparison measures the change associated with enabling refined preference.

| Composition | Load | Control | Individual geometric mean change (%) | Median makespan change (%) |
| --- | --- | --- | ---: | ---: |
| Tool-intensive | low | B1 | +0.33 | +0.23 |
| Tool-intensive | low | B2 | +0.25 | +0.11 |
| Tool-intensive | moderate | B1 | -0.66 | -0.69 |
| Tool-intensive | moderate | B2 | -0.14 | -1.89 |
| Transition-intensive | low | B1 | -0.15 | -0.11 |
| Transition-intensive | low | B2 | -0.01 | +0.29 |
| Mixed | low | B1 | -0.26 | -0.13 |
| Mixed | low | B2 | +0.13 | +0.09 |
| Mixed | moderate | B1 | -0.57 | -0.53 |
| Mixed | moderate | B2 | -0.34 | -0.11 |

Across the 5 fully measured settings, enabling preference reduced the observed individual geometric mean in 3 and the observed median makespan in 2. Each setting has three repetitions per policy. These descriptive comparisons do not quantify statistical uncertainty.

If replay failure rates differ by policy, that can affect which trials enter the comparison.

![Normalized agent completion times and makespans under low, moderate and high contention](evidence/followup08-heavy/normalized-times.svg)

Boxes show the interquartile range of individual normalized times with Tukey whiskers. The adjacent diamonds show the median normalized makespan with the minimum and maximum verified repetitions. All panels share a vertical scale and the EEVDF reference at 1.0. [PDF](evidence/followup08-heavy/normalized-times.pdf) · [PNG](evidence/followup08-heavy/normalized-times.png)

## Validation and limitations

| Policy | Low passed / attempted | Moderate passed / attempted | High passed / attempted |
| --- | ---: | ---: | ---: |
| B1 | 9 / 9 | 8 / 9 | 0 / 9 |
| B2 | 9 / 9 | 8 / 9 | 0 / 9 |
| B3 | 9 / 9 | 8 / 9 | 0 / 9 |

The checks and kernel counts below cover the additional high-contention campaign. The [earlier report](https://github.com/BeenoSun/CSE506-OS-project/blob/c8eb6a738661245067cd48a66234409376a43f16/docs/END_TO_END_RESULTS.md) contains corresponding receipts for low and moderate.

Each replay runs in its own fresh workspace with a separate offline session. The checker captures the complete Git patch and compares its bytes with both independently accepted Follow-up 07 patches. It rechecks the grading inputs and the two prior official grades. The official test suite ran in Follow-up 07. [Correctness checker](../scripts/benchmark_e2e_grade.py)

### Calibration evidence

| Policy | Trial receipts | Agents matching offline replay | Accepted patches | Observer confirmed scheduler | Enrollment passed | External tool witnessed | Clean scheduler after trial |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| B1 | 1 | 1 / 5 | 2 / 5 | 1 / 1 | 1 / 1 | 1 / 1 | 1 / 1 |

Fractions count passed checks among receipts containing that check. The enrollment observer samples agent, tool and worker threads and checks task scheduling class, CPU affinity and kernel enrollment. Short-lived tools can exit between samples.

| Policy | Agent thread checks | Tool thread checks | Worker thread checks | Off-workload service thread checks | Mismatched checks across all roles |
| --- | ---: | ---: | ---: | ---: | ---: |
| B1 | 3510 | 91 | 244 | 610 | 0 |

The local relay journals recorded 0 outbound POST attempts across 5 agent receipts.

The controller confirmed cleanup of 5 of 5 recorded workspaces.

### Policy comparison evidence

| Policy | Trial receipts | Agents matching offline replay | Accepted patches | Observer confirmed scheduler | Enrollment passed | External tool witnessed | Clean scheduler after trial |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| B1 | 9 | 20 / 45 | 23 / 45 | 9 / 9 | 9 / 9 | 9 / 9 | 9 / 9 |
| B2 | 9 | 22 / 45 | 24 / 45 | 9 / 9 | 9 / 9 | 9 / 9 | 9 / 9 |
| B3 | 9 | 24 / 45 | 24 / 45 | 9 / 9 | 9 / 9 | 9 / 9 | 9 / 9 |

Fractions count passed checks among receipts containing that check. The enrollment observer samples agent, tool and worker threads and checks task scheduling class, CPU affinity and kernel enrollment. Short-lived tools can exit between samples.

| Policy | Agent thread checks | Tool thread checks | Worker thread checks | Off-workload service thread checks | Mismatched checks across all roles |
| --- | ---: | ---: | ---: | ---: | ---: |
| B1 | 39741 | 800 | 2280 | 6278 | 0 |
| B2 | 43565 | 959 | 2816 | 8127 | 0 |
| B3 | 43914 | 995 | 2800 | 8122 | 0 |

The local relay journals recorded 0 outbound POST attempts across 135 agent receipts.

The controller confirmed cleanup of 135 of 135 recorded workspaces.

### Observed policy modes

| Policy | Observed mode (trial count) | Passed trials | Failed trials | Complete kernel accounting / available trials | Preferred admissions (sum) | Admissions from failed trials |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| B1 | EEVDF without hooks (9) | 0 | 9 | — | — | — |
| B2 | off (9) | 0 | 9 | 9 / 9 | 0 | 0 |
| B3 | refined (9) | 0 | 9 | 9 / 9 | 100,607 | 100,607 |

B2 and B3 modes come from the scheduler attachment receipts. Admission totals cover complete kernel accounting receipts from both passed and failed policy trials. A dash marks an inapplicable or unavailable count. B1 runs EEVDF without design hooks.

### Post-run investigation of replay failures

The diagnostic compares the original and failed full native output digests for the same shell command. The first evidence column for each phase also requires matching both the original and failed signed model-visible tool results. The other column counts cases where only the native output reconstruction was verified. Each failed agent session appears in one category, using the strongest verified reconstruction of an affected shell result.

| Reconstructed difference | Calibration, native and signed | Calibration, native only | Policy trials, native and signed | Policy trials, native only |
| --- | ---: | ---: | ---: | ---: |
| Directory timestamps printed by GNU ls | 3 | 0 | 15 | 0 |
| Elapsed seconds printed by the command | 0 | 0 | 2 | 1 |

Of 4 failed agent sessions during calibration and 69 during policy trials, 1 and 51, respectively, have no verified native reconstruction. A reconstructed shell result can explain one divergent input in a request containing several. [Screened per-session diagnostics](evidence/followup08-heavy/failure-diagnostics.json)

The heavy campaign ran after local midnight, later than the low and moderate campaign. The directory reconstructions vary the displayed date and minute. Counting each failed agent session once, 15 showed a calendar-day change during the policy trials and 3 during calibration. The time of collection therefore differs systematically by load. The design cannot isolate how much of the change in replay reliability came from CPU demand. These post-run checks leave all recorded trial verdicts intact.

### Divergent trials

Each failed assignment remains in the trial inventory. A whole failed trial contributes zero timing samples, even when other agents in that trial completed successfully.

| Load | Source trial ID | Affected instance | Recorded reason | Served exchanges | Accepted patch |
| --- | --- | --- | --- | ---: | --- |
| moderate | `r2-transition_only-high-B2` | pytest-dev__pytest-9359 | request_signature_mismatch | 9 | Yes |
| moderate | `r2-transition_only-high-B3` | pytest-dev__pytest-9359 | request_signature_mismatch | 9 | Yes |
| moderate | `r3-transition_only-high-B1` | sphinx-doc__sphinx-8713 | request_signature_mismatch | 4 | No |
| high | `heavy-r1-transition_only-high-B3` | pytest-dev__pytest-9359 | request_signature_mismatch | 4 | No |
| high | `heavy-r1-transition_only-high-B2` | pytest-dev__pytest-9359 | request_signature_mismatch | 4 | No |
| high | `heavy-r1-transition_only-high-B2` | scikit-learn__scikit-learn-15535 | request_signature_mismatch | 9 | Yes |
| high | `heavy-r1-transition_only-high-B1` | pytest-dev__pytest-9359 | request_signature_mismatch | 4 | No |
| high | `heavy-r1-transition_only-high-B1` | scikit-learn__scikit-learn-15535 | request_signature_mismatch | 9 | Yes |
| high | `heavy-r1-tool_only-high-B2` | matplotlib__matplotlib-23987 | request_signature_mismatch | 4 | No |
| high | `heavy-r1-tool_only-high-B2` | astropy__astropy-6938 | request_signature_mismatch | 5 | No |
| high | `heavy-r1-tool_only-high-B2` | astropy__astropy-14995 | request_signature_mismatch | 5 | No |
| high | `heavy-r1-tool_only-high-B1` | matplotlib__matplotlib-23987 | request_signature_mismatch | 4 | No |
| high | `heavy-r1-tool_only-high-B1` | astropy__astropy-6938 | request_signature_mismatch | 5 | No |
| high | `heavy-r1-tool_only-high-B1` | astropy__astropy-14995 | request_signature_mismatch | 5 | No |
| high | `heavy-r1-tool_only-high-B3` | matplotlib__matplotlib-23987 | request_signature_mismatch | 4 | No |
| high | `heavy-r1-tool_only-high-B3` | astropy__astropy-6938 | request_signature_mismatch | 5 | No |
| high | `heavy-r1-tool_only-high-B3` | astropy__astropy-14995 | request_signature_mismatch | 5 | No |
| high | `heavy-r1-mixed-high-B1` | matplotlib__matplotlib-23987 | request_signature_mismatch | 4 | No |
| high | `heavy-r1-mixed-high-B1` | astropy__astropy-6938 | request_signature_mismatch | 5 | No |
| high | `heavy-r1-mixed-high-B1` | pytest-dev__pytest-9359 | request_signature_mismatch | 4 | No |
| high | `heavy-r1-mixed-high-B3` | matplotlib__matplotlib-23987 | request_signature_mismatch | 4 | No |
| high | `heavy-r1-mixed-high-B3` | astropy__astropy-6938 | request_signature_mismatch | 5 | No |
| high | `heavy-r1-mixed-high-B3` | pytest-dev__pytest-9359 | request_signature_mismatch | 4 | No |
| high | `heavy-r1-mixed-high-B2` | matplotlib__matplotlib-23987 | request_signature_mismatch | 4 | No |
| high | `heavy-r1-mixed-high-B2` | astropy__astropy-6938 | request_signature_mismatch | 5 | No |
| high | `heavy-r1-mixed-high-B2` | pytest-dev__pytest-9359 | request_signature_mismatch | 4 | No |
| high | `heavy-r2-tool_only-high-B1` | matplotlib__matplotlib-23987 | request_signature_mismatch | 4 | No |
| high | `heavy-r2-tool_only-high-B1` | pytest-dev__pytest-5495 | request_signature_mismatch | 1 | No |
| high | `heavy-r2-tool_only-high-B1` | astropy__astropy-6938 | request_signature_mismatch | 5 | No |
| high | `heavy-r2-tool_only-high-B1` | astropy__astropy-14995 | request_signature_mismatch | 5 | No |
| high | `heavy-r2-tool_only-high-B3` | matplotlib__matplotlib-23987 | request_signature_mismatch | 4 | No |
| high | `heavy-r2-tool_only-high-B3` | astropy__astropy-6938 | request_signature_mismatch | 5 | No |
| high | `heavy-r2-tool_only-high-B3` | astropy__astropy-14995 | request_signature_mismatch | 5 | No |
| high | `heavy-r2-tool_only-high-B2` | matplotlib__matplotlib-23987 | request_signature_mismatch | 4 | No |
| high | `heavy-r2-tool_only-high-B2` | astropy__astropy-6938 | request_signature_mismatch | 5 | No |
| high | `heavy-r2-tool_only-high-B2` | astropy__astropy-14995 | request_signature_mismatch | 5 | No |
| high | `heavy-r2-mixed-high-B3` | matplotlib__matplotlib-23987 | request_signature_mismatch | 4 | No |
| high | `heavy-r2-mixed-high-B3` | astropy__astropy-6938 | request_signature_mismatch | 5 | No |
| high | `heavy-r2-mixed-high-B3` | pytest-dev__pytest-9359 | request_signature_mismatch | 4 | No |
| high | `heavy-r2-mixed-high-B2` | matplotlib__matplotlib-23987 | request_signature_mismatch | 4 | No |
| high | `heavy-r2-mixed-high-B2` | astropy__astropy-6938 | request_signature_mismatch | 5 | No |
| high | `heavy-r2-mixed-high-B2` | pytest-dev__pytest-9359 | request_signature_mismatch | 4 | No |
| high | `heavy-r2-mixed-high-B1` | matplotlib__matplotlib-23987 | request_signature_mismatch | 4 | No |
| high | `heavy-r2-mixed-high-B1` | astropy__astropy-6938 | request_signature_mismatch | 5 | No |
| high | `heavy-r2-mixed-high-B1` | pytest-dev__pytest-9359 | request_signature_mismatch | 4 | No |
| high | `heavy-r2-transition_only-high-B2` | pytest-dev__pytest-9359 | request_signature_mismatch | 4 | No |
| high | `heavy-r2-transition_only-high-B2` | scikit-learn__scikit-learn-15535 | request_signature_mismatch | 9 | Yes |
| high | `heavy-r2-transition_only-high-B1` | pytest-dev__pytest-9359 | request_signature_mismatch | 4 | No |
| high | `heavy-r2-transition_only-high-B3` | pytest-dev__pytest-9359 | request_signature_mismatch | 4 | No |
| high | `heavy-r3-mixed-high-B2` | matplotlib__matplotlib-23987 | request_signature_mismatch | 4 | No |
| high | `heavy-r3-mixed-high-B2` | astropy__astropy-6938 | request_signature_mismatch | 5 | No |
| high | `heavy-r3-mixed-high-B2` | pytest-dev__pytest-9359 | request_signature_mismatch | 4 | No |
| high | `heavy-r3-mixed-high-B1` | matplotlib__matplotlib-23987 | request_signature_mismatch | 4 | No |
| high | `heavy-r3-mixed-high-B1` | pytest-dev__pytest-5692 | request_signature_mismatch | 8 | Yes |
| high | `heavy-r3-mixed-high-B1` | astropy__astropy-6938 | request_signature_mismatch | 5 | No |
| high | `heavy-r3-mixed-high-B1` | pytest-dev__pytest-9359 | request_signature_mismatch | 4 | No |
| high | `heavy-r3-mixed-high-B3` | matplotlib__matplotlib-23987 | request_signature_mismatch | 4 | No |
| high | `heavy-r3-mixed-high-B3` | astropy__astropy-6938 | request_signature_mismatch | 5 | No |
| high | `heavy-r3-mixed-high-B3` | pytest-dev__pytest-9359 | request_signature_mismatch | 4 | No |
| high | `heavy-r3-transition_only-high-B1` | pytest-dev__pytest-9359 | request_signature_mismatch | 4 | No |
| high | `heavy-r3-transition_only-high-B1` | scikit-learn__scikit-learn-15535 | request_signature_mismatch | 9 | Yes |
| high | `heavy-r3-transition_only-high-B3` | pytest-dev__pytest-9359 | request_signature_mismatch | 4 | No |
| high | `heavy-r3-transition_only-high-B2` | pytest-dev__pytest-9359 | request_signature_mismatch | 4 | No |
| high | `heavy-r3-tool_only-high-B3` | matplotlib__matplotlib-23987 | request_signature_mismatch | 4 | No |
| high | `heavy-r3-tool_only-high-B3` | astropy__astropy-6938 | request_signature_mismatch | 5 | No |
| high | `heavy-r3-tool_only-high-B3` | astropy__astropy-14995 | request_signature_mismatch | 5 | No |
| high | `heavy-r3-tool_only-high-B2` | matplotlib__matplotlib-23987 | request_signature_mismatch | 4 | No |
| high | `heavy-r3-tool_only-high-B2` | astropy__astropy-6938 | request_signature_mismatch | 5 | No |
| high | `heavy-r3-tool_only-high-B2` | astropy__astropy-14995 | request_signature_mismatch | 5 | No |
| high | `heavy-r3-tool_only-high-B1` | matplotlib__matplotlib-23987 | request_signature_mismatch | 4 | No |
| high | `heavy-r3-tool_only-high-B1` | astropy__astropy-6938 | request_signature_mismatch | 5 | No |
| high | `heavy-r3-tool_only-high-B1` | astropy__astropy-14995 | request_signature_mismatch | 5 | No |

A timing observation requires a complete five-agent trial that passes replay, exact patch acceptance, scheduling-class enrollment and cleanup. Agents in a trial share CPU conditions. Three planned repetitions per policy and a single host limit precision. A B1 reference uses only verified repetitions of the same instance, composition and load. A missing matched reference leaves its normalized endpoint unavailable. Cross-load differences also compare campaigns collected at different times. The scheduling effects describe these offline replays.

## Reproduction

From a checkout, regenerate the combined analysis and figure from the two screened snapshots. The reporter loads the pinned earlier snapshot from its original path.

```sh
python3 -m venv /tmp/cse506-followup08-figure-venv
/tmp/cse506-followup08-figure-venv/bin/python -m pip install matplotlib==3.11.2
/tmp/cse506-followup08-figure-venv/bin/python scripts/report_benchmark_e2e.py docs/evidence/followup08-heavy/snapshot.json
```

On the prepared Linux machine with the frozen tapes, the following commands resume the high-contention campaign and export the screened snapshot. The controller stores its measurements separately from both earlier campaigns.

```sh
python3 scripts/benchmark_e2e_policy.py --build-frozen
pkexec /usr/bin/python3 -I -B "$PWD/scripts/heavy/run.py" --run --uid "$(id -u)"
mkdir -p docs/evidence/followup08-heavy
cp /var/lib/cse506-followup08/heavy/status.json docs/evidence/followup08-heavy/snapshot.json
```

[Combined analysis and reporting](../scripts/report_benchmark_e2e_heavy.py) · [Plotting](../scripts/plot_benchmark_e2e.py)
