# Follow-up 06 — public Responses API recording and replay

## Practical replay fidelity update

**One hosted recording and two independent offline replays passed.** Native
Codex 0.169.0 completed the clarified intervals repair in five model
requests and four local tool calls. Both fresh clients received all 786
recorded events, ran the same tools with matching outcomes, produced
identical final files and passed held-out acceptance. Both replay runs
made zero external API requests. [Recording](evidence/followup06-update-recording.json) ·
[First replay](evidence/followup06-update-replay-one.json) ·
[Independent repeat](evidence/followup06-update-repeatability.json)

| Measurement | Hosted recording | Offline replay 1 | Offline replay 2 |
| --- | ---: | ---: | ---: |
| Agent wall time (s) | 20.903 | 20.967 | 20.823 |
| Local tool elapsed time (s) | 1.886 | 1.895 | 1.899 |
| TCP response-ready wakes | 64 | 69 | 63 |
| Post-tool request-ready wakes | 3 | 4 | 3 |
| Median absolute event flush error (ms) | 0.012 | 0.065 | 0.066 |
| p95 absolute event flush error (ms) | 0.041 | 0.146 | 0.376 |

Flush error is the difference between the target time of a complete event
and the time the relay finished writing it, measured from that request.
The two replays finished 0.144 s apart. Both readiness signals came from
kernel events, and their counts varied across equivalent inputs. These
three runs used the refined scheduler on the same host. They establish the
feasibility of this workload for a later scheduler comparison. [Timing and
kernel evidence](evidence/followup06-update-repeatability.json)

All 570 Linux tests passed. The archived Follow-up 04 report reproduced
byte-for-byte, and all 742 historical evidence files matched the plan
revision in both content and mode. [Test log](evidence/followup06-update-tests.log) ·
[Historical integrity](evidence/followup06-update-integrity.json)

### Acquisition history

| Acquisition | Paid requests | Completed exchanges | Local tools completed | Outcome |
| --- | ---: | ---: | ---: | --- |
| [4](evidence/followup06-update-attempt-4.json) | 1 | 0 | 0 | Codex received 19 events. The recorder rejected an output item in the first exchange. |
| [5](evidence/followup06-update-attempt-5.json) | 8 | 8 | 7 | Each exchange returned usage. The task failed acceptance after the available requests were consumed. |
| [6](evidence/followup06-update-recording.json) | 5 | 5 | 4 | The repair passed held-out acceptance and the private recording was independently verified. |

The hosted repair passed all five public cases. It merged
`[(3,4), (1,2)]` into `[(1,4)]`. These closed intervals are disjoint.
The expected result is `[(1,2), (3,4)]`. The
public README illustrated intervals that share an endpoint, but did not
give an example with a one-unit gap. The extension used a clarified public
fixture that distinguishes the two cases. Its independent acceptance tests
were unchanged. A scripted recording and replay exercised the revised
fixture through native Codex at zero API cost. [Held-out result](evidence/followup06-update-acceptance.json) ·
[Clarified fixture control](evidence/followup06-update-clarified-control.json)

The scheduler detached after acquisitions 4 and 5. The driver discarded the
fifth run's provisional stream with its private staging directory after
acceptance failed. Acquisition 6 retained the verified tape privately.
The API identified the model as `gpt-5.4-mini-2026-03-17`. The recorder
rewrote 31 of the 786 event payloads for the tape. Its rules remove echoed
request fields and replace opaque data with digests. This yielded 229,210
replay bytes from 294,538 live wire bytes at the original event offsets.
[Recording verification](evidence/followup06-update-recording.json) · [Event handling](../scripts/replay_tape.py)

