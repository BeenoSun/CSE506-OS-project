# Scheduler mechanism ablation and parameter sensitivity

Across the original and supplemental schedules, 60 trials produced 300 verified accepted patches from 300 assigned agents. The offline relays recorded 0 outbound model requests.

## Matched moderate-load signal comparison

12 of the 12 supplemental trials have receipts. 12 passed frozen replay, and 60 of 60 patches matched their accepted references. All four arms used a loader that keeps both classifiers active after the 2,048-enqueue recording limit. The kernel directly witnessed continued classification in 12 of 12 trials.

With classifier work matched, enabling both preferences changed five-agent makespan by **-1.47 s** on average over 3 matched blocks. The original moderate-load estimate was +0.49 s. The difference between these two collections includes run-to-run variation as well as the change in classifier handling.

These three additional randomized blocks used seed 50612 and the original moderate-load roster, 4-credit budget and 2 ms slice. The original 48 trials finished before the supplemental schedule began. Each estimate pairs arms from the same block and collection period. [Matched measurement evidence](evidence/followup11/matched-moderate.json)

| Preferred signal | Makespan by repetition (s) | Individual time, n · median / p95 (s) | Response wake, n · median / p95 (ms) | Request wake, n · median / p95 (ms) | M2, n · median / p95 (ms) | M3, n · median / p95 (ms) |
|---|---|---|---|---|---|---|
| neither | 87.53 / 87.69 / 87.75 | 15 · 52.13 / 87.75 | 28,465 · 0.07 / 5.10 | 162 · 0.05 / 5.06 | 168 · 253.11 / 429.38 | 168 · 140.97 / 257.18 |
| response | 87.88 / 87.37 / 87.67 | 15 · 52.45 / 87.88 | 29,378 · 0.07 / 2.54 | 155 · 0.05 / 5.83 | 168 · 243.72 / 453.33 | 168 · 139.38 / 260.09 |
| request | 85.97 / 87.73 / 87.73 | 15 · 52.31 / 87.73 | 28,533 · 0.06 / 5.17 | 161 · 0.04 / 0.07 | 168 · 246.38 / 433.29 | 168 · 140.30 / 236.73 |
| both | 87.65 / 84.81 / 86.10 | 15 · 52.06 / 87.65 | 29,085 · 0.07 / 2.51 | 157 · 0.04 / 1.73 | 168 · 249.37 / 336.39 | 168 · 139.45 / 194.20 |

| Contrast | Original moderate mean (s) | Matched mean (s) | Matched differences by repetition (s) | Matched median wake change, response / request (ms) | Matched median transition change, M2 / M3 (ms) |
|---|---:|---:|---|---|---|
| response minus neither | 0.52 | -0.01 | +0.35 / -0.32 / -0.07 | 0.01 / 0.02 | -13.34 / -1.86 |
| request minus neither | -0.45 | -0.52 | -1.57 / +0.04 / -0.02 | -0.00 / -0.02 | -10.44 / -0.83 |
| both minus neither | 0.49 | -1.47 | +0.11 / -2.87 / -1.65 | 0.01 / -0.02 | -13.05 / -1.04 |
| interaction | 0.42 | -0.94 | +1.33 / -2.60 / -1.56 | 0.00 / -0.02 | 10.73 / 1.65 |

| Preferred signal | Wake callbacks classified after limit | Response / request candidates after limit | Enqueues beyond recording limit | All response / request admissions | Both queues occupied / sampled | CPU busy, median (%) | Worker CPU per execution, median (ms) |
|---|---:|---:|---:|---:|---:|---:|---:|
| neither | 4,329 | 1,155 / 0 | 4,329 | 0 / 0 | 0 / 872,243 | 40.46 | 1.85 |
| response | 5,206 | 1,346 / 0 | 5,206 | 63,360 / 0 | 102,179 / 913,062 | 40.60 | 1.85 |
| request | 4,750 | 1,279 / 0 | 4,749 | 0 / 6,458 | 14,161 / 872,478 | 40.38 | 1.86 |
| both | 5,511 | 1,541 / 0 | 5,511 | 63,909 / 6,077 | 110,908 / 869,887 | 39.92 | 1.85 |

