# Follow-up 12 — Joint queue occupancy

The B3 scheduler sampled the normal and preferred dispatch queues in six fixed-trajectory mixed-workload replays. Each heatmap cell gives the share of both-nonempty dispatch observations with that pair of lengths. [Vector PDF](joint-queues.pdf) · [Preview](joint-queues.png) · [Recorded counts](joint-queue-data.json)

When both queues contained work, the preferred queue was shorter in **70.44%** of dispatch observations at low contention and **78.22%** at moderate contention.

| CPU contention | Repetition | Valid dispatch samples | Both nonempty (% of valid) | Preferred shorter (% of both) | Equal (% of both) | Preferred longer (% of both) |
|---|---|---:|---:|---:|---:|---:|
| Low | 1 | 255,426 | 18,238 (7.14%) | 13,338 (73.13%) | 2,367 (12.98%) | 2,533 (13.89%) |
| Low | 2 | 285,511 | 19,404 (6.80%) | 13,225 (68.16%) | 2,556 (13.17%) | 3,623 (18.67%) |
| Low | 3 | 281,580 | 19,516 (6.93%) | 13,698 (70.19%) | 2,741 (14.04%) | 3,077 (15.77%) |
| Low | **Pooled** | 822,517 | 57,158 (6.95%) | 40,261 (70.44%) | 7,664 (13.41%) | 9,233 (16.15%) |
| Moderate | 1 | 296,631 | 37,984 (12.81%) | 29,507 (77.68%) | 4,627 (12.18%) | 3,850 (10.14%) |
| Moderate | 2 | 305,091 | 38,153 (12.51%) | 29,669 (77.76%) | 4,546 (11.92%) | 3,938 (10.32%) |
| Moderate | 3 | 295,291 | 37,461 (12.69%) | 29,684 (79.24%) | 4,420 (11.80%) | 3,357 (8.96%) |
| Moderate | **Pooled** | 897,013 | 113,598 (12.66%) | 88,860 (78.22%) | 13,593 (11.97%) | 11,145 (9.81%) |

## Figure and sampling

Normal queue length runs horizontally and preferred queue length vertically. The panels share integer bins, a square-root percentage color scale, and a final **≥12** bin on each axis. The plotted range keeps at least 99% of qualifying pairs in exact integer bins where the acquisition resolution permits. The dashed diagonal marks equal lengths in the exact bins. The corner where both axes overflow can contain all three orderings. The table uses the kernel's comparisons of the original lengths before either was capped.

- Low contention contributed 24 observations (0.04%) to the displayed overflow row or column, including 0 in their shared corner. Both measured lengths reached the kernel's ≥16 bin in 0 observations.
- Moderate contention contributed 727 observations (0.64%) to the displayed overflow row or column, including 0 in their shared corner. Both measured lengths reached the kernel's ≥16 bin in 0 observations.

The sampler reads normal depth followed immediately by preferred depth in each dispatch callback. The queues can change between the reads. Each qualifying callback contributes one paired observation. Periods with more dispatches carry greater weight per second. The percentages use pooled integer counts across the three repetitions at each load. The comparison describes queue lengths when both queues contain work.

## Acquisition and validation

All 30 native clients ran the frozen five-agent mixed roster on workload CPUs 2 and 4. Low contention used zero background workers. Moderate contention used four synchronized workers active for 10 ms in every 40 ms. Load order alternated across repetition blocks. B3 used its default four response admissions, 2 ms time slice and the original dispatch policy. The loader adds 256 paired counters (lengths 1–15 and ≥16 in each dimension) and three exact-order counters per CPU. All updates use the existing queue reads. [Measurement patch](../../../src/followup12-joint-depths.patch)

Every client passed the fixed-trajectory, offline relay and reference-patch checks. The verifier checked scheduler enrollment, CPU affinity, worker coverage and clean detachment in all six trials. Each trial reported zero queue read errors and zero outbound inference requests. Each joint histogram sums to its both-nonempty count. Row and column projections reproduce both recorded marginal histograms after capping. Per-CPU records reconcile to the final aggregate. The exact-order counters partition every conditional observation. [Acquisition](../../../scripts/run_joint_queues.py) · [Count checks](../../../scripts/joint_queues.py)

The acquisition used frozen B3 source `9d2bd66b0773977395d56948ef1464b68d4b0d29`, measurement loader SHA-256 `6a1c776bd68d63e061498e6028b3b192776d264dd57b4bff0be12e718f90d476` and acquisition protocol SHA-256 `57de3e7977079ed782a2d3bf0255c7631463d10538c97079912c21a931fe26e2`. The screened design file has SHA-256 `d550762a413b2597877401ba06ccde9e05f162b044454f4355f2c7205aec3a32`. The data file records all six receipt digests, per-trial sparse joint counts, the original conditional marginals and maxima. The earlier Follow-up 08 marginal distributions are a separate measurement. [Exact acquisition code](https://github.com/BeenoSun/CSE506-OS-project/commit/45b4f58b014b62e4bfb2cb9bf84a2875fb234bd9) · [Archived marginal statistics](README.md#archived-follow-up-08-marginal-statistics)

## Reproduction

From the repository root, render the panel and regenerate this report from the published counts with Matplotlib. The second command independently imports the six screened receipts on the measurement laptop.

```sh
python3 scripts/plot_joint_queues.py
python3 scripts/plot_joint_queues.py --from-host /var/lib/cse506-followup12 --output-dir /tmp/cse506-queue-figure
```

To reproduce the acquisition on the prepared laptop, build the separate observer from the pinned B3 revision, inspect the assignments and run the six-trial controller. The controller reuses completed receipts on restart.

```sh
python3 scripts/build_sensitivity_control.py --joint-queues
python3 -I scripts/run_joint_queues.py --plan
pkexec --disable-internal-agent /usr/bin/python3 -I -B "$PWD/scripts/run_joint_queues.py" --run --uid "$(id -u)"
```
