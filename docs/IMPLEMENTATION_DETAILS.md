# Implementation walkthrough: readiness before the target wakeup

This refinement keeps the working `agent_demo` Linux `sched_ext` scheduler and replaces its coarse self-reported phases with **producer-side, synthetic readiness events**. A registered producer publishes evidence for a blocked target process, waits for the controller to commit it, and only then releases the target's private pipe. The kernel can therefore classify the first relevant wakeup before the target resumes. The two FIFO queues and bounded preference rule remain small and inspectable.

This is a controlled demonstration of signal selection and timing, not a real LLM integration or a performance claim. [PROGRESS.md](PROGRESS.md) records actual builds, live results, commands and unresolved issues. The [initial-round source at `9072f9b`](https://github.com/BeenoSun/CSE506-OS-project/tree/9072f9ba37a507b568eb5e66b538d8c470e2280b), [initial evidence](evidence/current-round/) and [callback screenshot](evidence/callback-proof.png) remain available; their old `LOCAL`/`RETURN` protocol should be reproduced using that historical revision.

## Why these signals were selected

The research questions remain whether contention delays (A) local work leading to a model request and (B) processing after a model response. The implementation must first show that its signal is selective enough and reaches the scheduler early enough to address those opportunities.

| Concern | Practical alternative | Assessment for this round |
| --- | --- | --- |
| A: coarse `LOCAL` | Predict command cost from names, prior executions, or CPU time consumed | Cost history might be useful, but requires additional association and validation; elapsed CPU is not remaining work |
| A | Detect a workflow boundary where required tool results are ready and request preparation is a known next prerequisite | Selected: narrower evidence than tool start; does not claim request preparation has a known remaining duration |
| A | Observe a runtime's actual pre-request hook | Available in current Codex, but its process/thread association and useful local service window have not been validated here |
| B: late `RETURN` | Arm a model-wait state before blocking and prefer the next generic wakeup | Simple, but an ACK, helper completion, unrelated I/O or streamed chunk can consume the preference |
| B | Associate socket traffic or trace network reads with response completion | A packet/read does not necessarily complete a response; TLS, streams and asynchronous runtimes make this costly and fragile |
| B | Publish readiness from a separate producer before releasing a known blocked receiver | Selected for the synthetic experiment: explicit identity, controlled wake source and timestamped ordering |

`REQUEST_READY` asserts that all required results for the fixed synthetic workflow are available and request construction can now proceed. It does not boost generic local computation and does not predict the agent's future actions. `RESPONSE_READY` asserts that the simulated response producer has made its response available. The simulation uses a timer; it makes no claim about actual network completion.

The controller rejects the former `LOCAL`, `RETURN` and `WAIT` commands. It does not silently map a coarse or late event onto the new policy. The normal demonstration explicitly checks rejection of `LOCAL` and `RETURN`.

### What the accessible Codex interface establishes

The installed binary reports **`codex-cli 0.167.1`**. A local, non-network schema inspection was performed with:

```sh
codex --version
codex app-server generate-json-schema --experimental --out /tmp/cse506-codex-schema
```

Its generated `HookEventName` includes `preModelRequest` and `postModelRequest`; the configuration schema exposes the corresponding `PreModelRequest` and `PostModelRequest` fields. These are genuine available lifecycle interfaces, not absent functionality.

Official documentation says `PreModelRequest` runs before each request attempt, including retries, and `PostModelRequest` reports its outcome. These hooks' output is diagnostic and cannot veto or modify the request. Command hooks normally finish before the triggering operation continues unless configured asynchronously. Inputs identify sessions, turns and sometimes agents, but the documented input fields do not identify a Linux receiver PID/TID. [Official hook semantics](https://learn.chatgpt.com/docs/hooks#premodelrequest-and-postmodelrequest)

The generated local `HookStartedNotification` likewise contains thread/turn identifiers and hook-run metadata, not a receiver PID/TID. No real hook invocation was measured or installed for this round. A pre-request hook could arm state, but the next wakeup of an asynchronous runtime need not mean response readiness. A post-request outcome callback has no documented guarantee of preceding the first CPU dispatch that processes the response. A helper command's PID is its own process, not automatically the agent's. These timing and identity questions—not lack of lifecycle hooks—are why authentic integration remains unverified.

## Source map

| Source | Main responsibilities |
| --- | --- |
| [`src/controller.c`](../src/controller.c) | `controller_receive`, `process_info`, registration ownership, event validation, cooldown, map publication and ACK |
| [`src/controller.h`](../src/controller.h) | 50 ms lease, 100 ms cooldown and controller entry point |
| [`src/scx_agent.bpf.c`](../src/scx_agent.bpf.c) | `classify_event`, `agent_enqueue`, `agent_dispatch`, `agent_running`, `emit_trace`, initialization and exit |
| [`src/agent_shared.h`](../src/agent_shared.h) | Readiness phases, signal/trace records, slice and counter definitions |
| [`src/scx_agent.c`](../src/scx_agent.c) | Libbpf lifecycle, credential-enabled socket, `on_trace`, `emit_stats`, duration and teardown |
| [`scripts/workload.py`](../scripts/workload.py) | Producer/target protocol, `blocked_in_gate`, `release`, synthetic stages and CPU contention |
| [`scripts/verify_demo.py`](../scripts/verify_demo.py) | Event, identity, ordering, kernel trace and worker-progress validation |
| [`scripts/run_demo.py`](../scripts/run_demo.py) | Bounded disabled/enabled trials, evidence capture, cleanup and source hashes |
| [`scripts/preflight.py`](../scripts/preflight.py) | Host kernel, BTF, tools and namespace inventory |
| [`scripts/capture_evidence.py`](../scripts/capture_evidence.py) | Actual desktop-window capture of verified recorded evidence |
| [`tests/test_verification.py`](../tests/test_verification.py) | Positive and negative evidence-verifier tests; not a substitute for kernel execution |
| [`Makefile`](../Makefile) | Host-BTF types, BPF compilation, skeleton, userspace build and tests |

## End-to-end control flow

```mermaid
flowchart LR
    A[Target completes prerequisite / submits request] --> B[Target blocks on private pipe]
    C[Synthetic producer observes readiness] --> D[Verify target asleep in exact pipe read]
    B --> D
    D --> E[Controller verifies registered parent and target identities]
    E --> F[Publish signal map; ACK producer]
    F --> G[Producer writes target pipe]
    G --> H[First target wakeup enqueue: classify_event]
    H --> I[Preferred or normal custom DSQ]
    I --> J[Bounded dispatch to CPU local DSQ]
    J --> K[First agent_running trace]
```

### 1. Limit scheduler participation and register a target

`main` in `scx_agent.c` opens the generated skeleton, sets `user_hz` and `boosts_enabled`, loads BPF, creates the ring-buffer reader, and attaches `agent_ops`. `agent_init` creates normal DSQ 0 and preferred DSQ 1. The control socket opens only after attachment; the runner also checks `state=enabled` and `root/ops=agent_demo`.

`SCX_OPS_SWITCH_PARTIAL` limits participation to processes explicitly selecting `SCHED_EXT`. Both independent agents and unrelated contention workers enroll. The producer, loader, parent runner and other host processes remain in the fair class, whose higher precedence can affect timing. The runner refuses to replace an already active custom scheduler. These participation rules follow the [Linux 7.0 sched_ext documentation](https://docs.kernel.org/7.0/scheduler/sched-ext.html).

The producer sends `REGISTER <target_tgid>`. `open_socket` enables `SO_PASSCRED`; `controller_receive` takes the producer identity from kernel-supplied `SCM_CREDENTIALS`, rather than a claimed sender field. It requires the loader's effective UID. The socket is private, and this demonstration runs the loader, producer and workers with the privileges needed for the experiment.

`process_info` parses `/proc/<pid>/stat` after its final `)`, then reads parent PID and process start ticks. Registration requires that the target is the producer's direct child. The controller retains both producer and target start ticks. Before publication or clearing, it rechecks both lifetimes and the parent relationship. Re-registering the same identity preserves the cooldown. The producer's PID is never substituted for the target's PID.

These checks support a trusted parent/child demo, not arbitrary helper delegation or a production multi-user service. The registry and BPF signals map each have a 1,024-entry bound. When capacity is needed, dead or reused target identities can be reclaimed. `CLEAR` deletes eligibility while retaining identity and cooldown state.

### 2. Establish useful evidence while the target remains blocked

Each agent has one private pipe read end; only its producer holds the corresponding writer. The single-threaded target emits a stage record and enters `read(fd, ..., 1)`. It never connects to the scheduler control socket or waits for its ACK.

`blocked_in_gate` reads `/proc/<pid>/syscall` and `/proc/<pid>/stat`, requiring a sleeping `S` state and a `read` syscall on the target's exact gate FD. The syscall-number check currently supports x86_64 only. With an empty private pipe, one known writer and no expected external or unrelated wakeups in the controlled trial, the producer controls the relevant wakeup. This is a synthetic invariant, not a generic proof that every sleeping process is waiting for a model response.

For A, an agent performs ordinary local work without any readiness signal, then reports `tool_results_ready` and blocks. The producer grants `REQUEST_READY` for the request-preparation stage only after observing that boundary and the blocked read. For B, the target reports `request_submitted` and blocks. After the simulated response delay, the producer marks response evidence available, verifies the read and grants `RESPONSE_READY` before releasing it.

The target already ran to report the tool-result boundary. The explicit pipe gate is added by this synthetic experiment: the demonstrated preference affects its subsequent request-preparation dispatch, not the preceding local computation. A real integration must find an equivalent useful boundary without introducing an artificial blocking handshake merely to create an opportunity.

The parent manages multiple independent agents but does not add dependencies or communication among them. It also runs unrelated CPU-bound controls. All worker processes share one selected CPU to make contention observable on this 12-CPU machine.

### 3. Publish a bounded event, then release the receiver

The controller accepts `REQUEST_READY <target_tgid>` and `RESPONSE_READY <target_tgid>` only for a valid registration. A grant contains a unique `event_id`, target start ticks, phase, one credit, a first-wakeup `observed=0` flag and a deadline 50 ms after `published_ns`. `published_ns` is sampled immediately before the map update; `committed_ns` is sampled after successful update.

The minimum interval between grants for a target identity is 100 ms. A grant consumes cooldown even if the target never uses it. A request during cooldown returns `THROTTLED` and deletes any older unconsumed lease. `CLEAR` cannot reset the cooldown. The selected constants are prototype choices, not tuned performance results.

A successful ACK contains the event ID and publication/commit/deadline timestamps. Only the **producer** receives this ACK. After receipt, `release` records `wake_before_ns`, writes one byte to the target's pipe, then records `wake_after_ns`. Publication therefore precedes the write that can make the target runnable; controller traffic does not wake the target.

The kernel wake/enqueue may occur inside the producer's `write` syscall, and the target may even run before that syscall returns on another CPU. Consequently `wake_after_ns` is an upper bound on producer syscall return, not a required predecessor of the kernel enqueue timestamp.

### 4. Classify only the first matching wakeup

`agent_select_cpu` delegates CPU selection to `scx_bpf_select_cpu_dfl` but does not perform the default direct local-queue insertion, which could bypass `agent_enqueue`. The kernel may omit this callback for a task restricted to one CPU; proving enqueue/dispatch/running execution does not imply every defined callback ran.

`agent_enqueue` increments `enqueue` and invokes `classify_event`. The latter:

1. Looks up the target TGID and accepts only a defined readiness phase.
2. Compares the group leader's kernel `start_boottime`, converted to `_SC_CLK_TCK`, with the registered start ticks.
3. Requires `SCX_ENQ_WAKEUP`. A slice-expiration requeue counts as `nonwake` and cannot spend the event.
4. Atomically changes `observed` from 0 to 1, claiming the first matching wake across threads of that TGID.
5. Checks the deadline and enabled mode; an unexpired enabled event atomically spends its single credit and increments the phase-specific preferred-admission counter.
6. Saves event attribution in task storage and emits an enqueue trace regardless of whether this observed wake received preference.

An expired first wake is observed and traced but goes to the normal queue. The disabled-policy control also observes and traces the first wake without boosting it. Later wakeups cannot reuse the same event, even if the first one expired; later non-wakeup requeues also remain ordinary.

The BPF map holds agent-level state, but the first observed wake may belong to any thread with that TGID. This experiment avoids ambiguity by using single-threaded targets. An unrelated thread waking first in a real asynchronous runtime remains an unresolved association problem.

Both queue classifications request the same 2 ms slice through `scx_bpf_dsq_insert`. Preference changes queue placement, not the target's nice value, scheduling class or slice length. One credit reserves one queue admission; it does not measure extra CPU consumed or impose a hard wall-time bound. A task may block early, be preempted or run until the kernel's scheduling granularity permits switching.

### 5. Dispatch fairly and identify the first target execution

`agent_dispatch` retains a per-CPU `normal_due` flag. With no normal turn due, it tries preferred DSQ 1, then normal DSQ 0. After a preferred move it sets the flag. On the next dispatch opportunity it tries eligible normal work first, clears the flag on success and increments `fairness_turn`. If no eligible normal task can be moved, it may use preferred work again; neither empty queue reserves CPU time.

Thus continuously eligible normal work gets a dispatch opportunity after each preferred move on that CPU. This is not a global exact CPU share, per-agent proportional fairness or a wall-clock latency guarantee. Affinity, other scheduling classes and ordinary FIFO queue length still matter. Both queues are custom DSQs because the built-in global DSQ can be drained before `agent_dispatch` executes.

`pending_runs` is `BPF_MAP_TYPE_TASK_STORAGE`. The first observed enqueue saves its event ID, phase, enqueue flags and decision on the actual task. `agent_running` clears the pending flag and emits one matching running trace when that task next executes. Task storage preserves attribution if the userspace signal record changes, and the kernel removes it when the task exits.

The 1 MiB ring buffer carries records containing monotonic timestamp, event ID, TGID, TID, trace kind, phase, wake flags and boosted decision. `emit_trace` or task-storage allocation failure increments `trace_dropped`; incomplete evidence must fail verification. Delivery and printed log order can lag behind kernel execution, so analysis correlates event IDs and kernel timestamps rather than stdout line order.

## Timing trace and concrete example

Consider target A asleep after reporting that its required synthetic tool results are ready, while two background workers remain runnable. Its producer owns the private pipe writer and has not sent a release byte.

| Step | Observation or action | Scheduling implication |
| --- | --- | --- |
| 1 | Producer records evidence and confirms A sleeping in the exact pipe read | A has not yet resumed request preparation |
| 2 | Controller validates parent/child lifetimes and commits event E as `REQUEST_READY` | Eligibility is present before the relevant wakeup |
| 3 | Producer receives E's ACK and begins the pipe write | The write, not the ACK, can wake A |
| 4 | `agent_enqueue(A, SCX_ENQ_WAKEUP)` claims E and traces its queue decision | An eligible enabled E enters preferred DSQ 1; disabled/expired E enters normal DSQ 0 |
| 5 | A is moved to the CPU's local DSQ; `agent_running` traces E | The first execution after that observed wake is attributable to E |
| 6 | At the next opportunity with eligible normal work, the CPU tries a normal task | Repeated preferences cannot skip the policy's normal turn |

The required order is `evidence <= blocked observation <= published <= committed <= wake_before <= enqueue <= first running`. `wake_before <= wake_after` also holds; enqueue need not wait for `wake_after`. An enabled preferred admission must occur before its deadline. Identity and event ID must agree among the producer release, controller event, enqueue and running records. Repeating the same sequence with `RESPONSE_READY` demonstrates the pre-response-processing opportunity in the controlled simulation.

The trace is stronger than a post-sleep self-report: the target receives no control ACK, is blocked before publication, and its first ensuing wake classification is explicit. It still does not prove that the preferred target would have run later under another scheduler, or quantify an improvement in real agent completion time.

## Validation, lifecycle and reproducibility

The default runner performs short preference-disabled and preference-enabled trials with the same producer-side protocol. The disabled trial is an ablation of this custom policy, not an EEVDF baseline. It must still exercise custom callbacks and produce correctly ordered event traces. All unrelated CPU workers must show measured CPU time and completed work in both trials.

The verifier checks recorded identities and phase associations, pre-wakeup publication order, one matching first-enqueue/running pair per accepted event, wakeup flags, mode-appropriate decisions, zero trace loss, aggregate classification counts, ordinary-work progress and clean teardown. Rejection and malformed-evidence unit tests protect these checks; they do not establish that BPF loaded. The actual privileged run and its kernel logs are the evidence of execution. [PROGRESS.md](PROGRESS.md) describes which checks were actually run and their results.

The source still uses Linux 7.0's one-argument `scx_bpf_dsq_move_to_local(dsq_id)` ABI. Its struct-ops/custom-DSQ foundation follows the [v7.0 `scx_simple` BPF example](https://raw.githubusercontent.com/torvalds/linux/v7.0/tools/sched_ext/scx_simple.bpf.c); the readiness admission, ownership protocol and trace attribution are this project's changes. The Makefile extracts `vmlinux.h` from host BTF, compiles BPF with `-mcpu=v3`, generates the skeleton and links the loader/controller against libbpf, libelf and zlib. Warnings in project source are treated as errors; only generated-header declaration warnings are suppressed locally.

The loader exits on SIGINT, SIGTERM, its duration limit or a kernel-reported exit. It destroys the struct-ops link, drains remaining traces, reads final counters and releases maps. The runner attempts cleanup on failure and verifies sched_ext is disabled afterward. No map or link is pinned. The 5-second `timeout_ms` remains a runnable-stall watchdog setting, not a latency objective.

Use the initial host PID/time namespaces. Start-time conversion and credentials are not validated for containers or nonzero time offsets. Recheck the host with `scripts/preflight.py`; changing kernel versions requires rebuilding and revalidating because sched_ext is not a stable ABI. New results belong in `docs/evidence/refinement-round/`; the first-round evidence and screenshot are preserved separately.

## Limits that remain explicit

- The readiness producer and response delay are synthetic. Real Codex request hooks exist, but their Linux target identity, streaming behavior and earliest useful scheduling moment were not measured here.
- The proof relies on one target thread, a private empty pipe, one controlled writer and no unrelated wake source. `/proc` observations alone cannot establish a general asynchronous API boundary.
- `REQUEST_READY` narrows admission to a known workflow prerequisite; it does not guarantee the work is short, useful to boost, or close in elapsed time to sending a real request.
- Expiry and clearing do not remove a task already queued, and map replacement can overlap an already executing classification. There is no forced preemption or retroactive queue promotion.
- TGID credit is shared atomically, but multicore/multithread races, PID reuse, registry exhaustion and long-duration operation require additional targeted testing before broader deployment.
- Shared FIFO queues do not implement nice weights, topology awareness or per-agent proportional CPU allocation. Partial switching leaves fair-class host activity above EXT workers.
- Timestamp ordering demonstrates mechanism timing. No broad benchmark, EEVDF latency comparison, exact remaining-time estimator, real-agent speedup or subagent scheduling is claimed.