The supplemental archive paired 116,096 of 116,096 classified wakes and recovered 672 M2 and 672 M3 intervals. Its runtime trace drop counter was 0. The policy event drop counter was 0. The host verified placements and worker lifetimes in 12 trials and clean detachments in 12. The local verifier matched 576 real shell exits and 96 native patch operations.

The continued-classification counter is taken at the wake callback. The observation-limit counter is taken at enqueue. Their denominators can differ. The three new counters aggregate events on each CPU without emitting additional per-event records. The supplemental results give the signal ablation with matched post-limit classifier work. The original high-load, budget and slice comparisons follow.

### Reproduce the matched comparison

```sh
python3 -B scripts/build_sensitivity_control.py
python3 -I scripts/run_design_sensitivity.py --plan --matched-moderate
pkexec --disable-internal-agent /usr/bin/python3 -I -B "$PWD/scripts/run_design_sensitivity.py" --run --matched-moderate --uid "$(id -u)"
python3 scripts/report_design_sensitivity.py --from-host /var/lib/cse506-followup11
```

## Original 48-trial sensitivity experiment

The campaign recorded 48 of 48 assigned trials. 48 passed the full five-agent offline replay check. 240 of 240 assigned patches matched their independently accepted frozen reference. The controller state is `completed`.

Under moderate contention, enabling both preferences changed five-agent makespan by **+0.49 s** on average across 3 matched repetitions. Mean paired changes in the per-trial median wake latency were +0.01 ms for RESPONSE_READY and +0.01 ms for REQUEST_READY. The corresponding M2 and M3 changes were -9.97 and -1.57 ms.

Under high contention, enabling both preferences changed five-agent makespan by **-0.89 s** on average across 3 matched repetitions. Mean paired changes in the per-trial median wake latency were -3.48 ms for RESPONSE_READY and -5.41 ms for REQUEST_READY. The corresponding M2 and M3 changes were -16.73 and -26.49 ms.

Five native Codex agents shared CPUs 2 and 4. Moderate contention added four workers active for 10 of every 40 ms. High contention used four continuously runnable workers. Each repetition ran every one of the 16 load and configuration combinations once in a seeded random order. The same loader and the same in-kernel wake classifier, queue sampler and endpoint instrumentation ran in every arm. Both policies expose the same in-kernel wake clocks. Follow-up 09 used an additional passive probe for comparisons with EEVDF. [Grouped and per-repetition measurements](evidence/followup11/analysis.json)

## End-to-end timing

Makespan spans the first native launch through the last of the five exits. The repetition column gives all observed makespans in run-block order. The individual distribution and policy contrasts use trials that passed frozen replay and attachment validation. The five concurrent agents share a trial and their times are dependent. With 15 individual times in a complete cell, the nearest-rank p95 is its slowest observed agent.

