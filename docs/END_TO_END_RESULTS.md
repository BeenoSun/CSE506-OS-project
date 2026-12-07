# Follow-up 08 — End-to-end performance evaluation

**All 54 planned policy trials ran.** 35 passed every check and 19 failed validation. The passing trials supplied 175 individual completion times and 35 makespans for the timing comparison.

The controller recorded state `completed_with_failures`. [Screened controller snapshot](evidence/followup08/snapshot.json) · [Portable trial data and references](evidence/followup08/analysis.json)

## Experimental settings

The Linux host ran kernel `7.0.0-43-generic` on `x86_64`. CPUs 0, 2, 4, 6, 8, 10 represent distinct physical cores. The controller allocated CPUs 2, 4 to the workload and CPUs 0, 6, 8, 10 to services.

B1 uses default EEVDF without preference hooks. B2 runs the custom scheduler with preference disabled. B3 runs the same scheduler with refined preference enabled. The design rotates policy order so each policy occupies each of the three positions once per composition and load. The policy-comparison roster covers 10 of the ten frozen trajectories, with 5 concurrent agents per trial. Set-up and independent grading fall outside the timed interval.

The workload names are relative to the Follow-up 07 cohort. Its tool-intensive trajectories used 3.576–5.515% of agent wall time as local tool CPU and had 18.431–33.290 transitions/min. The transition-intensive group used 2.463–3.228% and had 23.929–27.125 transitions/min. The transition rates overlap. [Frozen workload characterization](BENCHMARK_WORKLOAD_RESULTS.md)

| Composition | Concurrent instances in each repetition |
| --- | --- |
| Tool-intensive | `matplotlib__matplotlib-23987`, `pytest-dev__pytest-5495`, `astropy__astropy-6938`, `astropy__astropy-14995`, `sympy__sympy-18189` |
| Transition-intensive | `scikit-learn__scikit-learn-13779`, `pytest-dev__pytest-5692`, `sphinx-doc__sphinx-8713`, `pytest-dev__pytest-9359`, `scikit-learn__scikit-learn-15535` |
| Mixed | `matplotlib__matplotlib-23987`, `pytest-dev__pytest-5692`, `astropy__astropy-6938`, `pytest-dev__pytest-9359`, `sympy__sympy-18189` |

The controller pinned scheduler revision `9d2bd66b0773977395d56948ef1464b68d4b0d29`, Codex binary SHA-256 `b452ca20f838a8855a88a41050ee4a694033fff4ea3ecdad5633e6e0e8d13f2b` and Follow-up 07 inventory SHA-256 `46a37ab6561f3a66b81216cc7858dc3b32dcd71df1c4150cbefa41c62eaae7bf`.

### Earlier contention protocol

The earlier campaign recorded 0 policy trials before the two-core protocol began. The screened snapshot retains its original rosters, decisions, per-agent outcomes and full pressure receipts in `shared_core.previous`.

| Earlier B1 setting | Attempt | CPUs | Full-run verdict | Replay verified | Accepted patches | Reasons |
| --- | ---: | --- | --- | ---: | ---: | --- |
| natural_one | 1 | 2 | Failed | 2 / 3 | 3 / 3 | `calibration_trajectory_validation_failed`, 1 × `offline_relay_failed` |
| natural_one | 2 | 2 | Failed | 0 / 3 | 2 / 3 | `calibration_trajectory_validation_failed`, 3 × `offline_relay_failed` |
| natural_one | 3 | 2 | Failed | 0 / 2 | 1 / 2 | `calibration_trajectory_validation_failed`, 2 × `offline_relay_failed` |
| natural_two | 1 | 2, 4 | Failed | 2 / 5 | 4 / 5 | 1 × `native_workflow_failed`, 2 × `offline_relay_failed` |
| natural_two | 2 | 2, 4 | Failed | 4 / 5 | 4 / 5 | `calibration_trajectory_validation_failed`, 1 × `offline_relay_failed` |
| natural_two | 3 | 2, 4 | Passed | 3 / 3 | 3 / 3 | — |
| natural_two | 4 | 2, 4 | Passed | 3 / 3 | 3 / 3 | — |
| natural_two | 5 | 2, 4 | Passed | 2 / 2 | 2 / 2 | — |

### Two-core workload qualification

EEVDF replays first cover two complementary five-agent groups on the two workload CPUs. Each initially unqualified instance can receive one individual retry. Qualification precedes contention selection and uses the recorded replay, patch, enrollment, interval, tape and offline-transport checks.

