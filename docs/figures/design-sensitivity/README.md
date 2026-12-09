# Design sensitivity

The figure uses 27 original Follow-up 11 mixed-workload replay trials. Each of the nine plotted configurations has three repetitions of the same five agents, totaling 135 verified completions. The combined vector figure is 3.45 inches wide at native size. [Combined PDF](combined.pdf) · [Panel (a), response budget](response-budget.pdf) · [Panel (b), time slice](time-slice.pdf) · [Shared legend](legend.pdf)

![Two panels showing preferred admissions rising with the response budget at moderate contention and completion times rising with the time slice for both policies at high contention.](preview.png)

## Paper caption

**Design sensitivity in mixed-workload replay.** (a) Under moderate CPU contention, B3 uses both readiness preferences and a 2 ms slice. Dashed squares show the percentage of all custom-queue admissions entering the preferred queue, pooled across three repetitions. The response budget (default 4) applies to response admissions only. (b) Under high contention, B2 (Shared FIFO) and B3 (Ours) use a fixed response budget of 4 as the configured slice varies (default 2 ms). Both panels show absolute times. Each box spans the middle half of 15 individual agent times, with the median marked inside. Whiskers reach the furthest observations within 1.5 interquartile ranges, and open circles mark observations beyond them. Each adjacent diamond is the median of three five-agent trial makespans, measured from first launch to last exit.

## Response budget at moderate contention

Five agents shared two CPUs with four workers active for 10 ms of every 40 ms. Raising the budget from 1 to 8 increased the preferred admission share by **16.59 percentage points**. The pooled median individual time varied by 0.21 s across the three settings and the median trial makespan by 0.70 s. Budget 4 had the lowest individual median and the highest makespan median. These three repetitions show broadly stable end-to-end timing across a substantial change in admission share. [Exact times and boxplot statistics](data.json)

| Response budget | Median individual time (s) | Median trial makespan (s) | Preferred admissions |
|---:|---:|---:|---:|
| 1 | 52.21 | 86.99 | 11.66% |
| 4 | 52.00 | 87.69 | 22.05% |
| 8 | 52.20 | 87.53 | 28.25% |

| Budget | Repetition | All custom enqueues | Normal | Preferred | Response | Request | Preferred / all |
|---:|:---|---:|---:|---:|---:|---:|---:|
| 1 | 1 | 106,621 | 94,247 | 12,374 | 10,328 | 2,046 | 11.61% |
| 1 | 2 | 106,859 | 94,443 | 12,416 | 10,296 | 2,120 | 11.62% |
| 1 | 3 | 106,698 | 94,143 | 12,555 | 10,335 | 2,220 | 11.77% |
| **1** | **Pooled** | **320,178** | **282,833** | **37,345** | **30,959** | **6,386** | **11.66%** |
| 4 | 1 | 106,905 | 83,553 | 23,352 | 21,408 | 1,944 | 21.84% |
| 4 | 2 | 106,523 | 83,144 | 23,379 | 21,291 | 2,088 | 21.95% |
| 4 | 3 | 93,767 | 72,766 | 21,001 | 19,050 | 1,951 | 22.40% |
| **4** | **Pooled** | **307,195** | **239,463** | **67,732** | **61,749** | **5,983** | **22.05%** |
| 8 | 1 | 104,828 | 75,286 | 29,542 | 27,495 | 2,047 | 28.18% |
| 8 | 2 | 105,052 | 75,045 | 30,007 | 27,955 | 2,052 | 28.56% |
| 8 | 3 | 108,395 | 78,023 | 30,372 | 28,381 | 1,991 | 28.02% |
| **8** | **Pooled** | **318,275** | **228,354** | **89,921** | **83,831** | **6,090** | **28.25%** |

Each enqueue into either custom queue counts once over the lifetime of that trial's scheduler attachment. The same thread can enter a queue many times. Unique threads, Linux-wide scheduling events, classified wakeups, capped observations and sampled dispatches each have a different denominator. The plotted percentage is 100 × the sum of preferred enqueues divided by the sum of all custom enqueues across the three repetitions.

## Time slice at high contention

