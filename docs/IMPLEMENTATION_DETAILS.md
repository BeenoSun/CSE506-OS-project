# Implementation Details — Real Codex Request-Window Instrumentation

This round adds authenticated, unprivileged **real Codex model-hook observations** to the working `agent_demo` scheduler. A bounded real run completed one Codex task as UID 1000 and verified 189 wake/next-running pairs across 11 target threads, with zero lost traces. It maps a logical request to a registered Linux process lifetime and preserves the synthetic readiness experiment. The real runner deliberately applies **no priority grants**: request boundaries and arbitrary runtime wakeups do not establish which wake can first process a complete model response. The actual evidence is in [real-round](evidence/real-round/verification.json), with test commands and results in [PROGRESS.md](PROGRESS.md).

## Design choice and research boundary

| Approach | What it can establish | Decision |
| --- | --- | --- |
| Codex model hooks plus verified ancestry and kernel tracing | Real request-attempt boundaries, target process identity, actual thread wake and running times | Implemented: smallest supported integration with directly checkable evidence |
| Grant `RESPONSE_READY` on `PostModelRequest` | Request outcome is known after runtime work has occurred | Rejected as an unproven first-response-dispatch signal |
| Arm a request and boost its next TGID wake | State exists before later dispatches | Rejected: hook continuation, timers, streaming and other threads can wake first |
| Infer completion from socket reads, packets or TLS interception | Transport activity | Deferred: transport activity does not by itself identify semantic response completion |
| Replace or patch the installed runtime | Could expose receiver/future semantics | Outside this bounded integration; no global installation change is needed |

**B remains the primary objective.** The implemented window makes the ordering problem measurable without asserting that a response-ready signal has been solved. `sched_waking` records kernel execution context and the target TID; it does not identify a logical future, stream boundary or response-caused packet. An application-level association between the request, its readiness condition and the task that can act on it is still needed before real preference is justified.

**A remains conservative.** `PreModelRequest` identifies a request attempt that the runtime is already about to submit. It does not identify earlier tool-result readiness or estimate how much local computation remains. No coarse `LOCAL` classification, prediction of future actions or real `REQUEST_READY` grant is introduced.