| Qualification trial | Assigned instances | Verified replays | Accepted patches | Outbound POST attempts |
| --- | --- | ---: | ---: | ---: |
| qualify-patches-mixed | `matplotlib__matplotlib-23987`, `pytest-dev__pytest-5692`, `astropy__astropy-6938`, `pytest-dev__pytest-9359`, `sympy__sympy-18189` | 4 / 5 | 5 / 5 | 0 |
| qualify-patches-complement | `scikit-learn__scikit-learn-13779`, `pytest-dev__pytest-5495`, `sphinx-doc__sphinx-8713`, `astropy__astropy-14995`, `scikit-learn__scikit-learn-15535` | 4 / 5 | 5 / 5 | 0 |
| qualify-patches-single-pytest-dev--pytest-5692 | `pytest-dev__pytest-5692` | 1 / 1 | 1 / 1 | 0 |
| qualify-patches-single-scikit-learn--scikit-learn-15535 | `scikit-learn__scikit-learn-15535` | 1 / 1 | 1 / 1 | 0 |

| Frozen instance | Category | Rank | Attempts | Latest source | Qualified | Selected | Reason |
| --- | --- | ---: | ---: | --- | --- | --- | --- |
| `matplotlib__matplotlib-23987` | tool_intensive | 1 | 1 | mixed | Yes | Yes | selected |
| `pytest-dev__pytest-5495` | tool_intensive | 2 | 1 | complement | Yes | Yes | selected |
| `astropy__astropy-6938` | tool_intensive | 3 | 1 | mixed | Yes | Yes | selected |
| `astropy__astropy-14995` | tool_intensive | 4 | 1 | complement | Yes | Yes | selected |
| `sympy__sympy-18189` | tool_intensive | 5 | 1 | mixed | Yes | Yes | selected |
| `scikit-learn__scikit-learn-13779` | transition_intensive | 1 | 1 | complement | Yes | Yes | selected |
| `pytest-dev__pytest-5692` | transition_intensive | 2 | 2 | single | Yes | Yes | selected |
| `sphinx-doc__sphinx-8713` | transition_intensive | 3 | 1 | complement | Yes | Yes | selected |
| `pytest-dev__pytest-9359` | transition_intensive | 4 | 1 | mixed | Yes | Yes | selected |
| `scikit-learn__scikit-learn-15535` | transition_intensive | 5 | 2 | single | Yes | Yes | selected |

The original inventory could classify 10 of 10 recordings. These contained 14 native patch actions with 0 sealed original results.

The frozen patch evidence covers 10 of 10 inventory instances with 14 qualified patch-result observations. These observations support replay checks of recorded patch outputs.

## Contention characterization

All candidates share the same two workload CPUs. The natural setting has no extra workers. The three higher-load candidates use four synchronized ordinary CPU workers, each busy for 10, 15 or 20 ms of each 40 ms period. The low and high settings must differ by at least 0.20 waiting tasks per CPU and either 12 percentage points of busy time or at least 100 µs and 25% in mean runqueue delay.

The native EEVDF trials measure pressure in a fixed 12-second window. Window eligibility and full-trajectory replay are checked separately. Only whole validated policy trials supply completion times and makespans.

### Concurrent native agents

| Candidate | Workers | Busy ms / period ms | Window (s) | Pressure eligible | Samples | CPU busy (%) | Waiting per CPU | Sampled excess per CPU | Runqueue delay (µs) | Whole native trial | Full-run replay | Accepted patches |
| --- | ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: |
| shared_natural | 0 | — | 12.001 | Yes | 119 | 44.5 | 0.867 | 0.723 | 404.183 | Passed | 5 / 5 | 5 / 5 |
| shared_10 | 4 | 10 / 40 | 12.001 | Yes | 119 | 60.4 | 1.325 | 1.105 | 685.801 | Passed | 5 / 5 | 5 / 5 |

The controller froze **shared_natural** and **shared_10** from the concurrent native replay measurements. The high setting increased `mean_waiting_per_cpu` by 0.459 and changed CPU busy time by 15.9 percentage points.

## Completion time and makespan

Individual time runs from native agent launch to completion and includes replayed model waits. Makespan runs from the first launch to the last completion in the same trial. Times below use seconds. Individual ratios use each instance’s B1 median within its composition and contention level. Makespan ratios use the corresponding B1 trial median. Lower ratios indicate faster completion. A dash denotes a missing measurement or baseline.

