# Scheduler implementation details

## Follow-up 03 — transition-specific preference, 2026-12-05

`refined` changes how long a registered agent's threads can enter the preferred
queue. Both signals still arrive at `sched_waking`, before enqueue. Follow-up
02 found that a process often spent all 16 admissions while a model response
was still streaming. The refined policy gives later classified TCP wakes a new
allowance and gives the shorter post-tool continuation a separate rule.
In the previous control, adjacent TCP signals were a median 160 ms apart, with
five observed wake enqueues between signals at the median. Those counts guided
the initial burst size. Later enqueues and remote model behavior still vary
from one live run to the next. [Follow-up 02 evidence](PROCESS_PREFERENCE_RESULTS.md) · [Baseline intervals](evidence/followup03-design-baseline.json)

**Response to tool.** Each recognized TCP-readable epoll wake in an eligible
model epoch replaces the remaining allowance with **four admissions** and sets a
**one-second deadline** from the latest signal. Any enqueued thread of the
registered TGID can spend an admission, including a thread admitted earlier
in that burst. Exhaustion suspends preference until another qualifying wake. A successful
`PostModelRequest` closes model observation and leaves the remaining allowance
available to coordinator threads advancing toward the tool.

**Tool to request.** An exit-to-pipe-release wake from the authenticated
`PostToolUse` helper opens **one second of eligibility from the first signal**.
Any enqueue of a thread in the same registered TGID can receive preferred
service during this interval, without an admission cap. A second helper wake
leaves the original deadline in place. The next `PreModelRequest`, `PreToolUse`,
`Stop`, abandonment, failure or group exit revokes eligibility in either phase.
`process` and `single` retain their earlier rules. The two FIFO queues,
per-CPU alternating dispatch and requested 2 ms slice apply in every mode.
[Eligibility and dispatch](../src/scx_agent.bpf.c) · [Lifecycle](../src/runtime_control.c)

**Concurrent updates.** The current epoch selects the deadline and admission
rule for its registered target. A response epoch packs the latest signal time
as a nanosecond offset from publication, the signal revision, and the remaining
allowance into one 64-bit field. Refreshes and admissions use compare-and-swap
on this field. A delayed callback keeps the latest timestamp. The event records
the successful revision and balance before and after the change. This lets the
verifier replay each charge even when callbacks run concurrently. An unresolved
conflict after bounded retries leaves the operation unapplied and increments
`policy_conflicts`, which must be zero in a verified trial. Each epoch retains
its TGID and process lifetime until detach. [Policy state](../src/agent_shared.h) · [Event replay](../scripts/verify_refined_events.py)

**Queue depth.** With `--queue-depths`, each dispatch callback reads the normal
and preferred DSQ lengths in that order before trying either queue. It updates
per-CPU histograms for all samples and for samples where both reads were
positive. After detach the loader reports each CPU's histogram and their sum.
The comparison also isolates callbacks on the CPU shared by the two coding
agents and their two competitors. Queue depths count tasks waiting in the
two shared DSQs. A task already running or moved to a CPU's
local queue is outside those counts. The two reads occur in succession, so
another CPU may enqueue or dispatch between them. The resulting distributions
weight dispatch callbacks equally. They describe occupancy seen by the
scheduler at dispatch. They include work that could be ineligible on that CPU
and do not estimate how long each depth persisted.

The histogram has exact bins for 0 through 63 and an overflow bin for 64 or
more. Negative kfunc returns count as read errors. `increment_depth_bin`
increments the fixed overflow index for large values. For smaller values, a
64-bit index and an explicit `& 63` give the BPF verifier a provable array
bound. The first load attempt failed verification with a variable index and
started no workers. The corrected program attached on this host. Separate
maxima retain the exact deepest observation. [Kernel sampler](../src/scx_agent.bpf.c) · [Load rejection](evidence/followup03-verifier-rejection.json)

The analyzer pools sample counts, reports nearest-rank median and p95,
distinguishes an empty
cohort from zero depth, and bounds a percentile inside an ambiguous overflow
bin. Verification checks both histograms against the dispatch count and rejects
read errors. Each CPU times its first sample and every 64th sample thereafter.
The interval starts after the per-CPU map lookup and covers the two queue reads
and histogram updates. This estimates sampling cost on the timed path. The
queue measurements never enter the dispatch decision.
[Histogram checks](../scripts/queue_depths.py)

**Reproduction.** `run_preference_trials.py --comparison refinement` runs
`off`, `process`, `refined` on the same `intervals` and `ledger` fixtures with
two ordinary CPU workers, then repeats the modes in reverse order. The same
queue sampling and wake classifier are enabled in every real trial. The
comparison includes every classified TCP wake and records whether it fell
inside an eligible epoch and which queue admitted it. Each matched enqueue and
first running callback gives a queue wait. Elapsed time from signal to next
hook also includes streaming and runtime work. The reports give task completion
and competing-worker progress alongside these timings. [Benchmark commands](../README.md) · [Refinement results](PREFERENCE_REFINEMENT_RESULTS.md) · [Progress](PROGRESS.md)