| Load | Preferred signal | Response budget | Slice (ms) | Valid / run | Makespan by repetition (s) | Individual time, n · median / p95 (s) |
|---|---|---:|---:|---:|---|---|
| moderate | neither | 4 | 2 | 3 / 3 | 87.69 / 87.56 / 86.27 | 15 · 52.16 / 87.69 |
| moderate | response | 4 | 2 | 3 / 3 | 87.69 / 87.58 / 87.79 | 15 · 52.31 / 87.79 |
| moderate | request | 4 | 2 | 3 / 3 | 87.50 / 85.22 / 87.44 | 15 · 52.14 / 87.50 |
| moderate | both | 4 | 2 | 3 / 3 | 87.74 / 87.56 / 87.69 | 15 · 52.00 / 87.74 |
| moderate | both | 1 | 2 | 3 / 3 | 87.88 / 86.99 / 85.41 | 15 · 52.21 / 87.88 |
| moderate | both | 8 | 2 | 3 / 3 | 84.71 / 87.53 / 87.58 | 15 · 52.20 / 87.58 |
| high | neither | 4 | 2 | 3 / 3 | 115.64 / 115.84 / 115.54 | 15 · 75.25 / 115.84 |
| high | response | 4 | 2 | 3 / 3 | 115.84 / 116.30 / 114.89 | 15 · 74.76 / 116.30 |
| high | request | 4 | 2 | 3 / 3 | 113.02 / 115.70 / 114.83 | 15 · 74.59 / 115.70 |
| high | both | 4 | 2 | 3 / 3 | 114.60 / 114.79 / 114.97 | 15 · 73.91 / 114.97 |
| high | both | 1 | 2 | 3 / 3 | 112.64 / 115.18 / 115.70 | 15 · 74.49 / 115.70 |
| high | both | 8 | 2 | 3 / 3 | 108.55 / 115.59 / 114.74 | 15 · 74.56 / 115.59 |
| high | neither | 4 | 1 | 3 / 3 | 112.38 / 112.02 / 112.33 | 15 · 71.13 / 112.38 |
| high | both | 4 | 1 | 3 / 3 | 112.71 / 111.57 / 110.58 | 15 · 71.02 / 112.71 |
| high | neither | 4 | 4 | 3 / 3 | 122.03 / 118.68 / 122.77 | 15 · 82.08 / 122.77 |
| high | both | 4 | 4 | 3 / 3 | 122.86 / 118.56 / 123.08 | 15 · 82.23 / 123.08 |

## Mechanism, budget and slice contrasts

Each difference uses two settings from the same randomized repetition block. The interaction is the change from enabling both signals after subtracting the two individual signal changes from the neither baseline (both − response − request + neither). B2 uses neither preference and B3 uses both. Negative values indicate shorter makespan for the first setting. Three repetitions provide a descriptive comparison for this roster and host.

| Load | Contrast | Matched blocks | Mean difference (s) | Differences by repetition (s) |
|---|---|---:|---:|---|
| moderate | response minus neither | 3 | 0.52 | +0.00 / +0.02 / +1.53 |
| moderate | request minus neither | 3 | -0.45 | -0.19 / -2.33 / +1.17 |
| moderate | both minus neither | 3 | 0.49 | +0.05 / +0.00 / +1.42 |
| moderate | interaction | 3 | 0.42 | +0.23 / +2.31 / -1.28 |
| moderate | budget 1 minus 4 | 3 | -0.90 | +0.14 / -0.57 / -2.28 |
| moderate | budget 8 minus 4 | 3 | -1.06 | -3.03 / -0.03 / -0.11 |
| high | response minus neither | 3 | 0.00 | +0.20 / +0.46 / -0.65 |
| high | request minus neither | 3 | -1.16 | -2.62 / -0.14 / -0.71 |
| high | both minus neither | 3 | -0.89 | -1.04 / -1.05 / -0.57 |
| high | interaction | 3 | 0.27 | +1.38 / -1.36 / +0.79 |
| high | budget 1 minus 4 | 3 | -0.28 | -1.96 / +0.39 / +0.73 |
| high | budget 8 minus 4 | 3 | -1.82 | -6.05 / +0.80 / -0.23 |
| high | B3 minus B2 at 1 ms | 3 | -0.62 | +0.33 / -0.45 / -1.75 |
| high | B3 minus B2 at 2 ms | 3 | -0.89 | -1.04 / -1.05 / -0.57 |
| high | B3 minus B2 at 4 ms | 3 | 0.34 | +0.83 / -0.12 / +0.31 |
| high | B2 slice 1 minus 2 ms | 3 | -3.43 | -3.26 / -3.82 / -3.21 |
| high | B2 slice 4 minus 2 ms | 3 | 5.49 | +6.39 / +2.84 / +7.23 |
| high | B3 slice 1 minus 2 ms | 3 | -3.16 | -1.89 / -3.22 / -4.39 |
| high | B3 slice 4 minus 2 ms | 3 | 6.71 | +8.26 / +3.77 / +8.11 |

