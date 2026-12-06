# Follow-up 08 — End-to-end performance evaluation

**No policy trials completed.** All 54 planned trials remain unmeasured. The snapshot provides no policy performance comparison.

The controller recorded state `characterization_failed`. [Screened controller snapshot](evidence/followup08/snapshot.json) · [Portable trial data and references](evidence/followup08/analysis.json)

## Experimental settings

The Linux host ran kernel `7.0.0-43-generic` on `x86_64`. CPUs 0, 2, 4, 6, 8, 10 represent distinct physical cores. The controller allocated CPUs 2, 4 to the workload and CPUs 0, 6, 8, 10 to services.

B1 uses default EEVDF without preference hooks. B2 runs the custom scheduler with preference disabled. B3 runs the same scheduler with refined preference enabled. The design rotates policy order so each policy occupies each of the three positions once per composition and load. The policy trials use 5 concurrent agents. Set-up and independent grading fall outside the timed interval.

The workload names are relative to the Follow-up 07 cohort. Its tool-intensive trajectories used 3.576–5.515% of agent wall time as local tool CPU and had 18.431–33.290 transitions/min. The transition-intensive group used 2.463–3.228% and had 23.929–27.125 transitions/min. The transition rates overlap. [Frozen workload characterization](BENCHMARK_WORKLOAD_RESULTS.md)

| Composition | Concurrent instances in each repetition |
| --- | --- |
| Tool-intensive | `matplotlib__matplotlib-23987`, `pytest-dev__pytest-5495`, `astropy__astropy-6938`, `astropy__astropy-14995`, `sympy__sympy-18189` |
| Transition-intensive | `scikit-learn__scikit-learn-13779`, `pytest-dev__pytest-5692`, `sphinx-doc__sphinx-8713`, `pytest-dev__pytest-9359`, `scikit-learn__scikit-learn-15535` |
| Mixed | `matplotlib__matplotlib-23987`, `pytest-dev__pytest-5692`, `astropy__astropy-6938`, `pytest-dev__pytest-9359`, `sympy__sympy-18189` |

The controller pinned scheduler revision `9d2bd66b0773977395d56948ef1464b68d4b0d29`, Codex binary SHA-256 `b452ca20f838a8855a88a41050ee4a694033fff4ea3ecdad5633e6e0e8d13f2b` and Follow-up 07 inventory SHA-256 `46a37ab6561f3a66b81216cc7858dc3b32dcd71df1c4150cbefa41c62eaae7bf`.

## Contention characterization

Baseline calibration uses the mixed composition on EEVDF. The prospective criterion requires an increase of at least 0.20 waiting tasks per workload CPU, together with either a 12-percentage-point increase in busy time or an increase in mean runqueue delay of at least 100 µs and 25%. The controller tries natural contention before adding CPU workers.

| Candidate | Workload CPUs | Workers | Outcome | Samples | Busy (%) | Waiting per CPU | Sampled excess runnable per CPU | Mean runqueue delay (µs) |
| --- | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| natural_two (attempt 1) | 2, 4 | 0 | Failed (1 × `native_workflow_failed`, 2 × `offline_relay_failed`) | 859 | 17.2 | 0.125 | 0.108 | 168.452 |

The snapshot contains no frozen contention pair. Comparative results are unavailable.

## Completion time and makespan

No whole policy trial passed validation. There are no completion-time or makespan estimates.

A normalized figure requires validated observations with matching B1 references. None are available in this export.

## Validation and limitations

Each replay runs in its own fresh workspace with a separate offline session. The checker captures the complete Git patch and compares its bytes with both independently accepted Follow-up 07 patches. It rechecks the grading inputs and the two prior official grades. The official test suite ran in Follow-up 07. [Correctness checker](../scripts/benchmark_e2e_grade.py)

### Earlier attempts

| Trial | Attempt | Recorded reason | Agent receipts | Replays verified | Accepted patches | Outbound POST attempts | Scheduler cleanup |
| --- | ---: | --- | ---: | ---: | ---: | ---: | --- |
| `cal-natural_two` | 1 | 1 × `native_workflow_failed`, 2 × `offline_relay_failed` | 5 | 2 / 5 | 4 / 5 | 0 | 1 / 1 |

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