## Follow-up 02 — process-level scheduling preference, 2026-12-05

The policy operates at enqueue. It can give a Codex process preferred service
after either of two signals first identified in Follow-up 01. A TCP receive
path through socket readability and epoll in a model window signals
`RESPONSE_READY`. In a continuation window, a pipe-release-to-epoll wake during
exit of the authenticated `PostToolUse` helper signals `REQUEST_READY`. The
first can precede completion of a streamed response. The second occurs after
the initial tool result has already reached Codex. Each signal identifies the
actual awakened TID and registered TGID. Several threads of that TGID may need
to run before the next model or tool boundary. [Classifier evidence](SIGNAL_TIMING_RESULTS.md)

The runner's `--real-policy` option selects `off`, `single` or `process` and
enables both kernel wake-path classification and synchronous lifecycle hooks
in all three modes. The runner supplies the same restricted Codex invocation,
two foreground coding workloads and two ordinary CPU workers. The experiment
runner and scheduler loader run as root. Codex and the workers run
under the selected non-root UID on the same CPU. [Restricted runner](../scripts/run_restricted_demo.py)

**Hook lifecycle.** Each policy-mode hook holds its per-agent guard lock and
sends a `POLICY` boundary before changing the observation window. The message
carries the target TGID, a hashed key, monotonic hook-entry time, and an action.
The controller authenticates the Unix datagram sender and checks it against the
registered process lifetime. A matching typed `BEGIN` from the same helper
identifies which model or continuation window may activate preference. A
successful `PostModelRequest` can close its observation window while leaving
preference active until `PreToolUse`, `PreModelRequest`, `Stop` or abandonment.
This covers coordinator execution between the model outcome and the next hook.
Model and tool successes must match a preceding accepted event's key. Failures,
denials and overlap publish `abandon`. The hook records the controller's
monotonic publication/commit times and checks its per-target acknowledgement
sequence. When the last thread exits, `sched_process_exit` revokes the TGID's
preference. The controller reaps the process through its pidfd and clears any
remaining observation window or preference gate.
[Hook](../scripts/restricted_hook.py) · [Controller](../src/runtime_control.c)

**Policy state.** The final build uses two BPF hash maps. `preference_states`
maps each eligible TGID to its current window ID. `policy_epochs` maps that
ID to the owning TGID and start ticks, the expected candidate, the opening
helper's identity, the activation time and the shared admission counter.
The controller creates the epoch with `BPF_NOEXIST`, installs the TGID gate,
then publishes the observation window. If that final write fails, the controller
attempts to remove the gate and retries a failed removal before accepting the
next transaction for that process. Each attachment can allocate
up to 8,192 epochs on demand. Exhaustion fails the new publication. The maps
are unpinned and their entries are released at teardown.

A scheduling callback reads the TGID's current ID once and checks that the
epoch belongs to that process lifetime. Closing a transition removes the gate.
An enqueue already in flight can finish against the old epoch. Its counter
remains allocated until teardown, so the enqueue cannot consume the next
transition's allowance. Opening a new transition always uses a fresh ID.
`sched_waking` captures the observation window for that wake and consults the
attachment's stack-class cache. Continuation activation also checks the waker's
TGID and start ticks against the helper recorded in the epoch. An unknown stack
ID becomes eligible on a later hit after the loader publishes its class. In `single`
mode, the matching awakened thread may claim one preferred wakeup enqueue for
that signal. In `process` mode, the first qualified wake atomically sets the
activation time before enqueue. Subsequent enqueues of threads sharing the
verified TGID can claim preferred admissions, including slice re-enqueues.
A tool subprocess has its own TGID and stays on the ordinary queue.
[Shared policy state](../src/agent_shared.h) · [Loader](../src/scx_agent.c)

In `process` mode, one epoch allows up to **16 preferred admissions across the entire process**.
The admission count is shared and updated by compare-and-swap. At a requested
2 ms per admission, the cap represents up to 32 ms of requested slices. A task
can block or be preempted before using its slice. A fixed **five-second expiry**
starts at the first classified wake. Repeated stream signals leave both the
count and expiry unchanged, including after the epoch spends its last slot.
In Follow-up 01, the first live TCP signal preceded the next model-window
endpoint by 1.8 seconds at the median, with 69 subsequent wake enqueues at
the median. The cap limits interference when TCP readability starts early in a response,
and expiry bounds late admissions if a hook fails to arrive. A cap event is
emitted on the last allowed admission. Expiry becomes observable when an
enqueue attempts a claim after the deadline. [Baseline counts](evidence/followup02-design-baseline.json) · [Policy admission logic](../src/agent_shared.h)