At moderate contention, RESPONSE_READY alone changed makespan by +0.52 s and REQUEST_READY alone by -0.45 s. Their interaction was +0.42 s. With both preferences enabled, changing the response budget from 4 to 1 changed makespan by -0.90 s. Changing it from 4 to 8 changed makespan by -1.06 s.

At high contention, RESPONSE_READY alone changed makespan by +0.00 s and REQUEST_READY alone by -1.16 s. Their interaction was +0.27 s. With both preferences enabled, changing the response budget from 4 to 1 changed makespan by -0.28 s. Changing it from 4 to 8 changed makespan by -1.82 s.

Under high contention, moving from 2 ms to 1 ms changed makespan by -3.43 s for B2 and -3.16 s for B3. Moving from 2 ms to 4 ms changed it by +5.49 s and +6.71 s, respectively.

## Wakeups and tool transitions

The configuration column gives load, preferred signal, response budget and requested slice in ms. Each entry shows count, median and nearest-rank p95 in milliseconds. Wake latency runs from the recognized kernel wake to its first execution. M2 spans the last emitted response event to the first local tool start. M3 spans the last tool end to receipt of the next request. Matched observations before a divergence retain their measurements. Early tool starts are counted separately.

| Configuration | RESPONSE_READY | REQUEST_READY | M2 | M3 |
|---|---|---|---|---|
| moderate · neither · 4 · 2 | 28,821 · 0.08 / 5.19 | 161 · 0.03 / 5.58 | 168 · 256.36 / 342.24 | 168 · 140.47 / 205.25 |
| moderate · response · 4 · 2 | 29,077 · 0.08 / 2.56 | 162 · 0.03 / 5.89 | 168 · 249.57 / 402.41 | 168 · 139.78 / 226.61 |
| moderate · request · 4 · 2 | 28,755 · 0.08 / 5.19 | 162 · 0.05 / 0.07 | 168 · 243.66 / 396.35 | 168 · 140.61 / 240.47 |
| moderate · both · 4 · 2 | 29,468 · 0.08 / 2.50 | 162 · 0.04 / 0.53 | 168 · 245.01 / 362.36 | 168 · 138.87 / 205.49 |
| moderate · both · 1 · 2 | 29,307 · 0.07 / 2.37 | 161 · 0.04 / 0.30 | 168 · 255.00 / 402.30 | 168 · 139.08 / 234.43 |
| moderate · both · 8 · 2 | 29,193 · 0.07 / 2.56 | 161 · 0.04 / 0.56 | 168 · 248.85 / 350.53 | 168 · 139.77 / 219.17 |
| high · neither · 4 · 2 | 21,735 · 4.62 / 7.12 | 143 · 5.44 / 8.60 | 168 · 643.62 / 913.92 | 168 · 478.50 / 642.53 |
| high · response · 4 · 2 | 27,012 · 1.14 / 3.60 | 147 · 5.53 / 8.43 | 168 · 629.32 / 915.46 | 168 · 477.48 / 656.23 |
| high · request · 4 · 2 | 21,554 · 4.56 / 7.09 | 142 · 0.05 / 0.08 | 168 · 639.52 / 968.89 | 168 · 456.81 / 637.26 |
| high · both · 4 · 2 | 26,681 · 1.15 / 3.77 | 147 · 0.06 / 2.65 | 168 · 626.56 / 908.91 | 168 · 454.35 / 622.32 |
| high · both · 1 · 2 | 26,129 · 0.96 / 2.66 | 139 · 0.05 / 2.23 | 168 · 642.47 / 923.35 | 168 · 464.23 / 665.12 |
| high · both · 8 · 2 | 27,104 · 1.20 / 4.49 | 146 · 0.06 / 2.69 | 168 · 638.65 / 943.42 | 168 · 460.61 / 641.34 |
| high · neither · 4 · 1 | 24,221 · 3.12 / 4.92 | 137 · 3.53 / 5.56 | 168 · 627.37 / 915.70 | 168 · 471.26 / 642.48 |
| high · both · 4 · 1 | 27,733 · 0.77 / 2.01 | 149 · 0.05 / 1.83 | 168 · 620.51 / 890.50 | 168 · 456.35 / 621.48 |
| high · neither · 4 · 4 | 18,779 · 7.58 / 11.72 | 134 · 9.23 / 13.84 | 168 · 687.23 / 1,098.16 | 168 · 510.96 / 663.42 |
| high · both · 4 · 4 | 24,016 · 2.21 / 8.60 | 132 · 0.05 / 4.63 | 168 · 690.32 / 1,144.02 | 168 · 483.88 / 655.40 |

