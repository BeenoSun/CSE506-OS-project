# Follow-up 13 — Scheduler CPU cost

Across three moderate-contention B3 replays, the five native agent trees used **46.663 CPU-seconds** after removing their lifecycle helpers. The attached BPF programs used **2.701 CPU-seconds (5.79%)** and user-space scheduler support used **41.857 CPU-seconds (89.70%)** relative to that reference. Lifecycle helpers accounted for 41.158 of the 41.857 user-space seconds. Those helpers also run the replay guard and write validation records. The duration measured specifically around lifecycle notification was 1.293 CPU-seconds (2.77% of workload CPU), included within the helper total. [Vector PDF](figures/overhead/overhead.pdf) · [Exact measurements and receipts](figures/overhead/data.json)

![Two horizontal bars show BPF program CPU at 5.79% and user-space support at 89.70% of local agent CPU. Lifecycle hooks dominate the user-space bar.](figures/overhead/preview.png)

**Paper caption.** CPU cost of the B3 scheduler during three fixed-trajectory, five-agent mixed replays at moderate contention. Both bars use the same denominator, the pooled user-plus-system CPU time of the agent trees after deducting lifecycle helpers. The upper bar measures execution inside the six active BPF programs. The lower bar includes the scheduler and validation work that shares the lifecycle helper processes, after deducting a separately timed diagnostic tree scan. The kernel and user-space estimates can overlap in system CPU time. The percentages characterize resource use at this operating point. Wall-clock slowdown and incremental cost relative to EEVDF would require a baseline comparison.

## CPU time and normalization

Each cell gives **CPU seconds (percent of that column’s workload reference)**. The pooled column divides summed component CPU time by summed workload CPU time across the three trials. Makespan is wall time.

| Component | Trial 1 | Trial 2 | Trial 3 | Pooled |
|---|---:|---:|---:|---:|
| Readiness detection | 0.44004 (2.905%) | 0.42162 (2.958%) | 0.42224 (2.446%) | 1.28391 (2.751%) |
| Enqueue and admission | 0.10439 (0.689%) | 0.10107 (0.709%) | 0.09933 (0.575%) | 0.30480 (0.653%) |
| Dispatch and CPU selection | 0.33512 (2.212%) | 0.33906 (2.379%) | 0.32632 (1.890%) | 1.00051 (2.144%) |
| Running and process-exit callbacks | 0.03816 (0.252%) | 0.03653 (0.256%) | 0.03681 (0.213%) | 0.11150 (0.239%) |
| **Kernel-side total** | **0.91771 (6.06%)** | **0.89829 (6.30%)** | **0.88471 (5.13%)** | **2.70071 (5.79%)** |
| Lifecycle helpers, shared cost | 13.51111 (89.195%) | 13.83219 (97.041%) | 13.81509 (80.035%) | 41.15839 (88.203%) |
| Loader state management | 0.06994 (0.462%) | 0.06852 (0.481%) | 0.07032 (0.407%) | 0.20878 (0.447%) |
| Loader stack classification | 0.00072 (0.0048%) | 0.00071 (0.0050%) | 0.00084 (0.0049%) | 0.00228 (0.0049%) |
| Other loader work | 0.17724 (1.170%) | 0.15239 (1.069%) | 0.15794 (0.915%) | 0.48756 (1.045%) |
| **User-space total** | **13.75901 (90.83%)** | **14.05381 (98.60%)** | **14.04419 (81.36%)** | **41.85701 (89.70%)** |

| Accounting boundary | Trial 1 | Trial 2 | Trial 3 | Sum |
|---|---:|---:|---:|---:|
| Agent cgroup CPU, user / system (s) | 17.486 / 11.402 | 16.810 / 11.507 | 19.622 / 11.688 | 53.918 / 34.597 |
| Agent cgroup CPU, inclusive (s) | 28.889 | 28.317 | 31.309 | 88.515 |
| Hook lifetime CPU, user / system (s) | 10.596 / 3.145 | 10.763 / 3.300 | 10.931 / 3.117 | 32.290 / 9.562 |
| **Workload reference (s)** | **15.148** | **14.254** | **17.261** | **46.663** |
| Independent native-tree `wait4` CPU (s) | 28.892 | 28.418 | 31.272 | 88.582 |
| Hook CPU spent sampling trees, deducted (s) | 0.230 | 0.231 | 0.233 | 0.694 |
| Notification within lifecycle helpers (s) | 0.425 | 0.432 | 0.436 | 1.293 |
| Loader process CPU (s) | 0.248 | 0.222 | 0.229 | 0.699 |
| Five-agent makespan (s) | 85.62 | 84.68 | 87.62 | 257.92 |