| Composition | Load | Policy | Trials passed / failed / missing | Agents with B1 reference | Median individual (s) | Individual geometric mean (× B1) | Median makespan (s) | Median makespan (× B1) |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Tool-intensive | low | B1 | 3 / 0 / 0 | 15 | 47.539 | 1.001 | 86.451 | 1.000 |
| Tool-intensive | low | B2 | 3 / 0 / 0 | 15 | 47.732 | 1.001 | 84.876 | 0.982 |
| Tool-intensive | low | B3 | 2 / 1 / 0 | 10 | 47.989 | 1.003 | 85.596 | 0.990 |
| Tool-intensive | high | B1 | 1 / 2 / 0 | 5 | 49.139 | 1.000 | 88.282 | 1.000 |
| Tool-intensive | high | B2 | 2 / 1 / 0 | 10 | 49.043 | 0.995 | 86.486 | 0.980 |
| Tool-intensive | high | B3 | 3 / 0 / 0 | 15 | 48.953 | 0.993 | 87.494 | 0.991 |
| Transition-intensive | low | B1 | 3 / 0 / 0 | 15 | 47.258 | 1.000 | 54.757 | 1.000 |
| Transition-intensive | low | B2 | 2 / 1 / 0 | 10 | 47.233 | 1.000 | 54.794 | 1.001 |
| Transition-intensive | low | B3 | 0 / 3 / 0 | 0 | — | — | — | — |
| Transition-intensive | high | B1 | 2 / 1 / 0 | 10 | 48.120 | 1.000 | 56.007 | 1.000 |
| Transition-intensive | high | B2 | 2 / 1 / 0 | 10 | 47.800 | 0.991 | 55.609 | 0.993 |
| Transition-intensive | high | B3 | 2 / 1 / 0 | 10 | 47.828 | 0.993 | 55.616 | 0.993 |
| Mixed | low | B1 | 2 / 1 / 0 | 10 | 51.145 | 1.000 | 86.425 | 1.000 |
| Mixed | low | B2 | 1 / 2 / 0 | 5 | 51.244 | 1.001 | 86.525 | 1.001 |
| Mixed | low | B3 | 2 / 1 / 0 | 10 | 51.155 | 0.996 | 85.449 | 0.989 |
| Mixed | high | B1 | 2 / 1 / 0 | 10 | 52.241 | 1.000 | 88.145 | 1.000 |
| Mixed | high | B2 | 1 / 2 / 0 | 5 | 52.036 | 0.998 | 87.550 | 0.993 |
| Mixed | high | B3 | 2 / 1 / 0 | 10 | 51.851 | 0.989 | 86.360 | 0.980 |

### Effect of refined preference

No setting has three verified repetitions for every policy. The available timing estimates describe successful trials only. Across 5 of 6 planned settings, successful-trial B3 versus B2 differences ranged from -0.90% to +0.23% for individual geometric means and from -1.36% to +1.17% for median makespans. If replay failure rates differ by policy, that can affect which trials enter the comparison.

![Individual normalized times and trial makespans across policies](evidence/followup08/normalized-times.svg)

Boxes cover the interquartile range of individual times with Tukey whiskers. Diamonds mark median normalized makespans with whiskers spanning the observed repetitions. The horizontal line marks the B1 reference of 1.0. [PDF](evidence/followup08/normalized-times.pdf) · [PNG](evidence/followup08/normalized-times.png)

## Validation and limitations

Each replay runs in its own fresh workspace with a separate offline session. The checker captures the complete Git patch and compares its bytes with both independently accepted Follow-up 07 patches. It rechecks the grading inputs and the two prior official grades. The official test suite ran in Follow-up 07. [Correctness checker](../scripts/benchmark_e2e_grade.py)

### Calibration evidence

| Policy | Trial receipts | Agents matching offline replay | Accepted patches | Observer confirmed scheduler | Enrollment passed | External tool witnessed | Clean scheduler after trial |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| B1 | 2 | 10 / 10 | 10 / 10 | 2 / 2 | 2 / 2 | 2 / 2 | 2 / 2 |

Fractions count passed checks among receipts containing that check. The enrollment observer samples agent, tool and worker threads and checks task scheduling class, CPU affinity and kernel enrollment. Short-lived tools can exit between samples.

| Policy | Agent thread checks | Tool thread checks | Worker thread checks | Off-workload service thread checks | Mismatched checks across all roles |
| --- | ---: | ---: | ---: | ---: | ---: |
| B1 | 12284 | 195 | 352 | 2004 | 0 |

The local relay journals recorded 0 outbound POST attempts across 10 agent receipts.

The controller confirmed cleanup of 10 of 10 recorded workspaces.

### Policy comparison evidence

| Policy | Trial receipts | Agents matching offline replay | Accepted patches | Observer confirmed scheduler | Enrollment passed | External tool witnessed | Clean scheduler after trial |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| B1 | 18 | 84 / 90 | 85 / 90 | 18 / 18 | 18 / 18 | 18 / 18 | 18 / 18 |
| B2 | 18 | 83 / 90 | 86 / 90 | 18 / 18 | 18 / 18 | 18 / 18 | 18 / 18 |
| B3 | 18 | 82 / 90 | 87 / 90 | 18 / 18 | 18 / 18 | 18 / 18 | 18 / 18 |

Fractions count passed checks among receipts containing that check. The enrollment observer samples agent, tool and worker threads and checks task scheduling class, CPU affinity and kernel enrollment. Short-lived tools can exit between samples.