The following differences use the median and p95 within each trial and then average the within-repetition contrasts. Each entry is a change in milliseconds (median / p95). The per-repetition differences and sample counts are in the numeric evidence.

| Load | Contrast | Response wake | Request wake | M2 | M3 |
|---|---|---:|---:|---:|---:|
| moderate | response minus neither | 0.00 / -2.63 | 0.00 / 0.82 | -4.86 / 43.00 | -0.58 / 18.19 |
| moderate | request minus neither | 0.00 / 0.00 | 0.01 / -5.52 | -11.49 / 46.38 | 0.05 / 40.01 |
| moderate | both minus neither | 0.01 / -2.70 | 0.01 / -4.71 | -9.97 / 19.22 | -1.57 / -6.45 |
| moderate | interaction | 0.00 / -0.07 | -0.01 / -0.01 | 6.39 / -70.16 | -1.04 / -64.65 |
| moderate | budget 1 minus 4 | -0.01 / -0.13 | -0.00 / 0.05 | 9.59 / 20.10 | 0.61 / 41.77 |
| moderate | budget 8 minus 4 | -0.01 / 0.07 | -0.00 / 0.82 | 3.89 / -1.40 | 1.15 / 22.69 |
| high | response minus neither | -3.48 / -3.54 | 0.02 / 0.16 | -12.24 / 4.01 | 1.92 / 20.53 |
| high | request minus neither | -0.06 / -0.00 | -5.41 / -7.14 | -2.07 / 26.84 | -16.32 / -21.30 |
| high | both minus neither | -3.48 / -3.35 | -5.41 / -5.75 | -16.73 / -14.26 | -26.49 / -45.12 |
| high | interaction | 0.06 / 0.20 | -0.02 / 1.23 | -2.42 / -45.11 | -12.09 / -44.34 |
| high | budget 1 minus 4 | -0.19 / -1.10 | -0.00 / -0.75 | 18.66 / -12.60 | 13.73 / 50.04 |
| high | budget 8 minus 4 | 0.05 / 0.72 | 0.00 / 0.15 | 11.15 / 17.28 | 10.98 / 28.47 |
| high | B3 minus B2 at 1 ms | -2.35 / -2.90 | -3.45 / -3.71 | -12.68 / -46.79 | -16.56 / -25.35 |
| high | B3 minus B2 at 2 ms | -3.48 / -3.35 | -5.41 / -5.75 | -16.73 / -14.26 | -26.49 / -45.12 |
| high | B3 minus B2 at 4 ms | -5.37 / -3.13 | -9.17 / -9.23 | 4.27 / 3.55 | -18.32 / 18.74 |
| high | B2 slice 1 minus 2 ms | -1.51 / -2.19 | -1.96 / -2.82 | -11.60 / -9.90 | -6.91 / -10.03 |
| high | B2 slice 4 minus 2 ms | 2.96 / 4.60 | 3.76 / 5.40 | 39.98 / 199.88 | 26.27 / 17.61 |
| high | B3 slice 1 minus 2 ms | -0.38 / -1.74 | -0.00 / -0.78 | -7.55 / -42.43 | 3.01 / 9.74 |
| high | B3 slice 4 minus 2 ms | 1.07 / 4.82 | -0.00 / 1.93 | 60.98 / 217.70 | 34.43 / 81.47 |