The inspected CLI is `codex-cli 0.167.1`. Its local experimental app-server schema includes the model hooks but supplies logical identifiers rather than a Linux receiver PID/TID. Official semantics describe `PreModelRequest` before each attempt, including retries, and `PostModelRequest` for the outcome. These hooks cannot veto or modify the request; ordinary command hooks complete synchronously unless configured asynchronous. The integration uses that supported interface. [Codex hook documentation](https://learn.chatgpt.com/docs/hooks)

## Source map

| File | Main entry points and responsibilities |
| --- | --- |
| [`scripts/run_real_demo.py`](../scripts/run_real_demo.py) | `codex_command`, `run_task`, `snapshot`, `main`: bounded real tasks, unprivileged launch, sanitization, ordinary workers and cleanup |
| [`scripts/codex_exec_child.py`](../scripts/codex_exec_child.py) | `main`: non-root guard, CPU affinity, `SCHED_EXT`, startup registration gate, then `exec`; bounded background-worker mode |
| [`scripts/codex_hook_probe.py`](../scripts/codex_hook_probe.py) | `collect_metadata`, `bridge_identity`, `bridge_event`, `append_record`: ancestry, request hash, datagram bridge and private metadata log |
| [`src/runtime_control.c`](../src/runtime_control.c) | `identity`, `is_descendant`, `runtime_receive`: credential/lifetime checks and observation-window publication |
| [`src/agent_shared.h`](../src/agent_shared.h) | Shared window/trace ABI, 120-second lifetime, 512-pair cap and runtime counters |
| [`src/scx_agent.bpf.c`](../src/scx_agent.bpf.c) | `runtime_waking`, `observe_runtime_enqueue`, `observe_runtime_running`; existing scheduling policy |
| [`src/scx_agent.c`](../src/scx_agent.c) | Optional runtime socket/tracepoint, `on_runtime_trace`, two ring readers, counter output and teardown |
| [`scripts/verify_real_demo.py`](../scripts/verify_real_demo.py) | `verify_tasks`, `verify`: cross-log identities, windows, actual thread pairs, privilege and evidence completeness |
| [`src/controller.c`](../src/controller.c), [`scripts/workload.py`](../scripts/workload.py) | Preserved synthetic producer registration, readiness grants and controlled receiver wakeup |
| [`scripts/run_demo.py`](../scripts/run_demo.py), [`scripts/verify_demo.py`](../scripts/verify_demo.py) | Preserved enabled/disabled synthetic trials and strict event verification |

## Real execution path

```mermaid
flowchart LR
    R[Root bounded runner] --> W[WATCH unprivileged direct child]
    W --> C[Exec Codex with the same PID and start ticks]
    C --> P[Actual PreModelRequest hook]
    P --> H[Same-UID helper resolves registered Codex ancestor]
    H --> B[Controller validates BEGIN and publishes observation window]
    B --> K[Kernel sched_waking and wakeup enqueue]
    K --> N[Normal queue; next running on that exact TID]
    C --> Q[Actual PostModelRequest hook]
    Q --> E[Authenticated END removes window]
    N --> V[Correlate hook, controller and kernel records]
    E --> V
```

### 1. Isolate the launch and keep Codex unprivileged

`run_real_demo.py` requires a root runner and an explicit nonzero `--uid`. Root is used to load/attach BPF, inspect identities and manage the bounded processes. Each Codex child and both ordinary CPU workers are launched with the selected UID/GID and no supplementary groups. The wrapper refuses UID or EUID zero. `tasks.jsonl` records these identities and sampled thread policies, which the verifier checks independently of launch intent.

The wrapper pins itself to the selected CPU and opts into `SCHED_EXT` (policy 7), inherited across `exec`. It prints its PID/start ticks, then waits for one startup byte. The root parent registers this direct child before releasing it; `exec` retains its identity. This gate exists **only before Codex starts**. There is no synthetic producer, pipe release or readiness handshake inserted into the real model-request/response path.

The runner creates a fresh temporary project, passes a fixed public one-sentence programming task, and enables only the reviewed inline `PreModelRequest`/`PostModelRequest` commands. Relevant CLI options are `--no-daemon`, `-a never`, `exec --ignore-user-config --ephemeral --skip-git-repo-check --sandbox read-only --json`, plus `--enable hooks`. No project code or private prompt is supplied. Correct user `HOME` preserves existing authentication access; the runner does not edit credentials or global configuration.

`--dangerously-bypass-hook-trust` is used for this one invocation after reviewing the exact inline command (`python3 scripts/codex_hook_probe.py` with the evidence path and runtime socket). The documented option supports externally vetted automation without persisting new hook trust. `--ignore-user-config`, an empty temporary project and inline configuration limit this run's configuration; this is not a change to global trust settings. [Hook configuration and trust](https://learn.chatgpt.com/docs/hooks)

### 2. Map actual hook events to the Linux target

`codex_hook_probe.py` consumes bounded hook JSON and accepts only `PreModelRequest` and `PostModelRequest`. It records monotonic entry/parse/write times, its own PID/PPID/UID, safe model/session/turn/agent identifiers, payload field names and the outcome enum. It walks at most 16 `/proc` ancestors, recording PID, parent PID, UID, executable basename and process start ticks. It never treats the hook helper's PID as the agent PID.

The wrapper sets `CSE506_EXPECTED_TGID` before `exec`. The probe requires that target to be a same-UID ancestor whose executable basename is `codex`; the nearest Codex ancestor is also logged for diagnosis. The trusted controller independently validates the ancestry and registered process lifetime. The environment value alone grants no authority.

A `request_key` is SHA-256 over canonical JSON `[session_id, turn_id, agent_id-or-null]`. It joins the logical context without exposing raw payload text. It is not a globally unique request-attempt identifier: retries can share it. A fresh controller `window_id` distinguishes each accepted BEGIN/END attempt; a second overlapping window for one TGID is rejected rather than guessed. Multiple concurrent requests within one Codex process and subagent execution are not claimed as supported by this demonstration.

The helper sends `BEGIN <target_tgid> <request_key> <hook_entry_ns>` or `END ...` to the runtime Unix datagram socket and waits at most one second for an ACK. Each configured hook has a three-second command timeout. The ACK supplies `window_id`, `published_ns` and `committed_ns`; the helper also records send and receive times. This synchronous instrumentation adds work and can itself wake the runtime. It supplies observation boundaries, not an independent indication that remote inference completed.

### 3. Authenticate and publish bounded observation state

`scx_agent.c` opens a separate `--runtime-socket` with `SO_PASSCRED`, owned by the explicitly selected `--runtime-uid`; the original synthetic controller socket remains separate. `runtime_receive` uses kernel `SCM_CREDENTIALS`, validates the fixed command and bounded message fields, and maintains at most 16 watched targets.

- `WATCH <tgid>` requires a root sender, a target with the configured non-root UID and a direct parent relationship to that sender. The controller stores the target's `/proc/<pid>/stat` start ticks.
- `BEGIN` and `END` require that same target lifetime and a sender of the configured UID whose parent chain reaches the target without crossing UIDs. A hook cannot register an arbitrary process or act on another watched target merely by naming its PID.
- `BEGIN` rejects overlap, assigns a new window ID and publishes a `runtime_window` keyed by TGID. `END` requires the active request key and removes that map entry.

The 40-byte window stores target start ticks, window ID, `published_ns`, deadline and an atomic observed count. Publication time is sampled immediately before `bpf_map_update_elem`; commit time immediately afterward. The deadline is 120 seconds after publication. The controller's `runtime_marker` records these values, sender identity and `boosted:false`. Its ACK establishes successful publication for the helper; it does not establish response readiness.

Map visibility starts somewhere within the publication/commit interval. A wake need not wait for userspace to sample the commit timestamp. Similarly, END deletion can overlap an in-flight kernel map reader, and task storage can emit its running record later. The verifier therefore requires `BEGIN.published_ns <= waking_ns < BEGIN.published_ns + 120 seconds` and `waking_ns <= enqueue <= running`, without inventing a strict END timestamp cutoff. It reports observations before BEGIN commit and after END commit separately. All five such interval/in-flight counts are zero in the captured run.

This is a trusted single-user experimental protocol. Same-UID descendants are authorized hook senders, not independently attested Codex binaries. The logs support checking this actual run; an offline verifier cannot authenticate invented input logs. PID/start-time checks reduce lifetime confusion but are not a general hostile-process security boundary.

### 4. Observe wakes and the next execution of each actual thread

When runtime instrumentation is enabled, the loader explicitly attaches `runtime_waking` at `tp_btf/sched_waking` before the scheduler. The synthetic-only runner does not load this optional tracepoint program. `runtime_identity_matches` checks the TGID's group-leader `start_boottime`, converted to the host clock-tick scale, and the bounded window lifetime.

`runtime_waking(p)` saves a waking timestamp and `bpf_get_current_pid_tgid()` in task storage associated with **target task `p`**. The latter pair is the current kernel execution context. In interrupt/softirq paths it can name the interrupted process; a helper PID match is a context observation, not proof of causal ownership of a network packet.

`agent_enqueue` invokes `observe_runtime_enqueue` only for an active matching window and a real `SCX_ENQ_WAKEUP`. It allocates a global pair sequence, copies TGID/TID, window, waking context and enqueue flags into target task storage, and emits an enqueue timestamp. Slice-expiration requeues do not create runtime wake pairs. The per-window atomic cap accepts at most **512 wake pairs** (up to 1,024 enqueue/running records), shared across the TGID's threads.

`agent_running` calls `observe_runtime_running`; a pending task record produces exactly one next-running record and is cleared. The running record stays associated with that TID even if userspace has already removed the observation window. It is the next observed `running` callback after the recorded wake enqueue, not the first execution that semantically handles a complete response. Task storage disappears when its task exits.

The separate 64-byte runtime trace contains `window_id`, `seq`, `ts_ns`, `waking_ns`, target TGID/TID, waker-context TGID/TID and enqueue flags. The loader renders `boosted:false`. Ring-buffer/task-storage failures, missing waking context or overwritten pending attribution increment `runtime_trace_dropped`; exhausted budgets increment `runtime_budget_exhausted`. Both must be zero for complete verification. A window is bounded even if a post hook never arrives, but such an unclosed window fails the real verifier.

### 5. Retain the working scheduling mechanism

The real runner passes `--no-boost`; runtime windows never populate the synthetic `signals` map. All its EXT tasks use normal DSQ 0 and the existing 2 ms slice. Two non-agent EXT workers contend on the same CPU, and verification requires their measured CPU time and completed loop work. `SCX_OPS_SWITCH_PARTIAL` keeps other host processes in their existing scheduling classes. Fair-class host activity can still influence the experiment. [Linux sched_ext participation rules](https://docs.kernel.org/7.0/scheduler/sched-ext.html)

The preserved synthetic protocol demonstrates actual priority admission when the relevant wake is known: a separate producer confirms the receiver asleep in its private pipe read, publishes `REQUEST_READY` or `RESPONSE_READY`, receives the controller ACK, then releases that exact receiver. Registration binds producer and target lifetimes. A grant has one atomic first-wakeup credit, a 50 ms lease and a 100 ms per-identity cooldown. Coarse `LOCAL`, `RETURN` and `WAIT` commands remain rejected.

`classify_event` observes only the first matching wake across the TGID. An enabled, unexpired credit admits the task to preferred DSQ 1; disabled/expired events use normal DSQ 0 and still produce evidence. Both queues use the same slice. `agent_dispatch` requests an eligible normal turn after each preferred move on that CPU, using per-CPU `normal_due`. This is bounded queue preference, not exact CPU-share fairness or a wall-clock latency guarantee. `agent_select_cpu` avoids direct insertion that would bypass enqueue classification.

The synthetic `pending_runs` task storage and trace ring retain event attribution through the next running callback. Required order is `evidence <= blocked observation <= publication <= commit <= release-write start <= enqueue <= running`. Enqueue can occur before the producer's write returns. This controlled proof and the earlier callback screenshot remain intact. The [previous full walkthrough](https://github.com/BeenoSun/CSE506-OS-project/blob/a8459dc1c0a9206f6d8fac8103098a35755aee6a/docs/IMPLEMENTATION_DETAILS.md) explains the synthetic protocol in greater depth.

## Reading one real execution trace

A complete real attempt is represented by the following join; these names refer to actual evidence fields rather than fabricated timings:

| Record | Join and timing evidence | What it establishes |
| --- | --- | --- |
| `tasks.jsonl`: `task_start` / `process_snapshot` | Target PID, start ticks, non-root UID, thread TIDs and policy 7 | The launched Codex process and sampled threads participate in EXT |
| `scheduler.jsonl`: `runtime_marker`, `WATCH` | Same target/start ticks, root direct-child registration | Controller's target lifetime |
| `hooks.jsonl`: `PreModelRequest` and bridge | Actual helper ancestry, logical hash, BEGIN window ID; entry/parse/send/ACK/write times | Supported runtime hook mapped to registered TGID |
| `scheduler.jsonl`: BEGIN | Hook PID/key/window agree; publication is the wake's lower time bound | The observation state was present for the paired wake; the example below also occurs after commit |
| `scheduler.jsonl`: enqueue/running | Same window, sequence, TGID/TID, wake context and flags; `waking_ns <= enqueue.ts_ns <= running.ts_ns` | One actual thread wake and its next execution |
| `hooks.jsonl`: `PostModelRequest`; controller END | Matching request key/window and outcome, END after BEGIN | The request-attempt observation window closes |

The captured [hook log](evidence/real-round/hooks.jsonl) identifies Codex TGID **35345**, start ticks **6164930**, and same-UID pre/post helpers **35549 / 35550**. Window **1**, sequence **1**, records target TID **35347** in the [scheduler log](evidence/real-round/scheduler.jsonl):

| Recorded event | Monotonic nanoseconds |
| --- | ---: |
| Pre-hook entry | 12693680229621 |
| Controller BEGIN publication | 12693722606467 |
| Controller BEGIN commit | 12693722612829 |
| Target `sched_waking` | 12693747670304 |
| Target wake enqueue | 12693747675765 |
| That TID's next running callback | 12693753004355 |
| Runner receives `agent_message` item metadata | 12695869127268 |
| Post-hook entry | 12695968386243 |
| Controller END commit | 12696004652771 |

The first wake's recorded current context is PID/TID **35549**, matching the pre-hook helper. This is evidence of helper-associated execution context, not a claim about packet causality. All 189 enqueue records and 188 of their running records precede post-hook entry. The runner also received the completed `agent_message` item's metadata before post-hook entry; it discarded the message text. These observations establish earlier runtime execution and the post hook's lateness, but do not label any pair as the response-completion wake. The CLI also emitted two nonfatal `error` item metadata records before its successful turn; their raw contents were intentionally not retained.

The [verification result](evidence/real-round/verification.json) contains each window's first pair and the counts above. It additionally counts enqueues before the pre-hook finishes writing its log (zero in this run) and waker-context matches to the pre-hook ancestry (one). Both ordinary workers progressed; no real priority grants, trace drops or budget exhaustion occurred. The result supports authentic instrumented observation, not an uninstrumented latency comparison or real-agent speedup.

These checks deliberately separate **kernel order** from log delivery order. They require matching identities and timestamps across logs, never just adjacent stdout lines. Hook entry is already execution of a helper after the runtime triggered it. Post-hook time therefore cannot retrospectively grant preference to a preceding response-processing dispatch. A successful report always sets `real_response_wakeup_identified:false`, `real_boosts_applied:false` and `speedup_claim:false`.

## Reproduction, evidence and verification

Build and run the meaningful offline checks on this Linux host:

```sh
make
make test
python3 scripts/preflight.py
```

Use a **new** output directory for each bounded real run. This example uses the host's selected non-root UID and installed Codex path; root is only the runner/loader identity:

```sh
sudo python3 scripts/run_real_demo.py \
  --output docs/evidence/real-round --uid 1000 \
  --codex /home/sun/.local/bin/codex
python3 scripts/verify_real_demo.py \
  --scheduler docs/evidence/real-round/scheduler.jsonl \
  --hooks docs/evidence/real-round/hooks.jsonl \
  --tasks docs/evidence/real-round/tasks.jsonl \
  > docs/evidence/real-round/verification.json
```

The default is one public task; `--tasks 2` permits at most two. Each task is limited to 60 seconds, overall task work to 100 seconds, the loader to 120 seconds and the background workers to 90 seconds. The runner refuses to replace an active scheduler, verifies `root/ops=agent_demo`, cleans up its own process groups and helpers, and requires sched_ext disabled afterward. The loader closes sockets, destroys tracepoint/struct-ops links, drains traces and reads final counters; no maps or links are pinned. The scheduler's five-second runnable-stall watchdog is separate from these experiment deadlines.

The real verifier requires completed real Codex turns, actual paired model hooks, consistent target lifetimes and ancestry, non-overlapping closed windows, complete wake/running pairs, nonzero ordinary-worker progress, no preference admission and zero trace loss/budget exhaustion. It fails on incomplete or mismatched evidence rather than treating a partly observed request as complete. Unit tests exercise invalid evidence and bridge behavior; only actual kernel logs establish successful attachment and execution.

`run.json` records configuration and scheduler states. `environment.json` records preflight information. `source-sha256.json` binds source/scripts/tests and the loader binary to the run. `tasks.jsonl` retains allowlisted event/item types, hashed thread IDs, timing, return codes and coarse stderr classes; raw Codex stdout/stderr are consumed in memory. The hook log uses an owned regular file opened with `O_NOFOLLOW`, mode 0600, and saves only permitted metadata. No raw API response, prompt payload, transcript, credential, environment dump or Codex/hook process command line is written into evidence. Scheduler stderr is local loader diagnostic output.

The synthetic fallback remains independently reproducible:

```sh
sudo python3 scripts/run_demo.py --output docs/evidence/real-fallback
```

Existing directories must be preserved; use a fresh suffix when repeating either command. Earlier evidence and screenshots remain under `docs/evidence/current-round/`, `docs/evidence/refinement-round/`, `callback-proof.png` and `refinement-proof.png`. [PROGRESS.md](PROGRESS.md) records which tests actually ran, their commands, result files and limitations.

The Makefile derives `vmlinux.h` from host BTF, compiles BPF with `-mcpu=v3`, generates the skeleton and links against libbpf, libelf and zlib. This source uses the Linux 7.0 one-argument `scx_bpf_dsq_move_to_local` ABI. Its base struct-ops/custom-DSQ structure follows the [Linux v7.0 example](https://raw.githubusercontent.com/torvalds/linux/v7.0/tools/sched_ext/scx_simple.bpf.c). Rebuild and revalidate after kernel changes; sched_ext is not a stable ABI. Use host PID/time namespaces: start-time conversion, credentials and monotonic ordering have not been validated across containers or shifted time namespaces.

## Remaining limits

The integration implements authentic runtime observation, not a verified real response-readiness scheduler. Async runtime threads, streamed responses, concurrent requests, helper continuations and unrelated wakes remain distinct phenomena. It does not measure an uninstrumented baseline, identify the first semantically useful response dispatch, estimate remaining local runtime, or demonstrate real-agent speedup. Hook overhead affects the observed wake population. Thread sampling is a bounded inventory, not proof that every transient helper/thread was sampled.

The preserved synthetic preference mechanism remains the reportable proof that a correctly identified pre-wakeup event can change queue admission and allow ordinary work to progress. Real preference should be added only after a runtime-supported readiness signal identifies the intended task early enough, with its own recorded publication-to-dispatch proof. No broader benchmark, subagent scheduler or production multi-user service is claimed in this round.
