# Follow-up 08 — End-to-end performance evaluation

**All 54 planned policy trials ran.** 51 passed every check and 3 failed validation. The passing trials supplied 255 individual completion times and 51 makespans for the timing comparison.

The controller recorded state `completed_with_failures`. [Screened controller snapshot](evidence/followup08-reliability/snapshot.json) · [Portable trial data and references](evidence/followup08-reliability/analysis.json)

## Replay reliability

The revised offline campaign uses the original ten recordings, rosters, calibrated contention settings, policy order and scheduler. Qualification and pressure calibration come from the original campaign. The timing analysis and figure use only revised policy trials and their matching revised B1 references. The original report and artifacts remain available. [Original report](https://github.com/BeenoSun/CSE506-OS-project/blob/2a41aacab160eb6676e5d7c3ab5cbe51ca4df3c7/docs/END_TO_END_RESULTS.md) · [Original snapshot](evidence/followup08/snapshot.json) · [Original timing data](evidence/followup08/analysis.json) · [Original SVG](evidence/followup08/normalized-times.svg) · [Original PDF](evidence/followup08/normalized-times.pdf) · [Original PNG](evidence/followup08/normalized-times.png)

The revised replay protocol has SHA-256 `a8d0b5753bea4575c17ea81784f25b078445c1215657a7b475e735c7ee25b903`. Each new session executes the local tools, plays recorded model responses offline and checks the complete final patch against both accepted Follow-up 07 patches. Each whole trial must pass the replay, correctness, enrollment and cleanup checks to supply timing measurements.

The original campaign validated 35 of 54 whole trials (64.8%). The other 19 contained 21 failed agent replay checks. Checking both the native and model-visible output hashes explains 21 of 21 original divergences. All 19 failed trials retain their original verdicts. All nine pytest 9359 failures produced the accepted patch. Moving one GNU `ls` error line to the end of its 213-line shell output reproduces both observed digests (native transcript and model-visible result). Every other byte and the exit code of 2 agree. The seven Matplotlib 23987 failures stopped at two shell results before producing the accepted patch. In two cases, moving one `ls` diagnostic and accounting for the previously verified directory display times and `/proc` link count reproduces both output digests. A separate concurrent EEVDF capture located one reordered GNU diagnostic in the 249-line output of the other command and reproduced both hashes for all five remaining Matplotlib failures. All seven commands retained their original exit status. [Concurrent diagnostic capture](evidence/followup08-reliability/concurrent-diagnostic.json)

Four additional original failures in Astropy and scikit-learn arose from reordering either GNU missing-file diagnostics or the shell's message that the `rg` executable was unavailable. In pytest 5692, a single Bash message that `python` was unavailable moved two positions earlier in the complete 371-line native output. The reconstruction matched the full native digest and reproduced the original clipping, which also matched the signed model-visible result for the failed run. [pytest 5692 diagnostic](evidence/followup08-reliability/pytest-5692-diagnostic.json) · [Original failure inventory](evidence/followup08-reliability/original-failures.json) · [Action diagnostics](evidence/followup08-reliability/original-diagnostics.json)

For eligible frozen shell results, the revised matcher can reconcile the position of a complete GNU missing-file diagnostic or a Bash message that a specific program was unavailable. It checks the operand or program against the recorded command, keeps the diagnostics and remaining output in their respective orders, and validates the reconstructed result against the native and model-facing receipts. Other command output and unrelated request fields retain their existing checks. [GNU output comparison](../scripts/benchmark_gnu_stream_order.py) · [Bash output comparison](../scripts/benchmark_shell_missing_order.py) · [Independent verification](../scripts/benchmark_e2e_gnu_fidelity.py)

| Policy | Original verified / attempted | Original pass rate | Revised verified / attempted | Revised pass rate | Change (percentage points) |
| --- | ---: | ---: | ---: | ---: | ---: |
| B1 | 13 / 18 | 72.2% | 17 / 18 | 94.4% | +22.2 |
| B2 | 11 / 18 | 61.1% | 17 / 18 | 94.4% | +33.3 |
| B3 | 11 / 18 | 61.1% | 17 / 18 | 94.4% | +33.3 |

### Concurrent validation

The revised protocol first launches the five mixed-roster agents together on high contention under EEVDF. These validation trials are excluded from all policy times and pass rates.

| Attempt | pytest 9359 replay / patch | Matplotlib 23987 replay / patch | Both priority workloads validated | Full trial | Verified replays | Accepted patches | Outbound POST attempts |
| ---: | --- | --- | --- | --- | ---: | ---: | ---: |
| 1 | Passed / Passed | Passed / Passed | Yes | Passed | 5 / 5 | 5 / 5 | 0 |

The verifier counts distinct shell actions requiring a GNU tool diagnostic or a Bash missing-executable error to move within the combined output. A model request can repeat an earlier tool result. The exchange count includes those repeats. Counts cover agents returning both verified counters.

| Phase | Agent receipts with counters / observed | Actions with reordered GNU or Bash diagnostics | Receiving exchanges |
| --- | ---: | ---: | ---: |
| Concurrent validation | 5 / 5 | 0 | 0 |
| Policy comparison | 267 / 270 | 10 | 62 |

### Replay failures by workload

Counts below show failed individual replay checks among the available agent receipts. Several agents can fail in one trial.

| Workload | Original failed / checked | Revised failed / checked |
| --- | ---: | ---: |
| `astropy__astropy-14995` | 1 / 18 | 0 / 18 |
| `astropy__astropy-6938` | 1 / 36 | 0 / 36 |
| `matplotlib__matplotlib-23987` | 7 / 36 | 0 / 36 |
| `pytest-dev__pytest-5692` | 1 / 36 | 0 / 36 |
| `pytest-dev__pytest-9359` | 9 / 36 | 2 / 36 |
| `scikit-learn__scikit-learn-15535` | 2 / 18 | 0 / 18 |
| `sphinx-doc__sphinx-8713` | 0 / 18 | 1 / 18 |

Each row below identifies a failed revised policy replay. Served exchanges count locally delivered responses. Residual fields come from the relay after its permitted comparisons. A dash marks an unavailable receipt.

| Trial | Workload | Served exchanges | Recorded reason | Residual request fields | Exact accepted patch |
| --- | --- | ---: | --- | --- | --- |
| `r2-transition_only-high-B2` | `pytest-dev__pytest-9359` | 9 | `request_signature_mismatch` | `input[29]`, `tool_results` | Yes |
| `r2-transition_only-high-B3` | `pytest-dev__pytest-9359` | 9 | `request_signature_mismatch` | `input[29]`, `tool_results` | Yes |
| `r3-transition_only-high-B1` | `sphinx-doc__sphinx-8713` | 4 | `request_signature_mismatch` | — | No |

The two pytest 9359 failures produced the independently accepted patch. In both, ordinary output appeared between the first four bytes and the remainder of one GNU ls error message. That reconstruction matched the native output digest and the signed model result. The frozen rule admits changes in whole-line order, so it rejected these byte-level splits.

The Sphinx 8713 failure occurred after four delivered exchanges. The shell command and exit status matched the recording, but both the complete native output digest and its clipped model-visible result differed. The retained clip includes a missing-executable diagnostic. It does not establish what changed in the complete output. The run also failed the final patch check. [Post-run diagnostic evidence](evidence/followup08-reliability/remaining-failures.json)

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
| Tool-intensive | low | B1 | 3 / 0 / 0 | 15 | 47.700 | 0.999 | 86.327 | 1.000 |
| Tool-intensive | low | B2 | 3 / 0 / 0 | 15 | 47.620 | 1.000 | 86.434 | 1.001 |
| Tool-intensive | low | B3 | 3 / 0 / 0 | 15 | 47.845 | 1.002 | 86.530 | 1.002 |
| Tool-intensive | high | B1 | 3 / 0 / 0 | 15 | 49.263 | 1.001 | 86.595 | 1.000 |
| Tool-intensive | high | B2 | 3 / 0 / 0 | 15 | 48.918 | 0.995 | 87.656 | 1.012 |
| Tool-intensive | high | B3 | 3 / 0 / 0 | 15 | 48.876 | 0.994 | 86.002 | 0.993 |
| Transition-intensive | low | B1 | 3 / 0 / 0 | 15 | 47.021 | 1.000 | 54.774 | 1.000 |
| Transition-intensive | low | B2 | 3 / 0 / 0 | 15 | 46.999 | 0.998 | 54.558 | 0.996 |
| Transition-intensive | low | B3 | 3 / 0 / 0 | 15 | 46.903 | 0.998 | 54.714 | 0.999 |
| Transition-intensive | high | B1 | 2 / 1 / 0 | 10 | 48.338 | 1.000 | 56.069 | 1.000 |
| Transition-intensive | high | B2 | 2 / 1 / 0 | 10 | 48.142 | 0.995 | 55.928 | 0.997 |
| Transition-intensive | high | B3 | 2 / 1 / 0 | 10 | 48.111 | 0.996 | 55.814 | 0.995 |
| Mixed | low | B1 | 3 / 0 / 0 | 15 | 51.159 | 1.001 | 86.560 | 1.000 |
| Mixed | low | B2 | 3 / 0 / 0 | 15 | 51.104 | 0.997 | 86.369 | 0.998 |
| Mixed | low | B3 | 3 / 0 / 0 | 15 | 50.926 | 0.998 | 86.450 | 0.999 |
| Mixed | high | B1 | 3 / 0 / 0 | 15 | 52.101 | 1.001 | 88.140 | 1.000 |
| Mixed | high | B2 | 3 / 0 / 0 | 15 | 52.331 | 0.998 | 87.772 | 0.996 |
| Mixed | high | B3 | 3 / 0 / 0 | 15 | 52.084 | 0.995 | 87.676 | 0.995 |

### Effect of refined preference

Each difference compares the B3 time with the named control in the same fully measured composition and load. Negative values indicate faster completion. The B3-to-B2 comparison measures the change associated with enabling refined preference.

| Composition | Load | Control | Individual geometric mean change (%) | Median makespan change (%) |
| --- | --- | --- | ---: | ---: |
| Tool-intensive | low | B1 | +0.33 | +0.23 |
| Tool-intensive | low | B2 | +0.25 | +0.11 |
| Tool-intensive | high | B1 | -0.66 | -0.69 |
| Tool-intensive | high | B2 | -0.14 | -1.89 |
| Transition-intensive | low | B1 | -0.15 | -0.11 |
| Transition-intensive | low | B2 | -0.01 | +0.29 |
| Mixed | low | B1 | -0.26 | -0.13 |
| Mixed | low | B2 | +0.13 | +0.09 |
| Mixed | high | B1 | -0.57 | -0.53 |
| Mixed | high | B2 | -0.34 | -0.11 |

Across the 5 fully measured settings, enabling preference reduced the observed individual geometric mean in 3 and the observed median makespan in 2. Each setting has three repetitions per policy. These descriptive comparisons do not quantify statistical uncertainty.

If replay failure rates differ by policy, that can affect which trials enter the comparison.

![Individual normalized times and trial makespans across policies](evidence/followup08-reliability/normalized-times.svg)

Boxes cover the interquartile range of individual times with Tukey whiskers. Diamonds mark median normalized makespans with whiskers spanning the observed repetitions. The horizontal line marks the B1 reference of 1.0. [PDF](evidence/followup08-reliability/normalized-times.pdf) · [PNG](evidence/followup08-reliability/normalized-times.png)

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
| B1 | 18 | 89 / 90 | 89 / 90 | 18 / 18 | 18 / 18 | 18 / 18 | 18 / 18 |
| B2 | 18 | 89 / 90 | 90 / 90 | 18 / 18 | 18 / 18 | 18 / 18 | 18 / 18 |
| B3 | 18 | 89 / 90 | 90 / 90 | 18 / 18 | 18 / 18 | 18 / 18 | 18 / 18 |

Fractions count passed checks among receipts containing that check. The enrollment observer samples agent, tool and worker threads and checks task scheduling class, CPU affinity and kernel enrollment. Short-lived tools can exit between samples.

| Policy | Agent thread checks | Tool thread checks | Worker thread checks | Off-workload service thread checks | Mismatched checks across all roles |
| --- | ---: | ---: | ---: | ---: | ---: |
| B1 | 106088 | 1528 | 2768 | 16423 | 0 |
| B2 | 98090 | 1385 | 2792 | 16497 | 0 |
| B3 | 97903 | 1402 | 2756 | 16444 | 0 |

The local relay journals recorded 0 outbound POST attempts across 270 agent receipts.

The controller confirmed cleanup of 270 of 270 recorded workspaces.

### Observed policy modes

| Policy | Observed mode (trial count) | Passed trials | Failed trials | Complete kernel accounting / available trials | Preferred admissions (sum) | Admissions from failed trials |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| B1 | EEVDF without hooks (18) | 17 | 1 | — | — | — |
| B2 | off (18) | 17 | 1 | 18 / 18 | 0 | 0 |
| B3 | refined (18) | 17 | 1 | 18 / 18 | 395,990 | 18,066 |

B2 and B3 modes come from the scheduler attachment receipts. Admission totals cover complete kernel accounting receipts from both passed and failed policy trials. A dash marks an inapplicable or unavailable count. B1 runs EEVDF without design hooks.

| Failed trial | Completed native intervals | Recorded reason |
| --- | ---: | --- |
| `r2-transition_only-high-B2` | 5 | 1 × `offline_relay_failed` |
| `r2-transition_only-high-B3` | 5 | 1 × `offline_relay_failed` |
| `r3-transition_only-high-B1` | 5 | 1 × `offline_relay_failed` |

The portable data retains each planned trial’s status, per-agent workload type, launch and finish timestamps where recorded, raw elapsed times, fixed B1 reference times and available normalized values. An invalid or incomplete trial cannot supply a timing reference. Sample sizes refer to observations on this host, and agents within a trial share CPU conditions. The design evaluates offline replay on the frozen recordings. The results cannot establish performance on arbitrary hosted workloads.

## Reproduction

To reproduce the published numerical results and figure, run these commands from a checkout as an ordinary user. The analysis reads the screened snapshot included in the repository.

```sh
python3 -m venv /tmp/cse506-followup08-figure-venv
/tmp/cse506-followup08-figure-venv/bin/python -m pip install matplotlib==3.11.2
/tmp/cse506-followup08-figure-venv/bin/python scripts/report_benchmark_e2e.py docs/evidence/followup08-reliability/snapshot.json
```

To collect measurements on the prepared Linux host with the private replay tapes, build the frozen scheduler and run the controller. It resumes the saved campaign and preserves completed trials. After copying the snapshot, rerun the reporting command above.

```sh
python3 scripts/benchmark_e2e_policy.py --build-frozen
pkexec /usr/bin/python3 -I "$PWD/scripts/run_benchmark_e2e.py" --reliability-v2 --uid "$(id -u)" --run
mkdir -p docs/evidence/followup08-reliability
cp /var/lib/cse506-followup08/reliability-v2/status.json docs/evidence/followup08-reliability/snapshot.json
```

The analysis JSON contains the `b1_individual_references` and `b1_makespan_references` arrays, including sample counts. The design and plotting scripts reproduce the numerical comparisons and figure. [Analysis](../scripts/benchmark_e2e_design.py) · [Plotting](../scripts/plot_benchmark_e2e.py)
