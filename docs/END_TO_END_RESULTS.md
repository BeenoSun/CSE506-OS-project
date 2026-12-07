# Follow-up 08 — End-to-end performance evaluation

**No policy trials completed.** All 54 planned trials remain unmeasured. The snapshot provides no policy performance comparison.

The controller recorded state `stopped`. [Screened controller snapshot](evidence/followup08/snapshot.json) · [Portable trial data and references](evidence/followup08/analysis.json)

## Experimental settings

The Linux host ran kernel `7.0.0-43-generic` on `x86_64`. CPUs 0, 2, 4, 6, 8, 10 represent distinct physical cores. The controller allocated CPUs 2, 4 to the workload and CPUs 0, 6, 8, 10 to services.

B1 uses default EEVDF without preference hooks. B2 runs the custom scheduler with preference disabled. B3 runs the same scheduler with refined preference enabled. The design rotates policy order so each policy occupies each of the three positions once per composition and load. The policy-comparison roster covers 4 of the ten frozen trajectories, with 2 concurrent agents per trial. Set-up and independent grading fall outside the timed interval.

The workload names are relative to the Follow-up 07 cohort. Its tool-intensive trajectories used 3.576–5.515% of agent wall time as local tool CPU and had 18.431–33.290 transitions/min. The transition-intensive group used 2.463–3.228% and had 23.929–27.125 transitions/min. The transition rates overlap. [Frozen workload characterization](BENCHMARK_WORKLOAD_RESULTS.md)

| Composition | Concurrent instances in each repetition |
| --- | --- |
| Tool-intensive | `astropy__astropy-6938`, `sympy__sympy-18189` |
| Transition-intensive | `scikit-learn__scikit-learn-13779`, `pytest-dev__pytest-9359` |
| Mixed | `astropy__astropy-6938`, `pytest-dev__pytest-9359` |

The controller pinned scheduler revision `9d2bd66b0773977395d56948ef1464b68d4b0d29`, Codex binary SHA-256 `b452ca20f838a8855a88a41050ee4a694033fff4ea3ecdad5633e6e0e8d13f2b` and Follow-up 07 inventory SHA-256 `46a37ab6561f3a66b81216cc7858dc3b32dcd71df1c4150cbefa41c62eaae7bf`.

### Workload admission

After two failed baseline calibration attempts, the admission procedure checks the five remaining frozen instances on EEVDF. The decision uses replay, correctness, timing interval, offline transport and recording identity before any policy comparison.

The complementary baseline trial verified 4 / 5 replays and 5 / 5 patches. Its relay journals recorded 0 outbound POST attempts.

The initial admission selected 3 agents per composition. Within each category, the controller retains qualified recordings in frozen rank order up to the common concurrency.

| Frozen instance | Category | Rank | Baseline source | Qualified | Selected | Recorded reason |
| --- | --- | ---: | --- | --- | --- | --- |
| `matplotlib__matplotlib-23987` | tool_intensive | 1 | `mixed` | Yes | Yes | selected |
| `pytest-dev__pytest-5495` | tool_intensive | 2 | `complement` | Yes | Yes | selected |
| `astropy__astropy-6938` | tool_intensive | 3 | `mixed` | Yes | Yes | selected |
| `astropy__astropy-14995` | tool_intensive | 4 | `complement` | Yes | No | outside_balanced_prefix |
| `sympy__sympy-18189` | tool_intensive | 5 | `mixed` | Yes | No | outside_balanced_prefix |
| `scikit-learn__scikit-learn-13779` | transition_intensive | 1 | `complement` | Yes | Yes | selected |
| `pytest-dev__pytest-5692` | transition_intensive | 2 | `mixed` | No | No | replay_unverified |
| `sphinx-doc__sphinx-8713` | transition_intensive | 3 | `complement` | Yes | Yes | selected |
| `pytest-dev__pytest-9359` | transition_intensive | 4 | `mixed` | Yes | Yes | selected |
| `scikit-learn__scikit-learn-15535` | transition_intensive | 5 | `complement` | No | No | replay_unverified |

#### Roster revision after `cal-natural_one`, attempt 1

The baseline trial verified 2 / 3 replays and 3 / 3 patches. The controller excluded `matplotlib__matplotlib-23987` (`calibration_replay_diverged`).

The revised roster contains 3 agents per composition.