The pooled denominator contains 21.628 s of user CPU and 25.035 s of system CPU. The user-space numerator is total helper CPU (41.852 s) minus the diagnostic tree scans (0.694 s), plus loader CPU (0.699 s). Notification is a nested diagnostic breakdown and appears once in this arithmetic. The machine-readable data also gives the two snapshots, every program’s per-trial invocation count, CPU time and percentage, and unrounded group ratios. [Measurements](figures/overhead/data.json)

## Experimental and accounting boundaries

- **Workload.** On Linux `7.0.0-43-generic`, each trial ran the frozen five-agent mixed roster on CPUs 2 and 4 with four periodic workers (10 ms active per 40 ms). B3 kept both preferences, a four-admission response budget, uncapped request continuations and a 2 ms slice. The clients executed their real tools against their restored workspaces using the accepted offline recordings. Replay, grading, placement monitoring and the controller ran outside the agent cgroup. [Acquisition controller](../scripts/run_overhead.py)
- **Agent CPU.** Before releasing any native exec gate, the controller moved exactly the five single-threaded, childless launchers to a fresh cgroup v2 child of their original group. Descendants inherit that membership. The controller checked the initial PID set, excluded all workers, relays, measurement services and the loader, read cumulative `cpu.stat`, then read it again after native exit and verified an empty group. The delta includes exited tools and threads. An independent `wait4` sum for the five native leaders and their waited-for descendants differed by at most 0.101 s (0.36%) per trial. Its boundary includes launcher CPU before cgroup enrollment. Time awaiting replay responses uses wall time and contributes CPU only when a local thread runs. [Acquisition boundaries](../scripts/overhead_measurement.py) · [Linux cgroup v2 CPU accounting](https://docs.kernel.org/admin-guide/cgroup-v2.html#cpu-interface-files)
- **Lifecycle helpers.** A taskstats listener registered for exits on the two workload CPUs. Every one of the 717 hook invocations matched its observed PID, parent, workload UID, native agent ancestor and affinity. Per-thread exit records were summed once for each hook process. Their user and system times, exported in microseconds, cover Python startup through exit. Each hook also measured CPU around notification and the required replay validator’s tree scan. The full helper CPU was removed from the workload reference because those helpers ran inside the agent trees. The helper cost in the bar still includes interpreter startup and teardown, identity and guard checks, shared lifecycle processing and receipt writes. The trial variation in user-space percentage (81.36–98.60%) also reflects variation in the workload denominator. [Exit collector](../scripts/overhead_taskstats.py) · [Linux taskstats exit accounting](https://docs.kernel.org/accounting/taskstats.html)
- **Kernel CPU.** The loader held a `BPF_ENABLE_STATS` file descriptor and read `run_time_ns` and `run_cnt` from its own program FDs, verifying program IDs on both sides of the interval. The first snapshot preceded first native launch by 0.60–0.61 ms. The last followed last exit by 0.81–0.91 ms. Native counters advanced for every active program, including all four active `struct_ops` callbacks. The callback-body timing fallback stayed disabled. Initialization, initial kernel-symbol loading and teardown fell outside the snapshots. Closing the statistics FD released this run’s reference, and the host setting read 0 after each trial. Runtime accounting is global while enabled and introduces timing overhead. Only the attached programs below contribute to the measured total. [Measurement loader](../src/followup13-overhead.patch) · [Linux BPF runtime statistics](https://docs.kernel.org/userspace-api/ebpf/syscall.html#bpf-enable-stats)
- **Loader CPU.** Nonoverlapping process-CPU timers measure control and lifecycle messages, map operations and periodic state cleanup in one block, and lookup, classification and publication for unseen stacks in another. The remainder of the process clock includes polling and ring consumption. Independent user-plus-system `getrusage` deltas agreed with the process clock within 1 µs in all three trials. The figure combines stack classification with the residual loader segment because the pooled classification time was 2.28 ms. [Measurement loader](../src/followup13-overhead.patch)
- **Shared work and overlap.** The measurement build disabled dispatch queue-depth sampling, periodic statistics dumps, and detailed policy-event and runtime-event JSON. It retained wake-stack collection and learning, enqueue/running ring delivery, per-phase admission accounting, lifecycle message receipts, guard enforcement and trajectory verification. Kernel and loader costs therefore include the retained observation path. In particular, the wake tracepoint executes a fast filter for unrelated host wakeups. Some BPF execution can be charged to an agent, a helper, the loader, or another host task. The workload reference retains any BPF CPU charged to its remaining threads. Layer totals are reported separately because the available counters do not partition that overlap by calling process.

## Attached BPF programs

Program IDs are in trial order. All six steady-state costs come from kernel program-info deltas. The setup and teardown callback IDs are included to identify their scope.

| Program | IDs in trials 1 / 2 / 3 | Invocations, pooled | CPU (s) | % of workload CPU |
|---|---|---:|---:|---:|
| `runtime_waking` | 6257 / 6272 / 6287 | 727,698 | 1.283910 | 2.75144 |
| `agent_enqueue` | 6259 / 6274 / 6289 | 320,810 | 0.304796 | 0.65318 |
| `agent_dispatch` | 6260 / 6275 / 6290 | 828,692 | 0.806203 | 1.72771 |
| `agent_select_cpu` | 6258 / 6273 / 6288 | 279,555 | 0.194305 | 0.41640 |
| `agent_running` | 6261 / 6276 / 6291 | 336,110 | 0.110414 | 0.23662 |
| `policy_process_exit` | 6255 / 6270 / 6285 | 6,688 | 0.001085 | 0.00233 |
| `agent_init` | 6262 / 6277 / 6292 | Before interval | — | — |
| `agent_exit` | 6263 / 6278 / 6293 | After interval | — | — |

## Correctness and pressure

All three first attempts passed. All 15 agents completed their fixed trajectories and produced accepted patches. The verifier matched 144 shell exits, 24 native patch actions and 183 replayed model requests, with zero outbound requests. All five agents in each trial had scheduler class 7 and affinity {2, 4}. The four contention workers spanned each complete interval. The loader detached cleanly after each run. [Screened trial receipts](figures/overhead/data.json)

| Check | Trial 1 | Trial 2 | Trial 3 |
|---|---:|---:|---:|
| Workload-CPU busy fraction | 39.44% | 39.70% | 40.44% |
| Mean runnable tasks waiting per CPU | 0.574 | 0.587 | 0.594 |
| Mean runqueue delay (ms) | 0.847 | 0.834 | 0.874 |
| Previously unseen stacks examined | 33 | 33 | 42 |
| Published TCP / continuation stack classes | 3 / 1 | 3 / 1 | 3 / 1 |
| Response / request preferred admissions in interval | 21,053 / 2,071 | 21,367 / 2,241 | 21,434 / 2,123 |
| Matched hook lifetimes | 239 | 239 | 239 |

All three terminal policy-accounting checks reconciled traced admissions with the kernel counter. Stack lookup and publication errors were zero. These runs characterize the measured implementation at one load with three repetitions. [Frozen design, pressure and classifier records](figures/overhead/data.json)

## Reproduction

From the repository root, redraw the figure from the checked-in data with Python, Matplotlib 3.11.2 and NumPy 2.5.5.

```sh
python3 docs/figures/overhead/plot_scheduler_overhead.py
```

The measurement laptop retains the completed, screened receipts in `/var/lib/cse506-followup13/trials`. Re-extract them and render in a separate directory to reproduce the release.

```sh
python3 scripts/report_scheduler_overhead.py --output /tmp/fu13-results/data.json
python3 docs/figures/overhead/plot_scheduler_overhead.py --data /tmp/fu13-results/data.json --output /tmp/fu13-results
```

For acquisition on a prepared Linux measurement host, build the isolated loader and inspect the assigned configuration. The final command runs the authenticated, checkpointed controller. On the original host it recognizes completed trials. Fresh acquisition uses a host with the frozen replay material and a fresh Follow-up 13 spool. Expected measurement loader SHA-256 is `1ff0789f2a760305b8ab048fd34cfffb6dba4951d688a6ab1f8af761e5850392`. [Pinned build](../scripts/build_sensitivity_control.py) · [Original scheduler source](https://github.com/BeenoSun/CSE506-OS-project/tree/270a6ab8eaec83a5563bee70b930513e4c43cfc5/src) · [Reducer](../scripts/report_scheduler_overhead.py)

```sh
python3 scripts/build_sensitivity_control.py --overhead
python3 -I -B scripts/run_overhead.py --plan
pkexec --disable-internal-agent /usr/bin/python3 -I -B "$PWD/scripts/run_overhead.py" --run --uid "$(id -u)"
```

## Isolated scheduler overhead — Follow-up 13 update

### What the revised measurement counts

The measurement-only variant uses the original two dispatch queues, readiness predicates, four-admission response budget, uncapped request preference, one-second expiry and 2 ms slice. Each of its three assigned trials uses the original frozen five-agent mixed roster on CPUs 2 and 4, with four workers each busy for 10 ms per 40 ms period. All model responses come from the existing fixed-trajectory replay. The workload, BPF and user-space numbers for this section share the same three acquisition intervals. [Isolated build](../experiments/followup13_isolated/build.py) · [Loader changes](../experiments/followup13_isolated/native.patch)

**Lifecycle.** The pinned Codex hook dispatcher can run matching hooks concurrently, and its command runner waits for the child and its output pipes. Each event therefore has one registered command. The original experiment guard processes a copy of the native payload, enforces tool restrictions, samples the process tree and writes its verification receipt. The gate waits for that child to exit. The original command PID then enters the scheduler's Python interpreter with the original payload. It derives the logical request and tool identities, resolves the native agent, loads its own lifecycle state and sends the original credential-checked phase and policy messages. The registered PID retains the Codex output pipes through its exit. PreToolUse denials propagate through the same pipes. This ordering makes it possible to verify an actual PostToolUse exit against each REQUEST_READY activation. [Pinned Codex hook dispatcher](https://github.com/openai/codex/blob/rust-v0.169.0/codex-rs/hooks/src/engine/dispatcher.rs#L126-L165) · [Pinned wait and pipe handling](https://github.com/openai/codex/blob/rust-v0.169.0/codex-rs/hooks/src/engine/command_runner.rs#L315-L336) · [Process gate](../experiments/followup13_isolated/gate.c) · [Scheduler helper](../experiments/followup13_isolated/scheduler_hook.py)

**CPU boundary.** The reference starts with the lifetime user-plus-system CPU of the five enrolled native process trees. Generic-netlink taskstats joins each registered command and its guard to their actual exit records. Thread CPU and identifiable subprocess CPU are assigned once to their respective families, including utilities invoked by the hook's login shell. Both complete families are deducted from the reference. Scheduler lifecycle cost includes the shell and interpreter startup, native JSON parsing, identity checks, state and RPC work, and process termination. The gate measures its own experimental work with the process CPU clock from entry to just before the scheduler `exec`. This interval is deducted once from the registered command's CPU. The gate's ELF startup, clock calls and final handoff instructions leave a small residual. Guard startup, execution and termination are accounted separately. The independent `wait4` totals and the cgroup's final emptiness check cover short-lived descendants. [CPU attribution and identity checks](../experiments/followup13_isolated/isolated_account.py) · [Linux taskstats](https://docs.kernel.org/accounting/taskstats.html) · [Linux cgroup v2](https://docs.kernel.org/admin-guide/cgroup-v2.html)

**Loader and BPF.** The kernel still delivers an enqueue sample at each eligible observation under the original per-window cap. The loader reads previously unseen stacks and publishes the learned class to the kernel. The variant removes the unused paired running records and the diagnostic ancestry walk. Per-CPU counters replace per-admission logging, with one kernel witness per first activation and a record of each cold readiness-class publication. The loader times and deducts CPU spent producing the private validation records and profiling snapshots. Functional notification handling, map maintenance, learning, polling and runtime event delivery remain charged. Per-program BPF time includes the small cost of collecting samples, witnesses and counters, as well as the effect of enabling kernel runtime statistics. Some BPF time can also be charged in an agent, hook or loader's system CPU. The two bars are reported separately. [Native changes](../experiments/followup13_isolated/native.patch) · [Kernel BPF runtime statistics](https://docs.kernel.org/userspace-api/ebpf/syscall.html#bpf-enable-stats)

The split introduces a fork, an additional interpreter startup for the experiment guard, and an in-memory copy of the native input for the two readers. The guard now finishes its validation before the scheduler publishes. These changes can shift wall-clock timings and the number of wakeups under contention. The comparison verifies the scheduling rules, opener identity and actual activations. Its CPU percentages describe this isolated support implementation. The original mixed-helper timings and end-to-end trials above retain their own measurement boundaries.

### Reproduce the isolated campaign

From the repository root on the prepared host, build the copy and inspect its frozen roster, hashes and assignment. The authenticated controller claims the campaign locks, enrolls the five agents, runs all three trials, checkpoints each receipt and releases the scheduler. The original recordings and grading inputs must be available. Expected loader SHA-256 is `3f3d772abe3385bb3a086a03aa6409e639ccfd28b8e476c51c3474c4980c4b4b`; the gate digest is listed alongside it. [Pinned binaries](../experiments/followup13_isolated/pins.json) · [Staged controller](../experiments/followup13_isolated/build.py)

```sh
python3 -I -B experiments/followup13_isolated/build.py
runtime="$(readlink -f build/followup13-isolated/current)"
python3 -I -B "$runtime/scripts/run_overhead.py" --plan
pkexec --disable-internal-agent /usr/bin/python3 -I -B "$runtime/scripts/run_overhead.py" --run --uid "$(id -u)"
```

Extract the three screened receipts on the measurement host. The renderer rechecks the embedded receipt hashes and recomputes the per-trial and pooled values before drawing the two bars. Python with Matplotlib 3.11.2 and NumPy 2.5.5 supplies the plotting environment. [Reducer](../experiments/followup13_isolated/report_isolated.py) · [Renderer](figures/overhead/isolated/plot_isolated_overhead.py)

```sh
python3 experiments/followup13_isolated/report_isolated.py --output /tmp/fu13-isolated/data.json
python3 docs/figures/overhead/isolated/plot_isolated_overhead.py --data /tmp/fu13-isolated/data.json --output /tmp/fu13-isolated
```
