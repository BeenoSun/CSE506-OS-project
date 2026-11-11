# Archived initial implementation round — 2026-11-11

**Status: implemented, built, loaded and verified on the dedicated Linux host.**
The custom `agent_demo` sched_ext scheduler executed its own BPF callbacks. Both
the preference-disabled control and preference-enabled contention demonstration
passed the evidence verifier. The host was left with sched_ext **disabled**.

The source-level architecture, algorithm, walkthrough and trade-offs are in
[the original walkthrough at commit 9072f9b](https://github.com/BeenoSun/CSE506-OS-project/blob/9072f9ba37a507b568eb5e66b538d8c470e2280b/docs/IMPLEMENTATION_DETAILS.md).

## Design selected

The practical first implementation uses explicit synthetic runtime events,
credential-based TGID association and two kernel FIFO dispatch queues. LOCAL and
RETURN events can each reserve one preferred 2 ms slice, with a 50 ms enqueue
eligibility window and 100 ms controller cooldown. A CPU tries ordinary work
after each preferred dispatch. Both the agents and unrelated contention workers
opt into `SCHED_EXT`; other host processes remain on the ordinary scheduler.

This demonstrates an agent-specific scheduling decision without assuming a
tool's remaining execution time or inferring API boundaries from tool hooks.
It does not establish that either hypothesized transition is a bottleneck.

## Implemented files

| File | Responsibility |
| --- | --- |
| `src/scx_agent.bpf.c` | BPF callbacks, signal admission, two DSQs, bounded preference, counters |
| `src/agent_shared.h` | Signal ABI, phases, slice and statistics definitions |
| `src/scx_agent.c` | libbpf loader, authenticated local events, cooldown, expiry, logging and teardown |
| `Makefile` | Host-BTF header, BPF compilation, skeleton, userspace build, unit tests |
| `scripts/preflight.py` | Read-only kernel/tool/namespace inventory |
| `scripts/workload.py` | Independent synthetic agents and unrelated CPU-bound controls |
| `scripts/run_demo.py` | Bounded two-mode integration run, cleanup, log capture and verification |
| `scripts/verify_demo.py` | Rejects incomplete, inconsistent or unsuccessful demonstration logs |
| `scripts/capture_evidence.py` | Captures an actual GTK window displaying verified recorded evidence |
| `tests/test_verification.py` | 16 positive/negative evidence-verifier tests |

## Environment and build

The authoritative [host inventory](evidence/current-round/environment.json)
records Ubuntu's `7.0.0-43-generic` x86_64 kernel, 12 logical CPUs, available BTF,
and `CONFIG_SCHED_CLASS_EXT=y`, `CONFIG_BPF_SYSCALL=y`,
`CONFIG_DEBUG_INFO_BTF=y`, `CONFIG_BPF_JIT=y`. Before the first trial,
`state=disabled` and `enable_seq=0`. Host PID/time namespaces and zero time
offsets were recorded. Clang was 21.1.8; linked libbpf was 1.6.3. The existing
bpftool was v7.7.0 (its own linked libbpf reports v1.7).

Build dependencies were initially missing. A temporary extracted toolchain
provided an early compile check; the user then installed the system packages.
The final build and tested executable use the installed toolchain:

```sh
sudo apt-get update
sudo apt-get install -y build-essential clang llvm libbpf-dev libelf-dev zlib1g-dev pkg-config
cd /home/sun/Documents/osproject/CSE506-OS-project
make clean > docs/evidence/build.log 2>&1
make -j2 >> docs/evidence/build.log 2>&1
make test > docs/evidence/unit-tests.log 2>&1
python3 -m py_compile scripts/*.py
```

[Build log](evidence/build.log): BPF object, generated skeleton and C loader built
successfully with warnings treated as errors. Generated Ubuntu BTF declarations
need a narrowly scoped `-Wmissing-declarations` suppression around `vmlinux.h`.
[Unit-test log](evidence/unit-tests.log): **16 tests passed**. These tests exercise
the evidence verifier; they are not substitutes for loading BPF in the kernel.

## Exact live run and screenshot commands

The sandbox cannot load BPF and host sudo required interactive authentication.
The test was run through the local desktop administrator-authentication flow:

```sh
pkexec /usr/bin/python3 \
  /home/sun/Documents/osproject/CSE506-OS-project/scripts/run_demo.py \
  --output /home/sun/Documents/osproject/CSE506-OS-project/docs/evidence/current-round
```

For reproduction from a terminal, the equivalent command is:

```sh
sudo python3 scripts/run_demo.py --output docs/evidence/my-new-run
```

The output directory must be new. The runner executes two six-second workloads,
each under a loader with a 26-second maximum lifetime; normal completion sends
SIGINT sooner. Exact expanded loader/workload commands, UTC start times and
before/active/after sysfs observations are captured in
[disabled.run.json](evidence/current-round/disabled.run.json) and
[enabled.run.json](evidence/current-round/enabled.run.json).

After successful verification, as the desktop user:

```sh
python3 scripts/capture_evidence.py docs/evidence/current-round \
  --output docs/evidence/callback-proof.png
```

The [callback-proof screenshot](evidence/callback-proof.png) is an actual capture
of a GTK/Xwayland window displaying **recorded** kernel counters and workload
results, with UTC run times and log hashes. It is not a live terminal screenshot,
an AI-generated image, or evidence of a speedup. The underlying JSONL is retained
so the image can be checked against the observations.

![Custom BPF callback evidence](evidence/callback-proof.png)

## Observed results

All four workers contended on CPU 0 in each trial. The two agents alternated
10 ms CPU stages, explicit WAIT/RETURN signals and 120 ms synthetic sleeps.
Neither background worker sent agent events.

| Observation | Preference disabled | Preference enabled |
| --- | ---: | ---: |
| BPF `init` calls | 1 | 1 |
| BPF `enqueue` calls | 2,194 | 2,200 |
| BPF `dispatch` calls | 13,881 | 13,026 |
| BPF `running` calls | 2,227 | 2,235 |
| LOCAL preferred admissions | 0 | 36 |
| RETURN preferred admissions | 0 | 36 |
| Preferred DSQ dispatches | 0 | 72 |
| Normal DSQ dispatches | 2,194 | 2,128 |
| Normal turns after preference | 0 | 72 |
| Expired signal observations | 0 | 36 |
| Exhausted credit observations | 0 | 216 |
| Process identity mismatches | 0 | 0 |
| BPF `exit` calls | 1 | 1 |
| Background CPU time, worker 1 | 2,625.2 ms | 2,645.2 ms |
| Background CPU time, worker 2 | 2,635.2 ms | 2,635.0 ms |
| Agent completed rounds | 18 / 19 | 18 / 18 |

The pinned workload recorded `select_cpu=0`; it does **not** establish execution
of that callback. The kernel may skip CPU selection for a task restricted to one
CPU. The positive `enqueue`, `dispatch`, `running`, `init` and `exit` counters
provide the required proof of custom BPF callback execution. Dispatch attempts
can find no task eligible for a particular CPU, so their count is larger than
successful DSQ moves. `running` need not equal `enqueue` because the kernel can
resume a task without a fresh enqueue.

Each loader returned 0 and its exit reason was `unregistered from user space`.
During each trial, sysfs showed `state=enabled`, `root/ops=agent_demo`,
`switch_all=0`; after each, `state=disabled`. The enable sequence advanced 0→1→2.
The preference-disabled trial still executes the custom scheduler; it is a policy
ablation, **not** an EEVDF baseline.

The evidence verifier checks callback execution, event/PID association, exact
enqueue classification totals, preferred admissions no greater than accepted
events, both phase-specific preferences, ordinary-worker progress, successful
cleanup, and zero preference in the disabled control. The
[disabled verification](evidence/current-round/disabled.verification.json),
[enabled verification](evidence/current-round/enabled.verification.json) and
[overall result](evidence/current-round/result.json) report success.

Raw evidence:

- [Disabled scheduler log](evidence/current-round/disabled.scheduler.jsonl) and
  [disabled workload log](evidence/current-round/disabled.workload.jsonl).
- [Enabled scheduler log](evidence/current-round/enabled.scheduler.jsonl) and
  [enabled workload log](evidence/current-round/enabled.workload.jsonl).
- [Tested source/executable hashes](evidence/current-round/source-sha256.json).
- [Artifact checksums](evidence/SHA256SUMS).

## Limits and remaining research questions

There are no blockers to this round's build/load/demonstration deliverables.
The following are deliberate scope limits, not completed research findings:

- All agent phases are synthetic. There is no coding-agent or LLM API integration.
  The response signal is emitted after the worker has resumed and needs a socket
  acknowledgement; this run cannot measure true API-return wakeup latency.
- LOCAL means a known local-stage boundary, not that the next request is imminent
  or that remaining execution is short. Tool subprocesses require explicit
  association; ownership is not inferred through a process tree.
- Slice reservations are admission bounds, not precise CPU accounting or a hard
  wall-clock latency guarantee. Expiry/cancellation does not remove an already
  queued preferred task. Slices may end early or overrun until a scheduling tick.
- Fairness is an eligible normal-queue dispatch opportunity after a preferred
  dispatch on each CPU. This is not a guaranteed global CPU fraction. Partial
  mode leaves fair-class host work at higher class precedence than EXT workers.
- The test uses one contention CPU and single-threaded agents. Shared TGID credit
  uses an atomic CAS, but simultaneous multithread/multicore admission races,
  CPU hotplug and long-duration operation have not been stress-tested.
- The root-only socket and 1,024-entry registry suit a trusted bounded demo.
  Cooldown is per TGID identity, not an adversarial tenant resource quota.
- There is no claim of faster task completion, lower API-boundary latency or
  improvement over Linux EEVDF. A proper benchmark and authentic instrumentation
  are outside this implementation round.
