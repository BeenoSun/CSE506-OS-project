# Follow-up 06 — public Responses API acquisition

## Practical replay update

**One hosted recording and two fresh offline replays passed independent
acceptance.** Each run used native Codex 0.169.0 on the clarified public
intervals fixture. Both replays matched all five requests, 786 events, four
tool calls and the final files. They produced 69 and 63 TCP response-ready
wakes and four and three post-tool request-ready wakes. The p95 absolute
event flush errors were 0.146 ms and 0.376 ms. The replay wall times differed
by 0.144 s. All runs used the refined scheduler and detached cleanly.
[Hosted recording](evidence/followup06-update-recording.json) ·
[Repeatability](evidence/followup06-update-repeatability.json)

An offline check of an earlier hosted repair passed all five public tests
from the original and Follow-up 04 fixtures. The independent test caught
the repair merging two intervals separated by a one-unit gap. The final
fixture clarified that distinction in the public task and kept the independent
acceptance checks intact. The
account owner authorized one additional recording capped at eight requests.
It used five, priced at $0.0080058. Both offline replays used zero API credits.
Across all 17 paid requests the upper bound is $1.30231305, including four
requests without a terminal usage receipt. [Failure diagnosis](evidence/followup06-update-acceptance.json) ·
[Usage and reproduction](API_REPLAY_RESULTS.md)

All 570 tests passed on Linux. The rebuilt scheduler and the archived
Follow-up 04 verification report matched byte-for-byte. All 742 prior
evidence files retained their contents and modes. [Host tests](evidence/followup06-update-tests.log) ·
[Archive and build verification](evidence/followup06-update-integrity.json)

## Initial pilot

**The public API accepted the key on three requests. The pilot produced no
hosted tape or replay.** On the third request Codex received two lifecycle
events before the recorder stopped at output-message metadata it could not
interpret. All three runs ended before a local tool call or a final usage
receipt. The persistent budget ledger bounds their combined charge at
$0.955296. Actual usage and cost are unknown. Paid acquisition stopped at
this point. [First attempt](evidence/followup06-api-attempt-1.json) ·
[Second attempt](evidence/followup06-api-attempt-2.json) ·
[Third attempt](evidence/followup06-api-attempt-3.json)

In the offline control, native Codex ran the failing test, repaired the public
intervals fixture and passed held-out acceptance. A replay under the refined
scheduler matched three requests and 15 scripted frames, with 15 TCP
response-ready wakes and two post-tool request-ready wakes. The p95 frame
flush timing error was 0.184 ms. The scheduler detached after all three
paid runs and the kernel control. Hosted replay fidelity remains unmeasured.
[Kernel control](evidence/followup06-kernel-control.json) ·
[Client and tool control](evidence/followup06-native-control.json) ·
[Results and reproduction](API_REPLAY_RESULTS.md)

All 539 tests passed on the Linux host. A clean build reproduced the
published scheduler binary. The Follow-up 04 verifier reproduced its archived
report byte-for-byte, and all 734 earlier evidence files matched the plan
commit in content and mode. [Host tests](evidence/followup06-tests.log) ·
[Build and archive verification](evidence/followup06-integrity.json)

# Follow-up 05 — hosted Codex trace acquisition

**Six live attempts have produced no accepted hosted tape.** In the December 6 update, the corrected header handling allowed 58 frames to reach Codex. It executed one local shell command. The private exporter rejected the first exchange's provider moderation metadata, and the task failed acceptance. The single authorized attempt used one of 12 permitted hosted requests. The scheduler detached, and no replay started. [Update receipt](evidence/followup05-update.json) · [Blocker and next step](HOSTED_REPLAY_RESULTS.md)