| Composition | Removed | Added | Revised order |
| --- | --- | --- | --- |
| Tool-intensive | `matplotlib__matplotlib-23987` | `astropy__astropy-14995` | `pytest-dev__pytest-5495`, `astropy__astropy-6938`, `astropy__astropy-14995` |
| Transition-intensive | — | — | `scikit-learn__scikit-learn-13779`, `sphinx-doc__sphinx-8713`, `pytest-dev__pytest-9359` |
| Mixed | `matplotlib__matplotlib-23987`, `astropy__astropy-6938` | `pytest-dev__pytest-5495`, `astropy__astropy-14995` | `pytest-dev__pytest-5495`, `sphinx-doc__sphinx-8713`, `astropy__astropy-14995` |

#### Roster revision after `cal-natural_one`, attempt 2

The baseline trial verified 0 / 3 replays and 2 / 3 patches. The controller excluded `pytest-dev__pytest-5495` (`calibration_replay_diverged`), `astropy__astropy-14995` (`calibration_replay_diverged`), `sphinx-doc__sphinx-8713` (`calibration_replay_diverged`).

The revised roster contains 2 agents per composition.

| Composition | Removed | Added | Revised order |
| --- | --- | --- | --- |
| Tool-intensive | `pytest-dev__pytest-5495`, `astropy__astropy-14995` | `sympy__sympy-18189` | `astropy__astropy-6938`, `sympy__sympy-18189` |
| Transition-intensive | `sphinx-doc__sphinx-8713` | — | `scikit-learn__scikit-learn-13779`, `pytest-dev__pytest-9359` |
| Mixed | `pytest-dev__pytest-5495`, `sphinx-doc__sphinx-8713`, `astropy__astropy-14995` | `astropy__astropy-6938`, `pytest-dev__pytest-9359` | `astropy__astropy-6938`, `pytest-dev__pytest-9359` |

## Contention characterization

Baseline calibration uses the mixed composition on EEVDF. The prospective criterion requires an increase of at least 0.20 waiting tasks per workload CPU, together with either a 12-percentage-point increase in busy time or an increase in mean runqueue delay of at least 100 µs and 25%. The controller tries natural contention before adding CPU workers.

| Candidate | Agent receipts | Workload CPUs | Workers | Outcome | Samples | Busy (%) | Waiting per CPU | Sampled excess runnable per CPU | Mean runqueue delay (µs) |
| --- | ---: | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| natural_two (attempt 1) | 5 | 2, 4 | 0 | Failed (1 × `native_workflow_failed`, 2 × `offline_relay_failed`) | 859 | 17.2 | 0.125 | 0.108 | 168.452 |
| natural_two (attempt 2) | 5 | 2, 4 | 0 | Failed (`calibration_trajectory_validation_failed`, 1 × `offline_relay_failed`) | 858 | 17.6 | 0.125 | 0.074 | 167.778 |
| natural_two (attempt 3) | 3 | 2, 4 | 0 | Passed under an earlier roster | 832 | 12.8 | 0.073 | 0.046 | 130.467 |
| natural_two (attempt 4) | 3 | 2, 4 | 0 | Passed under an earlier roster | 534 | 17.6 | 0.086 | 0.067 | 121.215 |
| natural_two (attempt 5) | 2 | 2, 4 | 0 | Passed | 496 | 11.9 | 0.124 | 0.021 | 244.916 |
| natural_one (attempt 1) | 3 | 2 | 0 | Failed (`calibration_trajectory_validation_failed`, 1 × `offline_relay_failed`) | 549 | 27.4 | 0.435 | 0.369 | 491.246 |
| natural_one (attempt 2) | 3 | 2 | 0 | Failed (`calibration_trajectory_validation_failed`, 3 × `offline_relay_failed`) | 371 | 26.2 | 0.797 | 0.665 | 913.943 |
| natural_one (attempt 3) | 2 | 2 | 0 | Failed (`calibration_trajectory_validation_failed`, 2 × `offline_relay_failed`) | 388 | 16.4 | 0.236 | 0.198 | 398.588 |

The snapshot contains no frozen contention pair. Comparative results are unavailable.

## Completion time and makespan

No whole policy trial passed validation. There are no completion-time or makespan estimates.

A normalized figure requires validated observations with matching B1 references. None are available in this export.

## Validation and limitations