## Preferred admissions and queues

The two wake columns give preferred enqueues over all classified enqueues for each signal. Process-wide admission counts also include later enqueues within active epochs. Queue depths come from the same dispatch-time samples in every arm.

| Configuration | Preferred / classified response wakes | Preferred / classified request wakes | All preferred admissions, response / request | Exhausted response revisions | Dispatches with both queues nonempty / sampled | Normal / preferred queue p95 |
|---|---:|---:|---:|---:|---:|---:|
| moderate · neither · 4 · 2 | 0 / 28,821 | 0 / 161 | 0 / 0 | 0 | 0 / 802,856 | 10 / 0 |
| moderate · response · 4 · 2 | 29,077 / 29,077 | 0 / 162 | 63,833 / 0 | 8,213 | 98,807 / 863,985 | 9 / 1 |
| moderate · request · 4 · 2 | 0 / 28,755 | 162 / 162 | 0 / 6,388 | 0 | 13,716 / 807,568 | 9 / 0 |
| moderate · both · 4 · 2 | 29,468 / 29,468 | 162 / 162 | 61,749 / 5,983 | 7,559 | 99,803 / 813,392 | 9 / 2 |
| moderate · both · 1 · 2 | 29,302 / 29,307 | 161 / 161 | 30,959 / 6,386 | 30,959 | 44,407 / 862,247 | 9 / 1 |
| moderate · both · 8 · 2 | 29,193 / 29,193 | 161 / 161 | 83,831 / 6,090 | 3,953 | 145,697 / 867,114 | 8 / 2 |
| high · neither · 4 · 2 | 0 / 21,735 | 0 / 143 | 0 / 0 | 0 | 0 / 912,197 | 15 / 0 |
| high · response · 4 · 2 | 27,012 / 27,012 | 0 / 147 | 55,125 / 0 | 5,837 | 236,403 / 965,705 | 14 / 2 |
| high · request · 4 · 2 | 0 / 21,554 | 142 / 142 | 0 / 5,151 | 0 | 25,404 / 993,567 | 15 / 0 |
| high · both · 4 · 2 | 26,681 / 26,681 | 147 / 147 | 56,648 / 5,238 | 6,608 | 283,016 / 1,019,658 | 14 / 3 |
| high · both · 1 · 2 | 26,127 / 26,129 | 139 / 139 | 26,129 / 5,208 | 26,129 | 121,877 / 1,015,330 | 15 / 1 |
| high · both · 8 · 2 | 27,104 / 27,104 | 146 / 146 | 65,184 / 5,185 | 1,422 | 308,297 / 964,623 | 14 / 3 |
| high · neither · 4 · 1 | 0 / 24,221 | 0 / 137 | 0 / 0 | 0 | 0 / 1,132,505 | 15 / 0 |
| high · both · 4 · 1 | 27,733 / 27,733 | 149 / 149 | 56,890 / 5,911 | 6,223 | 237,649 / 1,070,535 | 14 / 2 |
| high · neither · 4 · 4 | 0 / 18,779 | 0 / 134 | 0 / 0 | 0 | 0 / 959,921 | 16 / 0 |
| high · both · 4 · 4 | 24,016 / 24,016 | 132 / 132 | 51,947 / 4,542 | 5,702 | 326,527 / 977,652 | 15 / 3 |

