# Scheduling effectiveness

## Joint queue occupancy at dispatch

The paper panel compares the normal and preferred queue lengths observed in the same B3 dispatch callback. The horizontal axis gives normal length and the vertical axis gives preferred length. Both panels use the same color scale. The dispatches below the dashed diagonal had a shorter preferred queue in the exact-length bins. [Paper PDF](joint-queues.pdf) · [Per-trial and pooled statistics](joint-statistics.md) · [Paired counts](joint-queue-data.json)

![Joint dispatch queue lengths under low and moderate contention, shown on a shared percentage scale](joint-queues.png)

## Wakeup to first execution

The archived Follow-up 08 kernel observer captured 116,483 qualifying wakeups across B2 and B3. At moderate contention, REQUEST_READY P95 was 5.902 ms under B2 and 0.183 ms under B3. RESPONSE_READY P95 was 5.187 ms and 2.525 ms, respectively. [Paper PDF](wake-latency.pdf) · [Exact statistics, coverage and reproduction](wake-statistics.md) · [Shared scheduler color key](../end-to-end/main-text/legend.pdf)

![Wakeup-to-running P50 and P95 in milliseconds for B2 and B3, grouped by readiness signal and contention](wake-latency.png)

## Archived Follow-up 08 marginal statistics

The six earlier Follow-up 08 trials recorded each queue’s length distribution separately. When B3 observed both shared dispatch queues occupied, the normal queue’s median length was **3 tasks** at both loads. The preferred queue’s median was **2 tasks** at low contention and **1 task** at moderate contention. Its 95th percentile was **4 tasks** at both loads. [Supplemental CDF](queue-length.pdf) · [Pooled marginal histogram counts](queue-length-data.json)

![Four empirical queue-length CDFs for the normal and preferred queues at low and moderate contention](queue-length.png)

At each integer length, a step gives the fraction of qualifying dispatch observations with at most that many tasks in the indicated queue. Blue denotes normal and orange denotes preferred. Dashed curves show low contention and solid curves show moderate contention.

| CPU contention | Verified trials | All dispatch samples | Both queues nonempty | Share of samples | Normal median / p95 / max (tasks) | Preferred median / p95 / max (tasks) |
|---|---:|---:|---:|---:|---:|---:|
| Low | 3 | 822,064 | 57,028 | 6.94% | 3 / 7 / 18 | 2 / 4 / 8 |
| Moderate | 3 | 873,272 | 112,666 | 12.90% | 3 / 8 / 21 | 1 / 4 / 10 |

Each qualifying dispatch contributes once to each queue’s histogram. The curves pool integer bin counts across the three repetitions before dividing by the number of qualifying dispatches. The median and p95 are nearest-rank order statistics. The percentages weight dispatch events equally, so periods with more dispatches contribute more samples per second. The kernel reads the normal queue first and the preferred queue immediately afterward, so queue membership can change between the reads. All six trials reported zero read errors. The final bin covers lengths of **64 or more**. All four conditional histograms had zero observations in that bin. [Kernel sampler](../../../src/scx_agent.bpf.c) · [Published queue results](../../SCHEDULING_EFFECTIVENESS_RESULTS.md#queue-depth-in-the-mixed-roster)

### Sources and reproduction

The histogram counts come from the original scheduler’s `queue_depths.both.normal` and `queue_depths.both.preferred` arrays, retained in six checksum-verified Follow-up 09 archive files for validated Follow-up 08 mixed-roster policy trials. The Follow-up 08 checkpoint calls the duty-cycled setting `high`; the scheduling report labels those same three trials *moderate*. The later continuous-worker campaign is a separate collection. The reducer checks each archive against the checkpoint, then checks the pooled denominators and conditional percentiles against the published scheduling aggregate. The figure data records the archive digests in repetition order and retains all 65 bins per curve. [Trial checkpoint](../../evidence/followup08-reliability/snapshot.json) · [Scheduling aggregate](../../evidence/followup09/scheduling-aggregate.json) · [Reducer and renderer](../../../scripts/plot_queue_length.py)

From the repository root, render the PDF and PNG offline from the published counts with Matplotlib 3.11.2. On the measurement laptop the plotting environment is available at `/tmp/cse506-followup08-figure-venv/bin/python`.

```sh
python scripts/plot_queue_length.py
```

To reproduce the counts on the laptop, rebuild from the retained archives in a temporary directory and compare the outputs.

```sh
queue_output=$(mktemp -d)
/tmp/cse506-followup08-figure-venv/bin/python scripts/plot_queue_length.py \
  --from-archive /var/lib/cse506-followup09/archive --output-dir "$queue_output"
for artifact in queue-length-data.json queue-length.pdf queue-length.png; do
  cmp "$queue_output/$artifact" "docs/figures/scheduling-effectiveness/$artifact" || exit 1
done
```
