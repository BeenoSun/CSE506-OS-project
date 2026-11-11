# Signal and scheduling refinement — 2026-11-11

**Completed on Linux `7.0.0-43-generic`: both live trials passed.** Each trial
verified 76 producer publications before the corresponding target wakeup enqueue
and first running callback. The enabled trial produced 38 `REQUEST_READY` and
38 `RESPONSE_READY` preferred admissions; the disabled trial produced zero.
All unrelated CPU workers progressed. The host was left with sched_ext disabled.

This implements plan revision
[`17483b6`](https://github.com/BeenoSun/CSE506-OS-project/commit/17483b65dc1118881de9a303d141555a442a5c8f).
The [technical walkthrough for that round](https://github.com/BeenoSun/CSE506-OS-project/blob/a8459dc1c0a9206f6d8fac8103098a35755aee6a/docs/IMPLEMENTATION_DETAILS.md) explains the source and
control flow. The [initial-round report](PROGRESS_INITIAL.md), original raw logs
and original callback screenshot are preserved.

## What changed and why

**A — selective local evidence.** The controller rejects coarse `LOCAL` signals.
The synthetic workflow now reports that required tool results are ready; a
separate registered producer publishes `REQUEST_READY` for subsequent request
preparation. Generic local execution receives no preference. This selects a known
prerequisite boundary without predicting remaining tool time or future agent
actions. The target already ran to report completion; the synthetic gate affects
a later request-preparation dispatch, not the preceding computation.

**B — information before the target resumes.** The target no longer sends a
post-sleep `RETURN` or waits on a controller acknowledgement. Its producer checks
that it is sleeping in `read()` on its exact private pipe FD, publishes
`RESPONSE_READY`, waits for map-commit acknowledgement, and then releases the
pipe. BPF traces the first wakeup decision and first subsequent running callback.
Response readiness here is a synthetic timer completion, not LLM network traffic.

Preference applies only to the **first** matching `SCX_ENQ_WAKEUP`, with one credit,
a 50 ms eligibility deadline and 100 ms per-target cooldown. Slice requeues cannot
consume it. The two FIFO queues retain equal 2 ms slices and an eligible normal
turn after each preferred dispatch on a CPU.

`src/controller.c`/`.h` now hold the producer/target protocol. Registration requires
a direct-child target and kernel-supplied sender credentials; publication checks
both process lifetimes and the parent relationship. `src/scx_agent.bpf.c` adds
first-wake classification, task-local first-running attribution and a ring-buffer
trace. The loader drains those traces and emits JSONL. The workload, evidence
verifier, tests and screenshot tool use the refined protocol.

## Runtime-interface investigation

Codex CLI **0.167.1** locally exposes `PreModelRequest` and `PostModelRequest` in
its generated experimental app-server schema. Current official documentation
confirms those hooks; it would be incorrect to claim only tool hooks exist.

Neither the documented inputs nor the inspected hook-start schema identified the
receiving Linux PID/TID. A post-request outcome callback has no demonstrated
pre-first-wakeup timing guarantee, and an asynchronous runtime's next wakeup need
not be a complete response. No live hooks were installed or API requests made.
The synthetic producer makes timing and target identity verifiable while those
real-runtime questions remain open. See the
[walkthrough's research section](https://github.com/BeenoSun/CSE506-OS-project/blob/a8459dc1c0a9206f6d8fac8103098a35755aee6a/docs/IMPLEMENTATION_DETAILS.md#what-the-accessible-codex-interface-establishes)
for commands and the official source.

## Exact build and validation commands

The existing system dependencies were reused. The
[host inventory](evidence/refinement-round/environment.json) reconfirms kernel
`7.0.0-43-generic`, 12 CPUs, BTF, sched_ext/BPF configuration, initial host PID/time
namespaces, Clang 21.1.8, libbpf 1.6.3 and bpftool v7.7.0.

```sh
cd /home/sun/Documents/osproject/CSE506-OS-project
make clean > docs/evidence/refinement-build.log 2>&1
make -j2 >> docs/evidence/refinement-build.log 2>&1
make test > docs/evidence/refinement-unit-tests.log 2>&1
python3 -m py_compile scripts/*.py
```

The [build log](evidence/refinement-build.log) records successful BPF and userspace
compilation with warnings treated as errors. The
[unit-test log](evidence/refinement-unit-tests.log) records **20 passing tests**,
including rejection of late signals, wrong target/producer identities, missing or
duplicated first-wake traces, non-wakeup decisions, trace loss, enabled/disabled
policy mismatches and stalled unrelated work. They validate evidence checks;
they do not replace the live kernel run.

The exact privileged invocation used desktop authentication:

```sh
pkexec /usr/bin/python3 \
  /home/sun/Documents/osproject/CSE506-OS-project/scripts/run_demo.py \
  --output /home/sun/Documents/osproject/CSE506-OS-project/docs/evidence/refinement-round
```

Equivalent terminal reproduction, with a new output directory:

```sh
sudo python3 scripts/run_demo.py --output docs/evidence/my-refinement-run
```

Each six-second trial used two independent synthetic agents and two unrelated
CPU-bound workers pinned to CPU 0. The loader had a 26-second maximum lifetime
and was stopped earlier after the workload finished. Expanded commands, UTC
times and sysfs states are in [disabled.run.json](evidence/refinement-round/disabled.run.json)
and [enabled.run.json](evidence/refinement-round/enabled.run.json).

```sh
python3 scripts/capture_evidence.py docs/evidence/refinement-round \
  --output docs/evidence/refinement-proof.png
```

The [refreshed screenshot](evidence/refinement-proof.png) captures an actual
GTK/Xwayland window displaying verified recorded kernel counters and timing
chains. The original [callback screenshot](evidence/callback-proof.png) is retained
for the November 13 report.

![Refined scheduler callback and timing evidence](evidence/refinement-proof.png)

## Observed live results

| Observation | Preference disabled | Preference enabled |
| --- | ---: | ---: |
| Fully verified readiness events | 76 | 76 |
| REQUEST_READY / RESPONSE_READY events | 38 / 38 | 38 / 38 |
| Custom BPF enqueue calls | 2,090 | 2,084 |
| Custom BPF dispatch calls | 16,261 | 15,025 |
| Custom BPF running calls | 2,137 | 2,118 |
| Preferred REQUEST_READY admissions | 0 | 38 |
| Preferred RESPONSE_READY admissions | 0 | 38 |
| Preferred queue dispatches | 0 | 76 |
| Normal queue dispatches | 2,090 | 2,008 |
| Normal turns after preference | 0 | 76 |
| Non-wakeup requeues denied eligibility | 187 | 186 |
| Later wakeups denied reuse | 38 | 38 |
| Expired first wakes | 0 | 0 |
| Identity mismatches / trace drops | 0 / 0 | 0 / 0 |
| Agent rounds per agent | 19 / 19 | 19 / 19 |
| Background CPU time per worker, approximately | 2,625 ms / 2,625 ms | 2,625 ms / 2,625 ms |

Each trial also recorded `init=1`, `exit=1`; `select_cpu=0` for the pinned workload
does not prove that callback executed. The positive enqueue/dispatch/running
counters preserve the required custom callback demonstration. Each agent's
`LOCAL` and old `RETURN` commands were rejected before an unmarked ordinary gate
release. Neither background worker had a registration or sent readiness events.

The [disabled verification](evidence/refinement-round/disabled.verification.json),
[enabled verification](evidence/refinement-round/enabled.verification.json) and
[overall result](evidence/refinement-round/result.json) all report success. Each
publication has exactly one enqueue/running pair with the correct target TGID/TID,
phase, wakeup flag, decision and ordering. Each trial has 152 matched trace records
for 76 events, with no dropped records or process-identity mismatches.

### Concrete timing examples from the enabled run

Both examples identify target **PID/TID 31035**, distinct from the producer and
controller. Times below are host `CLOCK_MONOTONIC` nanoseconds, not wall time.

| Point | REQUEST_READY, event 1 | RESPONSE_READY, event 3 |
| --- | ---: | ---: |
| Synthetic evidence observed | 9,391,090,929,348 | 9,391,231,497,151 |
| Target sleeping in gate FD 8 | 9,391,091,547,224 | 9,391,231,786,206 |
| Before map publication | 9,391,091,854,654 | 9,391,232,078,668 |
| Map update committed | 9,391,091,867,568 | 9,391,232,088,066 |
| Producer begins pipe write | 9,391,091,953,420 | 9,391,232,169,960 |
| BPF first wakeup enqueue | 9,391,091,968,950 | 9,391,232,180,710 |
| BPF first running callback | 9,391,092,181,451 | 9,391,233,010,055 |

For A, evidence is the target's `tool_results_ready` stage record; its subsequent
blocked gate precedes publication. For B, evidence is the producer's timer
completion after the target's `request_submitted` stage. Both wakeups enter the
preferred DSQ before first running. The disabled control verifies the same
ordering with normal queue decisions.

The verifier checks `committed <= wake_before <= enqueue <= running` and stage
provenance for **every** event, not just these examples. Enqueue may occur inside
the write syscall, so its return timestamp is not required to precede enqueue.
These intervals establish ordering, not a latency improvement or speedup.

## Evidence, cleanup and remaining limits

- [Enabled scheduler/trace log](evidence/refinement-round/enabled.scheduler.jsonl)
  and [enabled workload log](evidence/refinement-round/enabled.workload.jsonl).
- [Disabled scheduler/trace log](evidence/refinement-round/disabled.scheduler.jsonl)
  and [disabled workload log](evidence/refinement-round/disabled.workload.jsonl).
- [Tested source, scripts, tests, Makefile and executable hashes](evidence/refinement-round/source-sha256.json).
- [Refinement artifact checksums](evidence/refinement-SHA256SUMS).

Both loaders returned 0 with exit reason `unregistered from user space`. Sysfs
showed `agent_demo`, `state=enabled`, `switch_all=0` during each trial, then
`state=disabled` after teardown. The enable sequence advanced 2→3→4. No maps or
links were pinned. Original-round logs and their checksum file remain unchanged;
reproduce that older protocol from commit `9072f9b`.

There are no blockers to this round's implemented synthetic demonstration.
Authentic coding-agent integration remains unverified. The private pipe gate is
an explicit experimental device; a real integration needs a naturally useful
equivalent boundary. The policy does not identify which socket or response caused
a generic wake, resolve streaming completion, select the correct thread in an
asynchronous runtime, or estimate remaining local work. Unexpected wakeups may
consume an event in a general runtime; the controlled trial has one thread and a
known writer and verifies the actual event order.

The admission budget, expiry and queue alternation bound preference but do not
guarantee exact CPU shares or wall-clock latency. Expiry does not retract an
already queued task. PID reuse, multithreaded races, registry exhaustion and
long-duration behavior need separate testing before broader use. No EEVDF
baseline, broad benchmark or real-agent performance improvement is claimed.