At requested response budgets 1, 4 and 8 the largest verified admission ordinals were 1, 4 and 8, respectively. Each new response signal reset the balance for its revision. Request continuation checks used the uncapped state in every arm that enabled it.

## CPU pressure, worker progress and effective slice

The table reports medians of trial measurements. Worker CPU time per scheduled execution divides timed CPU service by the four workers’ Linux schedstat timeslice count. Continuous high-load workers give the closest view of effective granularity. Duty-cycled workers can yield early. The workload-CPU counters also include other work scheduled on those CPUs. Dispatch calls and worker counters have different scopes. Worker CPU share uses the two workload CPUs' timed capacity. Worker progress includes startup and shutdown, and its rate sums the four workers' iterations per lifetime second.

| Configuration | CPU busy (%) | Waiting threads / CPU | Runqueue delay (ms) | Worker CPU / execution (ms) | Workload CPU / execution (ms) | Worker executions | Dispatch calls | Worker CPU (s / % of capacity) | Worker iterations (total / per s) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| moderate · neither · 4 · 2 | 40.43 | 0.62 | 0.96 | 1.86 | 0.61 | 20,837 | 283,474 | 38.67 / 22.11 | 1,002,941 / 11,446 |
| moderate · response · 4 · 2 | 40.40 | 0.60 | 0.88 | 1.85 | 0.59 | 20,882 | 288,251 | 38.63 / 22.05 | 1,010,140 / 11,498 |
| moderate · request · 4 · 2 | 40.16 | 0.60 | 0.94 | 1.86 | 0.60 | 20,876 | 281,109 | 38.69 / 22.17 | 1,001,663 / 11,449 |
| moderate · both · 4 · 2 | 40.51 | 0.57 | 0.90 | 1.85 | 0.60 | 20,943 | 284,841 | 38.67 / 22.05 | 1,000,482 / 11,402 |
| moderate · both · 1 · 2 | 40.13 | 0.60 | 0.88 | 1.85 | 0.59 | 20,756 | 286,861 | 38.44 / 22.09 | 1,006,841 / 11,549 |
| moderate · both · 8 · 2 | 40.26 | 0.59 | 0.86 | 1.85 | 0.59 | 20,829 | 282,439 | 38.58 / 22.10 | 1,003,225 / 11,588 |
| high · neither · 4 · 2 | 100.00 | 2.76 | 4.59 | 2.88 | 1.66 | 69,278 | 287,270 | 199.70 / 86.41 | 6,256,149 / 53,980 |
| high · response · 4 · 2 | 100.00 | 2.67 | 4.19 | 2.88 | 1.57 | 69,307 | 339,060 | 199.78 / 86.43 | 6,259,763 / 54,092 |
| high · request · 4 · 2 | 100.00 | 2.85 | 4.55 | 2.89 | 1.60 | 68,751 | 332,959 | 198.35 / 86.47 | 6,231,951 / 54,244 |
| high · both · 4 · 2 | 100.00 | 2.63 | 4.12 | 2.88 | 1.56 | 68,678 | 339,230 | 198.05 / 86.26 | 6,221,769 / 54,169 |
| high · both · 1 · 2 | 100.00 | 2.75 | 4.36 | 2.88 | 1.58 | 68,763 | 339,987 | 198.47 / 86.31 | 6,211,752 / 53,785 |
| high · both · 8 · 2 | 100.00 | 2.64 | 4.08 | 2.88 | 1.56 | 68,739 | 332,836 | 198.35 / 86.42 | 5,945,969 / 53,679 |
| high · neither · 4 · 1 | 100.00 | 2.60 | 3.14 | 1.94 | 1.21 | 99,089 | 378,980 | 192.71 / 85.78 | 5,994,600 / 53,342 |
| high · both · 4 · 1 | 100.00 | 2.38 | 2.84 | 1.94 | 1.20 | 98,381 | 372,633 | 191.38 / 85.87 | 5,975,251 / 53,531 |
| high · neither · 4 · 4 | 100.00 | 3.42 | 7.50 | 4.70 | 2.19 | 45,180 | 320,968 | 212.86 / 87.20 | 6,692,637 / 55,157 |
| high · both · 4 · 4 | 100.00 | 3.17 | 6.70 | 4.70 | 2.13 | 45,478 | 317,122 | 213.97 / 87.13 | 6,720,791 / 54,578 |