| Policy | Agent thread checks | Tool thread checks | Worker thread checks | Off-workload service thread checks | Mismatched checks across all roles |
| --- | ---: | ---: | ---: | ---: | ---: |
| B1 | 101945 | 1499 | 2512 | 15671 | 0 |
| B2 | 93727 | 1335 | 2612 | 15394 | 0 |
| B3 | 93817 | 1312 | 2756 | 15641 | 0 |

The local relay journals recorded 0 outbound POST attempts across 270 agent receipts.

The controller confirmed cleanup of 270 of 270 recorded workspaces.

### Observed policy modes

| Policy | Observed mode (trial count) | Passed trials | Failed trials | Complete kernel accounting / available trials | Preferred admissions (sum) | Admissions from failed trials |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| B1 | EEVDF without hooks (18) | 13 | 5 | — | — | — |
| B2 | off (18) | 11 | 7 | 18 / 18 | 0 | 0 |
| B3 | refined (18) | 11 | 7 | 18 / 18 | 376,995 | 128,071 |

B2 and B3 modes come from the scheduler attachment receipts. Admission totals cover complete kernel accounting receipts from both passed and failed policy trials. A dash marks an inapplicable or unavailable count. B1 runs EEVDF without design hooks.

| Failed trial | Completed native intervals | Recorded reason |
| --- | ---: | --- |
| `r1-transition_only-high-B3` | 5 | 1 × `offline_relay_failed` |
| `r1-transition_only-high-B2` | 5 | 1 × `offline_relay_failed` |
| `r1-mixed-low-B1` | 5 | 1 × `offline_relay_failed` |
| `r1-tool_only-high-B2` | 5 | 1 × `offline_relay_failed` |
| `r1-transition_only-low-B3` | 5 | 1 × `offline_relay_failed` |
| `r1-transition_only-low-B2` | 5 | 1 × `offline_relay_failed` |
| `r1-mixed-high-B2` | 5 | 1 × `offline_relay_failed` |
| `r2-mixed-low-B2` | 5 | 1 × `offline_relay_failed` |
| `r2-tool_only-high-B1` | 5 | 1 × `offline_relay_failed` |
| `r2-transition_only-low-B3` | 5 | 1 × `offline_relay_failed` |
| `r2-tool_only-low-B3` | 5 | 1 × `offline_relay_failed` |
| `r3-transition_only-low-B3` | 5 | 2 × `offline_relay_failed` |
| `r3-mixed-high-B2` | 5 | 1 × `offline_relay_failed` |
| `r3-mixed-high-B1` | 5 | 2 × `offline_relay_failed` |
| `r3-mixed-high-B3` | 5 | 1 × `offline_relay_failed` |
| `r3-transition_only-high-B1` | 5 | 1 × `offline_relay_failed` |
| `r3-mixed-low-B2` | 5 | 1 × `offline_relay_failed` |
| `r3-mixed-low-B3` | 5 | 1 × `offline_relay_failed` |
| `r3-tool_only-high-B1` | 5 | 1 × `offline_relay_failed` |

The portable data retains each planned trial’s status, per-agent workload type, launch and finish timestamps where recorded, raw elapsed times, fixed B1 reference times and available normalized values. An invalid or incomplete trial cannot supply a timing reference. Sample sizes refer to observations on this host, and agents within a trial share CPU conditions. The design evaluates offline replay on the frozen recordings. The results cannot establish performance on arbitrary hosted workloads.

## Reproduction

To reproduce the published numerical results and figure, run these commands from a checkout as an ordinary user. The analysis reads the screened snapshot included in the repository.

```sh
python3 -m venv /tmp/cse506-followup08-figure-venv
/tmp/cse506-followup08-figure-venv/bin/python -m pip install matplotlib==3.11.2
/tmp/cse506-followup08-figure-venv/bin/python scripts/report_benchmark_e2e.py docs/evidence/followup08/snapshot.json
```

To collect measurements on the prepared Linux host with the private replay tapes, build the frozen scheduler and run the controller. It resumes the saved campaign and preserves completed trials. After copying the snapshot, rerun the reporting command above.

```sh
python3 scripts/benchmark_e2e_policy.py --build-frozen
pkexec /usr/bin/python3 -I "$PWD/scripts/run_benchmark_e2e.py" --shared-cores --run
mkdir -p docs/evidence/followup08
cp /var/lib/cse506-followup08/status.json docs/evidence/followup08/snapshot.json
```

The analysis JSON contains the `b1_individual_references` and `b1_makespan_references` arrays, including sample counts. The design and plotting scripts reproduce the numerical comparisons and figure. [Analysis](../scripts/benchmark_e2e_design.py) · [Plotting](../scripts/plot_benchmark_e2e.py)