The scheduler can observe a client waking more than once while a model streams
one answer. The spacing between events therefore matters for this experiment.
We kept the existing relay, which timestamps each complete server-sent event
against its request and flushes it at the corresponding offset on replay.
The alternative, cs-vcr, supports real Codex and credential-free replay. Its
cassette stores event order and total request latency, and its replay emits
events as quickly as the client can read them. Reusing our relay also retains
the existing budget ledger and kernel instrumentation. [cs-vcr specification,
§§1.2 and 9.2–9.3](https://github.com/codesweep-ai/vcr/blob/main/SPEC.md#93-streamed-responses) ·
[Recording and replay clocks](../scripts/replay_server.py)

Each fresh client restores the starting fixture, executes the recorded model's
tool decisions, and submits the resulting tool outputs in its next request.
Finishing a tool earlier can advance that request and its response. The
recorded offsets describe complete application events at the relay. Socket
buffering, TCP segmentation, and Linux scheduling determine the wakeups
again on each run. Held-out tests, final files, and the actual tool sequence
establish whether the runs accomplished comparable work. [Independent
verifier](../scripts/verify_api_replay.py)

Codex 0.169.0 parses output messages into a typed structure that has no
generic `metadata` member. It handles provider control events separately.
In a no-credit check, two fresh clients each received 18 scripted frames.
One stream added a synthetic `content_token_count` annotation to the
first commentary message. Neither of that client's subsequent
requests echoed that field. Both clients sent the same normalized requests,
ran the same two commands (exit codes 1 and 0), passed held-out acceptance,
and produced identical final source files. This checks one annotation and
client build. [Pinned message type](https://github.com/openai/codex/blob/rust-v0.169.0/codex-rs/protocol/src/models.rs#L1094-L1127) ·
[Provider control handling](https://github.com/openai/codex/blob/rust-v0.169.0/codex-rs/codex-api/src/sse/responses.rs#L645-L668) ·
[Native control evidence](evidence/followup06-update-native-control.json)

A second pair of fresh clients tested the same annotation on both
model-specified shell calls. Both produced identical request and command
sequences, retained the same plaintext arguments and corresponding tool
results, and passed the held-out task. The shell's attempted private-file
read was denied in both cases. These controls used no provider or scheduler.
[Native tool-call control](evidence/followup06-update-native-call-control.json)

## Initial pilot

**The pilot stopped after three authenticated public API requests. It produced
zero accepted recordings and zero hosted replays.** Each attempt used Codex
0.169.0 on the public `intervals` task and requested `gpt-5.4-mini` through
the standard Responses endpoint. All three reached the API, failed the local
recorder's schema checks before a tool could run, and detached the scheduler.
The six earlier attempts used the separate ChatGPT-specific backend.
[Earlier hosted attempts](HOSTED_REPLAY_RESULTS.md) ·
[Codex authentication](https://developers.openai.com/codex/auth/) ·
[Responses streaming events](https://developers.openai.com/api/reference/resources/responses/streaming-events)

| Attempt | Events delivered to Codex | Recorder finding |
| --- | ---: | --- |
| 1 | 0 | The API returned an event stream. The first response envelope failed validation. [Evidence](evidence/followup06-api-attempt-1.json) |
| 2 | 2 | After `response.created` and `response.in_progress`, the recorder rejected an output item. The diagnostic did not identify a field. [Evidence](evidence/followup06-api-attempt-2.json) |
| 3 | 2 | The next item carried an unsupported output-message metadata object. The recorder stopped before delivering the item. [Evidence](evidence/followup06-api-attempt-3.json) |

The initial pilot stopped before a fourth request. It had no evidence about
how the native client interpreted that metadata. At that point, the two
genuine local-model recordings and six verified replayed agents from Follow-up
04 remained available for the scheduler evaluation. [Third attempt](evidence/followup06-api-attempt-3.json) ·
[Verified scheduler workloads](REPLAY_RESULTS.md)

All 538 tests passed at the commit used for the third attempt. A final
Linux run passed 539 tests, including a synthetic regression that checks
the recorder rejects unknown message metadata without disclosing its contents.
Both test runs made zero paid API requests. [Test log](evidence/followup06-tests.log)

### Native client control

An unprivileged Linux test ran Codex 0.169.0 against the production recorder
with a scripted response source, then restored the fixture and replayed the
tape. In each run the shell observed the broken intervals tests, repaired the
code and passed independent acceptance. Both runs produced the same final
files. The verifier matched all three requests and 15 frames. Each run had two
allowed shell calls, two corresponding completions, and zero guard violations.
The workload tools could neither see a credential in their environment nor
read the private canary file. The control made zero external API requests and
incurred no charges. [Screened test result](evidence/followup06-native-control.json)

An isolated checkout of `6622740` ran the native client and refined scheduler
against a scripted tape. All three requests and 15 frames matched.
The native shell reproduced the failing test and repaired it, and the independent
acceptance check passed. The kernel classified 15 TCP response-ready wakes and
two post-tool helper request-ready wakes. The 95th-percentile absolute frame
flush error was 0.184 ms. The scheduler detached and the run incurred zero
API charges. Earlier offline controls rejected mismatched sandbox context and
a guard-denied shell command. A separate run failed the source-integrity
check after its recorder changed during measurement. [Kernel control evidence](evidence/followup06-kernel-control.json)

Run the control as an ordinary Linux user with Codex installed and Landlock
ABI 4 or later. It uses a fresh temporary directory and requires no API key
or scheduler attachment.

```sh
python3 -B tests/manual_api_control.py --codex "$(command -v codex)"
```

## Usage and cost

**The 13 completed requests had $0.02858505 in priced usage. Across all 17
dispatched requests, the cumulative charge is at most $1.30231305.** The
earliest four requests ended without terminal usage receipts. Their actual
charges are unknown, and the ledger still reserves up to $1.273728 for them.
The fifth acquisition reported 54,217 input and 1,201 output tokens, priced
at $0.02057925. The accepted sixth acquisition reported 32,620 input tokens
(29,824 cached) and 816 output tokens, priced at **$0.00800580**. All
scripted controls incurred $0. [Final ledger and accepted task usage](evidence/followup06-update-recording.json) ·
[Fifth acquisition](evidence/followup06-update-attempt-5.json) ·
[Fourth request](evidence/followup06-update-attempt-4.json)

The requested model was `gpt-5.4-mini` at the standard text rate. Per million tokens,
uncached input costs $0.75, cached input $0.075, and output $4.50. Output usage
includes reasoning tokens. The relay reserves up to 400,000 uncached input
tokens and 4,096 output tokens for each attempted inference. This uses the
full context window as a conservative upper bound for input. Each request
reserves **$0.318432**. The original 12-request limit gave a cumulative
ceiling of **$3.821184** within the $10 pilot budget. The one-time extension
keeps the same dollar ceiling across all requests and carries forward every
earlier unsettled reservation. The ledger prices completed requests from
provider-reported token usage.
[Model and pricing](https://developers.openai.com/api/docs/models/gpt-5.4-mini)

Before each POST, the relay reserves its maximum cost in a persistent ledger.
A completed provider usage receipt settles it using actual token counts. A
request with no valid final receipt keeps its full reservation, including
after interruption or restart. The anonymous replay has no provider
connection or inference charge. [Budget implementation](../scripts/replay_api_budget.py) ·
[Independent usage verification](../scripts/verify_api_usage.py)

## Reproduction

From the checkout on the evaluation host, the account owner can recheck
the retained private recording and both replays without credentials,
scheduler privileges or API traffic. This command reproduced the published
repeatability report byte-for-byte after the archives were copied to
persistent storage.

```sh
api_archive="$HOME/.local/state/cse506/followup06-aa69e72"
api_report=$(mktemp)
python3 scripts/verify_api_replay.py "$api_archive/replay-two" \
  --reference "$api_archive/original" --previous-replay "$api_archive/replay-one" \
  --output "$api_report" &&
  cmp "$api_report" docs/evidence/followup06-update-repeatability.json
```

For a fresh zero-credit replay, the privileged launcher attaches the
scheduler while a new unprivileged Codex process runs the fixture. CPU 0
is the workload core and CPU 10 is the relay core. The verifier below
compares the fresh run with the original and a prior replay.

```sh
api_private=$(mktemp -d)
sudo python3 scripts/run_api_replay.py --reference "$api_archive/original" \
  --output "$api_private/replay" --uid "$(id -u)" --codex "$(command -v codex)" \
  --cpu 0 --server-cpu 10
python3 scripts/verify_api_replay.py "$api_private/replay" \
  --reference "$api_archive/original" --previous-replay "$api_archive/replay-one" \
  --output "$api_private/repeatability.json"
```

The live acquisition used `--record-only --authorized-extension` with a
180-second task timeout and an eight-request cap. That grant was consumed
once. Only the recording relay received the API key from the protected
credential file. Both replays ran from private tape. [Pilot driver](../scripts/run_api_replay.py) ·
[Key installer](../scripts/configure_api_key.py)

The verifier checks ordered requests, per-request event content and timing,
real tool executions, final files and independent task acceptance. It also
requires both TCP response-readiness and post-tool readiness during replay,
and checks scheduler detachment. [Verifier](../scripts/verify_api_replay.py) ·
[Implementation](IMPLEMENTATION_DETAILS.md#follow-up-06--public-responses-api)