At requested slices of 1, 2 and 4 ms, the B2 high-load workers actually received 1.94, 2.88 and 4.70 ms per scheduled execution (median across repetitions).

At requested slices of 1, 2 and 4 ms, the B3 high-load workers actually received 1.94, 2.88 and 4.70 ms per scheduled execution (median across repetitions).

30 of 30 high-contention trials met the frozen full-run thresholds of 90% busy, one waiting thread per CPU and 1 ms mean runqueue delay.

## Validation and limitations

The independent verifier reconciled the response credit resets, debits, exhaustion and expiry, the uncapped request continuations, and the final accounting in 48 of 48 trials. 48 attachments matched their assigned configuration. 48 trials verified scheduler enrollment, 48 verified that all four workers spanned the native interval and 48 verified detachment.

Both readiness classes produced classified wakes in 48 trials. Per-phase admission counts matched the enabled preferences in 48 trials.

The offline relay receipts covered 240 agents and recorded 0 outbound inference requests. The verifier matched 2,304 real shell exits and 384 native patch operations. It checked the final patches against the accepted SWE-bench references.

The kernel archive paired 421,970 of 421,970 classified enqueues, with 0 missing first executions, 0 orphan running events and 0 invalid pairs. The kernel runtime trace drop counter was 4. It includes missing wake metadata and failed delivery. The per-window observation cap omitted 27,467 enqueue observations. The endpoint matcher found 0 early starts, 0 missing next requests and 0 unmatched native actions. Per-repetition summaries include the complete coverage counters.

In 3 moderate-contention B2 trials, 3,684 of 171,883 window wake enqueues (2.14%) fell beyond the 2,048-enqueue observation limit.

In 9 high-contention B2 trials, 0 of 346,983 window wake enqueues (0.00%) fell beyond the 2,048-enqueue observation limit.

Both signal classifiers were enabled and used the same recording limit. The original B2 off path stops collecting stacks once a window fills. Each refined arm continues classifying to drive its enabled preferences beyond that point. In windows that fill, end-to-end comparisons with B2 include this difference in classifier work. The recorded wake distributions cover the common observation range. [Kernel wake and enqueue paths](../src/scx_agent.bpf.c)

This experiment used the existing fixed-trajectory mixed roster and a common in-kernel observer. The observational limit and cold stack classifications restrict the wake sample. Earlier replay and live-inference measurements retain their original instrumentation and budgets. The original scheduler defaults remain four response admissions and a 2 ms slice. [Implementation](IMPLEMENTATION_DETAILS.md#follow-up-11--mechanism-ablation-and-parameter-sensitivity)

## Reproduction

From the project root on the prepared laptop, build the loader, display the frozen assignment, run or resume it, and regenerate the public evidence. The host retains the original trial receipts, trace files and endpoint clocks under `/var/lib/cse506-followup11`. The exact acquisition source for a fresh original 48-trial replication is archived in [commit 270a6ab](https://github.com/BeenoSun/CSE506-OS-project/commit/270a6ab8eaec83a5563bee70b930513e4c43cfc5).

```sh
make -j2
python3 -I scripts/run_design_sensitivity.py --plan
pkexec --disable-internal-agent /usr/bin/python3 -I -B "$PWD/scripts/run_design_sensitivity.py" --run --uid "$(id -u)"
python3 scripts/report_design_sensitivity.py --from-host /var/lib/cse506-followup11
python3 scripts/report_design_sensitivity.py --render docs/evidence/followup11/analysis.json
```
