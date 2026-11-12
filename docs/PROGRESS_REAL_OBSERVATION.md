# Real Codex runtime integration — 2026-11-11

**Implemented and verified on Linux `7.0.0-43-generic`: genuine Codex hooks now
reach the userspace/BPF observer, with a verified process identity and actual
per-thread wake/enqueue/running traces.** One bounded real task completed as UID
1000. Its request window contained 189 complete wake/running pairs across 11
threads, with zero dropped traces. Both ordinary CPU workers progressed. The
host was left with sched_ext disabled.

This implements the feasible observation path requested by plan revision
[`f88b7b6`](https://github.com/BeenoSun/CSE506-OS-project/commit/f88b7b6).
**Real response-ready scheduling remains unresolved:** neither hook establishes
which asynchronous thread can consume a usable model response before dispatch.
No real-runtime boost or performance improvement is claimed. The separately
verified synthetic scheduling demonstration remains available for the report.

The [technical walkthrough](https://github.com/BeenoSun/CSE506-OS-project/blob/8fcd9f6bd950b11202d4e984e3ae66179e88e5a8/docs/IMPLEMENTATION_DETAILS.md) explains the code and a
concrete execution trace. The [refinement report](PROGRESS_REFINEMENT.md),
[initial report](PROGRESS_INITIAL.md), previous logs and both verified callback
screenshots are preserved.

## Approach selected

We considered documented Codex hooks, app-server lifecycle events, and lower-level
network/runtime interception. Hooks were the smallest supported way to obtain
real request boundaries without modifying Codex or decoding private traffic.
Generic network readiness does not identify a completed streamed response or its
continuation thread; the inspected lifecycle interface did not supply that Linux
identity either. Interception would require substantially more instrumentation
without resolving those semantics by itself.

The implementation therefore measures real boundaries before granting preference.
`PreModelRequest` opens an observation window; `PostModelRequest` closes it.
A SHA-256 key links session/turn/optional agent identity to a sequential window ID.
These hooks have no individual attempt ID: sequential attempts receive separate
window IDs, while overlapping windows in one process are rejected. Hook helpers
are distinct from the Codex target. The root runner registers its unprivileged
child before exec; the controller checks target lifetime and same-UID helper
ancestry using kernel socket credentials. BPF tracks actual target TIDs.

For **B**, this is a genuine observation pipeline but no proven response-specific
pre-wakeup signal. For **A**, `PreModelRequest` reports a boundary local work
already reached; it does not selectively identify earlier unfinished work that
deserves preference. Coarse `LOCAL` remains rejected.

## Commands and test evidence

Earlier build dependencies were reused. No global Codex installation, credential
or authentication configuration was changed. Current official
[Codex hook documentation](https://learn.chatgpt.com/docs/hooks) and the locally
generated CLI schema were checked. CLI 0.167.1 supplied genuine request hooks;
the observed model field was `gpt-6.1-sol`.

```sh
cd /home/sun/Documents/osproject/CSE506-OS-project
make clean > docs/evidence/real-build.log 2>&1
make -j2 >> docs/evidence/real-build.log 2>&1
make test > docs/evidence/real-unit-tests.log 2>&1
python3 -m py_compile scripts/*.py
```

The [build log](evidence/real-build.log) records successful BPF/userspace compilation
with warnings treated as errors. The [test log](evidence/real-unit-tests.log)
records **42 passing tests**, with the Unix socket test executed on the host.
Coverage includes hook filtering and target selection, evidence identity/order,
loss/budget failures, publication/deletion races, and synthetic verification.

The exact real-task invocation used desktop authentication:

```sh
pkexec /usr/bin/python3 \
  /home/sun/Documents/osproject/CSE506-OS-project/scripts/run_real_demo.py \
  --output /home/sun/Documents/osproject/CSE506-OS-project/docs/evidence/real-round \
  --uid 1000 --codex /home/sun/.local/bin/codex --tasks 1

python3 scripts/verify_real_demo.py \
  --scheduler docs/evidence/real-round/scheduler.jsonl \
  --hooks docs/evidence/real-round/hooks.jsonl \
  --tasks docs/evidence/real-round/tasks.jsonl \
  > docs/evidence/real-round/verification.json
```

Only one real Codex task was launched this round. It asked a fixed public Python
operator question, with no tools requested, and finished in about 10.78 seconds.
It used a temporary project, read-only sandbox, ignored user configuration, and
ephemeral mode. Reviewed inline hooks used the documented one-invocation
hook-trust override. Task timeout was 60 seconds, runner deadline 100 seconds and
loader maximum lifetime 120 seconds. A startup pipe allowed registration before
exec; no synthetic gate or producer was inserted in the model request path.

The agent, hooks and two competing workers ran as UID/EUID 1000, with `SCHED_EXT`
policy 7 on CPU 0. Only the runner/loader were root. Evidence retains sanitized
event types, allowlisted hook identifiers, process/thread metadata, timestamps
and counters. Raw model/CLI output, private prompts, transcript paths, errors
and credentials were not retained. Two initial `item.completed` events had
`item_type=error`; their messages were deliberately discarded. The later model
outcome and turn completed with exit 0; this is not an error-free CLI claim.

## Actual live result

| Observation | Real task |
| --- | ---: |
| Target TGID / process start ticks | 35345 / 6164930 |
| Pre / Post hook helper PIDs | 35549 / 35550 |
| Completed real tasks / request windows | 1 / 1 |
| Matched wake/enqueue/running pairs | 189 |
| Distinct target TIDs in those pairs | 11 |
| Custom BPF enqueue / dispatch / running calls | 5,993 / 29,293 / 6,281 |
| Runtime trace drops / exhausted window budget | 0 / 0 |
| Real preferred admissions / dispatches | 0 / 0 |
| Enqueues / running callbacks before Post hook entry | 189 / 188 |
| Pre helper PID matches in recorded waker context | 1 |
| Ordinary worker CPU time | 4,939 ms / 5,078 ms |

`init=1`, `exit=1`, `normal_enqueue=normal_dispatch=5993`. Pinned workers produced
`select_cpu=0`; positive enqueue/dispatch/running counters prove those callbacks.
[Strict verification](evidence/real-round/verification.json) reports `ok: true`,
`observation_complete: true`, and explicitly false values for
`real_response_wakeup_identified`, `real_boosts_applied` and `speedup_claim`.

One observed chain, in host `CLOCK_MONOTONIC` nanoseconds:

| Point | Timestamp |
| --- | ---: |
| PreModelRequest helper entry | 12,693,680,229,621 |
| Before BEGIN map publication | 12,693,722,606,467 |
| BEGIN map update returned | 12,693,722,612,829 |
| First observed target waking, TID 35347 | 12,693,747,670,304 |
| First observed target enqueue | 12,693,747,675,765 |
| Next running callback for that TID | 12,693,753,004,355 |
| PostModelRequest helper entry | 12,695,968,386,243 |
| END map deletion returned | 12,696,004,652,771 |

The first pair's kernel waker PID/TID was 35549, matching the Pre hook helper.
That is execution-context evidence, not proof of network or semantic causation.
The synchronous hook can itself introduce wakeups. Generic first-wake boosting
therefore has no demonstrated connection to response readiness. Sanitized
`agent_message` metadata reached the runner 99.259 ms before Post hook entry,
showing that the hook followed some local output processing in this run.

Publication occurs within the controller's before/after timestamp interval.
The verifier permits observations during that interval and in-flight observations
after deletion, with explicit counters; all those counters were zero in this
run. It checks every pair's identity and ordering, not just the example above.

## Synthetic fallback, cleanup and limits

The current BPF/loader also passed both synthetic modes again:

```sh
pkexec /usr/bin/python3 \
  /home/sun/Documents/osproject/CSE506-OS-project/scripts/run_demo.py \
  --seconds 2 \
  --output /home/sun/Documents/osproject/CSE506-OS-project/docs/evidence/real-fallback
```

Each trial verified 28 events, evenly divided between `REQUEST_READY` and
`RESPONSE_READY`. Enabled mode granted 14 preferred admissions per phase and
28 preferred dispatches; disabled mode granted zero. All unrelated workers
progressed. Both trials had zero identity mismatches and trace drops, and no
runtime observer events. See the [overall result](evidence/real-fallback/result.json)
and [enabled verification](evidence/real-fallback/enabled.verification.json).

A separate one-second loader smoke test also attached `tp_btf/sched_waking`.
The real trial supplies retained proof with actual targets. Its
[run metadata](evidence/real-round/run.json) shows `agent_demo`, `switch_all=0`
while active and `state=disabled` afterward. The loader returned 0 with exit
reason `unregistered from user space`; task groups and temporary directories
were cleaned up. No BPF maps or links were pinned.

- [Hook metadata](evidence/real-round/hooks.jsonl),
  [task/thread metadata](evidence/real-round/tasks.jsonl), and
  [kernel/controller log](evidence/real-round/scheduler.jsonl).
- [Source and executable hashes at capture](evidence/real-round/source-sha256.json).
  The verifier and its tests were subsequently tightened for publication/deletion
  races; runtime sources and the rebuilt executable still match.
  [Final validated source hashes](evidence/real-validation-source-sha256.json)
  record those two changes without rewriting the capture manifest.
- [Artifact checksums](evidence/real-SHA256SUMS).
- Preserved [original screenshot](evidence/callback-proof.png) and
  [refinement screenshot](evidence/refinement-proof.png).

The remaining blocker to real scheduling preference is semantic attribution:
identify a useful response/request continuation and its target thread early
enough to influence the intended dispatch. Streaming, unrelated wakes, hook
overhead and asynchronous threads prevent that conclusion from these hooks
alone. The observer supports 16 registered targets, 512 pairs per window, a
120-second lease and one active window per process. Its procfs ancestry checks
are not pidfd-atomic and are intended for this controlled trusted-UID experiment,
not a hostile multiuser service. The drop counter includes missing wake provenance
and pending-trace overwrite as well as ring-buffer loss. No full benchmark,
latency guarantee or coding-agent speedup is claimed.