Five agents shared two CPUs with four continuously runnable workers. Moving from 1 to 4 ms increased median trial makespan by **9.70 s for B2** and **11.29 s for B3**. Both policies also showed longer individual completion times. B3 had the shorter median makespan at 1 and 2 ms, and B2 at 4 ms. The measured worker CPU service per execution increased for both policies. The experiment shows a shared association with scheduling granularity. [CPU pressure and worker measurements](../../DESIGN_SENSITIVITY_RESULTS.md#cpu-pressure-worker-progress-and-effective-slice)

| Configured slice (ms) | B2 individual median (s) | B3 individual median (s) | B2 makespan median (s) | B3 makespan median (s) | Worker CPU ms/execution, B2 / B3¹ |
|---:|---:|---:|---:|---:|---:|
| 1 | 71.13 | 71.02 | 112.33 | 111.57 | 1.94 / 1.94 |
| 2 | 75.25 | 73.91 | 115.64 | 114.79 | 2.88 / 2.88 |
| 4 | 82.08 | 82.23 | 122.03 | 122.86 | 4.70 / 4.70 |

¹ Median of three trial values. Each trial divides total measured worker CPU time by the total number of worker executions. The data file also retains each cell’s wakeup and workflow transition summaries (count, median, p95, and extrema) and preferred admission counts. [Supporting statistics](data.json) · [Original per-trial measurements](../../evidence/followup11/analysis.json)

## Readiness-signal ablation for the paper text

In the supplemental moderate-contention replay, all four policies continued classifying wakeups after the recording cap. Response-only preference reduced pooled response-wakeup p95 from 5.10 to 2.54 ms, while request-wakeup p95 rose from 5.06 to 5.83 ms. Request-only preference reduced request-wakeup p95 to 0.07 ms, with response-wakeup p95 at 5.17 ms. Enabling both yielded 2.51 and 1.73 ms, respectively. With both enabled, response-to-tool and tool-to-request p95 fell from 429.38 to 336.39 ms and from 257.18 to 194.20 ms. Response-only preference increased both transition p95s, to 453.33 and 260.09 ms. Across just three matched blocks, the makespan changes for both preferences versus neither were +0.11, −2.87 and −1.65 s (mean −1.47 s). The response-only and request-only mean changes were −0.01 and −0.52 s. [Matched-classifier results and sample counts](../../DESIGN_SENSITIVITY_RESULTS.md#matched-moderate-load-signal-comparison) · [Matched measurements](../../evidence/followup11/matched-moderate.json)

## Measurement provenance and reproduction

The acquisition revision maps `STAT_ENQUEUE` to `enqueue` and `STAT_NORMAL_ENQUEUE` to `normal_enqueue`. The enqueue callback increments the first counter once, determines the destination, increments the second for a normal insertion, then inserts into exactly one custom queue. Their difference counts preferred admissions. The runtime observation cap affects a separate measurement path. [Counter names](https://github.com/BeenoSun/CSE506-OS-project/blob/270a6ab8eaec83a5563bee70b930513e4c43cfc5/src/agent_shared.h#L418-L421) · [Enqueue path](https://github.com/BeenoSun/CSE506-OS-project/blob/270a6ab8eaec83a5563bee70b930513e4c43cfc5/src/scx_agent.bpf.c#L748-L761)

Each trial starts a separate loader with a fresh, zero-initialized per-CPU counter map. The loader sums each counter across CPUs on every poll. Its final snapshot follows detachment and a ring-buffer drain. The reducer uses this one cumulative snapshot per receipt, with an initial value of zero. Agent wall clocks cover the narrower launch-to-exit intervals. [Per-trial loader](https://github.com/BeenoSun/CSE506-OS-project/blob/270a6ab8eaec83a5563bee70b930513e4c43cfc5/scripts/benchmark_e2e_native.py#L419-L425) · [Map declaration](https://github.com/BeenoSun/CSE506-OS-project/blob/270a6ab8eaec83a5563bee70b930513e4c43cfc5/src/scx_agent.bpf.c#L63-L68) · [Counter collection](https://github.com/BeenoSun/CSE506-OS-project/blob/270a6ab8eaec83a5563bee70b930513e4c43cfc5/src/scx_agent.c#L83-L126) · [Final snapshot](https://github.com/BeenoSun/CSE506-OS-project/blob/270a6ab8eaec83a5563bee70b930513e4c43cfc5/src/scx_agent.c#L578-L585) · [Receipt export](https://github.com/BeenoSun/CSE506-OS-project/blob/270a6ab8eaec83a5563bee70b930513e4c43cfc5/scripts/run_design_sensitivity.py#L60-L77)

All 27 selected receipts and event archives were recovered. The extractor checks the frozen assignment, event digest, replay grades, clean detach, terminal accounting and both readiness-specific debit streams against the validated original trial. In every trial the two legacy boost counters were zero, and total minus normal exactly matched both the loader’s policy counter and the number of archived response plus request admissions. The public data contains exact per-task durations and per-trial makespans in nanoseconds, each receipt and event archive digest, the configuration, and pooled statistics. The three repeated five-task rosters bound the interpretation of the observed differences. [Figure data](data.json) · [Validated original analysis](../../evidence/followup11/analysis.json)

From the repository root, render from the public data with Python, Matplotlib 3.11.2 and NumPy 2.5.5. The command writes the two standalone PDFs, shared key, combined PDF and PNG preview.

```sh
python3 scripts/plot_design_sensitivity.py
```

On the measurement laptop, regenerate the data from the archived receipts, then render it. Both commands run offline. Use `--spool` on the extractor to select a mirror of the original archive.

```sh
python3 scripts/report_design_figure.py
python3 scripts/plot_design_sensitivity.py
```

The plot uses the Preparation 01 policy colors, linearly interpolated quartiles and the two physical panel sizes shown in the combined PDF. Overleaf can use the combined PDF directly or position the two standalone panels with the shared key below. [Extractor](../../../scripts/report_design_figure.py) · [Renderer](../../../scripts/plot_design_sensitivity.py) · [Regression tests](../../../tests/test_design_sensitivity_figure.py)
