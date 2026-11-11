# Implementation walkthrough: agent-aware sched_ext prototype

This round implements `agent_demo`, a Linux `sched_ext` scheduler whose queue admission depends on an explicitly supplied agent phase. It uses two FIFO dispatch queues, equal 2 ms requested slices, and a bounded preference rule. The controller and workload use **synthetic events**; there is no connection to a live LLM service or coding-agent runtime. Recorded execution results, build commands, and current blockers belong in [PROGRESS.md](PROGRESS.md).

## Design choice and observable information

Three approaches were considered briefly:

| Approach | Useful information | Cost or uncertainty this round |
| --- | --- | --- |
| Infer phases from sleeping, wakeups, or network activity | Generic runnable/sleeping state and traffic timing | Cannot reliably identify an LLM request, response, or local work that gates the next request; duplicates signals already available to ordinary scheduling |
| Instrument a real agent runtime or tool hooks | Explicit tool boundaries; API boundaries if the runtime separately exposes them | No authenticated runtime integration was immediately available; a tool hook alone does not establish an API boundary |
| Explicit phase protocol with synthetic agents | Known event sender, asserted phase, process lifetime, event receipt time | Tests scheduling mechanics with clearly labeled approximations; does not validate a real-agent bottleneck |

The third approach makes the mechanism small and verifiable. We chose bounded FIFO preference over a virtual-runtime bonus because its queue decisions, admission count, and fairness turn are easy to inspect. We did not choose strict priority: an unlimited stream of preferred tasks could otherwise suppress ordinary work. There is no prediction of future tool actions, remaining execution time, or imminent API submission.

`LOCAL` means the synthetic agent has begun a local CPU stage. It is a coarse stand-in for local work that might precede an API request, **not** a claim that the stage is almost finished. `RETURN` means its simulated remote wait ended. `WAIT` cancels eligibility for a new preference. The scheduler cannot shorten the remote wait itself. Whether either transition benefits from custom CPU scheduling remains a research hypothesis.

## Files and responsibilities

| File | Responsibility and main entry points |
| --- | --- |
| [`src/scx_agent.bpf.c`](../src/scx_agent.bpf.c) | Kernel policy: `take_boost`, `agent_select_cpu`, `agent_enqueue`, `agent_dispatch`, `agent_running`, `agent_init`, `agent_exit` |
| [`src/agent_shared.h`](../src/agent_shared.h) | Signal layout, phase IDs, slice constant, counter IDs and names |
| [`src/scx_agent.c`](../src/scx_agent.c) | Libbpf loader and controller: `main`, `open_socket`, `receive_event`, `process_start`, `emit_stats` |
| [`scripts/workload.py`](../scripts/workload.py) | Synthetic event client, process CPU work, affinity, and explicit `SCHED_EXT` enrollment |
| [`scripts/run_demo.py`](../scripts/run_demo.py) | Bounded disabled/enabled trials, evidence collection, loader teardown, verification |
| [`scripts/verify_demo.py`](../scripts/verify_demo.py) | Checks required observations and consistency between kernel counters and worker/event logs |
| [`scripts/preflight.py`](../scripts/preflight.py) | Read-only kernel, BTF, configuration, tool, CPU, and namespace inventory |
| [`scripts/capture_evidence.py`](../scripts/capture_evidence.py) | Displays verified recorded evidence in a GTK window and captures the actual window |
| [`tests/test_verification.py`](../tests/test_verification.py) | Positive and negative tests for evidence validation; these do not execute BPF |
| [`Makefile`](../Makefile) | Generates target-kernel types and libbpf skeleton, compiles BPF and controller, runs unit tests |

## End-to-end path

