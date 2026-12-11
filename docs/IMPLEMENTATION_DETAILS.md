# Scheduler implementation details

## Follow-up 06 — public Responses API

### Practical replay update

The recording can now end after the hosted task. `--record-only` produces
a private acquisition with its own task, tool, source and billing checks.
Each `--reference` replay restores the fixture and starts a fresh anonymous
Codex process against the same tape. This lets a failed replay be diagnosed
without repeating inference. The independent verifier can compare two replay
directories with `--previous-replay`; it checks distinct native and relay
process lifetimes as well as measured delays, tool outcomes and final files.
[Runner](../scripts/run_api_replay.py) · [Verifier](../scripts/verify_api_replay.py)

In Codex 0.169.0 the typed message, function call, custom tool call and
reasoning item omit a generic `metadata` member. The client processes
provider controls separately. The private recorder preserves reviewed
telemetry in its original slot and binds it to the original item. For
tool calls the binding covers call identity and arguments. Unknown
annotations on action and reasoning items stop before delivery. A bounded,
unclassified data annotation on an assistant message can enter an owner-only
archive that the replay loader rejects. Potential interventions and
sensitive or ambiguous payloads stop before delivery. The checks apply
when an item is added, when it finishes and when the API repeats it in
the completed response. The loader recomputes eligibility from the tape.
The endpoint retains each event's original offset from its request.
[Native message type](https://github.com/openai/codex/blob/rust-v0.169.0/codex-rs/protocol/src/models.rs#L1094-L1127) ·
[Native control handling](https://github.com/openai/codex/blob/rust-v0.169.0/codex-rs/codex-api/src/sse/responses.rs#L645-L668) ·
[Private annotation handling](../scripts/replay_api_annotations.py)

The additional owner-authorized recording used a separate public fixture
profile. Its README and public tests distinguish a shared endpoint from
a one-unit gap. The independent acceptance program is common to the
original and clarified fixtures. The relay claims the one-recording grant
under the existing ledger lock, then reserves each request before dispatch.
The grant allows at most eight additional requests and caps the cumulative
upper bound at $3.821184, including prior unsettled reservations. Offline
replays inherit the fixture profile, model and request limit. Only the
recording endpoint receives the key and ledger descriptors.
[Fixture definitions](../scripts/restricted_workloads.py) · [Budget ledger](../scripts/replay_api_budget.py)

### Initial implementation

The native Codex client builds the prompts, tool schemas and conversation for
the standard public `intervals` fixture. Codex calls a private loopback
Responses endpoint with no login. During recording the relay authenticates
to `https://api.openai.com/v1/responses` using a project API key. The
privileged launcher passes the key to the recording relay through a pipe.
The credential stays outside the workload's environment, configuration and
tool filesystem. During replay a fresh relay reads the private tape and a
fresh Codex executes tools under the same fixture permissions. The
ChatGPT-specific recorder and the earlier local-model tapes have separate
provenance. [Driver](../scripts/run_api_replay.py) ·
[Descriptor handling](../scripts/api_replay_fds.py)

The relay accepts text-only requests for a fixed model and local tools. It
preserves native prompt and tool content, sets the standard service tier and
`store=false`, and limits output to 4,096 tokens or a lower client request.
It reserves the maximum cost before dispatch. Request signatures cover the
original and effective fields. The verifier checks that the changes are
limited to the budget and retention settings, and independently prices the
provider's completed usage receipts. It also checks that anonymous replay
has no provider dispatch or receipt. [API budget](../scripts/replay_api_budget.py) ·
[Usage verification](../scripts/verify_api_usage.py)

The recorder validates streamed events before delivery and stops on an
unsupported safety control. Matched replay requests start a new clock for
their recorded headers and complete SSE events. Tool execution and kernel
tracing run again on Linux. The independent verifier checks tool and
workspace consistency, held-out acceptance and both readiness signals before
producing an aggregate result. The source archive remains private.
[API verifier](../scripts/verify_api_replay.py) · [Pilot status and reproduction](API_REPLAY_RESULTS.md)

The root launcher opens the protected key and budget ledger, verifies their
ownership and modes, and splices the key into the relay's pipe in kernel
memory. The relay caps outbound attempts across restarts using the same
ledger. An unclosed reservation stays charged at its ceiling for budget
purposes. The client and its descendants inherit a Linux Landlock TCP
restriction to their relay port. The harness records this restriction at
client startup, and local tools also run under the existing Codex tool
permissions. The recording and replay endpoint runs on a separate physical
core from the client and its two competing workers.
[Descriptor checks](../scripts/api_replay_fds.py) · [Pilot driver](../scripts/run_api_replay.py)

The first live stream exposed an incompatibility in the response envelope.
After support for additional ordinary response fields, both later attempts
delivered the first two lifecycle events. The item validator recognizes the
client's native message, reasoning and local tool-call forms. It accepts
empty generic item metadata and rejects a nonempty object with unknown
semantics before delivering the item. An owner-only journal can record the
failed check, known field names and JSON types. It omits field values and
unreviewed names. The public receipts retain a failure category and counts.
The client and provider schemas reviewed for this round did not define how
to interpret the output-message metadata encountered by the pilot.
[Stream validation](../scripts/replay_tape.py) · [Endpoint diagnostics](../scripts/replay_server.py) ·
[Public output-message schema](https://github.com/openai/openai-python/blob/main/src/openai/types/responses/response_output_message.py)

## Follow-up 05 — hosted Codex acquisition

Codex CLI 0.169.0 can write native rollout traces with requests, completed
response items, tool calls and their outputs. Its inference tracer omits stream
deltas, so completion timestamps leave gaps in the sequence of data arrivals.
The scheduler can observe a socket becoming readable in any of those gaps. We
therefore capture complete server-sent events at the Responses endpoint. This
records the data and timing needed to exercise the same client again, while
keeping native rollouts and their raw prompts and paths outside the archive.
[Tagged rollout format](https://github.com/openai/codex/blob/rust-v0.169.0/codex-rs/rollout-trace/README.md) ·
[Tagged inference tracer](https://github.com/openai/codex/blob/rust-v0.169.0/codex-rs/rollout-trace/src/inference.rs#L74-L86)

**Live acquisition.** The hosted runner selects the standard public
`intervals` fixture, a single Codex agent, the refined policy and a separate
CPU for the relay. Codex uses the native Responses protocol over a private
loopback route. Per-run settings disable WebSockets, request compression and
provider retries. Only the recording home links to the ordinary user's
existing Codex login. The relay holds the bearer and account headers in memory
and forwards each request over certificate-verified HTTPS to the fixed
`chatgpt.com/backend-api/codex/responses` endpoint. The tool permission
profile allows the minimal system runtime, read access to the Codex helper,
and writes to the public fixture. Shell commands run with network access
disabled. Linux scheduler attachment and Codex sign-in use separate
authorizations. The runner accepts a cap of 2–15 hosted POSTs per fresh
acquisition. It passes the limit to both the client watchdog and the relay,
which rejects the first excess request before forwarding it. Once the relay
records an exchange failure, later submissions also stop at the relay.
[Runner](../scripts/run_hosted_replay.py) ·
[Tool permissions](../scripts/restricted_config.py) · [Recording transport](../scripts/replay_record.py)

The provider returned HTTP 200 without a media type in the live pilot. For
hosted responses with a missing or `application/octet-stream` media type, the
recorder examines at most 256 KiB for the first model event. It requires SSE
framing and a typed `response.created` event with a response object before
delivering model data. Explicit JSON, HTML and unexpected media types are
rejected. An identified `response.completed` event ends the exchange as it
does for Codex. This permits recording even when the provider keeps the HTTP
connection open. [Hosted transport tests](../tests/test_hosted_stream_media.py) ·
[Acquisition evidence](HOSTED_REPLAY_RESULTS.md)

When the provider sets native safety-buffering HTTP headers, the transport
records the enabled-header presence and any supported faster-model hint for
that exchange. It sends the corresponding headers to both the original client
and the replay client. The captured build accepted eight public model names.
The revised reader uses the first physical fallback header, including an
explicitly empty value, as Codex does. A bounded, screened model name outside
the public list requires an owner-only version 2 tape, even when no private
moderation event occurs. The original value stays local, and each exchange's
journal binds it by digest. A malformed or credential-like name still ends
capture before the first model frame. [Native header handling](https://github.com/openai/codex/blob/rust-v0.169.0/codex-rs/codex-api/src/safety_buffering.rs#L3-L18) ·
[Relay](../scripts/replay_server.py)

**Replay clock.** Receipt of a complete POST starts a monotonic clock.
The recorder timestamps the upstream response headers and each complete model
event. A fresh anonymous Codex process runs the original task and tools. Its
loopback server checks each request against the next recorded exchange and
delivers the screened event bytes at the offsets from *this* request.
An earlier completed tool can bring its next request and response forward.
The endpoint rejects credential-bearing requests or content mismatches. TCP
packetization, thread wakeups and time spent waiting for a CPU are measured
again on each run. [HTTP endpoint](../scripts/replay_server.py) ·
[Request matching and event representation](../scripts/replay_tape.py)

**Content screening.** The private staging directory holds the candidate
archive. Requests are represented by canonical field digests. Response
envelopes have selected request echoes removed, and opaque reasoning fields
are replaced by digest markers. For a changed frame, the journal records the
original byte count and both digests. Task-visible response text
and shell arguments are still readable when decoded. The archive audit scans
the allowed files, including reconstructed split text and tool arguments.
The portable format can represent a typed, action-bound assessment with
`requires_review=false`. Unrecognized controls stop capture. On failure the
relay records fixed categories, counts and delivery state. These diagnostics
do not identify the unrecorded payload or establish a successful replay.
[Archive auditor](../scripts/audit_replay_artifacts.py) ·
[Diagnostic example](evidence/followup05-private-rejection.json)

**Owner-only recording.** The owner authorized local retention of original
moderation JSON on success or failure. Permission to retain a provider event
and its eligibility for anonymous offline replay are separate decisions.
The private audit can inspect a `private_archive_only` tape. The executable
loader checks its contents independently and rejects that classification.
For eligible events the exporter preserves the moderation JSON value and
original event offset, and screens other fields in the enclosing SSE event.
The client still applies the current run's tool permissions. The tape resides in
an owner-only directory (0700) outside Git and the tape file has mode 0600.
The whole archive is marked withheld, including when the recording uses only
portable frames. The public archive auditor rejects it. A separate private
verifier can emit a report of comparison outcomes, event and scheduler
counts, and timings. Only that aggregate report is eligible for publication
after review.
[Private schema and file checks](../scripts/replay_private_controls.py) ·
[Private verifier](../scripts/verify_hosted_replay.py)

The additional December 6 capture delivered the first model response before
the exporter encountered an unsupported moderation event. The captured build
logged the error family and counts of delivered event types. It discarded
the underlying event, so an offline replay cannot reconstruct it. On the
revised private recorder, a rejection includes a fixed reason code from the
event that triggered it. This identifies a structural or confidentiality
check without retaining new field names or values. The recording, retention
and replay eligibility checks still apply. [Update receipt](evidence/followup05-update.json) ·
[Recorder diagnostics](../scripts/replay_server.py)

The independent verifier checks acquisition source and recorder hashes,
requested-model digests, any returned model identifier, matched tool
invocations, fixture acceptance, event timing, both scheduler signal types
and detachment. The report identifies the requested alias and records the
provider's model identifier when present.
A replay-only run also binds its tape and manifest to an accepted original.
The acquisition outcome and measured values are recorded separately.
[Hosted verifier](../scripts/verify_hosted_replay.py) · [Hosted replay results](HOSTED_REPLAY_RESULTS.md)

## Follow-up 04 — application-level record and replay

Mahimahi records HTTP exchanges and serves the corresponding response when a
real client issues a matching request. Vroom used Mahimahi to drive Chrome on
a phone, placed the replay servers on a separate desktop and checked replay
timing against live page loads. We use the same experimental principle at the
model endpoint. Fixing what the model sends makes it possible to observe how
the real Codex client processes the stream, schedules its tools and submits its
next request. [Mahimahi, §3](https://files.usenix.org/s3fs-public/cdn/atc15-paper-netravali.pdf#page=4) · [Vroom, §6.1](https://web.eecs.umich.edu/~harshavm/papers/vroom_sigcomm17.pdf#page=9)

Our timing unit is an application stream event. The server starts a fresh
monotonic clock after receiving the complete body of each request. An event
observed at offset `d` becomes due at that request's replay start plus `d`. A faster
local tool can therefore bring the next response forward. Linux and the client
still determine how TCP writes are buffered, which thread wakes and when it
runs. Counts of kernel wakeups and elapsed task time remain experimental
outcomes even when every response byte and event deadline match.

**Recording boundary.** Codex CLI 0.169.0 submits an HTTP Responses request to
the recorder. In local recording mode, the recorder sends the request to the
configured llama.cpp listener at `127.0.0.1`, using an anonymous connection
and rejecting any client authentication headers. The optional hosted mode
forwards the request over HTTPS to the fixed Codex backend, using native
Codex bearer and account headers in memory. The live measurement on this
host uses the local model. The recorder reads through the terminating blank line of
each server-sent event before delivering it to the client. It forwards model
event and data lines, and drops keepalives and account-control events. Its
event offsets therefore describe the point at which an application event
became available at the recorder. TCP packet boundaries, the provider's token
generation times and Codex's eventual callback times can all differ.
[Recording transport](../scripts/replay_record.py)

The public tape contains model text, tool calls, tool arguments and request
digests. The exporter strips nonempty request echoes, including instructions
and session metadata, from response envelopes. When present, encrypted
reasoning content becomes a SHA-256 marker so a subsequent request can still
be associated with the corresponding model item. A rewritten frame keeps its
time offset, and the recording journal retains the original byte length and
digest. Frame-by-frame replay fidelity uses the public bytes. The
publication audit decodes events and reassembles text deltas before looking
for credential patterns, private paths, raw request echoes and local endpoint
URLs. Pattern checks have limited coverage for arbitrary prose, so the
recording workloads use disposable public fixtures. [Archive audit](../scripts/audit_replay_artifacts.py)

**Matching a turn.** A fixture's tape stores one exchange per model request.
The request signature hashes its ordered input and settings, including tool
definitions, the model's tool calls and the results returned by local tools.
This binds the next response to the agent's actual progress. The tape stores
the response event contents, byte digests and monotonic offsets from the start
of that request. Loading checks the digest and event order and requires a
completed response. [Tape format and matching rules](../scripts/replay_tape.py)

Each agent has its own loopback TCP endpoint and tape cursor. The endpoint
sleeps until each recorded deadline and flushes the frame in a separate HTTP
chunk. Each deadline is relative to the request start, so a late flush does
not shift the targets for the rest of the stream. An extra or mismatched
request yields an HTTP 409 and invalidates the session. The final summary
also checks that every expected exchange was consumed. Server affinity and
process CPU time are available in the journal. [Replay endpoint](../scripts/replay_server.py)

**Local inference.** Both accepted recordings used Qwen3.5-4B
(`qwen3.5-4b-local`). Earlier runs used Qwen3-4B
(`qwen3-4b-local`). For both aliases the normal
Codex CLI loads a 286-byte coding-agent instruction file and applies the same
instructions and client-side tool definitions in recording and replay. The
fixture supplies the public README, initial implementation, tests and task
prompt. The recorded model chooses commands and edits. A separately labelled
scripted control exercises the replay infrastructure with authored responses
and is verified with `--scripted-control`. The main verifier requires
recordings from a live model. [Local model instructions](../scripts/replay_model_instructions.md) · [Workload definitions](../scripts/restricted_workloads.py) · [Verifier](../scripts/verify_replay.py)

During local recording, the recorder presents the Qwen model with one required
string parameter, `cmd`, for the native `exec_command` function. The profile
uses a strict schema that disallows extra properties. This keeps optional
working-directory, terminal and privilege arguments out of the model's tool
choices. Codex executes each returned command with its native defaults. The
projection applies only to the local model aliases `qwen3-4b-local` and
`qwen3.5-4b-local`. The other tool declarations, model input history, tool
results and streamed model responses retain their original content. The
record journal fingerprints the native and effective requests and shell
schemas with canonical JSON SHA-256. The tape matches subsequent clients
against their native request signatures. [Local recording transport](../scripts/replay_record.py) · [Schema regression](../tests/test_replay_record.py)

Qwen3.5's chat template accepts a single initial system message. The local
bridge appends the contiguous initial Codex developer/system messages to the
existing instructions, in order, with explicit role boundaries. It preserves
the text of every part, including whitespace. User messages, model calls and
tool results retain their original positions relative to one another. The
bridge rejects a later interleaved developer/system message or a non-text
instruction instead of moving it. The journal identifies a folded request
with `qwen35_exec_cmd_only_leading_instructions_v1` and hashes the complete
native and model-facing bodies. [Model bridge and validation](../scripts/replay_record.py)

| Local inference artifact | SHA-256 |
| --- | --- |
| Qwen3-4B-Q4_K_M.gguf, 2,497,280,256 bytes | `7485fe6f11af29433bc51cab58009521f205840f5b4ae3a32fa7f92e8534fdf5` |
| Qwen3.5-4B-Q4_K_M.gguf, 3,032,091,584 bytes | `217002fa8008ef4fc6d548353a3aebef055a96e6ff8e0e2c0953ef8254a89c14` |
| llama-b13024-bin-ubuntu-x64.tar.gz | `a0a13d30a81bd6ed7d801f11567c6768a4b91eed237ea513b6cebabbf3520a46` |
| Extracted llama-server, release b13024, commit 2ed8d0971 | `e0ea8e45b18f3d19e68798de940014ab0136f9bf03c468e9499ae9eea9ac0a39` |
| Local Codex model instructions | `5ab6eb88718658e639f30be0f2b8cc014b53d95f68e930829e55ccb03908fbe1` |

In the first intervals recording the server used greedy decoding at
temperature zero and seed 42. The model repeated its final command ten times,
made no implementation change and reached the 16-request guard. A seventeenth
request hook began before the polling guard stopped the agent. The independent
acceptance check failed. [First attempt](evidence/followup04-first-attempt.json)

The second Qwen3-4B attempt used the model's non-thinking sampling settings of
temperature 0.7, top-p 0.8, top-k 20 and min-p 0, with a presence penalty
of 0.5 and seed 42. A tool began without a matching completion. The guard
denied the eight subsequent overlapping calls, and independent acceptance
failed again. Neither Qwen3-4B attempt supplied a tape to the comparison.
[Second attempt](evidence/followup04-second-attempt.json) · [Qwen3-4B weights](https://huggingface.co/Qwen/Qwen3-4B-GGUF/blob/main/Qwen3-4B-Q4_K_M.gguf) · [Qwen3 sampling settings](https://huggingface.co/Qwen/Qwen3-4B#best-practices)

The Qwen3.5-4B configuration uses temperature 0.7, top-p 0.8, top-k 20,
min-p 0, presence penalty 1.5, repetition penalty 1 and seed 42. The
local-model prompt directs one initial read and test, then asks the model
to write its own repair and regression test and rerun the tests. It supplies
fixture filenames and the test command. The model chooses the implementation
and test contents. In this attempt the recorder narrows the local model's
declaration of `exec_command` to one required `cmd` string. It records digests
of both the full request from Codex and the request sent to the model,
including both tool declarations. Codex executes the tool call normally.
[Local adapter](../scripts/replay_record.py) · [Qwen3.5 GGUF weights](https://huggingface.co/ggml-org/Qwen3.5-4B-GGUF/blob/main/Qwen3.5-4B-Q4_K_M.gguf) · [Qwen3.5 model card](https://huggingface.co/Qwen/Qwen3.5-4B#best-practices)

The CPU server uses one slot, a 16,384-token context and four evaluation and
batch threads. CPUs 2, 4, 6 and 8 provide one hardware thread on each of four
physical cores. The optional authenticated hosted recording path was not
exercised in this evaluation. [llama.cpp release](https://github.com/ggml-org/llama.cpp/releases/tag/b13024)

**Running the fixtures.** The batch records the intervals repair, replays it
twice, records the ledger repair and then replays the two recordings together
twice. The two agents in a paired run each have their own restored workspace
and server. The client and competing workers use the workload CPU. The batch
pins the unprivileged servers to a CPU outside that core's SMT sibling set.
Both client modes use the same model alias and HTTP streaming configuration.
Replaying the saved responses uses a disposable client home and disables
provider authentication. Endpoint timing and the public tape suffice for
replay even after the inference process has exited.
[Batch](../scripts/run_replay_trials.py) · [Client configuration and fixtures](../scripts/run_restricted_demo.py)

An early Qwen3.5 intervals repair passed the original public tests but failed
held-out cases for preserving the input and containing nested ranges.
Intervals therefore uses `replay-public-contract-v1`, which adds
`test_replay_contract.py` to the initial workspace. Its public cases exercise
those two documented properties. The held-out acceptance program runs
separately after the agent exits. In the accepted intervals recording,
four genuine Qwen3.5 responses drove three local shell calls. The final
workspace changed only `intervals.py`. The agent added no regression test of
its own. The verifier checks fixture and final source hashes on replay.
[Earlier rejected repair](evidence/followup04-model-quality.json) · [Public profile and acceptance](../scripts/restricted_workloads.py) · [Four-turn tape identity and mismatch check](evidence/followup04-divergence.json)

The first ledger recording used the v1 public fixture. After eight completed
local tool calls the agent reached its 480-second deadline with a CLI that
serialized a sorted list of account/balance pairs. Held-out acceptance
requires a JSON object and rejected the repair. The failed run produced no
accepted ledger tape. The ledger-specific `replay-ledger-json-object-v2` test
now parses stdout normally, checks that it is a dictionary, and checks key
order and balances separately. Its other public case checks quoted account
names, signed integer cents and zero balances. The underlying task and the
held-out validator are the same. The recorded intervals data keep their v1
fixture hashes. The accepted v2 ledger recording contains eleven real model
turns and ten local shell calls. Only `ledger.py` changed. As with intervals,
the agent added no regression test of its own. [Ledger failure and tape identity](evidence/followup04-ledger-timeout.json) · [Versioned fixtures](../scripts/restricted_workloads.py) · [Accepted ledger tape and model server shutdown](evidence/followup04-engine-stop.json)

The original held-out ledger checks passed. An additional check after recording
found that the generated code converts dollar amounts through binary floating
point. On `90071992547409.93` dollars it returned 9,007,199,254,740,994 cents,
one cent above the exact total. The archived implementation preserves this
behavior for repeatable execution. [Input, expected cents and actual cents](evidence/followup04-ledger-precision.json)

`resume_replay_trials.py` accepts a finished source batch whose intervals
recording and two solo replays passed. It verifies those three stages against
the original tape, raw run and endpoint records, acquisition hashes, and
scheduler build. It copies the verified intervals evidence and original
manifest into a fresh batch, then acquires ledger and the concurrent replays.
The resumed manifest identifies each reused stage and inventories its file
hashes. The `--verify-origins` command checks the provenance again offline,
and the regular batch verifier checks the six stages together.
[Resume and provenance checks](../scripts/resume_replay_trials.py) · [Reproduction commands](../README.md)

**Long local requests.** The initial trace and counters reconstructed 5,077
eligible wake enqueues in one window, exceeding the ordinary 2,048-observation limit.
The local refined runner therefore opts into `--replay-trace`, which raises
the per-window trace limit to 32,768. This controls how many wake enqueues
the runtime observer records. The classifiers, admission budgets, expiry,
queue selection and requested slice follow the existing refined policy.
The first attempt also exposed an ordinary worker's 300-second guard.
For a local run with a 480-second agent limit, the two workers can now run
up to 540 seconds and the loader up to 560 seconds, covering setup, acceptance
and detach. [Observer limit](../src/agent_shared.h) · [Loader configuration](../src/scx_agent.c) · [Worker bounds](../scripts/codex_exec_child.py)

The trace cap and the controller's **120-second observation lease** are
independent. For each authenticated window, the verifier compares its
BEGIN publication and END commit with the lease deadline. If a local model
window outlasts its lease, the report gives its uncovered duration and leaves
the number of unobserved enqueues unknown. The count cap may be unexhausted
even then. In the accepted intervals recording, model window 4 continued for
2.562 seconds beyond the deadline. The HTTP journal still covers the whole
response. The kernel checks apply to the portion the observer could see.
This lease is separate from the one-second scheduling preference expiry.
[Controller lease](../src/runtime_control.c) · [Coverage accounting](../scripts/verify_restricted_demo.py) · [Independent replay verification](../scripts/verify_replay.py)

**Fidelity checks.** For each replay the stream verifier compares the observed
request signature, frame hashes, send order and offsets with the tape. It
reports frame lateness and changes in inter-event gaps. Aligning each run at
its first request also shows whether an earlier subsequent request brought
forward the first and last frame of its own response. The local verifier
checks the initial fixture, hook sequence, tool call identities, command
outcomes, final implementation hashes and independent acceptance. Hook spans
and task completion times measure the work the agent actually performed.
[Stream timing](../scripts/replay_fidelity.py) · [Local execution checks](../scripts/replay_local_checks.py)

For scheduler compatibility, the kernel audit links the target's actual
wakeup, enqueue and running events to the same registered Codex lifetime. A
response verdict needs the TCP receive, socket-readability and epoll wake
path during a model epoch. A next-request verdict needs the pipe-release and
epoll path from the specific PostToolUse helper that opened the continuation.
The audit reports a matching path that preceded classifier publication
separately from a verdict available before enqueue. One stream event can
produce zero, one or several wakeups. [Kernel evidence checks](../scripts/replay_kernel_evidence.py)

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

## Follow-up 07 — benchmark characterization

The sampler hashes the seed and instance ID within six SWE-bench Lite repositories, then interleaves their sorted lists. The first 30 candidates therefore have equal repository representation, and requesting 50 extends the existing order. The manifest records the exact dataset revision and source commits. The selection code computes C and F as exact fractions from integer counters and nanosecond wall time. Replay failures preserve the original eligible pool's median C. [Sampler](../scripts/sample_benchmark_candidates.py) · [Selection](../scripts/select_benchmark_trajectories.py) · [Candidate inventory](evidence/followup07-candidates.json)

Two small probes split account feasibility into a model lookup and a streamed inference with a fixed prompt. Both open the configured credential with ownership and mode checks, drop privileges before reading it, and report only enumerated status fields. The inference probe validates each provider event through completion, checks the reported model and reasoning configuration, and extracts token counts. An independent anonymous loopback check captures the native CLI's outbound field names and model settings. The CLI emits medium effort and omits the mode. The benchmark relay writes the documented default `standard` explicitly on the forwarded public request. [Model lookup](../scripts/probe_benchmark_model.py) · [Inference probe](../scripts/probe_benchmark_responses.py) · [Pricing and request limits](../scripts/benchmark_budget.py) · [Feasibility results](BENCHMARK_WORKLOAD_RESULTS.md)

The 30 grader entries pin the official SWE-bench harness commit and linux/amd64 image digests. Each entry maps a public instance ID to its base commit. The registry probe read only tag metadata. In separate Astropy workspaces the grader accepted the reference patch on the target test and 56 maintenance tests, rejected a README-only patch that failed the target test, and classified an empty diff. Two fresh native clients exercised the shell and stream paths against a synthetic local endpoint with zero external requests. [Grader pins](evidence/followup07-grader-pins.json) · [Grader controls](evidence/followup07-grader-control.json) · [Native control](evidence/followup07-native-control.json)

The native client and relay use separate physical cores. Under the default fair scheduler the client runs one restricted shell tool at a time. The monotonic clock starts immediately before the native Codex spawn and stops when its termination is observed. Both denominators include hook and meter overhead in that interval. Preparation, independent grading and later replay are timed separately. [Native client](../scripts/benchmark_client.py)

For C, a child subreaper sums user and system CPU from Linux `wait4` for the foreground Bash process and its reaped descendants, including adopted orphans. Linux supplies microsecond precision. Descendants explicitly auto-reaped through `SIGCHLD=SIG_IGN` or `SA_NOCLDWAIT` can leave CPU outside the returned usage and cause an undercount. The public fixture has write access to the transient per-action scratch area. The post-tool hook archives each receipt privately, and the verifier checks the action ID, command digest and lifecycle timestamps. This accounting assumes a trusted public fixture. For F, each switch between verified model and tool phases counts once. Adjacent actions of the same type add no transition. [Tool accounting](../scripts/benchmark_metrics.py) · [Six Linux meter tests](../tests/test_benchmark_metrics.py) · [Native control](evidence/followup07-native-control.json)

The recording uses a separate relay account, an instance-bound private tape and a shared round-wide spending ledger. A fresh replay restores the same base workspace, re-executes the native tools and checks the final patch, independent official tests and event timing against the recording. The coordinator holds the OS privileges needed to hand off the private credential and ledger, launch separate identities and observe kernel wakes. One invocation covers the remaining round. The screened snapshot at `/var/lib/cse506-followup07/reports/status.json` can be read by the login user. A verified recording supplies its tape digest. Once native replay passes, the snapshot adds a private reference under `tasks/<instance_id>/record-relay/tape.json` relative to the private spool. The reporter computes ranking from the native counters and reports round-wide reservations separately from each trial's settled usage. [Relay](../scripts/benchmark_relay.py) · [Fidelity checks](../scripts/benchmark_trial_fidelity.py) · [Results reporter](../scripts/report_benchmark_workloads.py)

The first three hosted pilots used host-stock Python and the same model and reasoning settings. To assess the working environment separately, each pinned pilot's extracted Python runtime was exposed read-only inside a restricted native shell. One public repository test and a two-response synthetic native run with one shell command passed in each environment. Hidden grading inputs stayed outside the working shell. The initial pilot aggregate is preserved separately from later attempts. [Working environment controls](evidence/followup07-working-python.json) · [Initial pilot aggregate](evidence/followup07-initial-pilots.json)

The corrected foreground-shell protocol requests synchronous commands and ordinary file edits through the metered shell. It detects intercepted patch actions before starting the meter. The coordinator gives this profile its own task and report directory under `protocols/foreground-shell-v2`. Original attempts retain their original profile identity. Both profiles share a billing ledger, while only the current profile contributes measurements to the characterization ranking. [Native client](../scripts/benchmark_client.py) · [Protocol layout](../scripts/benchmark_protocol.py) · [Unbilled native control](evidence/followup07-foreground-control.json)

### Update — native tools and practical request matching

The `native-tools-v3` profile supports normal shell execution, direct patches and patches intercepted by the native client. It uses one estimator for all three action types. At a local-action boundary, the meter sums CPU service across the live native process tree and the service already charged to processes for their waited children. Linux process CPU clocks cover worker threads, while waited-child totals use kernel ticks. The measurement therefore captures native patch work within Codex as well as subprocess work. It subtracts observed Python hook CPU. Native dispatch, helper tail work and any other service inside the same measured interval remain in the estimate. On this host, waited-child CPU has 10 ms resolution, and rounding within two ticks can yield zero for short phases. Explicit auto-reaping or a descendant escaping the tree can lose accounted CPU. An allowed pre-tool event normally opens the local phase. A completed model request can provide the boundary when the first action lacks a tool hook. A subsequent native action, model request or stop closes the interval. Consecutive native actions form one model-to-tool transition, followed by a tool-to-model transition only if a new model request begins. Independent grading and the relay run in other processes outside this tree. The same agent wall interval supplies C and F. [Native estimator](../scripts/benchmark_native_metrics.py) · [Trial receipt](../scripts/benchmark_trial.py)

The reporter ranks the current protocol's measured executions against the original sample inventory. History is keyed by protocol, instance and attempt number. Thus Matplotlib's first attempt under each profile remains individually visible, and only the selected profile contributes to the median and ranked pools. All profiles share the ledger. For a validated mixed-tool replay, the inventory checks shell exit counts, the direct/intercepted patch counts, action status matches, final patch and both independent grades. Private tape references are relative to the current protocol directory. [Protocol layout](../scripts/benchmark_protocol.py) · [Results reporter](../scripts/report_benchmark_workloads.py) · [Recording inventory](../scripts/benchmark_recording_inventory.py)

Practical replay computes SHA-256 request fingerprints after normalizing verified context differences such as the date, timezone aliases, restored workspace paths and the order of disjoint filesystem rules. Tool calls and results remain bound by identity. For a recognized pytest invocation, the matcher can normalize the duration in a standard summary line while retaining test counts, statuses and output content. Provider controls, effective filesystem policy, approval decisions and substantive tool output are checked during replay. [Context matching](../scripts/benchmark_context.py) · [Result matching](../scripts/benchmark_result_match.py) · [Practical control](evidence/followup07-native-tools-practical-match.json)

The stable-home acquisition profile uses the same native tool workflow, accounting and model settings. It runs Codex with a private home that avoids introducing a new random helper grant on each launch. It has its own protocol directory and ranking cohort. The recording and replay receipts bind the layout `stable-private-tmp-v1`; the reporter checks both before publishing a private tape reference. [Production-layout drift](evidence/followup07-native-home-drift.json) · [Two-client stable-home control](evidence/followup07-stable-native-home-control.json)

For new native recordings, `--phase native-round --retain-tool-results` opts into retaining selected shell and patch results for offline diagnosis. A completed recording writes `tool-results.json` beside its private tape, with mode 0600 under the relay's mode-0700 directory. The sidecar stays with this local run and is excluded from public reports. It contains at most 128 values, 32 KiB encoded per value and 1 MiB in total. The recorder keeps one complete value per model call, skips unrecognized or denied actions, and excludes results containing recognized credential or private-path patterns, the relay's API key, or an echoed complete user or developer message. Its inputs for storage are the tool's returned value and hashed identities. The recording journal reports retained counts, coverage and the sidecar's SHA-256. Coverage can be partial.

To verify privately, run `python3 scripts/benchmark_tool_result_evidence.py --tape TAPE --instance INSTANCE --workspace ORIGINAL_WORKSPACE --sidecar-sha256 DIGEST` with the digest from the recording journal. The verifier checks the original raw bytes against this seal, finds the earlier model decision in the sealed response stream, and recomputes the corresponding recorded request's tool-result digest using its original matching rules. It emits aggregate counts and a digest. Playback continues to use the recorded Responses tape. Prior recordings retain the evidence collected when they ran. [Sidecar and verifier](../scripts/benchmark_tool_result_evidence.py) · [Integrity and privacy tests](../tests/test_benchmark_tool_result_evidence.py)

The first stable-home Matplotlib replay diverged on a shell result from a compound command containing two long directory listings. Each native output contained 13,306 bytes. Only the five displayed modification times for temporary directories differed. The historical proof binds an owner-only pair of outputs to the recording digest, request, call ID and command. The matcher verifies that every byte outside those five minute fields agrees, including file contents, exit status, permissions, names, sizes and dates. The next command exposed six directory-listing times and the link count displayed for the live `/proc` filesystem. Its paired outputs agreed outside those fields. The public inventory reports exact shell output digests separately from verified differences in listing times and the `/proc` link count. A single shell action may contribute to both kinds of differences. [Listing comparison](../scripts/benchmark_listing_match.py) · [Recording inventory](../scripts/benchmark_recording_inventory.py)

A reserve extension takes a fixed prefix of 40 or 50 from the precommitted 50-task sample. The first 30 entries must exactly match the original manifest. Before extending a frozen cohort with a measured shortfall, the coordinator archives its status, ranking and any available concurrent proof. The admission receipt binds both inventory digests and records the old cutoff and category shortfalls. The active report checks the ordered receipts against the published manifests, then computes the new ranking using all admitted rows. [Reserve admission](../scripts/benchmark_reserve.py) · [Preselected reserve](evidence/followup07-reserve-candidates.json)

For the other recorded tasks, the directory-listing comparison uses the result actually delivered to Codex, bound to its original request and executed native command. It permits differences only in identified GNU directory-listing minute cells and verifies every other model-visible byte. For complete output it also verifies the full native stdout outside those cells. When Codex truncated the result, the returned prefix, suffix and truncation metadata can be checked, while differences inside omitted bytes remain unknown. The inventory distinguishes both cases from a clipped shell result that is already byte-identical in the model-visible transcript even though its full native digests differ. Each changed directory action, exact native output and otherwise identical clipped result is counted separately. Hidden bytes remain unverified. Final patch equality, command and exit status, official acceptance, stream timing and the other requests still participate in pair verification. [Native output comparison](../scripts/benchmark_directory_result_fidelity.py) · [Pair verification](../scripts/benchmark_directory_fidelity.py)

The final 30-candidate checkpoint passed 1,047 Linux tests in 9.182 seconds with `taskset -c 5,7 make test`, with zero skips. `make -j3` found the build current and sched_ext was disabled. The offline writer consumed only the screened snapshot and pinned inventory and reproduced the published measured section byte for byte. [Results and reproduction](BENCHMARK_WORKLOAD_RESULTS.md)

The admitted 40-task draw retains the 30-task measurements and their shared budget. The sampler added only positions 31–40. After grading, the coordinator recalculated the median C across all 23 accepted trajectories. The cutoff rose from 3.194% to 3.320%. This made the previously validated scikit-learn 13779 eligible for the fifth transition-intensive slot. pytest 5495 displaced SymPy 17655 in the tool-intensive group. The coordinator verified the ten selected private recordings, with two independent grades per recording and zero upstream replay POSTs, then produced a new pairwise kernel observation. The receipt enumerates the recording digests in both ranked groups. The reporting CLI checks those identities against the individual verification receipts before publishing the concurrent counts. [Full 40-task evidence](evidence/followup07-stable-home-results.json) · [Original 30-task checkpoint](https://github.com/BeenoSun/CSE506-OS-project/blob/4f7ef431d4d684b2fa7f9d921bf0280e819f147d/docs/BENCHMARK_WORKLOAD_RESULTS.md)

The final 40-task screened snapshot has SHA-256 `46a37ab6561f3a66b81216cc7858dc3b32dcd71df1c4150cbefa41c62eaae7bf`. Recomputing the ranking from integer CPU service, wall time and transition counts reproduced the stored ordering and all ten recording digests. Matplotlib 23987 and scikit-learn 13779 overlapped for 40.516 s with 3,822 and 1,511 TCP-readiness wakes, 13 and 9 post-tool wakes, and zero lost events. `make -j3` found the build current, `taskset -c 5,7 make test` passed all 1,047 tests in 9.242 seconds, and sched_ext remained disabled. [Verified 40-task snapshot](evidence/followup07-stable-home-results.json)

## Follow-up 08 — end-to-end offline evaluation

### Workloads and trial order

The campaign checks the SHA-256 of the final Follow-up 07 snapshot and reconstructs its selection before starting a trial. The snapshot identifies ten independently accepted and replay-validated recordings by instance ID, category, rank and tape digest. Each composition runs five native Codex processes. The two homogeneous compositions use all five members of their respective categories. The mixed composition takes tool-intensive ranks 1, 3 and 5 and transition-intensive ranks 2 and 4. These categories describe the trajectories relative to the measured pool. Tool CPU intensity was low across the pool and the transition-frequency distributions overlap. [Frozen inventory](evidence/followup07-stable-home-results.json) · [Design](../scripts/benchmark_e2e_design.py)

The controller chooses one logical CPU per physical core using package and core IDs. It reserves two physical cores for workloads and separate cores for services. EEVDF calibration runs the mixed composition with two workload cores, then one core, then one core with one or two ordinary CPU workers as needed. The two-core natural run supplies the low reference. A candidate high setting must raise mean waiting per workload CPU by at least 0.20, and either increase the busy fraction by 0.12 or increase mean runqueue delay by both 0.1 ms and 25%. When comparable kernel wait counters are unavailable, the design uses sampled excess runnable threads per CPU and the busy-fraction criterion. The first qualifying setting completes the freeze. If none qualifies, the controller stops before comparing policies. A deterministic rotation schedules each policy in each ordinal position across the three repetitions of a composition and contention level. The nominal matrix contains 54 policy trials, plus calibration. [Controller](../scripts/run_benchmark_e2e.py) · [Contention criteria and order](../scripts/benchmark_e2e_design.py)

### Scheduling and timing

| Arm | Workload class | Scheduler and transitions |
| --- | --- | --- |
| B1 | `SCHED_OTHER` | Default EEVDF with sched_ext disabled. The agent retains the sandbox and replay validation hooks used throughout the experiment. The scheduler control bridge is inactive. |
| B2 | `SCHED_EXT` | Follow-up 03 `agent_demo` in partial-switch mode with `--real-policy off`. The loader observes wake paths and queue depths with zero preference admissions. |
| B3 | `SCHED_EXT` | The same loader, watch registration, hook publication and observations as B2, with `--real-policy refined`. A qualifying TCP wake refreshes four admissions for one second. A qualifying post-tool continuation opens a separate one-second window. |

Both custom arms rebuild from commit `9d2bd66b0773977395d56948ef1464b68d4b0d29`. The build checks the archived Makefile and scheduler sources against the Follow-up 03 hashes. The privileged launcher copies the executable into a sealed file descriptor after matching an approved digest. This pins the historical 2,048-event observation limit. Later source revisions introduced an optional larger replay-tracing limit. The launcher checks the reported policy, 2 ms slice, partial switching and classifier options, and records the sched_ext generation before and after each trial. Teardown requests normal detach and checks that the system returned to its original disabled state. [Original scheduler sources](https://github.com/BeenoSun/CSE506-OS-project/tree/9d2bd66b0773977395d56948ef1464b68d4b0d29/src) · [Build, enrollment and cleanup](../scripts/benchmark_e2e_policy.py)

Each native process starts behind a gate as the ordinary workload user with supplementary groups cleared. Before exec it sets its CPU mask and scheduling class. In B2 and B3 its direct parent registers the gated PID through the loader’s authenticated runtime socket. External tools inherit scheduling class and affinity, and competing CPU workers explicitly enroll in the same arm. Relay and monitoring services use EEVDF on service CPUs. The common observer checks live thread lifetimes, CPU masks, `sched_getscheduler` and `ext.enabled` in procfs. Its samples can miss very short-lived descendants. It measures CPU busy time from `/proc/stat` and, when available, aggregates wait time and timeslices from `/proc/schedstat`. [Native launch gate](../scripts/benchmark_e2e_launch.py) · [Common observer](../scripts/benchmark_e2e_observe.py)

An individual time starts at the child’s monotonic timestamp after gate release immediately before exec. It ends when the parent observes the native process exit. The interval includes recorded model waits, native tools, scheduling and process-exit observation. Source restoration, relay preparation and the post-run correctness check fall outside it. Makespan runs from the earliest of the five starts to the latest finish. Only complete validated trials contribute performance observations. Each individual time uses the median successful B1 duration of the same instance, composition and load as its denominator. Makespan uses the median B1 makespan of the matching composition and load. The analysis retains raw times, reference values, sample counts, exclusions and geometric means of the normalized individual times. A missing baseline leaves a ratio undefined. [Launch timestamps](../scripts/benchmark_e2e_launch.py) · [Normalization](../scripts/benchmark_e2e_design.py)

### Replay fidelity and correctness

The workload uses its pinned source checkout and original issue with the stable private Codex home layout. The local relay serves the selected recording to the pinned Codex 0.169.0 executable. Replay opens neither the API credential nor the spend ledger. The unprivileged client can connect only to its assigned loopback replay port. The native sandbox, hook guards and provider controls still apply. Public evidence carries identities, digests and aggregate verification results. The private tape, model text, tool outputs and detailed diagnostics remain on the machine. [Replay relay](../scripts/benchmark_relay_process.py) · [Client restrictions](../scripts/benchmark_client.py) · [Private home](../scripts/benchmark_native_home.py)

Practical replay verification compares model requests, streamed responses and timing, native tool decisions, actions and exit status. The Follow-up 07 rules cover recorded sources of output variation such as identified directory-listing timestamps. A clipped result establishes agreement only for its model-visible bytes unless full-output evidence is available. A matching final patch alone cannot establish replay fidelity. [Native verifier](../scripts/benchmark_native_fidelity.py) · [Directory-output evidence](../scripts/benchmark_directory_fidelity.py)

Two narrowly scoped comparisons can reconstruct the original signed request during evaluation. On the first request, the parent attests the pinned clean Git checkout, its workspace root and its empty remote list before launch. The matcher may compare the pinned client’s optional Git enrichment against exactly that state. On input 21 of the frozen pytest-5692 tape, the patch matcher can try the six permutations of three displayed success lines. It checks their path and operation digest against the direct model-selected patch, requires the whole signed input and every tool-result digest to match, and checks a retained original result when available. Independent verification reconstructs both request signatures and binds each changed display to the original and current completed native actions. A changed status, shell output, patch argument or unaccounted-for wrapper byte fails the comparison. Private journals retain the proof. Public diagnostics expose bounded counts, result types and equality flags. [Initial Git check](../scripts/benchmark_e2e_git_metadata.py) · [Patch result comparison](../scripts/benchmark_e2e_patch_result.py) · [Screened diagnostics](../scripts/benchmark_diagnostics.py)

After timing, the grader reconstructs the binary Git diff of the evaluation workspace against the pinned base using an independent index under the ordinary workload account. It checks the official record and replay grades from Follow-up 07 against their distinct run IDs, dataset revision, grading image, test expectations, resolved reports and archived patch inputs. The evaluation patch must match both accepted inputs byte for byte. The receipt names the method `exact_patch_prior_official_grades` and sets `grading_tests_rerun` to false. A difference yields an unverified patch and a failed timing observation. This avoids running Docker or the official test suites during the performance trial. [Post-run correctness check](../scripts/benchmark_e2e_grade.py)

### Reproduction on the prepared host

From the repository root, build the pinned loader as the ordinary user and print the prospective design. The privileged command runs or resumes the offline campaign for the invoking workload account. It requires the prepared Follow-up 07 source and grading caches, its private tape spool, the pinned Codex executable and an initially disabled sched_ext. The controller takes both the campaign and source-cohort locks. It checkpoints intent before dispatch, preserves interrupted attempts, and resumes from the last completed ordinal using the original design. [Campaign entry point](../scripts/run_benchmark_e2e.py)

```sh
python3 scripts/benchmark_e2e_policy.py --build-frozen
python3 scripts/run_benchmark_e2e.py --plan
pkexec /usr/bin/python3 -I "$PWD/scripts/run_benchmark_e2e.py" --run --uid "$(id -u)"
```

The public checkpoint is `/var/lib/cse506-followup08/status.json`. The coordinator keeps detailed per-attempt files under its private directory. To rebuild the analysis, Markdown report and three-panel figure, use a Python environment with Matplotlib 3.11.2. Report generation reads the screened checkpoint and requires ordinary user privileges. [Report generator](../scripts/report_benchmark_e2e.py) · [Plotting code](../scripts/plot_benchmark_e2e.py)

```sh
mkdir -p docs/evidence/followup08
cp /var/lib/cse506-followup08/status.json docs/evidence/followup08/snapshot.json
python3 scripts/report_benchmark_e2e.py docs/evidence/followup08/snapshot.json
```

### Fixed two-core evaluation

Reducing the workload mask to one CPU caused signed tool-result differences during EEVDF characterization. The alternative evaluation holds the workload on CPUs 2 and 4. Qualification runs the original ten trajectories in two groups under EEVDF with no background workers. An initially unqualified trajectory can receive one individual second attempt. Admission uses the original category ranks to choose equally sized fixed groups from the verified trajectories. Qualification time does not enter the policy comparison. [Shared-core controller](../scripts/benchmark_e2e_shared.py) · [Qualification and selection](../scripts/benchmark_e2e_shared_design.py)

The low setting has no background workers. The three prospective higher settings use four ordinary workers sharing the two workload CPUs. Each has a synchronized 40 ms period with a 10, 15 or 20 ms busy interval. The controller measures the first 12 seconds of concurrent activity under EEVDF on each candidate setting and freezes the first higher setting that meets the stated utilization, queueing and delay criteria. A usable window requires concurrent native lifetimes, verified enrollment, isolated services, a signed offline model exchange for each agent and no earlier divergence. The receipt separately records the complete workflow outcome. If the native windows cannot separate the levels, the controller measures the same settings in paired worker-only controls. It labels the pressure source in the freeze and records achieved pressure in each real trial. [Window validation](../scripts/benchmark_e2e_window.py) · [Worker controls](../scripts/benchmark_e2e_load_control.py)

For a direct native patch, qualification can retain a concrete success display whose signed item and tool-result digests match the frozen recording. The private witness binds the original tool call, its affected paths and operations, both actual native completions and an independently accepted final patch. It can account for the CLI's elapsed-time display and the order in which paths within the same operation group are listed. The replay and independent verifier reconstruct the entire frozen request. Any additional output, setting, or permission difference still rejects the exchange. The controller freezes witnesses before comparative trials and keeps them outside Git. [Witness management](../scripts/benchmark_e2e_witness.py) · [Independent verification](../scripts/benchmark_e2e_patch_fidelity.py)

Run the fixed-two-core protocol on the prepared laptop with `pkexec /usr/bin/python3 -I "$PWD/scripts/run_benchmark_e2e.py" --run --shared-cores`. A subsequent `--run` resumes the stored design. The screened snapshot retains earlier characterization attempts and the reason for changing the CPU configuration.

The fixed-two-core campaign qualified all ten original trajectories and retained their original category rankings. Both selected native calibration windows contained all five mixed agents. Low contention used no workers, and high contention used four workers with a synchronized 10 ms busy interval in each 40 ms period. The first policy trial began after this choice was saved. [Measured settings and qualification](END_TO_END_RESULTS.md)

A policy timing enters the analysis only when all five agents in that trial verify. The raw trial record preserves each observed launch, finish, replay status and patch grade even when another agent in the same trial diverges. For each composition and contention level, the analysis takes the median of the valid B1 times for each instance and calculates the makespan reference separately. A missing B1 reference leaves the corresponding normalized value unavailable. The figure prints the number of eligible individual times and makespans under each policy. [Analysis](../scripts/benchmark_e2e_design.py) · [Plotting](../scripts/plot_benchmark_e2e.py)

The report checks B1's scheduler state and reads the observed B2 and B3 modes from their kernel attachment receipts. It reports preferred admissions from complete kernel accounting, including the contribution from failed trials. It computes a three-repetition policy contrast only when all three policies have complete timing samples in that setting. When every setting has missing repetitions, it reports the range of observed B3-to-B2 differences across settings with both endpoints, alongside the number of contributing settings. These estimates describe the successful trials on this host. [Reporting code](../scripts/report_benchmark_e2e.py)

### Follow-up 08 replay reliability update

The corrected evaluation uses the original ten tapes, five-agent rosters, two contention settings and 54 policy assignments. The original screened snapshot is pinned by SHA-256 (`ca7891bcac698756fcd35f6444989b24f5e9a7365a783530aef3b669f941aa9f`). The new controller assigns fresh session names and stores its state in a separate directory. It reuses the frozen patch witnesses and verifies the corrected runtime fingerprint on resume. A concurrent five-agent, high-contention EEVDF trial verifies the two priority trajectories before the policy matrix begins. Completion times and B1 normalization references for the new matrix come exclusively from its own policy trials. [Controller](../scripts/benchmark_e2e_reliability.py) · [Original report](https://github.com/BeenoSun/CSE506-OS-project/blob/2a41aac/docs/END_TO_END_RESULTS.md)

The original 19 failed trials contained 21 agent-level divergences. The failure inventory can be regenerated from the tracked snapshot alone. Fixed-path diagnostic programs on the benchmark host can also authenticate the original tape, model-visible tool result and native shell completion against a failed run. They publish classifications and digest comparisons. Shell output retained for the diagnostic stays in the host’s private benchmark directories. [Original failure inventory](evidence/followup08-reliability/original-failures.json) · [Screened diagnostic results](evidence/followup08-reliability/original-diagnostics.json)

The revised matcher limits stream-order comparisons to eight calls identified by the frozen tape, issued command and call hashes, and model input position. It can reconstruct the observed placement of specific missing-path or missing-executable diagnostics while checking the remaining output bytes. The Matplotlib root-listing case composes that check with the existing verified clock and procfs fields. The clipped pytest case also reconstructs the pinned Codex clipping rule from the full native body. The relay still checks the entire signed request and its components. The independent verifier matches the command, native exit and full output digest for both executions, including bytes outside the visible clip. The root-owned diagnostic captures reach the isolated relay through read-only descriptors for the specific recordings that need them. [Matcher](../scripts/benchmark_e2e_gnu_result.py) · [Independent verifier](../scripts/benchmark_e2e_gnu_fidelity.py) · [Private witness loader](../scripts/benchmark_e2e_shell_witness.py)

After the last policy trial, the fixed-case diagnostic scripts gained a read-only `--revised` mode for the three remaining divergences. The pytest check reconstructs the split diagnostic and compares the full native and signed-result digests. The Sphinx check records the matching command and exit status alongside the differing output digests. The report associates these findings with the exact measured snapshot by SHA-256 and retains the original trial verdicts. [Pytest diagnostic](../scripts/diagnose_f08_pytest9359.py) · [Sphinx diagnostic](../scripts/diagnose_f08_remaining.py) · [Screened results](evidence/followup08-reliability/remaining-failures.json)

### Follow-up 08 heavy CPU contention

The three-level comparison takes the 54 corrected low and moderate trials from the published snapshot with SHA-256 `13f02a52b302ba734857e9ded69467cec831062c886a1987a6f9e6d215814345`. Its original `high` label denotes the four duty-cycled workers, now called moderate. To put sustained demand on both workload CPUs, the new candidates use ordinary continuous workers on the same two CPUs. The 27 new assignments retain the five-agent rosters, three repetitions and balanced policy order. Load selection uses only EEVDF observations. [Corrected trial source](evidence/followup08-reliability/snapshot.json)

The controller characterizes CPU utilization, runnable wait and scheduling delay for both the full trial interval and a fixed 12-second window when all five native agents and the workers are present. Runqueue waiting time summed across the two CPUs and divided by their available CPU time gives the average number of tasks waiting per CPU. Dividing the same summed waiting time by the dispatch count gives the mean delay per dispatch. The observer and offline replay services run on separate physical cores. [Pressure counters](../scripts/benchmark_e2e_observe.py) · [Window verification](../scripts/benchmark_e2e_window.py)

Candidate order and thresholds are fixed in code. Four continuous workers run first, with six available if the first setting falls short. In each interval the observer must record at least 90% busy time, one waiting task per CPU and 1 ms mean delay per dispatch. A candidate also needs verified worker progress, five overlapping agents with offline exchanges, correct scheduler enrollment and teardown. The controller persists the first qualifying setting and timestamps the freeze before dispatching the policy matrix. It checkpoints each scheduled attempt and retains genuine replay failures. [Selection criteria](../scripts/heavy/benchmark_e2e_heavy_calibration.py) · [Campaign controller](../scripts/heavy/benchmark_e2e_heavy.py)

The new entry point uses the same two campaign locks, ten tapes, native executable, replay verifier, patch witnesses and scheduler binary as the corrected campaign. One change to the native runner permits its existing EEVDF sampling window on a session named `v2-heavy-cal-…`. The controller verifies that reversing this single session-name check reproduces the published native module and the full corrected runtime fingerprint. It separately checks the actual heavy-run fingerprint before and after each trial. The timed campaign uses `2a89a448a5764f4e0b4c34dddec75dab5b625074169adb9ca2389dc012220406`. [Entry point](../scripts/heavy/run.py) · [Native runner](../scripts/benchmark_e2e_native.py)

On the prepared host, `python3 -I scripts/heavy/run.py --plan` prints the published Follow-up 08 workload, candidate loads, runtime fingerprint and trial order. To run or resume the historical heavy campaign, use a checkout at `184eb77` and execute `pkexec /usr/bin/python3 -I -B "$PWD/scripts/heavy/run.py" --run --uid "$(id -u)"` there. Native execution verifies the checkout's actual runtime fingerprint. The screened checkpoint is `/var/lib/cse506-followup08/heavy/status.json`. The two-level controller is archived at `c8eb6a7`. [Heavy controller](https://github.com/BeenoSun/CSE506-OS-project/blob/184eb77/scripts/heavy/run.py) · [Two-level controller](https://github.com/BeenoSun/CSE506-OS-project/blob/c8eb6a738661245067cd48a66234409376a43f16/scripts/run_benchmark_e2e.py)

The failure diagnostic can test whether changing only printed file dates or elapsed seconds reproduces the complete native output digest of a failed shell action. Where an authenticated recording and failed signed result are available, it independently reconstructs the tool result that the agent saw. The published early checkpoint preserves these paired checks for the first seven policy trials and the calibration. Subsequent checks compare the completed trial receipts against that exact checkpoint before carrying a finding forward. The final report gives separate counts for verified signed results, native-only reconstructions and unresolved cases. Every policy timing uses the original trial verdict. [Diagnostic](../scripts/diagnose_f08_heavy.py) · [Early screened checks](evidence/followup08-heavy/diagnostic-prefix-results.json)

## Follow-up 09 — Scheduling effectiveness

Follow-up 09 reuses the ten offline recordings, previously accepted patches, two workload CPUs and four continuous workers from the high-contention evaluation. The scheduler binary and its three policy configurations come from the frozen Follow-up 03 implementation. Setup, evidence extraction and grading are outside the end-to-end interval. The input snapshots are pinned by digest. [Experiment design](../scripts/followup09/campaign.py) · [Host entry point](../scripts/followup09/run.py)

The controller checks all three five-agent compositions under EEVDF, then checks the mixed composition under each custom scheduler mode. A passing qualification requires a common interval with all five agents running their trajectories, five complete offline replays, five accepted patches, the expected recordings and request/tool counts, verified scheduler enrollment, worker progress and cleanup. Each failed combination may have one further qualification attempt with exactly the same implementation. Only a complete set of passing qualifications admits the 27 new balanced policy trials. The controller retains every attempt. The separate diagnostic runs use the mixed roster and fall back to moderate contention if the high-load qualification fails. [Qualification and checkpoint logic](../scripts/followup09/campaign.py)

The relay checks the frozen tool call and request when reconciling differences in displayed file timestamps, displayed elapsed seconds or the ordering of an identified shell diagnostic. The independent verifier reconstructs native output and model-visible tool results, including the original clipping rule where applicable. It also checks that the issued command, exit status, recorded action and other request fields agree. Both stages operate on results of real local execution. [Display fields and stream order](../scripts/benchmark_f09_fields.py) · [Relay comparison](../scripts/benchmark_f09_result.py) · [Independent verifier](../scripts/benchmark_f09_fidelity.py)

The transition analysis joins each agent's local tool lifecycle to its own model exchanges. It identifies the send time of a Responses event from the flush carrying its final bytes, using the recorded stream to identify the event type. M1 starts at the first response event, M2 starts at the response completion event, and both end at initiation of the first tool in the corresponding batch. M3 runs from the last tool's completion to receipt of the next request. The analysis retains early starts, exclusions and missing pairs separately. [Transition extraction](../scripts/followup09/transitions.py) · [Responses streaming events](https://developers.openai.com/api/reference/resources/responses/streaming-events)

Kernel measurements distinguish a thread becoming runnable from its first subsequent execution. Historical custom-scheduler traces already record classified wakeups and whether they received preferred treatment. New diagnostic trials can additionally attach a passive observer to the enrolled workload processes. The clean end-to-end EEVDF baseline uses its original instrumentation. Trial evidence retains queue depth distributions, worker CPU service and iteration counts alongside coverage and trace-loss counters. [Archived scheduler traces](../scripts/followup09/scheduler_archive.py) · [Passive observer](../scripts/followup09/wake_trace.py) · [Linux wakeup latency measurement](https://docs.kernel.org/trace/histogram.html)

### Native launch and measurement validation

Each relay runs under a separate account and loads a restricted copy of the Python modules. The first Follow-up 09 protocol referenced a verifier in a subdirectory that this copy omitted. A test invoking Python in the actual staged directory reproduced the missing-module exception when a tool result required fallback matching. The corrected deployment puts the shared verification functions in the relay's normal module set. The host keeps responsibility for reading private evidence. The regression test exercises fallback, verifies a reconstructed output against its recorded digest, and rejects changed output. [Staged relay regression](../tests/test_followup09_staged_projection.py)

The passive observer originally read bpftrace's standard output as newline-delimited JSON. Its live preflight returned a JSON decoding error. The revised invocation directs bpftrace's structured output to a dedicated private file and saves compiler diagnostics separately. It skips empty lines and reconciles the recorded waking, runnable and switch counts with the kernel totals and reports overwritten wakes separately. A reported loss or malformed event invalidates that observation. The controller stores the preflight result by protocol fingerprint and repeats it after a protocol correction. [Passive trace parser](../scripts/followup09/wake_trace.py) · [Live preflight](../scripts/followup09/wake_smoke.py)

The measurement host retains the original checkpoints, compressed event files and detailed analyses. For public reporting, the reducer groups each source, load, roster and policy separately and requires three contributing repetitions for duration percentiles. Counts include usable observations before a failed replay, and the reports give whole-trial acceptance separately. Distinct protocol revisions keep independent qualification and timing records. [Scheduling reducer](../scripts/report_followup09_public.py) · [End-to-end reducer](../scripts/report_followup09_e2e_public.py)

The end-to-end reducer authenticates each compressed first-rejection record against its trial checkpoint. It distinguishes tool outputs issued in the immediately preceding exchange from older results that reappear in the request. It then compares the exit status and full-output digest of uniquely matched native commands. These checks locate a divergence even when the actual output text is unavailable. [Rejection analysis](../scripts/report_followup09_e2e_public.py)

The passive analysis verifies the observer's own counters for each diagnostic. It reports every recorded wake missing its first switch, the subset inside the two qualifying phases, overwrites of pending wakes and reported transport losses. An accepted stream with zero reported transport losses can still contain an unmatched wake. Phase percentiles use only observed matched pairs. The small preflight fixture and the full five-agent diagnostic each produce their own validation receipt. [Trace validation](../scripts/followup09/wake_trace.py) · [Scheduling analysis](../scripts/report_scheduling_effectiveness.py)

### Follow-up 09 fixed-trajectory replay

The update changes the experimental unit to a frozen sequence of model decisions and the native work those decisions produce. Another output-specific filter would still require predicting the next clock, listing, or diagnostic difference. The new path checks the identity and outcome of each executed tool. It reuses the ten recordings, the pinned Codex client, the reference workspaces, and the existing timed Responses stream. An ordinary output change therefore needs no new rule for its content. [Request handler](../scripts/benchmark_practical_http.py) · [Trajectory matcher](../scripts/benchmark_fixed_trajectory.py)

Before launching clients, the supervisor verifies each recording digest against the frozen selection and associates model-issued call IDs with the original native completion records. The isolated offline relay receives an ordered list of integer shell exits, native patch outcomes, and empty entries for decisions without execution. On each incoming request it checks the recorded turn, the order of input items, request settings, tool identities and arguments, environment and permission controls. An ordinary result can differ only at the position of an earlier issued call. The result must have the expected native envelope and outcome. The same check applies when several results change at once or an old result reappears in later history. A changed refusal, pre-execution failure, unknown control envelope or request setting fails the comparison. The relay serves the original response frames on the recorded relative schedule only after the actual request passes. [Relay setup](../scripts/benchmark_relay.py) · [Native recording verification](../scripts/benchmark_native_fidelity.py)

After the client exits, the verifier rechecks the changed request positions against the sealed recording and independently matches the native hooks and CLI completion records. It verifies ordered model and tool calls, exact shell commands and exit codes, patch paths and operations, the final diff previously accepted by two official grading runs, and zero outbound relay requests. It also checks the stream, the assigned CPUs and scheduler, and process cleanup. The private receipt retains native tool CPU service for both recording and replay, plus counts of results whose output varied. CPU service can vary with scheduling and is reported as a sanity measurement. The completed output text is never replaced in the client. [Independent verification](../scripts/benchmark_native_fidelity.py) · [Final workspace check](../scripts/benchmark_e2e_grade.py)

The pilot launches the two mixed-roster clients implicated in earlier failures under EEVDF on the two workload CPUs with four continuous workers. The controller requires overlapping execution, both accepted patches and both complete replay receipts before starting five-agent qualification. The five assigned qualification settings, 27 clean timing runs, and separate passive-tracing runs retain their existing order and definitions. The pilot has its own checkpoint and contributes no policy timing sample. The protocol fingerprint binds dispatch, replay, verification and instrumentation for the entire campaign. Earlier checkpoints remain independently reproducible. [Pilot and qualification](../scripts/followup09/campaign.py) · [Linux runner](../scripts/followup09/run.py)

Before dispatch, the controller checkpoints the assigned roster, policy and attempt. If power or an operator interrupts a run, the next invocation records that attempt as interrupted and retries its assigned cell with a fresh session. Completed trials retain their original receipts. The endpoint and wakeup analyses draw their observations from completed trial exports. [Checkpoint validation and retry logic](../scripts/followup09/campaign.py)

On the prepared Linux host, the following commands show the assignment, run or resume it under the invoking account, and regenerate the grouped end-to-end results.

```sh
python3 -I scripts/followup09/run.py --plan
pkexec /usr/bin/python3 -I -B "$PWD/scripts/followup09/run.py" --run --uid "$(id -u)"
python3 scripts/report_followup09_e2e_public.py /var/lib/cse506-followup09/status.json
```

The focused regression tests exercise changed and repeated shell and patch results, an exact nonzero exit, denied and malformed returns, changed arguments and request fields, changed native status, and tampered verification evidence. The HTTP test checks the actual returned stream bytes and confirms that a rejected request receives no model event. [Matcher tests](../tests/test_benchmark_fixed_trajectory.py) · [HTTP tests](../tests/test_benchmark_practical_http.py) · [Pilot tests](../tests/test_followup09_campaign.py)

## Follow-up 10 — Live evaluation

The live controller reuses the native launch barrier, CPU placement, hook permissions, contention workers, kernel observer and frozen scheduler from Follow-up 08. A live loopback relay streams each genuine Responses API frame to Codex as it arrives. This lets the model choose its next action from the current workspace and eliminates the need to fit a live interaction into a stored trajectory. The pilot runs the first frozen mixed-roster task with B3 on the two workload CPUs. The gate requires verified native lifetime and placement and a delivered provider response with the requested model family, reasoning effort, mode and service tier. Task correctness is measured independently. [Controller](../scripts/run_live_evaluation.py) · [Native launch and measurement](../scripts/benchmark_e2e_native.py) · [Live relay](../scripts/benchmark_live_relay.py)

### Assignment and timing

The controller reads the archived Follow-up 08 roster and pins each instance's base commit. An unprivileged worker restores a fresh Git checkout and verifies its clean status, base commit and absence of remotes. The five ordinary-user native clients and any workload workers share CPUs 2 and 4. Service processes occupy separate physical cores. Each low-contention trial uses zero background workers. A moderate trial uses four workers aligned to the same monotonic 40 ms period with 10 ms of active work. B1 uses the default Linux scheduler. B3 attaches the pinned refined loader, enrolls the native processes and their descendants under `SCHED_EXT`, and receives the ordinary native hook transitions. The observer samples workload and service enrollment, while the loader reports TCP and child-exit wake candidates, actual policy admissions and detach status. Very short-lived threads can fall between samples. [Scheduler and worker implementation](../scripts/benchmark_e2e_policy.py) · [Placement observer](../scripts/benchmark_e2e_observe.py)

Each of ten blocks per load has one B1 and one B3 trial, with five B1-first and five B3-first blocks at each load. The two loads alternate their order across blocks. A root-owned assignment intent is saved before any native execution. A process interruption consumes that assignment. Each client has a 360-second native limit, 48 requests and up to 16,384 output tokens per request. Its interval begins immediately before gated native exec and ends at the supervisor's observation of kernel pidfd readiness. A trial's makespan spans its earliest launch through its last exit. Independent checkouts, relay startup, scheduler attachment and official grading fall outside those clocks. The relay records request arrival, dispatch, provider headers, terminal response and delivery outcome on the same monotonic clock. Remote durations include the network and stream delivery, and overlapping agents can accumulate more remote seconds than the makespan. [Process clocks](../scripts/benchmark_e2e_launch.py) · [Assignment and pilot gate](../scripts/run_live_evaluation.py)

### Credential isolation and billing

Each relay runs as a separate unprivileged service account with a fresh random loopback endpoint. The supervisor passes a credential pipe and a descriptor for the round ledger, closes its copies at launch, and keeps the key out of the workload's environment, files and command line. The relay refuses inbound authentication headers and accepts text requests and local tools under the existing native restrictions. It pins `gpt-6.2-sol`, medium effort, standard reasoning, default service tier and `store=false`. It connects to the fixed public Responses endpoint, applies the existing provider-control checks, and forwards the validated stream and supported safety headers to the client. The project retains request timings, effective configuration and billing receipts. [Descriptor handoff](../scripts/benchmark_relay_fds.py) · [Responses transport](../scripts/benchmark_stream.py) · [Native permissions](../scripts/benchmark_client.py)

The Follow-up 10 ledger starts at zero, includes the pilot, and has a $40 target and a $60 maximum. A process lock serializes reservations and settlements across all relays. A reservation covers the full 922,000-token model input bound at the most expensive long-context cache-write rate plus the output cap. A validated terminal usage receipt releases the unused amount. An interrupted or unaccounted request keeps its upper bound. A relay can wait up to 65 seconds for other reservations to settle and records that admission delay separately. Receipt estimates use ordinary input, cached reads, short and long cache writes, and output at the published rates. [Billing model](../scripts/benchmark_budget.py) · [OpenAI pricing](https://developers.openai.com/api/docs/models/gpt-6.2-sol)

### Raw evidence, grading and analysis

The local campaign root is `/var/lib/cse506-followup10`. Its administrator-only `private/` directory holds the design, intents, individual timing receipts and trial reports. The protocol's task directories retain owner-only native hook journals, relay receipts and the official grader's patch and logs. After each timed arm, the controller preserves the checkout for that specific attempt. After the measurement schedule closes, it grades each saved checkout under the ordinary account with the pinned SWE-bench harness and rootless Docker image. Different instances can be graded concurrently. An empty patch, an unresolved patch, an official test timeout and a grader error have distinct evidence. A successful native turn can produce an incorrect patch. A timed-out native turn can leave a patch that passes. [Independent grader](../scripts/benchmark_grader.py) · [Native tool CPU meter](../scripts/benchmark_native_metrics.py)

The public report uses grouped trial receipts. It gives elapsed time to exit, successful completion times, full-roster makespans, completion and acceptance rates, model and tool counts, and receipt coverage. Paired differences compare both policies within the same load and block. Resampling an entire paired block preserves the dependence among the five concurrent agents. The report also reconstructs the matching mixed-roster replay makespan differences from the archived Follow-up 08 analysis. [Report generator](../scripts/report_live_evaluation.py) · [Live evaluation results](LIVE_EVALUATION_RESULTS.md)

The local raw-receipt audit reproduces each public trial from its private agent records, reconciles terminal usage with the ledger, and pools individual and remote durations by policy and load. It checks native classes and affinities, service placement, overlapping native lifetimes and synchronized worker progress. Its export includes hashes of the retained runtime source files. A second audit under the ordinary account checks every available graded patch against the pinned instance, image, grader and official outcome. [Raw-receipt audit](../scripts/benchmark_live_audit.py) · [Grading reconciliation](../scripts/report_live_evaluation.py)

When an official grader returns an infrastructure error, the controller keeps the failed attempt and its patch. After the parallel graders close, it gives each such workspace one serial local regrade and checks the original patch digest before cleaning up. The independent audit also compares the saved patches byte for byte. The `--finish-grades` entry point performs this work on a closed native schedule using its existing private trial receipts. On this host one observed failure occurred when the Docker client tried to inspect an already removed container during final reporting. [Local grade recovery](../scripts/run_live_evaluation.py) · [Recovery regression test](../tests/test_live_evaluation.py)

The retained runtime fingerprint identifies the code used during acquisition. Comparing its nine recorded modules with the released sources found two differences. The native launcher now requires the literal Boolean `True` to select live mode, which was the value on every measured trial. The controller gained grade-only recovery, receipt export and changes to post-measurement grading. The serial recovery ran on the saved checkout after all native intervals had closed. [Acquisition fingerprints and checks](evidence/followup10/distributions.json) · [Final grade audit](evidence/followup10/grading.json)

### Follow-up 10 high-contention extension

The `--high` option reads the four-worker continuous setting from the fingerprinted Follow-up 08 freeze and the original live pilot and comparison from their published receipt. It assigns ten new blocks, each with one B1 and one B3 run. B1 runs first in odd blocks. All five source commits, the Codex executable, the scheduler loader, CPU placement and the limits of 360 seconds, 48 requests and 16,384 output tokens per response match the original live evaluation. The completed pilot supplies the configuration check. High-contention trials have their own assignment intents and raw measurement directory under `/var/lib/cse506-followup10/high/`. A single campaign lock protects all live phases. On resume an existing intent consumes its assigned run, and a closed native interval can be graded separately. [Live controller](../scripts/run_live_evaluation.py) · [Frozen high setting](evidence/followup08-heavy/snapshot.json)

The original append-only ledger remains the sole authority for paid requests. The extension verifies the opening balance against the completed original receipt, including its unsettled reservation. Each high trial saves balances before and after execution. The relay measures its existing admission path from request arrival through dispatch. It additionally timestamps the first refusal caused by outstanding reservations and measures the elapsed wait through eventual admission or terminal refusal. This interval includes intervening backoff and ledger-lock acquisition. The published evidence distinguishes affected requests and failed admissions. Remote response time starts at dispatch, and the aggregate delays of concurrent clients overlap. [Relay](../scripts/benchmark_live_relay.py) · [Cumulative accounting](../scripts/benchmark_budget.py)

The data audit independently walks each ledger entry in append order, including the earlier phase. For a reservation it adds the maximum allowed charge. For a settlement it replaces that amount with the receipt's lower and upper estimates. It verifies the original closing balance at the boundary, checks the ceiling after every entry and compares the final balances with the public snapshot. This yields peak simultaneous exposure even between trial checkpoints. [Ordered accounting and pressure audit](../scripts/benchmark_live_audit.py)

Each continuous worker must show CPU service, completed loop iterations, the expected scheduler and affinity, and a lifetime spanning the native observation interval. The common service-CPU observer takes extra per-CPU counter snapshots approximately every five seconds in both high-load arms. Consecutive snapshots partition the timed interval, including the final partial window. The pressure audit checks elapsed time and CPU ticks against the enclosing trial. Full-trial busy fraction, accumulated scheduler wait per CPU-second, average wait per timeslice and sampled runnable threads per CPU document the actual pressure. The table counts windows of at least five seconds. The trial evidence retains every window. [Observer](../scripts/benchmark_e2e_observe.py) · [Raw-receipt audit](../scripts/benchmark_live_audit.py)

The high-contention report uses the same paired-block bootstrap and independent SWE-bench grading as the first phase. It compares live and fixed-trajectory replay medians within the high-load mixed roster and keeps the two collection periods identifiable. The original four public evidence files remain the inputs for their original analysis. The extension publishes its own grouped measurements, paired estimates, timing audit and grade audit. [Live results](LIVE_EVALUATION_RESULTS.md) · [High-contention report generator](../scripts/report_live_high.py)

All 20 trials used the same archived measurement runtime, `runtime-e4b2a62b3347fdabce4e9cc3`. Its recorded module hashes match the published sources except for the controller. The published controller also checks the binary and source pins against the original phase before starting, reuses measured checkpoints on resume, and acquires the campaign lock for an offline audit. The host retains the acquisition copy and its module hashes for verification. [Runtime hashes](evidence/followup10-high/distributions.json) · [Controller](../scripts/run_live_evaluation.py)

## Follow-up 11 — Mechanism ablation and parameter sensitivity

One configurable loader supplies all 16 experimental settings. This keeps compilation and observation costs common across the ablations. Before loading BPF, the executable sets read-only parameters for RESPONSE_READY preference, REQUEST_READY preference, credits per response and the slice. B2 selects the original off mode with both classifiers active. In refined mode, the new flags gate the start or refresh of a preference epoch after the normal classifier identifies the signal. Configured slices apply at the shared insertion point for both dispatch queues, including background workers. The normal-after-preferred dispatch rule and one-second expiration are the original rules. The historical experiment controllers continue to use their separately pinned loader. [Kernel admission and dispatch](../src/scx_agent.bpf.c) · [Loader and settings](../src/scx_agent.c)

The response state uses one atomic 64-bit compare-and-swap. Its top 37 bits hold the exact nanosecond offset from window publication. A 23-bit revision counter and four-bit balance occupy the remaining bits. Credits 0 through 8 and the expiry value 15 are distinct. This preserves the 137-second timestamp range for a 120-second observation window. The revision counter detects saturation at 8,388,607 and records a conflict on a subsequent update. Continuations use their existing uncapped counter. The same compiled C logic is exercised for budgets 1, 4 and 8, including stale refreshes, saturation, concurrent depletions and post-tool expiry. Against the source header from the measured Follow-up 03 commit, all 65,536 default-policy transitions produced identical observable fields. [Packed state](../src/agent_shared.h) · [Compatibility fixture](../tests/refined_compat_fixture.c) · [Boundary tests](../tests/test_preference_kernel.py)

On the prepared host, the following commands independently regenerate the two decision streams and check that they match.

```sh
trial_build=$(mktemp -d)
git show 9d2bd66b0773977395d56948ef1464b68d4b0d29:src/agent_shared.h > "$trial_build/agent_shared.h"
cc -O2 -DARCHIVED_ABI -I"$trial_build" tests/refined_compat_fixture.c -o "$trial_build/original"
cc -O2 -Isrc tests/refined_compat_fixture.c -o "$trial_build/current"
"$trial_build/original" > "$trial_build/original.txt"
"$trial_build/current" > "$trial_build/current.txt"
cmp "$trial_build/original.txt" "$trial_build/current.txt"
sha256sum "$trial_build/original.txt" "$trial_build/current.txt"
```

The controller uses three randomized complete blocks with seed 50611. Each block contains six moderate and ten high settings. Budget 4 and slice 2 ms serve as shared reference cells. The job uses the Follow-up 09 tapes, clean source checkouts, native Linux scheduling class and two workload CPUs for five agents. Four workers share those CPUs, and the service processes run on the original service CPUs. The concurrent clients replay fixed responses against real native tool calls and verify action outcomes, final patches and zero outbound inference. Setup, extraction and grading occur outside the measurement interval. A written assignment intent precedes each launch. Resuming keeps completed and interrupted attempts in order. [Experiment controller](../scripts/run_design_sensitivity.py) · [Shared native measurement](../scripts/benchmark_e2e_native.py)

The prepared host uses kernel `7.0.0-43-generic`. Its sensitivity loader SHA-256 is `d41d3242768a4cc816e7cdf56238e3823c249687054c5a5a4cbef4ff1506f700`. The controller checks that digest, seals the executable bytes and verifies the loader's attachment receipt for each trial. A rebuild in a different checkout or against different kernel BTF can change the digest. The two untimed attachment checks exercised B2 at 2 ms and B3 at 1 ms with eight response credits before any measured workload launched. [Attachment checks and executable pin](../scripts/benchmark_e2e_policy.py)

Every arm uses the same existing in-kernel wake and queue instrumentation. Follow-up 09's endpoint extractor joins response completion, tool boundaries and the next request. Four `/proc/PID/schedstat` reads immediately before release and four after the last native exit give worker CPU service, runqueue wait and timeslices. Their ratio measures actual CPU time per scheduled execution. The worker loop also reports lifetime service and completed iterations. The main CPU counters cover all work on the two workload CPUs, while the worker counters describe only those four enrolled processes. Native lifetimes and accepted patches remain independently checked against the frozen references. [Trial observer](../scripts/benchmark_e2e_observe.py) · [Measurement and debit reconstruction](../scripts/report_design_sensitivity.py)

The measurement host retains each assignment intent, original scheduler log, trial receipt and compressed event archive under `/var/lib/cse506-followup11`. Each trial also has distinct native tool and relay journals in the existing stable-home task directories under `/var/lib/cse506-followup07`. The reducer checks the assigned configuration and the digest of each archive, reconstructs successful revisions and debits from policy events, and counts unmatched wakes and transitions. The public evidence contains numeric per-repetition and per-configuration summaries. Within-block differences quantify the two main signal effects, their interaction, budget sensitivity and the B3–B2 difference at each slice. [Results and reproduction](DESIGN_SENSITIVITY_RESULTS.md)

### Matched moderate-load classifier control

The original B2 path stops taking stacks once a window reaches its 2,048 recorded wake enqueues. Policy-enabled arms continue classifying beyond that point to drive preference. The supplemental experiment repeats all four moderate-load signal variants in three new complete blocks using seed 50612, four response credits and a 2 ms slice. The same loader now classifies throughout every eligible window in all four arms. All arms keep the 2,048-enqueue event recording limit. Three per-CPU counters record wake callbacks classified after the limit and the response and request candidates found there. The counts belong to the wake callback, while the recording-limit counter belongs to enqueue. [Matched loader changes](../src/followup11-classifier-control.patch)

The builder reads the original scheduler sources from commit `270a6ab`, applies the matched-control patch and maps the temporary build path out of its debug information. Independent builds produced SHA-256 `bec27ab3faed2e94dd828cc249b0c277a7469ebabaf8306f7d3aa6d8e94e45a5`. The matched controller acquires the original campaign lock, verifies its closed 48-trial checkpoint and writes under `/var/lib/cse506-followup11/matched-moderate`. Signal-effect estimates pair arms within each block and collection period. The host retains the event archives for both series. The report can be rebuilt from those archives or rendered from the published measurements. [Pinned build](../scripts/build_sensitivity_control.py) · [Matched evidence](evidence/followup11/matched-moderate.json)

For each supplemental trial, the verifier checked the loader's continued-classification flag, the number of callbacks classified after the limit and the sum of the response and request candidates among those callbacks. All twelve trials also recorded an enqueue beyond the limit. The three B2 trials classified 4,329 such callbacks and recognized 1,155 response candidates. Both preferred-admission counters stayed at zero. [Per-configuration counts and coverage](DESIGN_SENSITIVITY_RESULTS.md#matched-moderate-load-signal-comparison)

## Results preparation 01 — End-to-end performance figure

The figure reducer reads three sets of native launch and exit clocks. The Follow-up 08 snapshot supplies low and moderate replay, the final Follow-up 09 checkpoint supplies clean high replay, and the two Follow-up 10 receipt directories supply live execution. Replay eligibility follows whole-trial validation. Live individual times require native completion, while all five observed process intervals determine a live trial’s makespan. Each task has a B1 median within its own method, roster and load. Each makespan uses the separately measured B1 trial median. The reducer checks the resulting replay statistics against the archived analyses and reconciles each live trial with its published completion counts, grades, elapsed-time distribution and makespan. [Data reducer](../scripts/prepare_end_to_end_data.py)

Only grouped plotting statistics leave the host reducer. The renderer draws the quartiles, observed Tukey whisker endpoints and unattributed outliers directly from that file. A second set of marks shows the normalized median trial makespan and its observed range. All three replay panels use one scale. The publication directory includes the original paired live estimates, the numerical B1 references and commands for rebuilding the data and figures. [Figure and data summary](figures/end-to-end/README.md) · [Plotting code](../scripts/plot_end_to_end_figure.py)

For the main-text revision, `--main-text` selects low and moderate contention from the same grouped data and writes to `docs/figures/end-to-end/main-text/`. The renderer checks each visible replay whisker, flier and makespan median against the fixed 0.96–1.03 scale. It derives the live scale from the visible live observations. The panels draw one diamond at each policy’s median makespan. The shared legend is cropped to a single row with the labels B1 EEVDF, B2 Shared FIFO and B3 Ours. The figure caption explains the timing marks and reference line. The default rendering command reproduces the three-load figures with their observed ranges. [Both versions and reproduction](figures/end-to-end/README.md#reproduction)

## Results preparation 02 — Archived dispatch queue lengths

The reducer selects three validated mixed-roster B3 trials per load from the pinned Follow-up 08 checkpoint. It joins each to its original histogram through the Follow-up 09 archive manifest and verifies the compressed file digest, trial identity, sample counts, read errors and recorded maxima. It checks each conditional count against the corresponding unconditional bin and requires zero conditional samples at depth zero. It sums the bin counts before computing each CDF and checks the resulting counts, median and p95 against the published scheduling aggregate. [Reducer and renderer](../scripts/plot_queue_length.py)

The grouped evidence stores every integer-depth bin from zero through 63, the capped ≥64 bin and the maximum actually observed. The last bin has zero mass in all four measured series. The supplemental figure draws a right-continuous step at each integer length. If a capped tail has mass, the renderer labels its terminal tick ≥64. The portable rendering path reads only the published grouped counts. [Archived sources and reproduction](figures/scheduling-effectiveness/README.md#archived-follow-up-08-marginal-statistics)

## Follow-up 12 — Joint queue occupancy

The host builds a separate B3 loader from the original scheduler revision `9d2bd66`. Its patch reuses the two existing DSQ length reads in the dispatch callback. A callback with both lengths positive increments one of three comparison counters and one cell of a 16 × 16 array. The comparison uses the two full lengths. On each axis, array indices 0–14 represent lengths 1–15 and index 15 represents all lengths ≥16. The additional 2,072 bytes of counters per CPU use the existing per-CPU map. The loader merges the stable counters after detachment and writes only positive cells as normal length, preferred length and count. [Measurement patch](../src/followup12-joint-depths.patch) · [Isolated build](../scripts/build_sensitivity_control.py)

The six assigned B3 trials use the Follow-up 09 fixed-trajectory replay runner, Follow-up 08’s frozen low and moderate worker settings and the original B3 defaults. Each repetition includes both loads, with starting load alternating. The controller verifies the executable digest before attachment and checks the normal scheduler, client enrollment, relay, trajectory and workspace-cleanup receipts. It also verifies that the four duty-cycled workers span the timed interval. Each trial’s sparse joint table must reproduce both conditional marginals after folding at 16. The reducer reconciles every CPU with the aggregate, the aggregate with the final dispatch count, and the exact comparison totals with the both-nonempty count. It allows any of the three comparisons inside the double-overflow bin. [Controller](../scripts/run_joint_queues.py) · [Count verification](../scripts/joint_queues.py)

The paper heatmaps normalize by the number of both-nonempty callbacks in each load, pooling counts across repetitions first. They share the same integer axes and square-root percentage color scale. The renderer selects the smallest common overflow threshold that keeps at least 99% of pairs exact in both loads when the acquisition bins permit. Exact comparisons in the accompanying table come directly from the kernel counters. [Heatmap renderer](../scripts/plot_joint_queues.py) · [Statistics and reproduction](figures/scheduling-effectiveness/joint-statistics.md)

## Results preparation 02 — Wakeup latency

The reducer verifies the 12 mixed B2/B3 trial archives against the Follow-up 08 snapshot and Follow-up 09 manifest. It selects the in-kernel observer and pools all matched wakeup events within each load, policy and signal. It checks each interval against the original `sched_waking` and first-running timestamps. Counts, admissions, coverage and rounded quantiles must agree with the published scheduling results. The figure data retains the original pooled median and nearest-rank p95 in nanoseconds, the per-trial sample counts and archive digests. The renderer converts nanoseconds to milliseconds, uses a logarithmic axis and borrows the policy colors from the end-to-end figure. The original 2,048-enqueue window limit and drop counters accompany the panel. [Code](../scripts/plot_wake_latency.py) · [Statistics and reproduction](figures/scheduling-effectiveness/wake-statistics.md)

## Results preparation 02 — Workflow transition latency and Overleaf panels

The workflow reducer selects the three validated Follow-up 08 mixed-roster repetitions for each low/moderate B1, B2 and B3 cell. It checks every matched batch against the endpoint’s frame-flush offsets and the CLI’s tool lifecycle observations. M2 uses the flush that completes `response.completed` and the first requested tool’s start. M3 uses the final tool’s completion and the immediately following authenticated request. An early M2 start contributes to a separate lead-time series. An absent or unverified next request or a negative M3 excludes that M3 observation. The original reducer computes the ordinary median and nearest-rank P95 across eligible batches. It reconciles each cell’s counts, coverage, exclusions and rounded quantiles with the original scheduling report. The public data retains exact nanosecond quantiles, per-trial counts and source digests. [Reducer](../scripts/report_transition_latency.py) · [Transition evidence](figures/scheduling-effectiveness/panels/transition-latency-data.json)

The four-panel renderer reuses the queue binning, normalization and wakeup-plot functions. It draws both queue panels using one color scale and draws each latency percentile at its policy’s horizontal offset. Both wakeup figures label the log axis from 0.01 to 10 ms. The transition axis is linear and its upper limit is derived from the largest plotted percentile. The same functions draw the independent PDFs and combined preview. Overleaf can position the queue scale and latency key separately. [Figure renderer](../scripts/plot_scheduling_panels.py) · [Panel guide](figures/scheduling-effectiveness/README.md#overleaf-panels)

## Results preparation 03 — Design sensitivity

The extractor verifies the original Follow-up 11 design and closed checkpoint against their SHA-256 digests. It selects nine moderate-contention budget trials and eighteen high-contention slice trials, joins each receipt to its assigned block and digest-verified event archive, and reruns the original validation for that trial. It computes each agent’s duration from its own clocks and each makespan from the earliest launch and latest exit. Trial and group timing summaries must agree with the published analysis. The public figure data retains the integer nanosecond observations keyed by task, trial and configuration. [Extractor](../scripts/report_design_figure.py) · [Observation data](figures/design-sensitivity/data.json)

The enqueue callback increments the total counter for each custom-queue insertion and increments the normal counter for ordinary insertions. Each attachment has its own per-CPU counter map. The reducer takes the final cross-CPU snapshot after detach and drain and reconciles total minus normal with both the terminal policy accounting and the replayed response and request admission events. It sums event counts across repetitions before computing the percentage. The reducer retains the supplemental matched-classifier results for the text separately from the original budget and slice trials. [Acquisition code, source digests and per-repetition accounting](figures/design-sensitivity/README.md#measurement-provenance-and-reproduction)

The renderer uses the Preparation 01 policy colors and Tukey calculation on the individual times in seconds. Each neighboring diamond shows the median of three actual makespans. Both panels share an absolute time scale. Only the budget panel has a second axis, labeled in percent and keyed to the dashed square-marked line. All PDFs and the combined preview use the same drawing functions. [Renderer](../scripts/plot_design_sensitivity.py) · [Single-column PDF](figures/design-sensitivity/combined.pdf)

## Follow-up 13 — Scheduler CPU accounting

The separate measurement loader builds from revision `270a6ab`. It preserves lifecycle notifications, cold-stack learning, both preference classes, the response budget and dispatch rules. The profile drops queue-depth sampling, periodic summaries, and per-event policy and runtime JSON formatting. The native replay verifier still receives its required lifecycle evidence. At each gate boundary the controller asks the loader for cumulative process clocks and program information from its own eight program handles. The loader times notification processing and maintenance separately from first-seen stack handling. It computes the fallback requirement during warm-up. This kernel supplied advancing native counters for all six steady-state programs and left the callback-body timers disabled throughout. [Loader patch](../src/followup13-overhead.patch) · [Frozen controller and input selection](../scripts/run_overhead.py)

The controller moves five gated native leaders to an empty cgroup before they can create threads or children. After exit, it checks that the group is empty and collects both the group’s lifetime CPU and the parent’s independent `wait4` accounting. A taskstats listener captures short-lived hook threads on the workload CPUs. The collector joins exit CPU to the verified lifecycle receipts and retains aggregate numeric measurements. The reducer deducts the entire helper lifetime once from the agent reference and the separately measured tree-sampling cost once from the helper numerator. Native BPF program time is reported separately because some of it runs in process contexts included in those clocks. [Acquisition boundaries](../scripts/overhead_measurement.py) · [Taskstats exit accounting](../scripts/overhead_taskstats.py) · [Reduction](../scripts/report_scheduler_overhead.py)

The portable figure takes two pooled layer totals on one absolute percentage axis. It labels the segments directly, includes stack classification with other loader work for display, and retains the separate stack measurement in the data and report. [Figure source](figures/overhead/plot_scheduler_overhead.py) · [Methods, measurements and reproduction](OVERHEAD_RESULTS.md)

### Follow-up 13 update — separating lifecycle CPU

The isolated build starts from the published FU13 commit `e7621d5`, applies its original measurement patch, then applies the isolated loader patch and stages the lifecycle changes in a separate runtime directory. Its executable digests, acquisition source digests, replay inventory and protocol digest identify a campaign. The loader and gate are checked against the pinned build before acquisition. The controller writes to `/var/lib/cse506-followup13-isolated` and shares the original host campaign locks to prevent overlapping trials. [Build and staging](../experiments/followup13_isolated/build.py)

Hook ordering determines what REQUEST_READY measures. In the pinned Codex 0.169.0 source, matching command hooks can run concurrently. On Unix the command runs through a login shell. Codex pipes the command's input and output, waits for the process and its output, and awaits PostToolUse before accepting the successful tool result. Two separately registered hooks could therefore authenticate one helper while the other still held up the continuation. The variant registers one command per event. The shell uses `exec` to enter a gate that owns the original PID and pipes. Its experiment guard runs as a child with private I/O and is reaped first. The gate then replaces its own process image with the scheduler helper. The scheduler authenticates to the loader with its actual process credentials, and its exit closes the original command's pipes. [Pinned dispatcher](https://github.com/openai/codex/blob/rust-v0.169.0/codex-rs/hooks/src/engine/dispatcher.rs#L126-L165) · [Command runner](https://github.com/openai/codex/blob/rust-v0.169.0/codex-rs/hooks/src/engine/command_runner.rs#L315-L336) · [Tool completion](https://github.com/openai/codex/blob/rust-v0.169.0/codex-rs/core/src/tools/registry.rs#L962-L973) · [Gate](../experiments/followup13_isolated/gate.c) · [Lifecycle processing](../experiments/followup13_isolated/scheduler_hook.py)

The scheduler processes the native input independently and uses the original policy publisher and wire protocol. Its activation and revocation state is checked against an independent reconstruction from the experiment guard receipts. The kernel witness for each first activation includes the native target PID and start time, phase window, learned stack ID and waker identity. For REQUEST_READY the collector checks the waker PID and birth time against the authenticated PostToolUse window opener. Each trial also checks that the guard has been reaped before publication, both phases learn and activate, and summed per-phase admissions match the kernel’s total. [Validator](../experiments/followup13_isolated/isolated_account.py) · [Loader and BPF changes](../experiments/followup13_isolated/native.patch)

The reducer removes both helper families from cgroup CPU. It subtracts the gate's measured interval from scheduler lifecycle CPU and the private validation timers from loader CPU. All six steady-state program costs come from independent runtime counter deltas on each trial’s own attached BPF program IDs. Private hook inputs stay on the host. The public JSON retains the three screened receipts, hashes, numeric validation counts, clock splits and reductions. Independent arithmetic reproduced 47,625,468,000 ns of workload CPU, 2,657,834,555 ns of BPF CPU and 28,283,018,634 ns of user-space support. [Reducer](../experiments/followup13_isolated/report_isolated.py) · [Measurements and reproduction](OVERHEAD_RESULTS.md#isolated-scheduler-overhead--follow-up-13-update)

## Follow-up 14 — Live demonstration

The launcher uses the original Follow-up 03 B3 executable (`abd204e6…` on the measurement host), the frozen mixed roster and the bounded Follow-up 09 offline verifier. The preparation command checks the binaries and public inputs before recording. Each authenticated run acquires the existing evaluation locks, creates a unique private session and invokes the original replay code. Only the coordinator observes four additional boundaries for launch registration, worker registration, verification and cleanup timing. The kernel, lifecycle hooks, native CLI, replay servers and grader use their original entry points. [Launcher and preparation](../experiments/followup14_video/demo) · [Coordinator](../experiments/followup14_video/run.py) · [Process supervision](../experiments/followup14_video/phases.py)

A passive thread reads the loader’s line-buffered statistics and policy events along with the native hook and tool journals. The reader retains an open descriptor across workspace renames, checks file ownership, and carries partial JSON records into the next poll. Only known events with checked numeric identities become terminal messages. The live reader joins a readiness witness to its registered process, birth time, phase and authenticated opener. Pidfds establish native exits independently of the later grades. Output to the terminal runs on a separate queue from the screened transcript. During the rehearsal the kernel reported `SCHED_OTHER`, `ext.enabled=0` and CPUs 0, 6, 8 and 10 for the monitor thread while `agent_demo` was active. [Monitor](../experiments/followup14_video/monitor.py) · [Screened output](../experiments/followup14_video/output.py)

The queue counts cover all tasks handled by the partial scheduler over its attachment, including enrolled contention workers. Periodic updates use the original per-CPU normal enqueue and policy admission counters. They can be sampled at slightly different instants. After detach, the monitor verifies that both queues sum to total enqueues and that traced admissions agree with the terminal policy count. It checks first activations and response refreshes against the kernel totals independently. A second, ordinary-user process received 53 live stdout lines and recorded a monotonic arrival time for each. Tests cover partial records, PID reuse, interrupted children, an unread terminal pipe and the published rehearsal clocks. [Counter reconciliation](../experiments/followup14_video/scheduler_feed.py) · [Tests](../tests/test_video_demo.py) · [Rehearsal and recording instructions](VIDEO_DEMO.md)

## Follow-up 15 — Source release preparation

The release audit covered the GitHub branch at `960eee7`, every reachable Git object and the accessible repository surfaces. The README now distinguishes building the current tree, building the exact evaluated B3 source, and running the private-input replay. The previous experiment instructions remain available. [Release audit and publication gate](RELEASE_READINESS.md) · [Reader instructions](../README.md) · [Historical commands](HISTORICAL_EXPERIMENTS.md)

## Figures 3 and 4 — Vertical shared legends

Each renderer’s `--vertical-layout` option writes a standalone policy key using the original swatch colors. Figure 4 adds the same square-root color scale as the two archived heatmaps. Colored edges on neighboring vector segments prevent hairline seams in PDF viewers. The preview builder compiles each Overleaf block with the actual four published panel PDFs at a seven-inch text width, then rasterizes that page. The paper can include the same block directly. [Preview builder](../scripts/figure_preview.py) · [Figure 3 assembly](figures/end-to-end/main-text/figure3-vertical.tex) · [Figure 4 assembly](figures/scheduling-effectiveness/panels/figure4-vertical.tex)