Each replay runs in its own fresh workspace with a separate offline session. The checker captures the complete Git patch and compares its bytes with both independently accepted Follow-up 07 patches. It rechecks the grading inputs and the two prior official grades. The official test suite ran in Follow-up 07. [Correctness checker](../scripts/benchmark_e2e_grade.py)

### Calibration evidence

| Policy | Trial receipts | Agents matching offline replay | Accepted patches | Observer confirmed scheduler | Enrollment passed | External tool witnessed | Clean scheduler after trial |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| B1 | 1 | 2 / 2 | 2 / 2 | 1 / 1 | 1 / 1 | 1 / 1 | 1 / 1 |

Fractions count passed checks among receipts containing that check. The enrollment observer samples agent, tool and worker threads and checks task scheduling class, CPU affinity and kernel enrollment. Short-lived tools can exit between samples.

| Policy | Agent thread checks | Tool thread checks | Worker thread checks | Off-workload service thread checks | Mismatched checks across all roles |
| --- | ---: | ---: | ---: | ---: | ---: |
| B1 | 1990 | 26 | 0 | 280 | 0 |

The local relay journals recorded 0 outbound POST attempts across 2 agent receipts.

The controller confirmed cleanup of 2 of 2 recorded workspaces.

### Earlier attempts

| Trial | Attempt | Recorded reason | Agent receipts | Replays verified | Accepted patches | Outbound POST attempts | Scheduler cleanup |
| --- | ---: | --- | ---: | ---: | ---: | ---: | --- |
| `cal-natural_two` | 1 | 1 × `native_workflow_failed`, 2 × `offline_relay_failed` | 5 | 2 / 5 | 4 / 5 | 0 | 1 / 1 |
| `cal-natural_two` | 2 | `calibration_trajectory_validation_failed`, 1 × `offline_relay_failed` | 5 | 4 / 5 | 4 / 5 | 0 | 1 / 1 |
| `cal-natural_one` | 1 | `calibration_trajectory_validation_failed`, 1 × `offline_relay_failed` | 3 | 2 / 3 | 3 / 3 | 0 | 1 / 1 |
| `cal-natural_two` | 3 | — | 3 | 3 / 3 | 3 / 3 | 0 | 1 / 1 |
| `cal-natural_one` | 2 | `calibration_trajectory_validation_failed`, 3 × `offline_relay_failed` | 3 | 0 / 3 | 2 / 3 | 0 | 1 / 1 |
| `cal-natural_two` | 4 | — | 3 | 3 / 3 | 3 / 3 | 0 | 1 / 1 |
| `cal-natural_one` | 3 | `calibration_trajectory_validation_failed`, 2 × `offline_relay_failed` | 2 | 0 / 2 | 1 / 2 | 0 | 1 / 1 |

The portable data retains each planned trial’s status, per-agent workload type, launch and finish timestamps where recorded, raw elapsed times, fixed B1 reference times and available normalized values. An invalid or incomplete trial cannot supply a timing reference. Sample sizes refer to observations on this host, and agents within a trial share CPU conditions. The design evaluates offline replay on the frozen recordings. The results cannot establish performance on arbitrary hosted workloads.

## Reproduction

From the repository root on the prepared Linux host, run the controller and copy its screened snapshot. Rebuilding the report and figures from the snapshot requires Python and Matplotlib 3.11.2. Offline plot generation can be done without scheduler privileges.

```sh
python3 scripts/benchmark_e2e_policy.py --build-frozen
pkexec /usr/bin/python3 -I "$PWD/scripts/run_benchmark_e2e.py" --run
mkdir -p docs/evidence/followup08
cp /var/lib/cse506-followup08/status.json docs/evidence/followup08/snapshot.json
python3 -m venv /tmp/cse506-followup08-figure-venv
/tmp/cse506-followup08-figure-venv/bin/python -m pip install matplotlib==3.11.2
/tmp/cse506-followup08-figure-venv/bin/python scripts/report_benchmark_e2e.py docs/evidence/followup08/snapshot.json
```

The analysis JSON contains the `b1_individual_references` and `b1_makespan_references` arrays, including sample counts. The design and plotting scripts reproduce the numerical comparisons and figure. [Analysis](../scripts/benchmark_e2e_design.py) · [Plotting](../scripts/plot_benchmark_e2e.py)