The new private diagnostic records the failed eligibility check as a fixed code. The Linux suite passed all 447 tests. The archived Follow-up 04 verification also reproduced byte-for-byte during the update. [Host tests](evidence/followup05-update-tests.log) · [Diagnostic implementation](IMPLEMENTATION_DETAILS.md#follow-up-05--hosted-codex-acquisition)

Three of the preceding five attempts reached a real shell command. The fifth attempt used one of its 12 permitted requests. The fixed HTTPS endpoint returned HTTP 200, and the recorder rejected the fallback-model header before reading any SSE body data. It delivered zero frames, started no replay and detached sched_ext. Hosted replay fidelity and performance remain unmeasured. The 20 acquisition source hashes in that batch matched the per-trial manifest and commit `c5db6b0`. The live scheduler binary matched the archived Follow-up 04 build. [Outcome and reproduction](HOSTED_REPLAY_RESULTS.md) · [Fifth attempt](evidence/followup05-owner-capture.json) · [Acquisition source](https://github.com/BeenoSun/CSE506-OS-project/commit/c5db6b0)

The installed Codex CLI authenticated with the existing ChatGPT sign-in. We used a fresh public intervals fixture, a native Responses provider with streaming over HTTP, and an endpoint on a separate physical core. A named filesystem profile allowed shell commands to use only the operating-system runtime, executable and project files. Controlled probes confirmed the CLI could edit the fixture and could not read the synthetic account home. [Capture method and outcomes](HOSTED_REPLAY_RESULTS.md) · [Host preflight](evidence/followup05-preflight.json)

The initial verified TLS request received HTTP 200 and was rejected by the recorder's overly strict media-type check. The next run proved that a real model decision reached Codex and executed a shell command. Later attempts isolated a portable-export failure involving provider moderation metadata. Each unsuccessful attempt detached the scheduler and produced no tape. [Transport rejection](evidence/followup05-media-rejection.json) · [Post-delivery rejection](evidence/followup05-export-rejection.json) · [Frame counts](evidence/followup05-control-rejection.json) · [Private exporter diagnostic](evidence/followup05-private-rejection.json)

After the fifth capture, offline tests verified first-header selection, an empty fallback header, private-only recording of screened fallback model names, and rejection of unrepresentable values before a body read. All 445 host tests passed. A forced Linux rebuild reproduced the loader hash, and the previous Follow-up 04 verification report reproduced byte-for-byte. [Host tests](evidence/followup05-tests.log) · [Integrity checks](evidence/followup05-integrity.json) · [Transport correction](https://github.com/BeenoSun/CSE506-OS-project/commit/eba1375)

A separate scripted loopback control drove two fresh native Codex processes. Each executed one shell command and produced the expected bytes. The anonymous replay matched two requests, all 12 scripted frames and both fallback headers. It used no model inference or scheduler attachment. [Native control evidence](evidence/followup05-native-loopback.json)

# Follow-up 04 — real Codex record and replay

The live coding tasks in Follow-up 03 differed in the number and timing of model and tool calls. This round fixes the model stream while retaining normal local tool execution and kernel readiness signals. [Replay findings](REPLAY_RESULTS.md) · [Implementation](IMPLEMENTATION_DETAILS.md)

All six stages completed. The two recordings and six fresh replay sessions passed held-out acceptance, with both two-agent runs completing after the model engine exited. The four replay trials reconstructed 38 matching requests, 4,666 frames and 32 real tool calls, plus 4,057 TCP and 30 authenticated post-tool wakes. The two pair makespans differed by 0.202 seconds. sched_ext detached and both background workers progressed in every stage. [Raw trials](evidence/followup04) · [Independent verification](evidence/followup04-verification.json) · [Publication audit](evidence/followup04-integrity.json)

A full Linux rebuild produced loader SHA-256 `0e2960c6b7bc49ee80a3bd17fdc9eb439559a8ae8c23a8c3645b2f48d3a4673e`. All 356 repository tests passed with host Unix and loopback sockets. The historical audit found all 606 prior evidence files unchanged and reproduced the verifier outcomes for 37 archived trials. [Build](evidence/followup04-build.log) · [Host tests](evidence/followup04-tests.log) · [Historical audit](evidence/followup04-historical.json)

After the measured trials, a separate optional rerun of the legacy synthetic demo required fresh interactive host authentication and was skipped. Its historical verifier outputs were reproduced offline. The live synthetic-response control and all genuine-model trials reported here completed earlier.

The installed CLI reached both anonymous and authenticated loopback endpoints in a no-inference probe. Automatic approval review prevented sending the signed-in requests to the hosted provider. All model inference used in the local experiment runs on the host, with CPU 0 for the agent and workers, CPU 10 for the endpoint, and separate physical cores for inference. Its transient systemd acquisition service permits only loopback IP traffic. The six agent executions across four scripted-control replay trials validated the application and kernel measurement path before collecting genuine model results. [Control evidence](evidence/followup04-scripted-control.json) · [Host and model settings](evidence/followup04-local-model.json)

The first accepted recording repaired the intervals fixture in four Qwen3.5 requests and three shell executions. The first native replay reproduced all 565 frames and the accepted workspace. Changing the first request produced HTTP 409, with zero tape entries consumed. The earlier genuine model attempts below the acceptance threshold were discarded before replay. [Request divergence](evidence/followup04-divergence.json) · [Rejected repair](evidence/followup04-model-quality.json)

The original ledger attempt exceeded 480 seconds and failed its held-out tests. We verified the original manifest and all three accepted intervals stages before continuing with the revised public ledger test. The subsequent real ledger session completed 11 requests and ten commands and passed independent acceptance. The engine exited before either concurrent client issued its first request. An additional large-value check found a one-cent error in ledger beyond the held-out cases. [Ledger timeout](evidence/followup04-ledger-timeout.json) · [Engine exit](evidence/followup04-engine-stop.json) · [Precision check](evidence/followup04-ledger-precision.json)

# Follow-up 03 — transition-specific preference, 2026-12-05

Follow-up 02's fixed budget ran out before 186 later TCP signals in its final process-mode trial. The earlier off and process trials recorded a median of five wake enqueues between successive TCP signals. All 17 observed helper-to-request continuations finished within 298 ms. We chose four admissions per TCP signal and a one-second safety deadline for each transition before running the new comparison. [Historical measurements](evidence/followup03-design-baseline.json) · [Policy and results](PREFERENCE_REFINEMENT_RESULTS.md)

The first kernel load stopped before attachment or workload launch. The verifier could not bound the variable histogram index. The sampler now uses a constant overflow slot and masks an in-range index to six bits. The corrected binary loaded and detached in one-second checks of refined, process and off before the measured batch began. The implementation and final analysis passed 231 unprivileged host tests, including socket credential checks, deadline and boundary cases, and concurrent signal and admission accounting. [Verifier diagnostic](evidence/followup03-verifier-rejection.json) · [Implementation commit](https://github.com/BeenoSun/CSE506-OS-project/commit/9d2bd66b0773977395d56948ef1464b68d4b0d29) · [Host tests](evidence/followup03-tests.log)

We ran the full forward and reverse blocks on CPU 0 under Linux 7.0.0-43-generic with Codex CLI 0.169.0. All 12 unprivileged coding tasks passed independent acceptance. All 20,747 matched wake/run pairs and 2,533 preferred admissions reconciled, with zero lost trace events, accounting conflicts or unrelated admissions. The synthetic control and preference runs verified 28 signal-to-running chains each. The scheduler detached after every trial and ended disabled. A full rebuild produced the live loader SHA-256 `c904cbb0aa06284935e18110ebde3167a9107fb4fc5a8c39d33b3a7185a5810b`. [Full build](evidence/followup03-build.log) · [Batch manifest](evidence/followup03/batch.json) · [Independent integrity audit](evidence/followup03-integrity.json) · [Synthetic control](evidence/followup03/synthetic/disabled.verification.json) · [Synthetic preference](evidence/followup03/synthetic/enabled.verification.json)

Across both refined trials, 469 of 469 classified TCP wakes received preference. The previous process policy admitted 42 of 405. The refined median wait after the first TCP wake fell from 4.42 to 1.51 ms, while the preferred queue's maximum remained four. The refined pair finished 0.21 s sooner in the first block and 2.53 s later in the second. The two competing workers received 0.60 and 1.24 percentage points less CPU. The two blocks support improved streaming wake service with an unresolved end-to-end benefit. [Results and limits](PREFERENCE_REFINEMENT_RESULTS.md) · [Six-trial comparison](evidence/followup03-comparison.json)

The batch uses fresh agent processes for the intervals and ledger fixtures plus two ordinary workers per trial, with identical hooks, classifier and queue instrumentation. The source manifest includes the analysis and tests present during acquisition. The final offline analysis also counts matching TCP wakes lacking a live label and checks which queue actually served them. Reproduce the six trials and both synthetic controls with one privileged launch into a fresh directory.

```bash
make -B -j4
make test
trial=/tmp/cse506-refinement
sudo python3 scripts/run_preference_trials.py --comparison refinement --blocks 2 \
  --output "$trial" --uid "$(id -u)" --codex "$(command -v codex)"
python3 scripts/verify_process_preference.py "$trial/trial-3-refined"
python3 scripts/compare_process_preference.py "$trial" --output /tmp/cse506-refinement-results.json
```

# Follow-up 02 — process-level scheduling preference, 2026-12-05

The December 5 plan adopts the two verified real-agent signals and asks how long a process should keep preference. In the previous live trace, the median time from the first TCP signal to the next tool or stop hook was 1.80 seconds, with a maximum of 15.35 seconds. The median for a PostToolUse helper wake to the next model request was 233 ms. These observations motivated an admission cap shared by all threads and an independent safety expiry. [Plan](IMPLEMENTATION_PLAN.md) · [Historical timing evidence](evidence/followup02-design-baseline.json) · [Policy and results](PROCESS_PREFERENCE_RESULTS.md)

The batch runner compares preference off, one preferred admission per classified wake, and process-wide preference. Every real trial ran the same intervals and ledger projects concurrently on one CPU with two ordinary workers, the same live classifier and the same hook instrumentation. Reversing mode order in the second block balanced the position of each mode across the initial batch. All 18 unprivileged agent tasks passed independent acceptance. The verifiers matched 32,245 wake/enqueue/running triples across the two builds.

| Evidence | Six exploratory trials | Three final-build trials |
| --- | --- | --- |
| Mode order | Off, single, process, process, single, off | Off, single, process |
| Verified wake/run pairs | 21,278 | 10,967 |
| Real preferred admissions, single / process | 473 / 608 | 258 / 320 |
| Source and results | [Exploratory implementation](https://github.com/BeenoSun/CSE506-OS-project/commit/9e52933) · [Comparison](evidence/followup02-comparison.json) · [Integrity](evidence/followup02-integrity.json) | [Final implementation](https://github.com/BeenoSun/CSE506-OS-project/commit/b3a6d3c) · [Comparison](evidence/followup02-confirmation-comparison.json) · [Integrity](evidence/followup02-confirmation-integrity.json) |

The final build isolates each transition's counters from later kernel hash-entry reuse. Its 185 host tests passed, including concurrent claims, generation changes, exact expiry, failed publications and pidfd cleanup. Trace replay found zero lost policy records or unmatched preferred dispatches. Normal hooks ended all live process-policy transitions after their allowance was spent. Expiry and abnormal cleanup coverage came from the regression tests. Both batches passed 28 synthetic ready events per mode and restored sched_ext to `disabled`. [Build](evidence/followup02-build.log) · [Host tests](evidence/followup02-tests.log) · [Final synthetic control](evidence/followup02-confirmation/synthetic/disabled.verification.json) · [Final synthetic preference](evidence/followup02-confirmation/synthetic/enabled.verification.json)

From the repository root, a single privileged launch runs the three final-build modes and both synthetic checks. Use `--blocks 2` for the reversed, six-trial order. Use a fresh output directory for each invocation.

```bash
make -B -j4
make test
trial=/tmp/cse506-preference
sudo python3 scripts/run_preference_trials.py --blocks 1 --output "$trial" \
  --uid "$(id -u)" --codex "$(command -v codex)"
python3 scripts/verify_process_preference.py "$trial/trial-3-process"
python3 scripts/compare_process_preference.py "$trial" --output /tmp/cse506-comparison.json
```

# Follow-up 01 — real-agent signal timing, 2026-12-04

We ran Codex CLI 0.169.0 on the project Linux host with two concurrent agents under contention in each trial. Each agent edited a disposable project and ran local tests as UID 1000. Independent acceptance checked the resulting code. The reports link wakeup, enqueue and running records for each registered target lifetime. [Findings and scheduling decision](SIGNAL_TIMING_RESULTS.md) · [Implementation and restrictions](IMPLEMENTATION_DETAILS.md)

| Real trial | Projects | Model windows / accepted tools | Matched wake/run pairs | Verification |
| --- | --- | ---: | ---: | --- |
| Pre-instrumentation control | Intervals, ledger | 11 / 9 | 3,500 | [Control audit](evidence/followup01-control-analysis.json) |
| Kernel paths 1 | Intervals, ledger | 12 / 10 | 3,445 | [Verified paths](evidence/followup01-paths-1-analysis.json) |
| Kernel paths 2 | C ring buffer, intervals | 11 / 9 | 3,239 | [Verified paths](evidence/followup01-paths-2-analysis.json) |
| Live candidate labels | Ledger, C ring buffer | 11 / 9 | 3,230 | [Verified live decisions](evidence/followup01-online-analysis.json) |

The first three pairs passed acceptance with zero runtime trace drops, budget exhaustion or boosts. The two ordinary workers received a combined 36.24, 35.18 and 30.31 CPU-seconds respectively. The host reported `disabled` after every detach. The control used the previous scheduler binary and this round's CLI configuration. The two diagnostic runs used the capture implementation in [6093a00](https://github.com/BeenoSun/CSE506-OS-project/commit/6093a00). Each run directory includes the binary and input source hashes at launch, the kernel and CLI configuration, the loader result, and the accepted code.

The final pair recorded 180 TCP readability labels and seven authenticated PostToolUse continuation labels before enqueue, with four cold TCP misses. Both tasks passed, the ordinary workers accumulated 32.57 CPU-seconds and the scheduler detached cleanly. A full rebuild produced the same binary SHA-256 as the live run. All 117 tests passed as the unprivileged host user, including Unix-socket credential tests. The final binary also passed both synthetic modes, validating 28 readiness events per mode. [Live result](evidence/followup01-online/result.json) · [Build](evidence/followup01-build.log) · [Host tests](evidence/followup01-tests.log) · [Synthetic preference disabled](evidence/followup01-fallback/disabled.verification.json) · [Synthetic preference enabled](evidence/followup01-fallback/enabled.verification.json)

All eight CLI sessions emitted two sanitized error items each. Their payloads were discarded. All attempts closed, all tools remained serialized, and independent acceptance passed.

The following commands reproduce the three instrumented trial configurations from the repository root. Each output directory must be new. The measured control used the scheduler from `38df078` with the updated CLI configuration in a temporary checkout. [Control configuration](evidence/followup01-control/run.json) · [Control source hashes](evidence/followup01-control/source-sha256.json)

```bash
make -B -j4
make test
common=(--uid "$(id -u)" --codex "$(command -v codex)")
sudo python3 scripts/run_restricted_demo.py "${common[@]}" --output /tmp/followup-paths-1 --workloads intervals ledger --wake-paths
sudo python3 scripts/run_restricted_demo.py "${common[@]}" --output /tmp/followup-paths-2 --workloads ringbuffer intervals --wake-paths
sudo python3 scripts/run_restricted_demo.py "${common[@]}" --output /tmp/followup-online --workloads ledger ringbuffer --classify-wakes
python3 scripts/verify_restricted_demo.py /tmp/followup-online
python3 scripts/analyze_signal_timing.py /tmp/followup-online
sudo python3 scripts/run_demo.py --seconds 2 --output /tmp/followup-fallback
```

# Historical restricted concurrent coding workflow — 2026-11-11

**Completed: five concurrent trial pairs, ten accepted real coding tasks, and
three trials with complete published-window traces.** The fully verified trials
contain 9,215 wake/running pairs across 72 target TIDs in six Codex process
lifetimes. Two earlier trials exceeded the initial trace budget; their failures
are preserved, and both affected workload pairs were repeated successfully.
All agents ran unprivileged. Ordinary CPU workers progressed, and sched_ext was
disabled after every run.

This executes plan
[`aee606b`](https://github.com/BeenoSun/CSE506-OS-project/commit/aee606b737a825281925a263d37cb64aabfa2752).
The [walkthrough](IMPLEMENTATION_DETAILS.md) explains the source and a concrete
current trace. The [previous real-observation report](PROGRESS_REAL_OBSERVATION.md),
[synthetic refinement report](PROGRESS_REFINEMENT.md), earlier logs and screenshots
are preserved.

**Design outcome:** completed tool output is a promising selective A-side boundary
in these workloads, but neither it nor model-request state identifies a proven
critical continuation thread before dispatch. Real-agent preference remains
disabled. This round implements restricted execution, phase-aware observation,
process inventory, acceptance checks and strict evidence validation; it does not
claim response-wakeup identification or a coding-agent speedup.

## Restrictions checked before the experiments

Codex 0.167.1 accepted the selected invocation-only configuration. The retained
[feature probe](evidence/restricted-feature-probe.json) confirms disabled features.
The strict parser rejects `parallel_tool_calls` and
`model_supports_parallel_tool_calls`; a user `unified_exec=false` setting is
ignored. Those unsupported controls were not relied upon.

| Requested restriction | Mechanism and actual evidence | Limit |
| --- | --- | --- |
| No subagents | Native agent tools disabled; guard allows only supported local tools; no SubagentStart events | Executable basenames alone cannot distinguish all internal helpers from arbitrary nested agent launches |
| One outstanding model request per agent | Native subagents/goals/async compaction disabled; paired model hooks audited | Model hooks cannot veto requests; non-overlap is observed, not transport-enforced |
| Sequential foreground tools | File-locked PreToolUse/PostToolUse guard denies overlapping accepted tools; verified trials have five serialized tools per agent | Resumable execution remains enabled; write_stdin has no fresh PreToolUse; specialized hook bypasses remain possible |
| No detached work | Explicit prompt plus rejection of obvious detached shell syntax; bounded process-tree sampling and cleanup | Arbitrary programs can spawn processes; sampling can miss short-lived or reparented children |
| No unrelated web/API/MCP calls | Web/apps/plugins/browser/computer/image tools disabled; workspace-write command network disabled; unsupported local tools denied | Model/control-plane traffic is outside command sandboxing; no packet-level absence proof; managed configuration is not overwritten |

No guard denials or hook violations were recorded in these tasks. Thus the live
runs establish the observed serialized workflow; denial branches are exercised
by offline tests, not a deliberately adversarial live task. The only accepted
tool types were Bash and apply_patch. Native features being disabled does not
mean every infrastructure helper disappears: samples included internal `codex`
and `codex-code-mode-host` executables. In trial 1, policy-0 observations were the
initial Python launchers before they enrolled in EXT; recorded task_start and
subsequent Codex thread snapshots used policy 7.

The implementation uses existing credentials, disposable workspaces and reviewed
inline hooks for one invocation. It changes no global Codex installation or
authentication configuration. Official sources were checked against the local
CLI: [configuration](https://learn.chatgpt.com/docs/config-file/config-reference),
[hooks](https://learn.chatgpt.com/docs/hooks), and
[hook enforcement limits](https://learn.chatgpt.com/docs/enterprise/security-cookbook).

## Implemented flow

`restricted_workloads.py` creates seeded Python interval-merging, Python CSV-ledger
and C ring-buffer repair projects. Agents can inspect, edit and run local tools.
Separate acceptance checks copy only fixed implementation files into an independent
temporary directory and execute as UID 1000. These checks require changed source,
reject the known seeded bugs, and pass general repaired implementations.

`restricted_hook.py` records sanitized actual model/tool lifecycle events and
maintains per-agent activity under a file lock. It opens `model`, `tool`,
`continuation` or permitted model/tool `overlap` windows through the existing
credential-checked BEGIN/END protocol. PostToolUse opens a continuation window;
the next model/tool/Stop boundary closes or replaces it. Logical identifiers,
phase keys, registered process start times and kernel-supplied socket credentials
join helpers to Codex TGIDs. BPF records actual target TIDs and the next running
callback after each observed wake enqueue. The existing scheduling policy and
controller wire protocol are unchanged.

`run_restricted_demo.py` runs two independent agents and two ordinary CPU workers
on CPU 0. Task timeouts are 180 seconds, the model-attempt monitor is limited to
16 attempts per agent, and the loader has a 240-second maximum lifetime.
The request monitor polls every 250 ms and may terminate after an extra attempt
has started; it is not an exact provider-side quota. Actual tasks took about
42.7–50.1 seconds. Each completed six model attempts and five tools: four Bash
calls and one apply_patch. There were 60 attempts and 50 accepted tools across
all five pairs.

`restricted_processes.py` inventories only each agent's descendants, through all
thread children, at one-second intervals with a 256-process bound. Process group
cleanup is followed by pidfd/lifetime-checked cleanup of sampled survivors.
Acceptance subprocesses also have bounded group and descendant cleanup.
`verify_restricted_demo.py` independently reconstructs hook activity, checks
phase markers and exact kernel pairs, validates accepted source changes, and
requires ordinary-worker progress and clean detach.

## Experiments and the measured refinement

| Trial | Concurrent tasks | Pair cap per window | Retained pairs | Beyond-cap observations | Strict trace result |
| --- | --- | ---: | ---: | ---: | --- |
| [1](evidence/restricted-trial-1/verification.json) | intervals + ledger | 512 | 2,122 | 0 | Pass |
| [2](evidence/restricted-trial-2/verification.json) | ledger + ringbuffer | 512 | 3,301 | 155 | Incomplete |
| [3](evidence/restricted-trial-3/verification.json) | intervals + ringbuffer | 512 | 3,289 | 61 | Incomplete |
| [4](evidence/restricted-trial-4/verification.json) | ledger + ringbuffer | 2,048 | 3,615 | 0 | Pass |
| [5](evidence/restricted-trial-5/verification.json) | intervals + ringbuffer | 2,048 | 3,478 | 0 | Pass |

All ten tasks passed independent acceptance, including the tasks in incomplete
trace trials. Trial 2's capped model windows lasted 18.851 and 17.129 seconds;
512 pairs were insufficient for those real coding rounds. The global exhaustion
counter cannot assign omitted observations to individual windows. Trial 3 had the
same class of limit. No ring/provenance trace drops were recorded in any trial.

The measured refinement raises `AGENT_RUNTIME_MAX_EVENTS` to **2,048 pairs** per
window while retaining the 120-second lease and 1 MiB trace ring. It changes
observation capacity, not priority policy. Repeated trials 4/5 observed windows
with up to 618/673 pairs, with zero exhausted budgets or drops. Their raw data
and source/binary capture hashes are retained alongside the rejected trials.

The [aggregate evidence](evidence/restricted-summary.json) uses only complete
trials 1/4/5 for phase statistics:

| Phase | Windows | Wake/running pairs | Distinct TIDs within one window |
| --- | ---: | ---: | ---: |
| Model request | 36 | 6,953 | 4–11 |
| Tool active, coordinator TGID only | 30 | 1,580 | 4 |
| Post-tool continuation | 30 | 682 | 4–5 |
| Model/tool overlap | 0 | 0 | — |

The six ordinary workers in these three trials accumulated 136.449 CPU-seconds.
Positive enqueue/dispatch/running counters prove custom callbacks executed;
`select_cpu=0` is expected for pinned workloads and is not callback-execution proof.
No real priority admission or preferred dispatch occurred.

## Scheduling findings

**B — response to local execution.** Even with one observed outstanding request,
a model window contained 62–673 wake/running pairs involving 4–11 TIDs. The first
model-window wake matched the PreModelRequest helper's kernel context in 23/36
windows. Such a wake can concern hook completion; it is not a response-ready
signal. Other wakes still mix timers, streaming, runtime coordination and useful
work. Model-window statistics exclude continuation tails between Pre hook entry
and its later map publication. PostModelRequest remains too late to identify the
first relevant execution retroactively.

**A — completed tool output to next request.** All 30 measured continuation
windows ended at the next PreModelRequest, with commit-to-hook-entry intervals of
223.946–303.652 ms (median 249.129 ms). This is more selective evidence than blanket
LOCAL. However, each continuation had 17–34 wakes across 4–5 TIDs. Its first wake
matched the PostToolUse helper context in only 19/30 windows, and no hook identifies
the runtime continuation that must run next. The three simple repair workloads
do not establish a general prediction rule. Synchronous hook overhead and CPU
contention affect these intervals; they are not an uninstrumented latency baseline.

The practical design therefore publishes and verifies these phase boundaries,
without granting a real boost. A useful next extension would need a runtime-level
request/continuation-to-task association, rather than selecting an arbitrary wake
inside a request or continuation window. Tool-phase traces cover the coordinator,
not compiler/test descendant kernel execution, and reveal no remaining tool runtime.

For one concrete A-side trace, trial 1 ledger TGID 41772, PostTool helper 41924,
continuation window 5, sequence 212 and target TID 41775 have the following host
CLOCK_MONOTONIC nanoseconds:

| Event | Timestamp |
| --- | ---: |
| PostToolUse helper entry | 20,099,015,857,128 |
| BEGIN publication / commit | 20,099,070,408,525 / 20,099,070,413,114 |
| Target waking | 20,099,091,577,495 |
| Target enqueue | 20,099,091,580,050 |
| Target next running | 20,099,100,006,011 |
| Next PreModelRequest entry | 20,099,333,216,087 |

The recorded waker context matches helper 41924, but context is not semantic
causality. The [walkthrough](IMPLEMENTATION_DETAILS.md) follows this exact record
through hook, controller, map, queue and running callback.

**Completeness has a limited scope.** Strict success means matching pairs inside
published windows, not continuous observation. Across the three complete trials,
90 between-window gaps total 11.153 seconds summed across agents, including
natural intervals between activities. The subset of 60 close/open transitions
within one hook totals 0.411 seconds. These are lower bounds measured from END
commit to the next BEGIN publication. They exclude time outside the first/last
windows. Pending running callbacks after END remain correctly attributed.

## Commands, tests and retained evidence

```sh
cd /home/sun/Documents/osproject/CSE506-OS-project
make -j2 > docs/evidence/restricted-build.log 2>&1
make test > docs/evidence/restricted-unit-tests.log 2>&1
python3 -m py_compile scripts/*.py
```

The [build log](evidence/restricted-build.log) records the rebuilt BPF/loader with
warnings treated as errors. The [test log](evidence/restricted-unit-tests.log)
records **86 passing host tests**. These cover installed configuration behavior,
hook state and denial decisions, seeded and repaired acceptance, non-root
validation, non-leader thread-child discovery, pidfd cleanup, and negative trace
cases including identity, overlap, loss, expired leases and publication races.

The initial launch used desktop authentication. Equivalent per-trial commands,
using a fresh output directory and the task pair from the table, are:

```sh
pkexec /usr/bin/python3 \
  /home/sun/Documents/osproject/CSE506-OS-project/scripts/run_restricted_demo.py \
  --output /home/sun/Documents/osproject/CSE506-OS-project/docs/evidence/new-restricted-trial \
  --uid 1000 \
  --codex /home/sun/.local/bin/codex --workloads intervals ledger
python3 scripts/verify_restricted_demo.py docs/evidence/new-restricted-trial \
  > docs/evidence/new-restricted-trial/verification.json
```

The actual initial invocation used absolute script/output paths. Repeats 4/5 and
the synthetic regression were run sequentially by one authenticated Python
wrapper invoking the same scripts with absolute paths. Every trial's `run.json`
records its workload pair, settings, bounds, loader command and sysfs states.
Use absolute paths with pkexec, since its working directory may differ.

```sh
pkexec /usr/bin/python3 \
  /home/sun/Documents/osproject/CSE506-OS-project/scripts/run_demo.py \
  --seconds 2 \
  --output /home/sun/Documents/osproject/CSE506-OS-project/docs/evidence/restricted-fallback
```

The [synthetic regression](evidence/restricted-fallback/result.json) passed both
modes with 28 events each (14 per phase). Enabled mode admitted/dispatched 28
preferred events; disabled mode admitted zero. All unrelated workers progressed.
Both original callback screenshots and all historical checksum manifests remain
unchanged.

Each trial retains sanitized hooks, task/thread/process metadata, controller/BPF
logs, configuration, acceptance results and the repaired public implementation
files. Source hashes match acceptance records. Public regression-test additions
and raw tool outputs were not retained, so specific added-test counts or public
test exit codes are not independently claimed. Each CLI emitted two initial
`error` item metadata records before successful completion; their text was
intentionally discarded. This is not an error-free CLI diagnostic claim.

Raw private prompts, model responses, credentials, model-generated command contents and transcripts
are absent. Opaque logical IDs, hashes, safe event types and coarse stderr classes
are retained. All task groups and sampled descendants were cleaned up. Every
loader returned 0 and every run ended with `state=disabled`; no maps/links were pinned.

- Per-trial `source-sha256.json` files preserve the exact capture manifests.
- [Final validated source hashes](evidence/restricted-final-source-sha256.json)
  include the postprocessing verifier refinement made after capture. Runtime
  differences between the initial and repeated runs are the documented trace cap
  and rebuilt executable; verification reports were regenerated with final code.
- [Artifact checksums](evidence/restricted-SHA256SUMS) cover all current-round data.
- [Original screenshot](evidence/callback-proof.png) and
  [refinement screenshot](evidence/refinement-proof.png) remain available for the report.

There is no blocker to reproducing the implemented restricted observation workflow
on this host. Genuine response-specific or critical-continuation preference remains
unproven; concurrency restrictions simplify the experiment but do not eliminate
asynchronous threads, helper effects or streaming ambiguity. No full benchmark,
latency guarantee or real-agent speedup is claimed.

## Follow-up 07 — benchmark preflight, 2026-12-06

Sampled 30 SWE-bench Lite instances across six repositories and pinned all 30 official grading images. Native Codex 0.169.0 sent the requested model and medium effort to an anonymous loopback endpoint. A separate authenticated model lookup returned HTTP 200. One direct Responses API call completed with nine events and confirmed standard reasoning, medium effort and the default service tier. Its 10 input and 5 output tokens cost $0.000070 at the model's published rates. [Round results](BENCHMARK_WORKLOAD_RESULTS.md) · [API preflight](evidence/followup07-api-preflight.json) · [Native preflight](evidence/followup07-native-preflight.json)

The independent Astropy grader classified an empty diff, rejected a README-only patch with 0/1 target and 56/56 maintenance tests passing, and accepted the published reference patch with all 57 tests passing in a separate workspace. Two fresh native Codex clients each executed a real shell command between two synthetic model responses. Their request signatures and shell results matched. These controls used zero external model requests. [Grader controls](evidence/followup07-grader-control.json) · [Native control](evidence/followup07-native-control.json)

At the infrastructure checkpoint, the full Linux suite (`make test`) passed **689 tests in 6.837 seconds**. The authenticated coordinator then ran the first Astropy pilot for 51.850 seconds on client CPU 0 and relay CPU 2. The relay completed 13 exchanges without divergence. The native client counted six completed tool calls. Five of 12 tool openings were denied and one allowed opening lacked a matching completion. The coordinator classified the trajectory as `local_tool_guard_rejected` and omitted incomplete C and F measurements. A separate official grading run against the retained 2,563-byte patch failed the target regression and passed all 56 maintenance tests. The trajectory remained ineligible for replay. The receipts contained 157,203 input and 2,041 output tokens, priced at $0.0731956. Adding the direct compatibility probe brought the round to $0.0732656 at the end of the first pilot. The coordinator then started the Matplotlib pilot. [Pilot snapshot](evidence/followup07-initial-pilots.json) · [Pilot grade](evidence/followup07-astropy-recorded-workspace-grade.json) · [Round status and command](BENCHMARK_WORKLOAD_RESULTS.md#reproduction)

The Matplotlib pilot's repair passed the target regression and 43/43 maintenance tests. The native client ran for 52.073 seconds and the relay settled 17 POSTs at $0.073483. Of 16 attempted tool actions, five closed, ten were denied and one allowed action had no completion. This excluded the trajectory from characterization and replay. The coordinator advanced to the pytest pilot under the same model and reasoning settings. [Screening snapshot](evidence/followup07-initial-pilots.json)

The pytest pilot ran for 68.846 seconds and made 35 model requests. It completed no local tools. Independent comparison with the pinned base found an empty patch, and no official tests started. Across the three initial pilots, all 65 native request receipts settled. Including the direct preflight, the total was $0.2061875. [pytest grade](evidence/followup07-pytest-recorded-workspace-grade.json) · [Screening snapshot](evidence/followup07-initial-pilots.json)

All three optional image-derived Python environments passed a public test and a guarded native shell control. The original three-pilot cohort used host-stock Python. The 27 main screening instances stayed pending because the initial pilots produced no replay-eligible trajectory. [Working environments](evidence/followup07-working-python.json) · [Initial pilot receipts](evidence/followup07-initial-pilots.json)

The corrected foreground-shell profile was tried once on Matplotlib with the same model and reasoning. Five metered tools completed. The last observed tool-opening decision denied the native patch helper before metering. The client was killed and the relay reported a broken pipe with six settled exchanges, seven provider POSTs and no complete recording. Across both profiles the round settled 71/72 native reservations. Including the direct probe, the known cost was $0.2565855 with a conservative upper bound of $9.7223455. A separate check of the revised workspace found an empty patch and started no official test. Main screening remained gated. [Revised patch grade](evidence/followup07-foreground-v2-matplotlib-grade.json) · [Revised pilot and global budget](evidence/followup07-foreground-pilot.json) · [Initial partial measurements](evidence/followup07-initial-partial-metrics.json)

A fresh native diagnostic replay of the original Matplotlib recording diverged on its first request at `input[2]`. The relay delivered zero response frames and made zero provider calls. All 120 tested orderings of the five reconstructed grants differed from the recorded digest. The underlying difference and the recording’s replay timing remain unverified. [Diagnostic receipt](evidence/followup07-foreground-pilot.json) · [Offline comparison](evidence/followup07-environment-comparison.json)

Final Linux verification found the build current with `make -j3`. The full command `taskset -c 5,7 make test` passed **739 tests in 7.109 seconds, with zero skips**. Four native hosted attempts covered three unique samples. Validated recordings and selected workloads both remained zero. [Round results](BENCHMARK_WORKLOAD_RESULTS.md)

### Native tool update

A passive EEVDF observer control with two unprivileged synthetic clients captured 77 of 77 kernel wake records. Each client produced eight TCP readiness signatures and eight helper-exit signatures. This control tested the observer without running benchmark workloads or using hosted requests. [Observer evidence and command](evidence/followup07-native-tools-observer-control.json)

Two synthetic native clients each executed direct and intercepted patches and one shell action. Their four local request fingerprints, tool results and final files matched. A separate native loopback control verified that practical request matching preserves approval decisions, effective filesystem policy, tool arguments and substantive tool output. The first hosted native-tools pilot then started on Matplotlib. [Native action evidence](evidence/followup07-native-tools-control.json) · [Matching evidence](evidence/followup07-native-tools-practical-match.json)

At the first native-tools recording checkpoint, Matplotlib passed 1/1 target and 43/43 maintenance tests. Its 10 measured shell actions and two measured native patches consumed 5.490 CPU seconds. All 13 terminal receipts settled at $0.1136906. Recording verification remained open. At the preceding Linux checkpoint the full suite passed 834 tests in 8.068 seconds. [Native-tools status](evidence/followup07-native-tools-results.json)

Offline recording verification subsequently accepted all 4,014 Matplotlib frames. A fresh replay rejected the first request, reporting a difference in the environment-permissions component at input index 2. The relay delivered no responses or provider calls. Astropy's separate native-tools run completed nine requests and seven tools. Its independent grade was unresolved and its workflow did not meet the measurement checks. [Native-tools receipts](evidence/followup07-native-tools-results.json)

The third native-tools pilot, pytest, completed 11 requests and ten measured actions. Nine shell actions and one patch gave C = 0.022989 and F = 21.674/min. Two target regressions failed and all 170 maintenance tests passed. Across this profile the three pilots settled 33 requests at $0.2786908. [Pilot receipts and estimates](evidence/followup07-native-tools-results.json)

Four fresh Matplotlib clients on the pinned checkout outside `/tmp` reproduced the environment-permissions mismatch. Each client created a differently named private helper directory with mode 0700, a 0600 lock and three expected helper aliases. The four literal-path fingerprints differed and a diagnostic substitution produced one fingerprint. The original recording's helper directory had already been removed by the client. This experiment involved no hosted calls and delivered no validated replay.

The stable-home Matplotlib recording passed the target test and all 43 maintenance tests. All 14 hosted requests settled ($0.1324769). The meter covered 12 shell actions and one direct patch, with C = 0.055155 and F = 18.431/min. Its first offline replay matched four whole exchanges before diverging on a tool result at input index 12. The relay made zero provider requests. [Stable-home receipts](evidence/followup07-stable-home-results.json)

The stable-home Astropy and pytest repairs both passed their maintenance tests and failed the target regressions (0/1 and 0/2 respectively). Pytest's ten action cycles yielded C = 0.045889 and F = 26.060/min. Across all three stable-home pilots, 34 provider requests settled at $0.2977135. [Stable-home receipts and costs](evidence/followup07-stable-home-results.json)

A second offline replay of the stable-home Matplotlib tape delivered five exchanges. The next request differed at two tool-result entries. The earlier replay's four exchanges are preserved as a separate attempt in the same receipt. Both made zero provider requests. [Stable-home replay attempts](evidence/followup07-stable-home-results.json)

The third Matplotlib replay reproduced all 14 exchanges and 13 native tools with zero upstream requests. Both official grades passed 1/1 target and 43/43 maintenance tests with the identical 3,246-byte patch. All 4,520 frames replayed; the p95 absolute inter-frame gap error was 0.412 ms. Ten of 12 shell outputs matched exactly, and the verifier accounted for eleven changed directory times and one changed `/proc` link count across the other two. Main screening began with the existing three lanes. [Immutable pilot verification](evidence/followup07-stable-home-feasibility.json) · [Cohort status](evidence/followup07-stable-home-results.json)

The official suite for SymPy 11870 reached its 600-second test limit after 600.04 seconds, before a per-test report was written. The grader verified the recorded harness outcome against the retained workspace and classified the repair as unresolved. The deadline stopped independent grading, outside the measured native task interval. No extra model or official grader run was needed to identify the result.

The first main screening pass completed all 30 fixed tasks. Sixteen recordings passed both the workflow checks and official grading. The initial replay pass validated six. Five occupied tool-intensive slots and one occupied a transition-intensive slot. The ten other recorded repairs diverged in local tool results during replay. These counts describe the initial matcher. The private tapes and recording-side measurements remain available for offline verification. [Initial aggregate](evidence/followup07-initial-validation.json)

The strongest tool- and transition-ranked recordings in the initial six-workload pool ran concurrently for 45.622 s, with 44.244 s overlap of their stream spans. Matplotlib 23987 had 3897 TCP-readiness and 13 post-tool wakes. scikit-learn 15535 had 1496 TCP-readiness and 9 post-tool wakes. The observer reported zero losses. [Initial selected-pair observation](evidence/followup07-initial-concurrent.json)

An offline comparison accounted for the first mismatching model-visible tool result in nine of the ten excluded replays. Across those results, 24 GNU directory-listing minute fields differed. All nine matched the sealed model-input digests under the narrow comparison. Seven also matched both native output digests after reconstructing complete stdout. Two outputs were clipped in the model context. This diagnostic justified testing the matcher with fresh clients. [Directory comparison evidence](evidence/followup07-directory-forensics.json)

The completed 30-task cohort froze five tool-intensive and four transition-intensive workloads across six repositories. Of 16 accepted recordings, ten passed fresh replay. scikit-learn 13779 was validated but lay above the transition group's eligible median and below the top five for CPU intensity. The two selected groups' median CPU shares were 3.863% and 2.724%, respectively. Their median transition rates were 27.444/min and 24.503/min. The remaining pytest 11148 retry delivered eleven exchanges before the model-visible result diverged at `input[31]`. Its upstream request count was zero. [Final 30-task selection and replay receipts](https://github.com/BeenoSun/CSE506-OS-project/blob/4f7ef431d4d684b2fa7f9d921bf0280e819f147d/docs/evidence/followup07-stable-home-results.json)

Matplotlib 23987 and pytest 5692 demonstrated both readiness signals during 45.030 s of task overlap and 44.130 s of stream-span overlap. The kernel observer recorded zero lost events. The 30 screening recordings consumed 360 provider requests at $2.9955118. Including the direct probe and earlier attempts, known round cost was $3.5307881, with a $12.9965481 conservative maximum. At that checkpoint the 40-candidate driver awaited local administrator authentication. The next ten reserve tasks had been prepared, and none had started. [Concurrent verification and budget](https://github.com/BeenoSun/CSE506-OS-project/blob/4f7ef431d4d684b2fa7f9d921bf0280e819f147d/docs/evidence/followup07-stable-home-results.json) · [Preselected reserve](evidence/followup07-reserve-candidates.json)

Final verification on the Linux host found the build current with `make -j3`. The full suite, `taskset -c 5,7 make test`, passed all 1,047 tests in 9.182 seconds without skips. sched_ext remained disabled. Offline rendering of the archived 30-task snapshot reproduced the generated report section byte for byte. [Published report](BENCHMARK_WORKLOAD_RESULTS.md) · [Screened snapshot](https://github.com/BeenoSun/CSE506-OS-project/blob/4f7ef431d4d684b2fa7f9d921bf0280e819f147d/docs/evidence/followup07-stable-home-results.json)

The 40-task extension started after local administrator authentication. The admission receipt verified the first 30 entries, preserved the previous nine-workload ranking and its 3.194% median C cutoff, and admitted the next ten preselected tasks on the same three CPU lanes. The 30-task checkpoint remains reproducible at commit `4f7ef43`. [30-task report](https://github.com/BeenoSun/CSE506-OS-project/blob/4f7ef431d4d684b2fa7f9d921bf0280e819f147d/docs/BENCHMARK_WORKLOAD_RESULTS.md) · [Reserve draw](evidence/followup07-reserve-candidates.json)

All ten reserve recordings completed. Seven passed independent grading and workflow checks, giving 23 accepted across the 40-task draw. Eleven accepted recordings passed fresh replay, eight diverged and four lower-ranked recordings remained unreplayed after the target was met. The frozen ranking now has five workloads in each category. pytest 5495 displaced SymPy 17655 among the tool-intensive workloads. The higher C cutoff made scikit-learn 13779 eligible for the previously empty transition-intensive slot. The 40 recordings consumed 476 provider requests at $3.927602. Their ten selected replays matched 117 requests, 107 local actions, 22,279 frames and the official grades with zero provider traffic. [Completed 40-task cohort](evidence/followup07-stable-home-results.json)

The final concurrent replay ran Matplotlib 23987 and scikit-learn 13779 together under EEVDF. Their native task intervals overlapped for 40.516 s and their stream spans for 39.023 s. Both produced observed TCP-readiness and post-tool wakes. Across the full sessions the counts were 3,822 and 13 for Matplotlib, and 1,511 and 9 for scikit-learn. The observer reported zero lost events. The receipt binds the two recordings to every member of the ten-workload frozen selection. [Final concurrent observation](evidence/followup07-stable-home-results.json)

Final Linux verification for the 40-task cohort passed all 1,047 tests in 9.242 seconds with zero skips (`taskset -c 5,7 make test`). `make -j3` found the build current, and sched_ext remained disabled. The screened source matched the published snapshot (SHA-256 `46a37ab6561f3a66b81216cc7858dc3b32dcd71df1c4150cbefa41c62eaae7bf`). Independent checks reproduced the ranking and all ten tape digests and confirmed two official grades and zero upstream replay POSTs per winner. [Final report and evidence](BENCHMARK_WORKLOAD_RESULTS.md)

## Follow-up 08 — End-to-end evaluation

The first EEVDF calibration launched five distinct mixed workloads together on CPUs 2 and 4. The common observer verified workload and external-tool enrollment, isolated service placement and scheduler cleanup. It collected 859 pressure samples over 86.14 seconds. All five working copies were cleaned up and the relays made zero upstream POSTs. Astropy 6938 and SymPy 18189 passed full replay and correctness verification. Four workspaces matched their independently graded patches. The controller retained the failed attempt and stopped before selecting contention levels. [Screened trial receipts](evidence/followup08/snapshot.json)

Matplotlib 23987 reproduced all 14 requests, all 13 tool actions, and its accepted patch. One local tool window used 1.080 CPU seconds over 1.049 seconds on two CPUs. Follow-up 07's one-CPU accounting bound rejected that observation. Rechecking against the verified two-CPU mask accounted for 4.815 seconds of tool CPU across the whole trajectory. The original calibration verdict remains recorded. Pytest 9359 diverged on first-request client metadata, and pytest 5692 diverged on a later signed tool result. [Matplotlib measurement check](evidence/followup08/matplotlib-cpu-capacity-control.json) · [End-to-end results](END_TO_END_RESULTS.md)

After the first calibration, the full Linux regression suite passed all 1,141 tests in 10.574 seconds with no skips. The tests include the shared-CPU accounting bound, an offline HTTP replay with independent witness verification, exact-patch grading, and recovery of interrupted trials. If the original mixed roster fails validation twice before policy comparison, the controller checks the other five frozen workloads under EEVDF and chooses equal-sized groups by their original Follow-up 07 ranks from the eligible tasks. It repeats contention calibration on those fixed groups. [Admission procedure](../scripts/benchmark_e2e_admission.py) · [Controller](../scripts/run_benchmark_e2e.py)

On the next five-agent EEVDF run, Matplotlib, Astropy, SymPy, and pytest 9359 passed. The remaining pytest workload failed first-request replay. Four of the five complementary workloads passed, giving eight eligible trajectories across the two groups and an initial balanced concurrency of three. All three revised mixed rosters subsequently failed complete validation on one CPU. Some native patch actions produced the same file changes while their signed tool results differed. Genuine disagreements remain visible in the receipts. The two-CPU setting completed successfully for each roster. No custom-policy timing entered this feasibility decision. [Baseline attempts and qualification evidence](evidence/followup08/snapshot.json)

The next protocol keeps both workload CPUs available, independently requalifies the original ten tapes under EEVDF, and varies contention with synchronized ordinary workers. It preserves the earlier single-core measurements. Successful calibration windows and completed policy trials have separate verification outcomes. [Design and reproduction](IMPLEMENTATION_DETAILS.md#fixed-two-core-evaluation)

Before the shared-core campaign, all 1,201 Linux tests passed in 11.561 seconds on service CPUs 0 and 6 with no skips. A single-CPU verification invocation had failed two subcases of the existing wake-observer reconciliation test. The two-CPU run exercised both subcases successfully. The shared-core checks cover authenticating patch-display witnesses, separating native pressure from worker-only controls, and retaining failed or interrupted observations.

All ten original workloads qualified on CPUs 2 and 4. Eight passed in the two five-agent batches. Pytest 5692 and scikit-learn 15535 each passed the predeclared individual retry. All twelve qualification runs at the agent level produced the independently accepted patch. The offline journals recorded zero outbound POST attempts. The balanced design therefore retains all five members of each category and five agents in the mixed group. [Qualification receipts](END_TO_END_RESULTS.md#two-core-workload-qualification)

Both complete five-agent mixed replays passed under EEVDF, with 119 pressure samples in each 12-second calibration window. Four ordinary workers, each busy for 10 ms per 40 ms period, raised CPU utilization from 44.50% to 60.43%, mean waiting tasks per CPU from 0.867 to 1.325 and mean runqueue delay from 404.18 to 685.80 μs. The controller froze the no-worker and four-worker settings before launching comparative trials. [Contention measurements](evidence/followup08/snapshot.json)

The first repetition completed all 18 policy assignments. Eleven whole trials passed, yielding 55 raw agent completion times and 11 makespans. Seven trials each had one offline replay divergence. Across the 90 agent receipts, 83 passed replay and 88 produced the accepted patch. All 18 scheduler teardowns passed, and every relay journal reported zero outbound POST attempts. An independent calculation reproduced the raw intervals, available matched B1 references and figure sample counts from the screened snapshot. [First-repetition results and figure](https://github.com/BeenoSun/CSE506-OS-project/blob/1d28939/docs/END_TO_END_RESULTS.md)

All 54 planned policy trials ran. With five agents per trial, 35 whole trials supplied 175 verified completion times and 35 makespans. B1 passed 13 of 18 trials, B2 passed 11 of 18, and B3 passed 11 of 18. The other 19 trials contained 21 offline request-signature mismatches. Nine mismatches occurred in pytest 9359 at request ten, at signed input index 29 and its tool-result evidence. All nine still produced the previously accepted patch. Seven other mismatches occurred in Matplotlib 23987. The screened receipts do not identify the differing bytes. Overall, 249 of 270 agents passed replay and 258 produced the accepted patch. [Policy validation and failures](END_TO_END_RESULTS.md#validation-and-limitations)

The observers verified scheduler state and enrollment in all 54 trials. All 270 workspaces were cleaned up. The 270 comparison journals, 12 qualification journals and 10 final characterization journals recorded zero outbound POST attempts. Kernel accounting was complete for all 36 custom-policy trials. B2 recorded zero preferred admissions and B3 recorded 376,995, including admissions in trials excluded from timing. The kernel returned to its default scheduler after the campaign. [Observed policy modes](END_TO_END_RESULTS.md#observed-policy-modes)

Refined preference showed no consistent timing benefit among the successful trials. Across the five settings with usable timings for both custom policies, the B3-to-B2 change ranged from −0.90% to +0.23% for individual geometric mean time and from −1.36% to +1.17% for median makespan. All three low-contention transition-intensive B3 trials failed replay validation. No setting supplied three verified repetitions for every policy. These results are descriptive, and the screened data do not establish a scheduler cause for the replay failures. [Timing table and figure](END_TO_END_RESULTS.md#completion-time-and-makespan)

An independent calculation from the final screened snapshot reproduced all 30 per-instance B1 references, six makespan references, 175 normalized individual times and 35 normalized makespans. It also checked the 18 cells and their figure sample counts. A second render reproduced the Markdown report, analysis JSON, PDF, SVG and PNG byte for byte. The published snapshot matches the host's final receipt (SHA-256 `ca7891bcac698756fcd35f6444989b24f5e9a7365a783530aef3b669f941aa9f`). [Screened source](evidence/followup08/snapshot.json) · [Portable timings and references](evidence/followup08/analysis.json)

The final Linux regression run passed all 1,205 tests in 11.955 seconds with zero skips (`taskset -c 0,6 make test`). The scheduler build was current, the controller exited successfully after recording the failed trials, and `/sys/kernel/sched_ext/state` read `disabled`.

### Follow-up 08 replay reliability update

An offline investigation accounted for every one of the 21 failed agent replays in the original 19 failed trials. In nine pytest 9359 runs, the same GNU `ls` missing-path message appeared later in the combined output. Moving that complete line reproduced both the observed native SHA-256 and the signed model result. The seven Matplotlib cases also contained a reordered `ls` diagnostic. Two additionally required the existing sandbox directory timestamp and procfs link-count checks. The other five failures involved GNU diagnostics or a shell reporting a missing executable. The diagnostic comparisons preserved the text of each error, the exit status and the order of the other output. [Original failed trials](evidence/followup08-reliability/original-failures.json) · [Archived comparisons](evidence/followup08-reliability/original-diagnostics.json)

A five-agent EEVDF replay at the frozen high-contention setting recovered the missing original Matplotlib action-six output on its first attempt. The raw native hash and the original signed model item both matched. The same run recovered the 10,478-byte original stdout for pytest 5692 action three. Moving one Bash missing-`python` diagnostic from zero-based position 365 to 363 reproduced the historical failed native digest. Applying the frozen clipping policy reproduced the failed model-facing result as well. These are diagnostic reconstructions of the original failures. The corrected comparisons use new sessions. [Concurrent diagnostic](evidence/followup08-reliability/concurrent-diagnostic.json) · [Clipped-result check](evidence/followup08-reliability/pytest-5692-diagnostic.json)

The corrected high-contention EEVDF validation passed on its first attempt. All five native agents overlapped for 42.013 seconds. Each completed its offline replay and matched its accepted patch. Pytest 9359 delivered all 11 model exchanges and Matplotlib 23987 all 14. The kernel observers confirmed enrollment and cleanup. The five journals recorded zero outbound POSTs. This validation preceded the 54 timed assignments. The corrected runtime fingerprint is `a8d0b5753bea4575c17ea81784f25b078445c1215657a7b475e735c7ee25b903`.

All 18 policy assignments in the first corrected repetition passed, compared with 11 of the same 18 original assignments. Each revised policy passed six trials. The 90 revised agent completions supplied timings against all 30 matching B1 instance references. The independent verifier accepted four diagnostic-order changes across 20 receiving exchanges. Every journal recorded zero outbound model requests. [First corrected repetition](https://github.com/BeenoSun/CSE506-OS-project/blob/2f16752/docs/END_TO_END_RESULTS.md)

The corrected campaign completed all 54 assigned trials. Each policy passed 17/18. Whole-trial validation rose from 35/54 (64.8%) to 51/54 (94.4%), a gain of 29.6 percentage points. Matplotlib 23987 went from seven failures in 36 policy runs to zero. Pytest 9359 went from nine in 36 to two. In the revised matrix, 267/270 agents passed offline replay and 269/270 produced the independently accepted patch. Across the verified replays, the independent verifier authenticated ten reordered tool outputs in 62 receiving exchanges. All 54 trials confirmed scheduler enrollment and teardown, all 270 workspaces were cleaned up, and the 270 relay journals recorded zero outbound POSTs. B2 recorded zero preferred admissions and B3 recorded 395,990, with complete kernel accounting in all 36 custom-scheduler trials. [Policy pass rates and validation](END_TO_END_RESULTS.md#replay-reliability)

The three failed trials were in the high-contention transition-intensive setting. In two pytest 9359 runs, splitting the same GNU diagnostic after its first four bytes and interleaving other output reproduced both failed hashes. The frozen rule only moved complete lines, and both trials remained failed despite producing the accepted patch. The Sphinx 8713 run changed a clipped shell result and stopped after four delivered exchanges. The original and failed shell exit codes agreed, but the complete output digests differed and the final patch check failed. The retained evidence does not establish the cause of the Sphinx difference. [Post-run checks](evidence/followup08-reliability/remaining-failures.json)

The 51 verified trials supply 255 individual completion times and 51 makespans, with 30 per-instance B1 references and six makespan references. Five settings have three verified repetitions for each policy. Across those settings, enabling refined preference changed geometric mean individual completion time by −0.34% to +0.25% and median makespan by −1.89% to +0.29% relative to preference disabled. The largest makespan decrease occurred in the high-contention tool-intensive setting. The individual and makespan effects varied by setting. High-contention transition-intensive timing has two verified repetitions per arm. [Measured comparisons and figure](END_TO_END_RESULTS.md#effect-of-refined-preference)

The host and published final snapshot have SHA-256 `13f02a52b302ba734857e9ded69467cec831062c886a1987a6f9e6d215814345`. Independent checks reproduced the raw intervals, denominators, normalized endpoints and all 18 plotted cells. Rendering twice reproduced the report, analysis JSON, PDF, SVG and PNG byte for byte. The original snapshot and figures remain available at their original paths. [Revised data](evidence/followup08-reliability/analysis.json) · [Revised vector figure](evidence/followup08-reliability/normalized-times.svg)

The final Linux `make test` run passed all 1,268 tests in 13.987 seconds. A synthetic diagnostic test now checks how the optional archive reader handles a missing historical witness. The host reported `sched_ext` disabled after the campaign.

### Follow-up 08 heavy CPU contention

The EEVDF calibration chose four ordinary continuous workers on CPUs 2 and 4 before any new scheduler comparison. CPU utilization was 100.0% over the full 61.054-second run and the 12.001-second active window. The full interval averaged 1.670 waiting tasks per CPU and 2.145 ms of runqueue delay per dispatch. The active window averaged 3.088 waiting tasks per CPU and 1.970 ms of delay. All five native agents qualified for the active pressure window. Across their complete trajectories, one replay passed and two patches matched their accepted references. The calibration contributes no policy timing samples. The earlier 54 corrected observations are retained under the low and moderate labels.

All 27 scheduled heavy comparisons ran once. Each policy passed zero of nine five-agent trials. Of the 135 individual agent runs, 66 completed verified replay and 71 produced the accepted patch. All 27 trials verified scheduler enrollment and teardown, all 135 workspaces were cleaned up, and all 135 relay journals recorded zero outbound POST attempts. During the nine EEVDF policy trials, CPU utilization ranged from 99.4% to 100.0%. All 18 custom-scheduler trials returned complete kernel accounting. B2 recorded zero preferred admissions and B3 recorded 100,607. [Trial data and validation](END_TO_END_RESULTS.md#validation-and-limitations)

The high setting has no verified B1 timing reference for any composition. Its completion-time and makespan comparisons are therefore unavailable. Across all three load levels, 51 of 81 trials qualify, supplying 255 normalized individual times and 51 normalized makespans from low and moderate contention. The figure marks the empty high-load cells explicitly. [Results and figure](END_TO_END_RESULTS.md#completion-time-and-makespan)

Among the 69 failed measured agent replays, changes in the date and minute printed by directory listings reproduced 15 native and signed tool results. Changes in printed elapsed seconds reproduced two more native and signed results, plus one native result. The remaining 51 failures lack a verified reconstruction. The new trials ran after local midnight, so CPU demand and the date of collection cannot be separated as causes of the observed change in replay reliability. [Screened diagnostics](evidence/followup08-heavy/failure-diagnostics.json)

The published and host snapshots have SHA-256 `f7e4f43a8827a79cbc4dc81a7043b1033fcc879e132d16d77620cf9de48a790a`. Independent checks reproduced the calibration from per-CPU counters, the timing table and the 27 figure cells from all 81 trial records. All 16 files from the original and corrected two-level evaluations matched the previously published bytes. Rendering twice reproduced the Markdown, analysis JSON, SVG, PDF and PNG files byte for byte. [Combined analysis](evidence/followup08-heavy/analysis.json) · [Vector figure](evidence/followup08-heavy/normalized-times.svg)

The scheduler build succeeded. The final Linux `make test` run passed all 1,286 tests in 14.545 seconds with the pinned Matplotlib environment and installed Codex CLI. The host reported `sched_ext` disabled after cleanup.

### Follow-up 09 scheduling effectiveness

The implementation adds replay checks for generated directory timestamps, displayed test durations and splits inside an identified GNU diagnostic. The relay and independent verifier use the frozen calls and recording, require matching native exit status and check model-visible outputs. Focused tests reject changes to commands, neighboring tool results, file permissions, regular-file timestamps and model instructions. The unchanged policy loader on this host has SHA-256 `abd204e6988a8144f9274603e0b38800aa0178802ecd3cf9203a517e0d87427b`. [Implementation](IMPLEMENTATION_DETAILS.md#follow-up-09--scheduling-effectiveness)

The measured design uses five high-load qualification combinations and 27 conditional policy comparisons. If a required composition or custom scheduler mode cannot validate, the controller retains the failed attempts and proceeds to the mixed-roster moderate diagnostics. Original and corrected Follow-up 08 evidence remain available. The archive exporter uses the 54 corrected low/moderate trials and 27 earlier heavy trials. An unprivileged check located all 405 historical clients and validated process identity across 17,047 hook events and 7,952 native tool event notifications. Exact transition measurements also require the replay endpoint's timestamps. [Host controller](../scripts/followup09/run.py) · [Archive importer](../scripts/followup09/archive.py)

The complete pre-launch Linux suite passed all 1,334 tests. On six published native Follow-up 03 traces, the new extractor reproduced the recorded classified wake-pair counts in every trial, covering 1,287 RESPONSE_READY and 46 REQUEST_READY wakeups. On six published Follow-up 04 replay journals, independently parsing the Responses stream reproduced all 38 first-event and completion-event send timestamps across 4,666 frames. These checks exercise the measurement software against real historical inputs. Follow-up 09 policy timings require the new five-agent qualification.

An independently verified first report covers 3,976 tool batches with a post-model hook and 3,904 with a subsequent pre-model hook. These measurements use the existing 81 trials. The published summary groups at least three repetitions per timing distribution. The host retains individual event records. The aggregate report and its local input agree byte for byte on regeneration. The release's Linux test suite passed all 1,338 tests in 15.246 seconds. At this checkpoint the local administrator handoff was pending, before any Follow-up 09 qualification or policy trial. [Scheduling effectiveness report](SCHEDULING_EFFECTIVENESS_RESULTS.md)

The first live Follow-up 09 protocol completed ten high-contention qualification attempts and nine moderate-contention mixed-roster diagnostics. The transition-intensive EEVDF replay qualified on its second attempt. Across qualification, 36 of 50 agent replays verified, 41 patches were accepted, and the relay recorded 14 stream errors and zero outbound requests. The four remaining configurations exhausted their retries. The controller withheld all 27 clean high-contention comparisons and detached the custom scheduler. [End-to-end outcomes](END_TO_END_RESULTS.md)

All nine moderate diagnostics produced endpoint measurements, including observations from agents that subsequently diverged. The three EEVDF, B2 and B3 repetitions yielded 431 matched M2 and 421 M3 intervals together. All 36 workers had positive CPU service and progress. The custom scheduler paired 39,364 classified wakeups to first execution across its six trials. Its trace reported zero dropped records and 4,058 observation-budget hits. The separate passive observer reported a JSON parsing failure on every policy, leaving its cross-policy wake comparison unavailable for this protocol. [Scheduling measurements](SCHEDULING_EFFECTIVENESS_RESULTS.md)

The host also exported all 81 archived Follow-up 08 trials. Independent reconstruction found 3,976 tool-issuing exchanges with matched response and tool clocks, 3,904 observed subsequent requests, and 395,204 classified wake-to-run pairs. Those observations remain in their own historical groups. The subsequent implementation revision corrects the staged relay import and separates structured bpftrace records from compiler output. It requires a fresh five-configuration qualification before any new high-contention comparison. [Native validation](IMPLEMENTATION_DETAILS.md#native-launch-and-measurement-validation)

After the first run detached its scheduler, the Linux release suite passed all 1,345 tests in 15.457 seconds with the corrected relay, observer and report generators. The end-to-end and scheduling reports reproduced from the first protocol's stored measurements. The comparison count for that protocol remains zero.

### Corrected Follow-up 09 run

The corrected relay completed all ten high-contention qualification attempts. The transition-intensive EEVDF roster qualified on its second attempt. Across the five settings, 37 of 50 agent replays verified. All 13 rejected agents retained the recorded tool-call order. Their changed signed tool results comprised 13 immediately preceding results and seven carried forward in later requests. Every one of the 20 matched command pairs had the recorded exit status and a different full-output digest. Seven rejections involved a Matplotlib directory listing. The receipts identify the affected commands. Determining which bytes changed requires both output bodies. All 50 agents recorded zero outbound model requests. With four configurations unqualified, the controller withheld the 27 clean policy comparisons. [Corrected and earlier qualification results](END_TO_END_RESULTS.md)

The mixed-roster moderate diagnostics completed three repetitions on each policy. The native passive observer succeeded in all nine, even though the standalone fixture reported an unexpected record. It paired all 62,303 qualifying wakeups to first execution with zero reported transport losses. Across all 560,859 waking events there were 143 pending-wake overwrites, all outside the qualifying phases. All 36 background workers received CPU time and made progress. Each policy verified 12 of 15 agent replays. None of the nine trials verified the entire roster. [Coverage and measurements](SCHEDULING_EFFECTIVENESS_RESULTS.md)

For RESPONSE_READY, wake-to-run p95 was 3.476 ms with EEVDF, 5.205 ms with B2 and 2.517 ms with B3. For REQUEST_READY it was 3.092, 5.334 and 0.423 ms respectively. EEVDF had the lowest median for both phases. The endpoint analysis matched 432 response completions to the first tool and 423 tool completions to the next request. The final reports retain the earlier protocol separately. The Linux suite passed all 1,348 tests in 15.316 seconds after the custom scheduler detached.

### Follow-up 09 fixed-trajectory update

The two-agent high-contention pilot passed on its first attempt. The matplotlib and pytest trajectories ran concurrently under EEVDF, shared two workload CPUs with four continuous workers, and produced both previously accepted final patches. The offline relay served all 25 requests. The verifier checked 21 exact shell exits and two native patch actions. Four distinct tool results varied in ordinary output across 14 receiving requests. The relays made zero outbound requests. Five-agent qualification began after the pilot passed. [Grouped evidence](evidence/followup09/end-to-end-aggregate.json) · [Protocol](IMPLEMENTATION_DETAILS.md#follow-up-09-fixed-trajectory-replay)

All five high-contention qualification settings passed on the first attempt. EEVDF qualified the mixed, tool-intensive and transition-intensive rosters. B2 and B3 each qualified the mixed roster. All 25 concurrent agent replays verified their final patches, 237 shell exits and 38 native patch actions. Across those replays, 61 result instances had different ordinary output across 176 receiving requests.

All 27 clean comparisons passed, with 135 verified replays and accepted patches, 1,269 matching shell exits, 198 matching native patch actions, and zero outbound requests. Ordinary output varied in 322 result instances spanning 904 receiving requests. EEVDF had the lowest median makespan on all three rosters. For the mixed roster, median makespan was 98.58 seconds under EEVDF, 117.81 under B2 and 117.75 under B3. Each cell contains three independent trial repetitions. [Clean timing results](END_TO_END_RESULTS.md#clean-high-contention-comparisons)

The operator paused the run for laptop power after the first high-contention mixed-roster EEVDF diagnostic passed. At that checkpoint, one of 18 diagnostic assignments was complete. The first B2 attempt was interrupted and contributes no sample. The supervisor exited, the kernel reported `sched_ext` disabled, and the five unfinished native client directories were archived alongside their workspaces. The host retains the checkpoint and event files, with a private copy in `../followup09-local-evidence/fixed-trajectory`. [Report at the pause](https://github.com/BeenoSun/CSE506-OS-project/blob/c51e7f378df4b61bb9681505a3a41f2dc84ffe13/docs/SCHEDULING_EFFECTIVENESS_RESULTS.md)

The pre-launch Linux suite passed 1,352 tests. At the pause, all 30 focused replay, HTTP, campaign, launcher and public-report tests passed. All 33 completed qualification, comparison and diagnostic event archives matched their checkpoint digests, and both public reports regenerated exactly from the retained data.

The laptop resumed on AC power. The controller retried the interrupted high-contention B2 assignment in a fresh session and completed the remaining 17 diagnostics. The pilot, five qualification settings, 27 clean comparisons and first diagnostic matched the saved checkpoint. Across all 18 mixed-roster diagnostics, 90 of 90 agent replays produced their accepted patches, 864 shell exits and 144 native patch actions matched, and the relays made zero outbound model requests. All 72 background workers received CPU time and made progress. The first high-contention EEVDF diagnostic preceded the pause, so the diagnostic repetitions span two host sessions. [Completed end-to-end results](END_TO_END_RESULTS.md#diagnostic-runs)

The endpoint records yielded 1,008 intervals for each of M1, M2 and M3, with 168 per policy and load. All tool starts followed response completion. At high contention, median M2/M3 in milliseconds was 832.81/657.35 under EEVDF, 919.61/746.83 under B2 and 915.92/732.64 under B3. Enabling preference modestly shortened both custom-scheduler medians. Their p95s increased from 1,301.51/1,002.38 to 1,329.01/1,035.27. [Transition measurements](SCHEDULING_EFFECTIVENESS_RESULTS.md#response-and-tool-transitions)

The common passive observer paired all 89,647 classified wakeups at moderate contention, with zero reported transport losses. REQUEST_READY wake-to-running p95 was 1.805 ms under EEVDF, 6.587 ms under B2 and 2.335 ms under B3. All nine high-contention passive streams reported `unexpected_passive_record`, leaving the high-contention EEVDF wake distribution unavailable. B2 and B3 retained their own in-kernel waking-to-running measurements. The report gives their distinct timing boundary, trace losses and observation limits. [Wakeup measurements and coverage](SCHEDULING_EFFECTIVENESS_RESULTS.md)

After the scheduler detached, the Linux release suite passed all 1,354 tests in 24.002 seconds. All 50 completed qualification, clean and diagnostic event archives matched their checkpoint digests. An independent pass reconstructed the endpoint intervals and eligible passive wake latencies from event timestamps and reproduced the published counts, medians and nearest-rank p95s. Both public reports regenerated from the retained evidence.

## Follow-up 10 — Live end-to-end evaluation

The December 8 native pilot completed 12 genuine Responses API requests and 11 tool calls under B3. All 12 terminal receipts identified `gpt-6.2-sol`, medium effort, standard reasoning and the default service tier. They accounted for 156,931 input tokens and 3,744 output tokens at $0.0979999. The kernel reported 1,956 TCP wake candidates, 11 helper-exit candidates and 5,249 policy admissions. The placement observer verified the assigned CPUs and scheduler, and the loader detached cleanly. [Implementation](IMPLEMENTATION_DETAILS.md#follow-up-10--live-evaluation) · [Live results](LIVE_EVALUATION_RESULTS.md)

All 40 assigned trials produced five native process intervals. The 20 paired blocks yielded 199 completed turns out of 200, zero native timeouts, and verified workload and service placement in every trial. One moderate-contention B3 agent recorded a provider-stream error after HTTP 200 and had no terminal usage receipt. Its observed interval and workspace stayed in the dataset. The B3 minus B1 mean paired makespan difference was +12.80 seconds under low contention (95% paired bootstrap interval −0.41 to +25.82) and −8.48 seconds under moderate contention (−25.71 to +16.33). [Trial receipts](evidence/followup10/status.json) · [Paired estimates](evidence/followup10/analysis.json)

Including the pilot, the ledger recorded 2,387 public API requests and 2,386 settled receipts totaling $18.2206878. The missing receipt retains a $9.46576 reservation, giving a $27.6864478 upper bound. The host returned to the default scheduler. The Linux build succeeded. The system Python release suite ran 1,362 tests in 20.089 seconds with one optional Matplotlib test skipped. With the completed grading evidence, the project's plotting environment passed all 1,362 tests in 15.364 seconds, including eight new tests for live accounting, forwarding, assignment, measurement and local grading recovery. [Ledger and settings](evidence/followup10/status.json) · [Live regression tests](../tests/test_live_evaluation.py)

SWE-bench accepted 192 of the 200 comparative submissions. Seven patches were unresolved, and the agent with the provider error submitted an empty patch. Both policies solved 49 of 50 low-contention cases. Under moderate contention, B1 solved 46 of 50 and B3 solved 48 of 50. One official pytest run passed its two regression tests and all 68 preservation tests before a Docker reporting error. A serial regrade of the identical 2,737-byte patch confirmed acceptance. The independent audit reconciled 199 official harness results and the empty submission. The pilot was graded separately and passed. [Grade audit](evidence/followup10/grading.json) · [Paired results](LIVE_EVALUATION_RESULTS.md)

The raw-receipt audit reconstructed all 41 trial receipts, checked 201 distinct clean workspaces, and reconciled every reservation with either terminal usage or the outstanding hold. All 200 comparative native lifetimes and placements, 400 service groups, and 80 moderate-contention workers passed their checks. An independent calculation reproduced both makespan intervals. Offline regeneration reproduced the report and all four public evidence files byte for byte. [Native, service and worker checks](evidence/followup10/distributions.json) · [Trial and cost receipts](evidence/followup10/status.json)

### Follow-up 10 live high-contention update

The extension opened with 2,387 previous requests, $18.2206878 in settled usage and one $9.46576 reservation on the original ledger. The host and published original receipts matched. The first two balanced blocks completed all 20 native turns with the same source pins, Codex executable and scheduler loader as the earlier trial. All 16 continuous-worker lifetimes spanned the measured intervals. Across 99 full five-second windows, the lowest per-window utilization was 97.80%. [Frozen assignment and earlier balance](evidence/followup10/status.json) · [High-load measurement method](IMPLEMENTATION_DETAILS.md#follow-up-10-high-contention-extension)

All 20 assigned arms produced a common five-agent timing interval. All 100 native executions finished within 360 seconds. The B3 minus EEVDF mean paired makespan difference was +15.816 seconds (95% whole-block bootstrap interval +2.742 to +31.155). Mean individual completion time increased by 11.187 seconds (+4.855 to +19.160). Median makespan was 135.375 seconds for EEVDF and 152.943 seconds for B3. All 20 trials met the three frozen pressure criteria. All 563 full five-second windows exceeded 90% CPU busy, with a minimum of 94.21%. The median trial-level runqueue delay was 2.086 ms for EEVDF and 4.006 ms for B3. [Paired estimates](evidence/followup10-high/analysis.json) · [CPU-pressure measurements](evidence/followup10-high/status.json)

SWE-bench accepted all 50 EEVDF submissions and 45 of 50 B3 submissions. Five B3 patches were unresolved. All 100 official grades matched the saved patches and test reports. The observed paired difference in acceptance was −10 percentage points for B3 (95% paired interval −16 to −4). The host audit verified all 100 native placements and lifetimes, all 200 service groups and all 80 continuous workers. [Official grades](evidence/followup10-high/grading.json) · [Host measurements](evidence/followup10-high/distributions.json)

All 1,212 new API requests settled at a cost of $9.204027. Including the earlier trials and pilot, settled usage reached $27.4247148. The single outstanding reservation from the earlier phase put the closing upper bound at $36.8904748. Peak exposure while requests were in flight was $59.9968877, within the $60 ceiling. Of the 1,212 new requests, 978 waited after a reservation refusal, accumulating 3,860.73 seconds across concurrent clients. Both policies completed every dispatch. [Ledger audit](evidence/followup10-high/distributions.json) · [Per-trial accounting](evidence/followup10-high/status.json)

The Linux build succeeded and all 1,367 tests passed in 16.280 seconds. An independent calculation reproduced the paired estimates and the ledger peak. Both offline report commands regenerated the combined report and evidence byte for byte, and the four original live evidence files matched their published versions. The host finished on the default scheduler. [Combined live report and reproduction commands](LIVE_EVALUATION_RESULTS.md) · [High-contention regression tests](../tests/test_live_high_evaluation.py)

## Follow-up 11 — Mechanism ablation and parameter sensitivity

The scheduler built on the evaluation laptop with three response budgets, three slice lengths and independent preference controls. The experiment freezes 48 offline trials in three randomized complete blocks. The default policy matched the pinned Follow-up 03 header across 65,536 decisions in two independent compilations. Both outputs had SHA-256 `2e15afac830af850dcac38d63f6f69fd696b6d309ea0873fc1fda57f6af7f79b`. The budget-1 and budget-8 fixtures also passed reset, debit, expiry, continuation and concurrency checks. [Methods](IMPLEMENTATION_DETAILS.md#follow-up-11--mechanism-ablation-and-parameter-sensitivity) · [Regression tests](../tests/test_design_sensitivity.py)

The pre-run Linux release suite passed all 1,373 tests in 15.780 seconds. An independent pass over two archived refined scheduler logs reconciled 485 revisions, 1,562 response admissions and 427 request admissions. The maximum observed response ordinal was four in each trace. These historical checks validate the new reducer. [Acquisition and analysis](DESIGN_SENSITIVITY_RESULTS.md)

The new extractor also reproduced the reported high-contention B3 diagnostic distributions from all three Follow-up 09 archives. It recovered 168 M2 samples at 915.92 / 1,329.01 ms median / p95, 168 M3 samples at 732.64 / 1,035.27 ms, 26,868 response wake pairs and 141 request wake pairs. At the implementation checkpoint, the host had opened its administrator dialog and had yet to attach the new scheduler. [Historical diagnostic measurements](SCHEDULING_EFFECTIVENESS_RESULTS.md) · [Follow-up 11 checkpoint](evidence/followup11/analysis.json)

After desktop authentication, both attachment checks passed. The first randomized block completed all 16 configurations and all 80 frozen replays. The independent audit verified both classifiers and the assigned admissions in every trial, including 7,124 classified response wakes with zero preferred response admissions in the high-load request-only arm. All ten high-load trials met the frozen pressure thresholds. At requested slices of 1, 2 and 4 ms, continuous B2 workers received 1.945, 2.881 and 4.711 ms per scheduled execution. B3 workers received 1.944, 2.882 and 4.705 ms in that block. [Measurement results](DESIGN_SENSITIVITY_RESULTS.md)

All 48 original trials and all 240 native replays passed. The independent host audit reconstructed 421,970 paired classified wakes, 2,688 M2 and 2,688 M3 intervals, 2,304 matching shell exits and 384 matching native patch operations. The 192 workers supplied 2,474,554 timed scheduled executions. All 30 high-load trials met the frozen pressure thresholds. There were no outbound inference requests, lost policy events or unresolved patches. The runtime trace reported four drops, and the common observation limit omitted 27,467 wake enqueues. [Original data and within-block contrasts](evidence/followup11/analysis.json)

With the original high-load 2 ms slice, enabling both preferences shortened mean paired makespan by 0.886 s. The corresponding changes in the median response and request wake delays were −3.477 and −5.412 ms. A 1 ms requested slice shortened makespan relative to 2 ms by 3.430 s for B2 and 3.165 s for B3. A 4 ms slice increased it by 5.486 and 6.712 s. The response debit reconstruction observed exact maximum ordinals of 1, 4 and 8 for the requested budgets. [Timing and admission results](DESIGN_SENSITIVITY_RESULTS.md)

In the three original moderate-load B2 trials, 3,684 of 171,883 window wake enqueues (2.14%) exceeded the recording limit, where the original B2 path also stops classifying. None of 346,983 high-load B2 enqueues crossed it. The approved 12-trial supplemental schedule uses the same four moderate-load configurations and an independently pinned loader that classifies beyond the limit in every arm. The original controller exited successfully before either supplemental smoke attachment. [Classifier control](IMPLEMENTATION_DETAILS.md#matched-moderate-load-classifier-control)

All 12 supplemental trials passed. The kernel classified 19,796 wake callbacks after the recording limit, including 5,321 response candidates. B2 classified 4,329 callbacks after the limit and granted zero preferred admissions. Enabling both preferences changed moderate-load makespan by +0.114, −2.874 and −1.647 seconds across the new blocks, averaging −1.469 seconds. The original moderate-load mean was +0.491 seconds. The two schedules ran in separate collection periods. [Matched results](DESIGN_SENSITIVITY_RESULTS.md#matched-moderate-load-signal-comparison) · [Matched trial evidence](evidence/followup11/matched-moderate.json)

Across all 60 trials, 300 of 300 native replays reproduced their independently accepted patches. The local verifier matched 2,880 shell exits and 480 native patch operations. The relays served 3,660 recorded exchanges with zero outbound inference requests. The supplemental host audit reconstructed 116,096 paired classified wakes, 672 M2 intervals and 672 M3 intervals. Each of the 48 supplemental workers spanned its trial. The Linux build succeeded, the host returned to its default scheduler, and the final release run passed all 1,375 tests in 16.182 seconds. Both public datasets and the combined report regenerated byte for byte. The earlier Follow-up 09 and 10 evidence matched the starting commit. [Results and reproduction](DESIGN_SENSITIVITY_RESULTS.md)

## Results preparation 01 — End-to-end performance figure

The paper figure uses 390 verified replay completions from 78 trials and 299 completed live turns from 60 trials. One moderate tool-light replay trial failed per policy. One moderate B3 live turn failed and its exit stayed in the trial makespan. Under high contention, median B3 makespan relative to EEVDF was 1.175× for tool-heavy replay, 1.204× for tool-light replay, 1.194× for mixed replay and 1.130× for the live mixed roster. The live high-load mean paired difference was +15.82 seconds with a 95% interval of +2.74 to +31.15 seconds. The preparation used only archived measurements. [Figure and data summary](figures/end-to-end/README.md)

An independent check reproduced all 27 replay boxes, their 41 outliers, all 45 task references and all nine replay makespan references. All six live makespan ranges and every paired estimate matched the published receipts and analyses. The four panel PDFs and legend contained embedded vector fonts, and all page text and timing marks fit their bounds. A second offline render reproduced all five PDFs and the combined preview byte for byte. The Linux build succeeded and all 1,378 tests passed in 15.872 seconds. [Figure regression tests](../tests/test_end_to_end_figure.py) · [Published statistics](figures/end-to-end/plot-data.json)

### Main-text revision

The four paper panels now display low and moderate contention. They cover 255 replay completions from 51 trials and 199 live completions from 40 trials. All 26 replay and seven live individual-time outliers fit on the axes. The 22 makespan diamonds mark the policy medians. All 33 supporting makespan ranges across the three loads reconciled with the 138 original trial measurements, and every live paired estimate matched its source. [Main-text figure](figures/end-to-end/README.md#main-text-figure) · [Full-range results for Discussion](figures/end-to-end/README.md#full-range-figure-and-supporting-statistics)

Both versions regenerated byte for byte. All five revised PDFs contain embedded fonts and vector marks, and the axis labels fit within their page bounds. The paper legend occupies a single 183.36 × 10.90 pt row labeled B1 EEVDF, B2 Shared FIFO and B3 Ours. The final Linux suite passed all 1,380 tests in 16.220 seconds. [Renderer regression tests](../tests/test_end_to_end_figure.py)

The three main-text replay PDFs now label the y-axis at 0.96, 0.98, 1.00 and 1.02. Text extraction confirmed those four ticks in each export, and all five figure tests passed. [Updated preview](figures/end-to-end/main-text/preview.png)

## Results preparation 02 — Archived dispatch queue lengths

Six validated B3 mixed-roster replay archives supplied the original queue histograms. Both shared queues were occupied in 57,028 of 822,064 dispatch observations at low contention (6.94%) and 112,666 of 873,272 at moderate contention (12.90%). The conditional normal-queue median/p95 was 3/7 and 3/8 tasks, respectively. The preferred queue measured 2/4 and 1/4 tasks. All four overflow bins were empty. [Archived figure and counts](figures/scheduling-effectiveness/README.md#archived-follow-up-08-marginal-statistics)

An independent check expanded the archived integer counts, reproduced all 260 pooled bins and cumulative counts, and verified all four median/p95 pairs. The host archive and its retained copy produced byte-identical data, PDF and PNG. Rendering from the published data reproduced both figures. The vector PDF embeds its font and the axis labels fit within the page. The Linux build succeeded and all 1,383 tests passed in 16.024 seconds. [Figure regression tests](../tests/test_queue_length_figure.py)

## Follow-up 12 and results preparation 02 — Joint queue occupancy

All six assigned offline trials passed their five-client fixed-trajectory checks, enrollment and cleanup. Both queues contained work in 57,158 of 822,517 dispatch observations at low contention (6.95%) and 113,598 of 897,013 at moderate contention (12.66%). The preferred queue was shorter, equal or longer in 40,261, 7,664 and 9,233 qualifying low-contention observations and in 88,860, 13,593 and 11,145 moderate-contention observations. All six trials reported zero queue read errors and zero outbound inference requests. [Report and paired heatmaps](figures/scheduling-effectiveness/joint-statistics.md)

An independent matrix reduction checked the six host receipt digests, both marginal projections, exact-order counts and displayed overflow cells. The ≥12 display bins retained all 24 low-load and 727 moderate-load tail observations. The simultaneous-overflow corner was empty at both loads. The two independent builds of the instrumented loader were byte-identical, and the existing Follow-up 11 build still produced its recorded digest. Rendering the published counts reproduced the vector PDF, PNG and report byte for byte. [Kernel measurement tests](../tests/test_joint_queues.py)

## Results preparation 02 — Wakeup latency

The 12 original mixed-roster B2/B3 archives supplied 116,483 matched classified wakeups. At moderate contention, B3 lowered observed P95 by 51.33% for RESPONSE_READY and 96.91% for REQUEST_READY relative to B2. At low contention, RESPONSE_READY P95 was 0.99% higher and REQUEST_READY P95 was 78.28% lower. The report retains exact P50 and P95 values, per-arm observation limits and all coverage counters. [Wakeup-to-running panel and statistics](figures/scheduling-effectiveness/wake-statistics.md)

An independent pass recomputed every interval from the retained timestamp pairs and reproduced all 16 plotted percentiles. Rendering from the mirrored archives and from the published statistics reproduced the PDFs and previews byte for byte. Both paper PDFs contain vector marks and embedded fonts, and all labels fit within the page bounds. The Linux build and all 1,389 regression tests passed in the final run (16.446 seconds for the test suite). [Panel tests](../tests/test_wake_latency_figure.py)

## Results preparation 02 — Workflow transitions and four-panel export

All 18 archived Follow-up 08 trials and 90 mixed-roster clients validated. Of 1,098 delivered exchanges, 1,008 issued tools. All 1,008 tool batches contributed both an M2 and an M3 interval. At moderate contention, B3’s M2 and M3 medians were 0.77% and 2.25% shorter than B2’s. Its P95s were 13.70% and 6.36% longer. At low contention, B3 reduced M2 P95 by 3.94% relative to B2 while M3 P95 increased by 16.23%. [Exact transition statistics and all B1/B2/B3 comparisons](figures/scheduling-effectiveness/panels/transition-statistics.md)

The Overleaf package contains four independent vector panels, a common heatmap scale, a shared scheduler/percentile key and a combined preview. Both wakeup PDFs and the combined preview now start the labeled log scale at 0.01 ms. An independent check reconstructed all 2,016 transition intervals from the endpoint flush and native lifecycle records and all 116,483 wakeup intervals from kernel timestamps. It reproduced all 40 plotted percentiles. Rendering from the archive mirror and from the published grouped data reproduced the exports byte for byte. The six Overleaf PDFs embed their fonts, use vector marks and keep all labels within their page bounds. The Linux build and all 1,391 tests passed. [Panels and preview](figures/scheduling-effectiveness/README.md#overleaf-panels) · [Regression tests](../tests/test_transition_latency_figure.py)

The workflow panel now labels the groups “LLM→tool” and “tool→LLM.” Both transition regression tests passed. PDF text extraction confirmed the labels, and a pixel comparison located all preview changes within those two labels. [Workflow PDF](figures/scheduling-effectiveness/panels/transition-latency.pdf)

## Results preparation 03 — Design sensitivity

All 27 selected original Follow-up 11 trials yielded five verified agent times and one makespan each. At moderate contention, budgets 1, 4 and 8 sent 11.66%, 22.05% and 28.25% of custom-queue admissions to the preferred queue. Median makespans spanned 86.99–87.69 s. At high contention, increasing the slice from 1 to 4 ms raised median makespan from 112.33 to 122.03 s for B2 and from 111.57 to 122.86 s for B3. The accompanying text reports the mixed latency and makespan outcomes from the 12 supplemental matched-classifier trials. [Caption and per-trial accounting](figures/design-sensitivity/README.md) · [Single-column figure](figures/design-sensitivity/combined.pdf)

An independent pass over the archived clocks and events reproduced all 135 durations, 27 makespans, nine sets of quartiles and 376,174 preferred admissions. A fresh extraction and render reproduced the public JSON, four PDFs and PNG byte for byte. All PDF pages contain vector marks and embedded type, and their text fits within the page bounds. The Linux build passed. All 1,395 regression tests passed in 24.05 s, including the new denominator, reconciliation, timing and plot checks. [Exact observations and source digests](figures/design-sensitivity/data.json) · [Figure tests](../tests/test_design_sensitivity_figure.py)

## Follow-up 13 — Scheduler overhead

The three moderate-contention B3 trials passed on their first attempts. All 15 agents produced accepted patches, matching 144 shell exits and 24 patch actions across 183 offline exchanges. The five-agent makespans were 85.62, 84.68 and 87.62 s. All 717 hook lifetimes matched kernel exit records, both readiness classes produced preferred admissions in every trial, all six active BPF programs had working runtime counters, and every trial detached cleanly. [Recorded measurements](figures/overhead/data.json) · [Setup and validation](OVERHEAD_RESULTS.md)

The pooled reference was 46.663 CPU-seconds after deducting the hooks from the native trees. Kernel programs used 2.701 s (5.79%). User-space support used 41.857 s (89.70%), including 41.158 s of lifecycle helper CPU after deducting their diagnostic tree scans. The independently timed notification portion of those helpers was 1.293 s. Separate arithmetic over the screened host receipts and loader user/system clocks reproduced both bar percentages. A second extraction and render reproduced the JSON, PDF and PNG byte for byte. The PDF contains vector marks and embedded fonts, and every label fits at single-column size. The Linux build and all 1,399 regression tests passed. [Figure](figures/overhead/overhead.pdf) · [Regression tests](../tests/test_scheduler_overhead.py)

## Follow-up 13 update — Isolated overhead

Two clean builds produced identical loader bytes (`3f3d772a…`). The isolated preference code reproduced all 65,536 compatibility-fixture transition records and passed the burst, continuation, expiry, budget and concurrent-claim checks. In real fork/exec tests the registered hook retained its PID and Codex output pipes through the scheduler stage, waited for the guard to exit, and propagated tool denials. The functional and frozen publishers produced identical wire messages across nine test events. The full unprivileged Linux suite passed all 1,413 tests, including the loopback tests. The original acquisition protocol hash and released figure files still match the prior release. [Isolation tests](../tests/test_isolated_scheduler.py) · [Accounting and rendering tests](../tests/test_isolated_overhead_report.py) · [Build pins](../experiments/followup13_isolated/pins.json)

All three first attempts passed on the five-agent roster at moderate contention. All 15 agents matched their frozen trajectories across 183 offline model requests. The guard exited before publication on all 717 authenticated lifecycle calls. Every one of the 159 request activations matched its PostToolUse opener, and all 183 response activations used a learned TCP class. The kernel recorded 67,394 response and 9,555 request admissions. Final host checks found sched_ext disabled and the BPF statistics sysctl at its initial value of zero. [Screened receipts](figures/overhead/isolated/data.json)

The pooled workload used 47.625 CPU-s. BPF used 2.658 CPU-s (5.58%), and isolated user-space support used 28.283 CPU-s (59.39%). The complete lifecycle path contributed 27.623 CPU-s (58.00%). The separate guards used 39.947 CPU-s. An independent sum over the host receipts reproduced the pooled costs to the nanosecond. A second extraction and render reproduced the JSON, vector PDF and preview byte for byte. [Preferred paper figure](figures/overhead/isolated/overhead.pdf) · [Report and accounting limits](OVERHEAD_RESULTS.md#isolated-scheduler-overhead--follow-up-13-update)

## Follow-up 14 — Video demonstration

The first full rehearsal on December 10 finished in **112.21 s from command invocation to exit**. The authenticated controller took 108.41 s, including 10.78 s of initialization, a 91.33 s workload makespan, 3.56 s of verification and 2.73 s of cleanup. All five native agents produced accepted matching patches over 61 replayed model requests, 48 shell exits and 8 patch actions. Outbound requests were zero. The monitor stayed in the fair class on service CPUs, and the independent terminal reader received all 18 progress reports before the final native exit. [Launch and narration guide](VIDEO_DEMO.md) · [Screened transcript](evidence/followup14/terminal.txt) · [Arrival times](evidence/followup14/terminal-timing.json)

The final 84,558 normal and 23,442 preferred admissions reconciled to 108,000 enqueues. Response readiness comprised 61 first activations and 9,638 refreshes. Request readiness comprised 54 activations. All 20 tracked processes exited, the scheduler detached, and sched_ext returned to disabled. All 19 demo tests and the full 1,432-test unprivileged Linux suite passed. [Verified run](evidence/followup14/summary.json) · [Tests](../tests/test_video_demo.py)

## Follow-up 15 — Public source preparation

A fresh checkout passed the kernel preflight, build and all 1,432 tests. The synthetic smoke test and independent verifier passed with preference off and on, and both runs detached. The history and GitHub audit found private machine and account details in tracked evidence, including screenshots. The audited repository remains private pending owner remediation. [Release findings and coverage](RELEASE_READINESS.md) · [Build and smoke commands](../README.md)

## Results preparation 01 and 02 — Vertical legends for Figures 3 and 4

At seven inches wide, Figure 3 saved 0.50 inches with the original four-line caption. Figure 4 saved 0.67 inches when the explicit heatmap denominator increased the reference caption from one line to two. Both typeset proofs fit across two columns, without clipped or overlapping labels. The 35 pre-existing figure and data files checked across the two preparations matched their original hashes. [Figure 3 preview and Overleaf instructions](figures/end-to-end/README.md#figure-3-with-a-vertical-legend) · [Figure 4 preview and Overleaf instructions](figures/scheduling-effectiveness/README.md#figure-4-with-vertical-keys)

Both Overleaf blocks compiled together as vector figures. The three new legend PDFs and two previews reproduced byte-for-byte in clean output directories, and the full 1,432-test suite passed.