**Dispatch.** Enqueue selects the ordinary or preferred dispatch queue and
requests a 2 ms slice. After a preferred dispatch the next dispatch on that CPU
tries the ordinary queue first. An empty or ineligible queue allows the other
queue to supply work. A phase boundary affects future enqueues. Work already
inserted retains its queue membership. [BPF scheduler](../src/scx_agent.bpf.c)

**Comparison.** The exploratory build kept mutable counters directly in the
TGID map. It ran `off`, `single`, `process`, `process`, `single`, `off` in
two blocks. The final build uses the separate gate and epoch maps described
above. Its confirmation uses one `off`, `single`, `process` block. The
comparison reports each build separately. [Exploratory build](https://github.com/BeenoSun/CSE506-OS-project/commit/9e529334c20aef4315e7a59ca57acb3cd8392fe5) · [Six-trial comparison](evidence/followup02-comparison.json)

Both experiments use the same `intervals` and `ledger` fixtures on a fixed
CPU. `run_preference_trials.py --blocks 1` runs the confirmation order and
`--blocks 2` runs both orders. The runner checks the loader hash between
trials, saves each run separately, and finishes with the synthetic scheduler
regression. The verifier joins policy events, target
identity, classifier signals and authenticated boundaries. The comparison
reports task outcomes, transition timing and ordinary worker progress. The
workers record CPU time and elapsed loop time, allowing service to be compared
across runs of different lengths. Running the same public fixtures controls
the inputs. Independent model calls can still produce
different tools, token counts and remote wait times. [Batch runner](../scripts/run_preference_trials.py) ·
[Trial verifier](../scripts/verify_process_preference.py) · [Comparison](../scripts/compare_process_preference.py)

The exact commands, retained evidence, and measured results are in the
[progress log](PROGRESS.md) and [process preference results](PROCESS_PREFERENCE_RESULTS.md).

## Follow-up 01 — identifying wake paths before enqueue, 2026-12-04

The follow-up asks whether a real Codex thread waking during a model or tool
phase carries enough information for a decision at enqueue. A hook identifies
the logical phase, but a thread can wake many times in that phase. Capturing the
kernel call stack at `sched_waking` distinguishes several causes of the wake
while preserving the target TID and its subsequent enqueue and running times.
Every real task in Follow-up 01 used the ordinary queue. Its control provided baseline timings.
The first two `--wake-paths` captures record stack IDs for retrospective
classification. The third trial uses `--classify-wakes` to test which candidate
wakes the scheduler can identify during execution. The flag also enables
`--wake-paths`, so the subsequent analysis can check each live observation.

1. The runner launches two unprivileged Codex processes in separate workspaces
   with ordinary CPU workers on the same CPU. Its six inline command hooks call
   `restricted_hook.py` with per-agent log and guard state and a shared control
   socket. `PreModelRequest` and `PostModelRequest` delimit attempts.
   `PreToolUse` and `PostToolUse` delimit supported calls and drive the foreground
   guard. `Stop` records the turn boundary and `SubagentStart` flags unexpected delegation.
   During live classification the hook appends `model`, `tool` or `continuation`
   to a BEGIN marker. The controller authenticates the sending hook's PID and
   UID from the Unix datagram credentials, checks its ancestry against the
   registered target and reads its start ticks from procfs. It publishes the
   phase, opener PID and opener start ticks together in the BPF window.
   Overlapping model and tool activity uses an untyped window. The control and
   retrospective runs use the original WATCH, BEGIN and END messages.
   [Runner](../scripts/run_restricted_demo.py) ·
   [Hook](../scripts/restricted_hook.py) · [Controller](../src/runtime_control.c)
2. With `--wake-paths`, `runtime_waking` filters the wake by target and active
   window, then calls `bpf_get_stackid` on the waker's kernel stack. It records
   capture completion time, waker identity and ancestry in target task storage.
   `observe_runtime_enqueue` consumes the wake on a wakeup enqueue, and
   `observe_runtime_running` completes the pair for that TID. The stack map
   holds up to 2,048 entries of 48 frames. After detach the loader resolves
   referenced IDs to kernel symbol names and records capture errors, missing
   symbols and depth limits. A successful capture makes an ID available before
   enqueue. The first two captures assigned path names after detach. The third
   trial lets the loader learn stack classes from earlier enqueues during the
   same attachment. At `sched_waking`, BPF looks up the captured stack ID. A
   known TCP-readability-to-epoll class in a model window marks a transport
   opportunity. An exit-to-pipe-release-to-epoll class in a continuation window
   marks a continuation only when the waker has the opening hook's PID and
   start ticks. Unknown IDs and failed captures yield no candidate. The callback
   saves the candidate in the awakened thread's task storage before recording
   capture completion. Enqueue and running records carry the decision through
   to offline verification. Each attachment starts with an empty class cache.
   [BPF callbacks](../src/scx_agent.bpf.c) · [Loader](../src/scx_agent.c)
3. The analyzer looks for TCP receive/readability leading to an epoll wake during
   a model wait and for tool output, descriptor release or child exit during a
   tool call. It compares each candidate with the next observed hook and
   distinguishes known hook helpers using process lifetimes. A periodic procfs
   sample counts established TCP sockets owned by each target and watched for
   epoll input. It records counts, timestamps and sampling errors. Individual
   socket ownership at wake time, response contents and the application work
   performed by the awakened TID remain unknown.
   [Timing analysis](../scripts/analyze_signal_timing.py) ·
   [Socket inventory](../scripts/socket_inventory.py)

**Codex CLI 0.169.0.** Each invocation enables `hooks` and uses
`exec --ignore-user-config` with `--strict-config`. Both `agents.enabled` and
`features.multi_agent` are false. The disabled `features` flags are `apps`,
`plugins`, `browser_use`, `computer_use`, `image_generation`, `goals`, `memories`,
`async_compaction`, `code_mode` and `shell_snapshot`. The runner sets
`web_search="disabled"`, `mcp_servers={}` and
`sandbox_workspace_write.network_access=false`. The CLI version and applied
restrictions are recorded for each trial. [Configuration](../scripts/restricted_config.py) ·
[Installed-CLI checks](../tests/test_restricted_config.py)

The CLI rejects the top-level keys `parallel_tool_calls` and
`model_supports_parallel_tool_calls` and ignores the user opt-out for unified
exec. The guard serializes supported calls through the original `PostToolUse`,
including commands that require `write_stdin` polling. It rejects explicit
detach syntax. Arbitrary child programs and specialized tools limit that
coverage. Model hooks report attempts, and the verifier checks for overlap per
registered agent. Sandboxed command networking and the Codex model connection
have separate scopes.

From the repository root, after `make`, use a fresh output directory for each
trial. This command requests live classification. Use `--wake-paths` alone
for retrospective capture or omit both flags for the control.

```bash
sudo python3 scripts/run_restricted_demo.py --uid "$(id -u)" --codex "$(command -v codex)" \
  --workloads intervals ledger --classify-wakes --output docs/evidence/classify-wakes-example
python3 scripts/analyze_signal_timing.py docs/evidence/classify-wakes-example
```

The measured lead times, coverage, ambiguous cases and control comparison are in
the [signal timing results](SIGNAL_TIMING_RESULTS.md). The [progress log](PROGRESS.md)
records the actual trial commands and test evidence.

## Historical restricted concurrent coding implementation — 2026-11-11

The November round extended the real Codex observer into a reproducible experiment with
independent coding agents, disposable source projects, foreground tool guards,
and separately identified model, tool and continuation phases. The runner keeps
Codex unprivileged and uses the existing `agent_demo` scheduler without granting
real-agent preference. The first concurrent trial repaired both Python projects:
each agent completed six real model attempts and five tools, and its changed
implementation passed independent acceptance. Strict verification matched 2,122
wake/running pairs across 24 target threads with no dropped records. Phase
boundaries make candidate signals measurable; they do not identify a
response-processing thread by themselves. The aggregate results and executed
commands are recorded in the [November progress log](https://github.com/BeenoSun/CSE506-OS-project/blob/38df078a0ccaa78f5857e606730f37874c4b328d/docs/PROGRESS.md).

The previous request-window implementation and its 189-pair demonstration are
preserved at [commit 8fcd9f6](https://github.com/BeenoSun/CSE506-OS-project/blob/8fcd9f6bd950b11202d4e984e3ae66179e88e5a8/docs/IMPLEMENTATION_DETAILS.md).
The November continuation trace and the earlier model-only trace below are
explicitly identified by their evidence directories.
The synthetic readiness scheduler and both callback screenshots remain intact.

## Chosen design and scheduling questions

| Candidate | Useful information | Remaining limitation / decision |
| --- | --- | --- |
| B: one outstanding request plus its next process wake | A known agent is attempting inference | Streaming, timers, helper completion and several executor threads remain possible; no first-wake boost |
| B: `PostModelRequest` | The runtime reports an attempt outcome | The runtime and helper have already executed; no guaranteed signal before useful response processing |
| B: waker context matching the Pre hook helper | A particular kernel execution context accompanies a wake | Context is not semantic causation; hook completion may be bookkeeping |
| A: `PostToolUse` to the next model boundary | Tool output exists and subsequent coordinator work can be measured | Another tool, a final answer or internal bookkeeping may intervene; implemented as a selective observation phase |
| A: prefer all time executing tools | An agent has local work | Remaining work and criticality are unknown; rejected blanket local preference |
| Decode transport traffic or patch the installed runtime | Potentially richer transport/runtime events | Transport completion is not application continuation readiness; no global interception or runtime modification in this round |

The practical refinement is **phase-aware observation**, with an explicit tool
call identity and state reconstruction. It adds information at a useful A-side
prerequisite boundary without guessing a preferred TID. For B, multiple real
coding attempts can now establish how many target wakes occur before the outcome
hook and whether the first wake context repeatedly matches an instrumentation
helper. These remain observations, not a trained readiness predictor or a latency
comparison. A single logical request still runs in a multithreaded Codex process.

The November trials used CLI 0.167.1. Its supported model hooks identify attempts and
outcomes; tool hooks identify local calls and their output boundaries. Bash,
`apply_patch` and ordinary local function tools use the tool hook path. Unified
exec can return a running session; its later `write_stdin` completion delivers
the original Post hook without a new Pre hook. Hosted tools and some specialized
paths do not share that coverage. [Official hook behavior](https://learn.chatgpt.com/docs/hooks)

## Restrictions: configuration, guards and observation

[`restricted_config.py`](../scripts/restricted_config.py) supplies single-invocation
overrides with `--strict-config`; no global installation, user configuration or
credential is rewritten. The runner also uses `exec --ignore-user-config`, an
empty disposable project, `--no-daemon`, `--ephemeral`, and `-a never`.
The installed parser was checked rather than assuming that an arbitrary TOML key
controls runtime behavior. Supported settings are described in the
[configuration reference](https://learn.chatgpt.com/docs/config-file/config-reference).

| Restriction | Mechanism | What must still be checked |
| --- | --- | --- |
| No native subagents | `agents.enabled=false`, `features.multi_agent=false`; guard denies agent/unknown tools | SubagentStart and CLI event records must show none; arbitrary nested processes are not ruled out by a feature flag |
| At most one outstanding model attempt | Subagents, goals and asynchronous compaction disabled | Reconstruct actual Pre/Post pairs; model hooks cannot veto an overlapping request |
| Sequential foreground tools | Per-agent locked Pre/Post tool state denies a second supported tool while one is active | No supported global parallel-tool switch was found; specialized bypass paths are outside this guard |
| No detached agent work | Explicit prompt; deny obvious `&`, `nohup`, `setsid`, `disown`, `bg`, `coproc`, `systemd-run`, `tmux`, `screen` forms | Shell syntax checks are not a proof about arbitrary programs; bounded process sampling has gaps |
| No unrelated web/API/MCP work | Native web/apps/plugins/browser/computer/image features disabled; empty MCP configuration; sandbox command networking denied | Command sandbox restrictions do not constitute packet-level proof for the model/control plane or erase managed configuration |

`features.code_mode=false` narrows the local tool surface. The supported
`workspace-write` sandbox permits edits only in the controlled workspace and
turns command network access off; generic `/tmp` and environment temp directories
are excluded from writable roots. Shell snapshotting and login shells are disabled.
The runner does not change the selected model, provider or authentication settings.

The parser rejected `parallel_tool_calls` and `model_supports_parallel_tool_calls`
as top-level settings. This installed version ignores a user opt-out from unified
exec, so the implementation does not advertise `unified_exec=false` as enforcement.
A running command remains active in the guard until its original PostToolUse;
the agent is instructed to poll it before starting another command.

The tool guard is a cooperative experiment restriction, not a hostile-code
security boundary. A denial is recorded as prevention, not as proof the rejected
tool executed. Actual model overlap, an unmatched outcome or a subagent start is
an evidence violation. Model/tool overlap is different: one model attempt and one
tool may coexist without violating either per-kind concurrency limit. The phase
machine records that condition explicitly rather than silently assuming it away.

## Source map and execution flow

| Source | Main responsibility |
| --- | --- |
| [`run_restricted_demo.py`](../scripts/run_restricted_demo.py) | `command_for`, `launch_agent`, `main`: concurrent pair, fresh projects, bounded root loader, unprivileged acceptance and ordinary workers |
| [`restricted_config.py`](../scripts/restricted_config.py) | `config_arguments`, `restrictions_manifest`: supported scoped settings and enforcement limits |
| [`restricted_workloads.py`](../scripts/restricted_workloads.py) | `prepare`, `validate`, `bounded_run`: public faulty projects and independent acceptance checks |
| [`restricted_hook.py`](../scripts/restricted_hook.py) | `collect`, `advance`, `selected_phase`, `change_phase`: metadata, tool guard and logical activity-to-window mapping |
| [`run_real_demo.py`](../scripts/run_real_demo.py) | Shared `run_task`, identity registration, stream sanitization, deadline and request-budget handling |
| [`codex_exec_child.py`](../scripts/codex_exec_child.py) | Drop-in unprivileged launcher: affinity, SCHED_EXT, pre-exec registration gate; ordinary CPU-worker mode |
| [`codex_hook_probe.py`](../scripts/codex_hook_probe.py) | Shared ancestry checks, safe metadata, authenticated bridge and owned-file append |
| [`restricted_processes.py`](../scripts/restricted_processes.py) | Bounded descendant identity sampling and pidfd-based cleanup helpers |
| [`verify_restricted_demo.py`](../scripts/verify_restricted_demo.py) | Independent logical state replay, hook/controller/kernel joins, acceptance and candidate analysis |
| [`src/runtime_control.c`](../src/runtime_control.c) | Existing WATCH/BEGIN/END credential, ancestry and lifetime validation |
| [`src/scx_agent.bpf.c`](../src/scx_agent.bpf.c) | Existing target wake/enqueue/next-running observation and unchanged scheduling policy |

```mermaid
flowchart LR
    R[Root runner and BPF loader] --> A[Two independent unprivileged Codex processes]
    A --> W[Separate disposable coding projects]
    A --> H[Actual model and tool hooks]
    H --> G[Per-agent locked activity state and tool guard]
    G --> C[Existing authenticated BEGIN and END protocol]
    C --> K[Target TGID wake and per-TID next-running traces]
    W --> T[Independent unprivileged acceptance checks]
    K --> V[Reconstruct phases and compare candidate signals]
    T --> V
```

### Launch and workload validity

Each Codex process and the two unrelated CPU workers run with the selected
nonzero UID/GID, no supplementary groups, a fresh process session and one selected
CPU. The wrapper joins SCHED_EXT policy 7, then pauses only before exec. Its root
parent registers the direct child using WATCH and releases startup; exec preserves
PID and start ticks. No synthetic producer or gate is inserted into tool execution
or the real model path. The root loader remains outside the experimental EXT tasks.

The fixture set contains Python closed-interval normalization, a Python CSV ledger
with exact integer-cent totals, and a C fixed-capacity FIFO ring buffer. Each starts
with faulty implementation code and public failing tests, requires file changes,
and requests regression tests and reruns. The projects use installed compilers,
make and the Python standard library. Different pairs and repeated trials can
exercise request/tool sequences without exposing private source or prompts.

Task completion is not enough to call the coding workload successful.
`restricted_workloads.validate` copies only designated implementation files into
another fresh directory and runs independent acceptance checks as the normal user.
For C it preserves the public header and compiles with warnings treated as errors.
It reports implementation hashes, changed filenames, return codes and timeouts;
raw model output and test text are discarded. Accepted implementation files from
these public fixtures are retained for review. The verifier requires both a
successful Codex turn and changed implementation that passes independent checks.

The default bound is 180 seconds per agent, up to 16 observed model attempts,
220 seconds for the shared task deadline/ordinary workers, and 240 seconds for
the loader. Request counts are polled every 250 ms: termination is a practical
usage bound, not an atomic API quota, and another attempt can start before it
is detected. Commands and exact bounds are recorded in each trial's `run.json`.

### Hook guard and phase state

Every configured handler is a synchronous command with a five-second timeout.
`restricted_hook.py` takes `--output`, `--state` and `--socket`. Its private state
file uses `O_NOFOLLOW`, ownership checks and `flock`; the lock covers the logical
transition, controller acknowledgements and metadata append. State files are
separate for each agent, so independent agents are not serialized together.

The guard allows canonical Bash, `apply_patch` and `update_plan` calls. It denies
unknown tools and obvious detached shell syntax before execution using the
supported PreToolUse JSON denial response. A generic local tool is not allowed
merely because it has an innocuous name. Known guard failures also deny PreToolUse;
model hooks remain diagnostic because their output cannot block inference.

The logical request key remains the hash of session, turn and optional agent ID.
Tool events add a hash of `tool_use_id`, a key binding session/turn/tool-call ID,
a canonical tool name, optional command SHA-256 and an output-presence boolean.
No raw tool arguments, patch content or tool output enters hook metadata.

`advance` updates active model attempts and the accepted active tool. The selected
phase is computed as follows:

| Logical activity after event | Observation phase |
| --- | --- |
| Model active, no tool active | `model` |
| Tool active, no model active | `tool` |
| One or more model attempts and an active tool | `overlap` |
| Tool completed; neither model nor tool active | `continuation` |
| Neither activity nor pending continuation | No window |

PostToolUse establishes a continuation candidate, not proof that inference is
next. A subsequent PreToolUse or PreModelRequest ends that candidate; Stop closes
it when the turn ends. Stop with unfinished activity is a violation, even though
its window is closed for cleanup. SubagentStart is logged as a violation; it is
not falsely described as vetoed by that notification hook.

`change_phase` closes an old window and opens the new phase only when the selected
phase changes. Each opening has a unique stage key hashing logical identity,
phase, active tool key and local transition sequence. A hook record contains
`phase_before`, reconstructed `activity` afterward, `guard` decisions/violations,
and an ordered `bridges` list. Each bridge retains the original authenticated
BEGIN/END reply fields plus a phase label. An overlap phase therefore requires
no new BPF ABI and no assertion that independent logical activities are exclusive.

### Controller and kernel protocol remain unchanged

This round reuses the existing runtime observer; it adds no real priority map
writes and no new BPF scheduling decision. WATCH requires a root sender and a
non-root direct child. BEGIN/END require the selected UID, same-UID helper ancestry,
the registered target's process start ticks and a matching key. The helper's own
PID is never substituted for the Codex TGID. These procfs checks support a bounded
trusted-user experiment; they are not pidfd-atomic authorization against hostile
processes or proof that user-supplied offline logs are authentic.

The controller still handles at most 16 watched targets. Each TGID window has a
120-second lease and at most 2,048 observed wake pairs. The initial 512-pair cap
was exhausted in two coding trials; those incomplete traces are retained, and
both affected workload pairs were repeated successfully with the larger bound. `runtime_waking` attaches at
`tp_btf/sched_waking`; matching target task storage records the actual waking TID
and current kernel PID/TID context. `observe_runtime_enqueue` accepts only real
`SCX_ENQ_WAKEUP` events, copies the window ID and sequence, and emits an enqueue
record. `observe_runtime_running` emits the next running callback for that exact
TID. Ring/task-storage failure, missing wake provenance and pending overwrite
count as dropped attribution; exhausted windows are separately counted.

A tool phase currently observes the **Codex coordinator TGID**, not all of its
compiler, test or shell descendants. An inherited scheduling policy is not an
identity join for those children. The process-tree helper can inventory bounded
PID/PPID/start-time/UID/policy/executable-basename metadata. Restricted runs enable
this per-second inventory in `run_task`, traversing children of all observed
threads up to the 256-process bound. After group cleanup, accumulated sampled
lifetimes are checked by start time and UID and cleaned up using pidfds. Sampling
errors and truncation are retained; a sample can miss short-lived or reparented
descendants. A different process group or session alone is not a detached-job
finding, because foreground tool runtimes can legitimately create both.
Neither those samples nor coordinator wake counts reveal a tool's remaining CPU
work or prove the absence of every detached child.

The first trial's samples included internal `codex` and `codex-code-mode-host`
helpers even with native agents and model code mode disabled. Executable basename
alone is therefore not a subagent finding. The policy-0 sample for each agent was its own Python launcher before it
enrolled in EXT and execed Codex. Recorded task_start identities and subsequent
Codex thread snapshots used policy 7. Participation claims apply to verified target identities, not every
process in the subtree.

Publication is an interval between the controller's pre-update and post-update
clock samples. Valid wakes can precede the post-update timestamp. END deletion
can overlap an in-flight BPF reader, and a pending running record can arrive later.
Verification requires publication lower bound <= waking <= enqueue <= running,
with the window lease bound, and reports boundary races separately.

## Evidence verification and candidate comparison

`verify_restricted_demo.py` first verifies unprivileged task identities, temporal
concurrency of independent agents, ordinary-worker CPU progress, successful
acceptance checks and graceful scheduler teardown. It reconstructs accepted tools
and model attempts from the raw hook metadata, rather than trusting the hook's
summarized counters. It checks phase transitions, unique keys, every bridge's
sender/lifetime/timestamps and the matching controller window, then joins complete
kernel pairs by window/sequence/TGID/TID. A phase can legitimately contain no
wakes; missing or dropped records cannot be called complete observation.

For A, analysis reports continuation windows ending at another tool, a model
request or Stop; the fraction proceeding directly to a model request; and elapsed
publication-to-next-model-hook times. A short direct transition is a candidate
opportunity, not proof that a particular queued thread should be preferred.
For B, it counts target wake/running pairs before each outcome hook and records
whether the first waker context matches the Pre hook helper. Interrupt contexts,
stream processing and asynchronous executors still prevent causal attribution.
A successful report explicitly leaves response-wakeup identification, real boosts
and speedup claims false.

All experimental tasks use the ordinary DSQ with the existing 2 ms configured
slice and `--no-boost`. Partial switching keeps unrelated host processes in their
existing scheduling classes. The original synthetic readiness mechanism still
uses a one-credit, 50 ms event lease and 100 ms cooldown; eligible first wakeups
may enter its preferred DSQ, with an ordinary turn requested after each preferred
dispatch. [Historical synthetic walkthrough](https://github.com/BeenoSun/CSE506-OS-project/blob/a8459dc1c0a9206f6d8fac8103098a35755aee6a/docs/IMPLEMENTATION_DETAILS.md)

## November trace — tool result to the next real model request

The first concurrent experiment ran interval normalization and CSV ledger agents
at the same time. Both repaired source files and passed independent acceptance;
each executed four Bash calls, one `apply_patch`, and six model attempts. The
[strict result](evidence/restricted-trial-1/verification.json) contains 32 phase
windows: 12 model, 10 tool and 10 continuation, with no model/tool-overlap phase.
All accepted tools were sequential and all observed model attempts were
non-overlapping per agent. Two ordinary workers accumulated 45.814 CPU-seconds.

Across this trial's ten continuation windows, every next boundary was a
PreModelRequest, with 226.995–297.487 ms between publication commit and that hook's
entry. There were 229 target wake/running pairs inside those continuation windows.
This supports examining completed tool output as a selective A-side signal for
this workload; it does not establish a general prediction rule or speedup.

One concrete join comes from the ledger agent, **TGID 41772**, start ticks
**6905114**. Its actual Bash PostToolUse helper **41924** closed tool window 3 and
opened continuation window **5**. The phase key is
`ff3eb2e5afabac6655e27931452a54e118761aceb2fddb7bb9a7c1f45fd0a4f0`.
The [hook records](evidence/restricted-trial-1/agents/2/hooks.jsonl) and
[controller/kernel records](evidence/restricted-trial-1/scheduler.jsonl) join on
that key, target lifetime, helper PID and window ID:

| Point | Host monotonic nanoseconds |
| --- | ---: |
| Actual PostToolUse helper entry | 20099015857128 |
| Continuation BEGIN publication | 20099070408525 |
| Continuation BEGIN commit | 20099070413114 |
| First observed target waking, TID 41775 | 20099091577495 |
| Wake enqueue, pair sequence 212 | 20099091580050 |
| Next running for TID 41775 | 20099100006011 |
| Next PreModelRequest helper entry, PID 41926 | 20099333216087 |
| Continuation END commit | 20099390144461 |
| Following model window 7 BEGIN commit | 20099398457629 |

Publication preceded this actual wake and its next running callback, while the
next model hook entered 262.803 ms after commit. The first waker's current
PID/TID was 41924, matching the PostToolUse helper itself. This can reflect hook
completion handling and does not prove that TID 41775 was the eventual model
request-preparation continuation. Consequently this measured early boundary is
retained as observation and grants no priority credit.

For B, nine of twelve model observation windows in this trial had a first recorded waker
context matching their PreModelRequest helper. Multiple target threads and earlier
local running callbacks were also observed; none of these records identifies a
request's arbitrary first wake as response readiness. The result
reports zero real boosts, zero dropped traces and zero exhausted observation
budgets; actual response-processing wake identification remains false.

## Historical trace: earlier model-only round

These values belong to preserved `docs/evidence/real-round/`, **not this round's
concurrent coding experiments**. Codex TGID 35345, start ticks 6164930, had Pre/Post
helpers 35549/35550. Window 1, sequence 1 observed target TID 35347:

| Event | Host monotonic nanoseconds |
| --- | ---: |
| Pre hook entry | 12693680229621 |
| BEGIN publication / commit | 12693722606467 / 12693722612829 |
| Target waking | 12693747670304 |
| Target enqueue | 12693747675765 |
| Next running for that TID | 12693753004355 |
| Runner receives completed message metadata | 12695869127268 |
| Post hook entry | 12695968386243 |
| END commit | 12696004652771 |

That first wake's current kernel context matched the Pre helper. The earlier
[verification](evidence/real-round/verification.json) counted 189 complete pairs
across 11 target TIDs; 188 running callbacks preceded Post hook entry. This is why
request state alone is insufficient and why the present round adds real tools,
concurrent agents and selective continuation observations.

## Reproduction and retained artifacts

Use new output directories; prior evidence must not be overwritten:

```sh
make
make test
sudo python3 scripts/run_restricted_demo.py \
  --output docs/evidence/my-restricted-run --uid 1000 \
  --codex /home/sun/.local/bin/codex --workloads intervals ringbuffer
python3 scripts/verify_restricted_demo.py docs/evidence/my-restricted-run \
  > docs/evidence/my-restricted-run/verification.json
```

The loader requires host BPF privileges, while Codex and independent acceptance
run as the non-root target user. Reviewed inline hooks use the documented
one-invocation hook-trust override; persistent global trust is not changed.
The runner refuses to replace an active scheduler, terminates its bounded process
groups and requires sched_ext disabled afterward. No maps or links are pinned.

Trial metadata includes scoped configuration, source/executable hashes, scheduler
states and worker results. Per-agent files retain sanitized CLI event types,
hook metadata, fixture provenance, independent acceptance and designated public
implementation files. Raw model responses, private prompts, tool output, transcript
paths, credentials and environment dumps are not evidence artifacts. Loader
commands and public fixture source are intentionally reviewable.

The existing build targets Linux 7.0 BTF and sched_ext kfuncs; rebuild/revalidate
on a different kernel. Initial host PID/time namespaces are assumed for process
identity and monotonic timing. See [PROGRESS.md](PROGRESS.md) for actual executed
trials, tests, failures and the current concrete trace. The earlier synthetic and
model-only evidence directories and callback screenshots remain preserved.