```mermaid
flowchart LR
    A[Independent synthetic agent] -->|LOCAL / WAIT / RETURN| B[Unix datagram controller]
    B -->|SO_PASSCRED sender and proc start ticks| C[signals map keyed by TGID]
    C --> D[agent_enqueue / take_boost]
    D -->|eligible + atomic credit| E[Preferred FIFO DSQ 1]
    D -->|otherwise| F[Normal FIFO DSQ 0]
    E --> G[agent_dispatch: bounded queue selection]
    F --> G
    G --> H[CPU local DSQ]
    H --> I[Task executes / agent_running counter]
```

### 1. Attach a scheduler with limited participation

`main` opens the generated skeleton, sets `user_hz` from `_SC_CLK_TCK`, sets `boosts_enabled`, loads the BPF object, and attaches `agent_ops` with `bpf_map__attach_struct_ops`. `agent_init` creates custom DSQs 0 and 1. The controller opens its socket only after attachment, so the runner treats socket readiness as a startup milestone and separately checks sysfs.

`agent_ops.flags = SCX_OPS_SWITCH_PARTIAL` means the experiment schedules tasks explicitly placed in `SCHED_EXT`. Other ordinary host processes remain in the fair scheduling class. All four workload processes, including the unrelated controls, explicitly opt into `SCHED_EXT`; otherwise controls in the higher-precedence fair class would not exercise fairness within this policy. The controller and parent runner remain ordinary host processes. This behavior follows the [Linux 7.0 sched_ext participation rules](https://docs.kernel.org/7.0/scheduler/sched-ext.html).

The experiment assumes it starts with no other BPF scheduler active. The runner refuses to replace an active scheduler. The 5-second `timeout_ms` is the sched_ext runnable-stall watchdog setting, not a desired task latency.

### 2. Associate an event with its sending process

`SignalClient.send` sends one exact ASCII message over `AF_UNIX/SOCK_DGRAM` and waits for `OK` or `THROTTLED`. It does not supply an arbitrary target PID. `open_socket` enables `SO_PASSCRED`; `receive_event` obtains the sender's credentials from `SCM_CREDENTIALS`, requires the loader's effective UID, and rejects malformed or truncated messages. The socket is created under `umask(077)` in the runner's private temporary directory. In the provided privileged demonstration, both loader and workers run as root; this is a trusted experiment interface, not a multi-user agent service.

The map key is the sender's TGID in the initial PID namespace. `process_start` reads field 22 of `/proc/<pid>/stat`, parsing after the final `)` so spaces in the process name do not shift fields. It records process start ticks alongside the signal. In BPF, `take_boost` reads `p->group_leader->start_boottime`, converts it using `user_hz`, and compares it with the recorded value. This guards against applying stale registrations to a later process that reuses a PID, at the clock-tick resolution exposed by `/proc`.

Run the controller and workload on the host in the **initial PID and time namespaces**. This is a documented precondition, not an automatically enforced container compatibility check. Noninitial time namespaces can offset `/proc` start times; PID namespaces can change sender PID interpretation. The preflight report records namespace information for review.

All threads of a registered process share its TGID credit. A child tool process has another TGID and receives no automatic association; it would need to send its own event. There is no process-tree discovery, cgroup association, subagent relationship, or cross-agent coordination in this round.

### 3. Publish bounded eligibility

The shared `struct agent_signal` is 24 bytes:

| Field | Meaning |
| --- | --- |
| `deadline_ns` | Absolute `CLOCK_MONOTONIC` deadline for a new preferred admission |
| `start_ticks` | Process identity check described above |
| `credit` | One available preferred admission, or zero |
| `phase` | `AGENT_LOCAL`, `AGENT_WAIT`, or `AGENT_RETURN` |

`receive_event` replaces the complete hash-map value. A `LOCAL` or `RETURN` event can grant one credit if at least 100 ms has elapsed since that process identity's last grant. The eligibility deadline is receipt time plus 50 ms. A grant is charged to the cooldown even if the kernel never uses it. Events during the cooldown receive `THROTTLED` and publish zero credit; they do not preserve an older unused preference. `WAIT` also publishes zero credit. `CLEAR` deletes the signal entry but retains cooldown identity so clearing and immediately re-registering cannot reset the timer.

The `signals` hash map and userspace `rates` table each allow 1,024 entries. When the rate table has no free slot, the controller looks for an exited or reused process identity, deletes its old signal, and reuses that slot. If all entries remain live, it rejects new registration. Expiry makes stale entries ineligible but does not itself delete them. This bounded, linear userspace lookup is suitable for the small demo; it is not a large-scale agent registry.

The disabled trial still receives and acknowledges the identical protocol. `boosts_enabled=false` causes BPF admission to ignore it, making this a control for the policy decision rather than a different workload protocol.

### 4. Classify a runnable task

`agent_select_cpu` calls `scx_bpf_select_cpu_dfl` for normal idle-CPU selection behavior but deliberately does not insert the task directly into a local queue. A direct insertion at this point would skip `agent_enqueue` and could bypass both the agent decision and its accounting.

`agent_enqueue` increments `enqueue` and calls `take_boost`. A task qualifies only when all of these hold:

1. Preference is enabled and its TGID has a signal entry.
2. The phase is `LOCAL` or `RETURN`.
3. `bpf_ktime_get_ns()` is before `deadline_ns`.
4. The process start ticks match.
5. An atomic compare-and-swap changes `credit` from 1 to 0.

The atomic operation prevents two concurrently enqueued threads from both consuming the same event's credit. Success increments `boost_local` or `boost_return` and inserts into preferred DSQ 1. Every other enqueue increments `normal_enqueue` and enters normal DSQ 0. Both use `scx_bpf_dsq_insert` with `AGENT_SLICE_NS = 2,000,000` and preserve the kernel's enqueue flags.

This is a **queue admission budget**, not accounting of additional CPU time. One admitted task is assigned a 2 ms requested slice; it may block sooner, be preempted, or experience timing granularity. The code does not measure consumed service or promise a hard 2 ms wall-time ceiling. Further enqueues need another eligible event. The signal changes queue position, not nice level, slice length, or the scheduling class of a previously unenrolled task.

Expiry and cancellation are checked only at enqueue. They cannot retract a task already inserted into a DSQ. Replacing a map value can also overlap an admission already in flight; the old record may complete its one credited admission. There is no retroactive queue reclassification or forced preemption of a currently running task.

### 5. Choose a queue and dispatch to a CPU

`agent_dispatch` maintains `normal_due`, one flag per CPU:

| Condition | Action |
| --- | --- |
| A previous preferred move made normal work due | First try to move an eligible normal task to this CPU's local DSQ; on success clear the flag and count `fairness_turn` |
| No normal task was moved on that first attempt | Try the preferred DSQ; on success set `normal_due = 1` |
| No preferred task was moved | Try the normal DSQ as a work-conserving fallback |

With both queues supplying eligible tasks, a CPU takes at most one preferred dispatch before giving normal work the next successful opportunity. If no eligible normal task can be moved, preference may continue; an idle queue does not reserve CPU time. Each custom queue is FIFO. The rule applies to dispatch opportunities on each CPU, not a global exact 50% service allocation, a per-agent CPU reservation, or a wall-clock latency guarantee. CPU affinity and other scheduling classes still matter.

Both queues are custom DSQs. Using `SCX_DSQ_GLOBAL` as the normal queue would interfere with this ordering because the kernel can drain that built-in queue before calling the policy's dispatch callback. `scx_bpf_dsq_move_to_local` performs the move from a custom DSQ to the dispatching CPU's local DSQ; the CPU executes from its local queue. The relevant dispatch mechanics are described in the [Linux 7.0 documentation](https://docs.kernel.org/7.0/scheduler/sched-ext.html).

`agent_running` increments a separate callback counter when a task starts execution. There is no `stopping` callback because this policy does not maintain virtual runtime or consumed-service balances.

## Concrete decision trace

Suppose agents A and B and background workers X and Y are runnable on the same CPU. The CPU currently owes no normal turn, and A sends `RETURN` after its synthetic wait:

1. The controller identifies A from its socket credentials, reads A's start ticks, and installs `{phase=RETURN, credit=1, deadline=now+50ms}`. Its previous grant was more than 100 ms ago.
2. A's next enqueue passes phase, expiry, and identity checks. The atomic credit change succeeds, `boost_return` increases by one, and A enters preferred DSQ 1 with a requested 2 ms slice.
3. `agent_dispatch` moves A to the CPU's local DSQ, increments `boost_dispatch`, and sets that CPU's `normal_due` flag. `agent_running` records execution.
4. If A remains runnable and is enqueued again without another grant, its credit is zero. It joins normal DSQ 0 and increments `no_credit` and `normal_enqueue`.
5. At the next dispatch opportunity with eligible normal work, the CPU moves the oldest eligible normal task, for example X, before any new preferred task. `normal_dispatch` and `fairness_turn` increase, and `normal_due` clears.

If A reaches step 2 after its 50 ms deadline, it goes directly to the normal queue and increments `expired`; the expired signal grants no new admission. If the controller receives `WAIT` after step 2, the already queued admission remains valid, but no later enqueue can reuse it.

## Demonstration and evidence

`run_demo.py` runs the same small workload twice: first with preference disabled, then enabled. Each default trial lasts approximately six seconds. Two independent synthetic agents alternate 10 ms of measured process CPU work, a 120 ms simulated remote sleep, another 10 ms CPU stage, and a 120 ms inter-round idle. Two unrelated workers continuously perform CPU work and send no agent events. All four pin themselves to the same allowed CPU, producing contention despite the host having multiple logical CPUs.

The `burn_cpu` loop uses `time.process_time_ns()` rather than wall time, so waiting for CPU does not satisfy a local-work target. Worker results report process CPU time, completed rounds, PID, affinity CPU, scheduling policy, per-phase event counts, and throttled acknowledgments. A shared start deadline reduces process-launch skew. The parent rejects missing progress and cleans up unfinished children.

The loader emits JSON Lines for attachment, each received event, approximately one-second counter snapshots, and detachment. `emit_stats` sums the per-CPU counters. Intermediate snapshots are not an atomic view across counters; final statistics are read after detachment, when callback updates have stopped.

The captured [enabled-trial log](evidence/current-round/enabled.scheduler.jsonl) records `init=1`, `enqueue=2200`, `dispatch=13026`, `running=2235`, `boost_local=36`, `boost_return=36`, and `boost_dispatch=72`. Its 72 fairness turns and 2,128 normal dispatches show the ordinary-work path also executed. `select_cpu=0` in this pinned workload: the kernel can skip CPU selection for a task with only one allowed CPU. The evidence proves the listed active callbacks, not execution of every callback defined in the object. The [disabled trial](evidence/current-round/disabled.scheduler.jsonl) records no preferred admissions or dispatches. See [PROGRESS.md](PROGRESS.md) for the complete observations and reproduction commands.

| Counter group | What it establishes |
| --- | --- |
| `init`, `select_cpu`, `enqueue`, `dispatch`, `running`, `exit` | Execution of specific custom BPF callbacks |
| `boost_local`, `boost_return`, `normal_enqueue` | Agent state changed the enqueue classification |
| `boost_dispatch`, `normal_dispatch`, `fairness_turn` | Actual custom-DSQ moves and execution of the bounded-preference path |
| `expired`, `no_credit`, `id_mismatch` | Reasons an asserted phase did not obtain preference |

`verify_demo.py` requires nonzero enqueue, dispatch, running, and normal-queue activity; both preferred admission types and preferred moves in the enabled trial; and zero preference in the disabled trial. It checks normal worker progress, sender-to-agent association, event and admission counts, exact final enqueue classification totals, and graceful detach. The enabled contention trial must exercise `fairness_turn`; identity mismatches fail validation. The unit tests exercise rejection of missing, malformed, decreasing, inconsistent, or incomplete evidence. Passing those unit tests does **not** establish that the kernel accepted or ran BPF.

The runner records kernel state before, during, and after each trial, the executed commands, source/binary hashes, compiler/environment information, and raw stdout/stderr. `capture_evidence.py` first reruns the evidence checks, then displays the recorded results and log hashes in a real desktop window and captures that window. This is a screenshot of verified **recorded output**, not a claim that a scheduler remains attached at screenshot time. The raw logs remain the reviewable source.

These checks demonstrate callback execution, event-dependent decisions, and progress of unrelated work. They do not authenticate arbitrary supplied log files, quantify speedup, establish an agent bottleneck, or compare latency with EEVDF.

## Build, lifecycle, and compatibility

The Makefile extracts `vmlinux.h` from `/sys/kernel/btf/vmlinux`, compiles the BPF source with Clang (`-target bpf -mcpu=v3` for atomic instructions), generates a libbpf skeleton with `bpftool`, and builds the controller against libbpf, libelf, and zlib. Generated objects and target-kernel headers stay in `build/`. A narrowly scoped diagnostic suppression handles forward declarations emitted from this distribution's BTF; warnings in the project's own code remain enabled as errors.

The struct-ops and custom-DSQ construction follows the [Linux v7.0 `scx_simple` BPF example](https://raw.githubusercontent.com/torvalds/linux/v7.0/tools/sched_ext/scx_simple.bpf.c); event admission and two-queue alternation are this project's modifications. The [matching userspace example](https://raw.githubusercontent.com/torvalds/linux/v7.0/tools/sched_ext/scx_simple.c) informed loading and counter aggregation. This implementation uses the target kernel's **one-argument** `scx_bpf_dsq_move_to_local(dsq_id)` signature. Newer sources may use different signatures; sched_ext offers no stable ABI, so regenerate types, rebuild, and revalidate after a kernel change.

The loader stops on SIGINT, SIGTERM, duration expiry, or a kernel-reported scheduler exit. It closes its socket, destroys the struct-ops link, reads final counters, reports exit kind/code/reason, and destroys maps through skeleton cleanup. `agent_exit` records the kernel exit information. An unexpected kernel exit makes the loader fail. The runner always attempts SIGINT teardown, falls back to killing a stuck loader after a timeout, and requires the final sysfs state to be `disabled`. No map or scheduler link is pinned for persistence.

## Remaining limits and interpretation

- Synthetic stage events exercise both research directions but are not live API instrumentation. A tool-start hook would supply only a local-stage approximation unless additional runtime information identifies the associated request cycle.
- An agent must execute enough code to send its event, and the controller must run before acknowledging it. Therefore `RETURN` does not measure initial network-response-to-first-instruction delay; the mechanism may affect a later enqueue or the acknowledgment wakeup.
- A signal published while a task is running or already queued takes effect at its next classification opportunity. There is no immediate rescheduling or queue promotion.
- The 50 ms lease, one admission per grant, and 100 ms cooldown are fixed prototype choices. They have not been optimized or established as beneficial for real agents.
- Shared FIFO queues ignore nice weights, topology, cache locality, and per-agent proportional fairness. A process with many threads can occupy more ordinary queue entries, although its preferred credit is shared. The demonstration is intentionally small and pinned to one CPU.
- Partial switching protects the scope of the experiment but lets normal fair-class host work preempt `SCHED_EXT` work. This is an interference source for timing measurements, not an EEVDF baseline.
- The ordinary demo verifies successful paths and progress, and its `no_credit=216` and `expired=36` counters show both rejection paths executed in the enabled run. Exact cooldown/expiry boundaries, malformed protocol, PID reuse, and capacity behavior still need separately targeted runtime checks before broader deployment; counters and verifier assertions alone do not prove all edge cases.
- No subagent coordination, autonomous runtime discovery, remaining-time estimate, network optimization, broad benchmarking, or performance conclusion is implemented in this round.
