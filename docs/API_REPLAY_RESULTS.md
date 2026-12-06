# Follow-up 06 — public Responses API recording and replay

## Result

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

The meaning of this metadata remains unknown. Dropping it would leave us
unable to verify that replay preserves the provider's behavior.
Acquisition stopped before a fourth request. For the scheduler evaluation,
use the two genuine local-model recordings and six verified replayed agents
from Follow-up 04. A future public API pilot needs provider-confirmed semantics
for message metadata and an offline test showing how the native client
receives it. [Third attempt](evidence/followup06-api-attempt-3.json) ·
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

**Three requests remain unsettled, with a combined upper bound of $0.955296.**
None produced a terminal usage receipt, so no tokens or charges could be
confirmed. Actual token consumption and cost are unknown. Both scripted
controls incurred $0. [Final ledger observation](evidence/followup06-api-attempt-3.json)

The requested model was `gpt-5.4-mini` at the standard text rate. Per million tokens,
uncached input costs $0.75, cached input $0.075, and output $4.50. Output usage
includes reasoning tokens. The relay reserves up to 400,000 uncached input
tokens and 4,096 output tokens for each attempted inference. This uses the
full context window as a conservative upper bound for input. The ceiling is
**$0.318432 per attempt and $3.821184 across 12 attempts**, within the $10
pilot budget. Actual cost is computed from provider usage receipts.
[Model and pricing](https://developers.openai.com/api/docs/models/gpt-5.4-mini)

Before each POST, the relay reserves its maximum cost in a persistent ledger.
A completed provider usage receipt settles it using actual token counts. A
request with no valid final receipt keeps its full reservation, including
after interruption or restart. The anonymous replay has no provider
connection or inference charge. [Budget implementation](../scripts/replay_api_budget.py) ·
[Independent usage verification](../scripts/verify_api_usage.py)

## Reproduction

On the evaluation Linux host, build the scheduler and install a project API
key through the hidden prompt in the account owner's terminal. The setup
program writes a root-owned 0600 file under the root-owned 0700 directory
`/etc/cse506`. The recording relay receives the credential separately from
the unprivileged Codex process and its shell tools. An existing installation
is sufficient. Use `--replace` only for an intentional key rotation.
[Key installer](../scripts/configure_api_key.py)

```sh
make -j4
sudo python3 scripts/configure_api_key.py
```

The command below documents the pilot configuration. Further paid acquisition
is stopped pending resolution of the metadata field. For a future authorized
run, use a fresh private parent outside the checkout. CPU 0 is the workload
core and CPU 10 is the relay core on this host. The driver starts anonymous
replay only after recording succeeds. The raw archive stays private.

```sh
api_private=$(mktemp -d)
sudo python3 scripts/run_api_replay.py --output "$api_private/original" \
  --uid "$(id -u)" --codex "$(command -v codex)" --cpu 0 --server-cpu 10 \
  --task-timeout 180 --max-requests 12
python3 scripts/verify_api_replay.py "$api_private/original" \
  --output "$api_private/aggregate.json"
```

Given an accepted original archive, run a fresh offline replay and compare
it to that original without opening the API credential or spending credits.

```sh
api_replay=$(mktemp -d)
sudo python3 scripts/run_api_replay.py --reference "$api_private/original" \
  --output "$api_replay/replay" --uid "$(id -u)" --codex "$(command -v codex)" \
  --cpu 0 --server-cpu 10
python3 scripts/verify_api_replay.py "$api_replay/replay" \
  --reference "$api_private/original" --output "$api_replay/aggregate.json"
```

The verifier checks ordered requests, per-request event content and timing,
real tool executions, final files and independent task acceptance. It also
requires both TCP response-readiness and post-tool readiness during replay,
and checks scheduler detachment. [Verifier](../scripts/verify_api_replay.py) ·
[Implementation](IMPLEMENTATION_DETAILS.md#follow-up-06--public-responses-api)
