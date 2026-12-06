# Follow-up 05 — hosted Codex recording and replay

## Result

**Hosted replay remains unverified.** The additional attempt authorized on December 6 used one of its 12 permitted hosted requests. Codex received 58 frames and ran one shell command, which exited 128. While exporting the first exchange, the recorder rejected provider moderation metadata. Across six attempts the public intervals fixture has produced zero accepted hosted tapes and zero hosted replays. The six verified local-model replays from Follow-up 04 remain a separate result. [Amendment](IMPLEMENTATION_PLAN.md#update--one-additional-hosted-recording-attempt-2026-12-06) · [Latest attempt](evidence/followup05-update.json) · [Local-model evidence](REPLAY_RESULTS.md)

| Attempt | Observed result | Tape |
| --- | --- | --- |
| First capture | HTTP 200. The recorder rejected the media type before reading a body. | None |
| Capture after media fix | Codex completed a model request and ran Bash. The exporter rejected the exchange. | None |
| Recovery 1 | Codex received 56 frames and ran a shell command. Control metadata stopped export. | None |
| Recovery 2 | Codex received 67 frames and ran a shell command. The exporter could not represent the moderation object. | None |
| Owner-only capture before the amendment | One POST returned HTTP 200. The recorder rejected the HTTP safety treatment before reading the response body. No frames reached Codex. | None |
| December 6 additional capture | Header handling succeeded. The stream included a completed function call and a completed response. Private tape export stopped on moderation metadata. | None |

**Latest blocker.** The endpoint reported `unsupported_provider_moderation_metadata` after delivery. A populated moderation field reached the tape exporter's rejection path despite owner-only mode being enabled. The six-attempt record contains no retained example of this rejected carrier. Its value, neighboring fields and the particular eligibility check that failed cannot be reconstructed from the event counts. The diagnostic does not establish a provider denial or a need to sign in again. The next model hook failed before a second outbound POST. The held-out check exited 1, the scheduler detached, and the batch stopped before replay. [Screened receipt](evidence/followup05-update.json)

An offline regression now distinguishes some failures that previously shared this error. A synthetic passive moderation event was accepted for private storage. Adding an unknown sibling next to the moderation field produced `extra_metadata_fields`. The diagnostic omitted the sibling’s name and value. A synthetic event combining moderation with active safety buffering still stopped at the buffering check. These cases demonstrate the revised diagnostics. They cannot identify which condition occurred in the hosted run. [Recorder implementation](../scripts/replay_server.py)

**Recommended next step.** Obtain a redacted structural example of the rejected event through a supported provider or account-owner workflow, then reproduce the failure offline before spending another hosted attempt. Preserve all controls that the native client dispatches from that event. Codex's tagged tests show that moderation, verification, buffering and tool review can occur together. Test the exporter against that case and independently check the original and replayed client behavior. Another hosted recording requires fresh authorization. [Native mixed-event test](https://github.com/openai/codex/blob/rust-v0.169.0/codex-rs/codex-api/tests/sse_end_to_end.rs#L362-L395)

The preceding owner-only capture requested `gpt-6.2-sol`. Its failure occurred in the local recorder's validation of the fallback-model HTTP header. The receipt does not identify that header's value or establish the served model. [Earlier capture receipt](evidence/followup05-owner-capture.json) · [Native interpretation of the HTTP header](https://github.com/openai/codex/blob/rust-v0.169.0/codex-rs/codex-api/src/safety_buffering.rs)

Before the additional capture, the relay was updated to preserve Codex's first-header behavior, distinguish an empty fallback from an absent header, and replay a screened unlisted model name from an owner-only tape. The old diagnostic cannot distinguish these cases. Linux loopback tests verified the revised behavior, and all 445 repository tests passed. A full rebuild reproduced the live loader hash. The historical Follow-up 04 replay verifier still returned a byte-identical report. [Tests](evidence/followup05-tests.log) · [Source and rebuild checks](evidence/followup05-integrity.json)

In a separate offline control, two fresh anonymous Codex CLI processes each executed a real shell command and produced the expected fixture bytes. The replay endpoint matched two requests and served 12 scripted frames with exact byte digests, including two passive moderation events. It reproduced both fallback-model headers. This control used zero model inference, zero credentials and zero scheduler attachments. [Native loopback control](evidence/followup05-native-loopback.json)

## Capture method

On this Linux host, Codex CLI 0.169.0 can associate a native rollout's outgoing requests with completed model items and tool calls. Its tagged inference implementation omits individual stream deltas. The trace does not contain the event-by-event arrival schedule needed to reproduce TCP readiness during streaming. Raw rollout bundles can include prompts, file paths and terminal output. [Rollout format](https://github.com/openai/codex/blob/rust-v0.169.0/codex-rs/rollout-trace/README.md) · [Versioned inference code](https://github.com/openai/codex/blob/rust-v0.169.0/codex-rs/rollout-trace/src/inference.rs#L74-L86)

The CLI also has a diagnostic stderr tracer that logs full SSE event JSON before it decodes each event. Joining those logs to rollout requests would require a private importer, a timing calibration and a separate redaction pass. The project has not validated that path. [Native SSE diagnostic](https://github.com/openai/codex/blob/rust-v0.169.0/codex-rs/codex-api/src/sse/responses.rs#L555-L605)

We selected the existing HTTP Responses recorder with Codex's custom provider settings. The ordinary signed-in CLI sends its request to a per-run loopback endpoint. The recorder forwards it over verified HTTPS to the fixed OpenAI Codex endpoint, then timestamps each complete server-sent event relative to the request. Codex continues to execute the public intervals task and its local tools. Replay uses a fresh workspace and anonymous CLI home. Each matching request starts a new timing clock. [Provider configuration](https://developers.openai.com/codex/config-reference/) · [Codex authentication](https://developers.openai.com/codex/auth/) · [Replay design](REPLAY_RESULTS.md)

The account owner authorized a bounded intervals recording and screened publication, then explicitly authorized two recovery attempts with a combined budget of 14 hosted requests. This covers the public fixture, its task prompt, shell commands and output, and the CLI's generated instructions and session metadata. Credentials and raw rollout files remain private. Kernel loading uses a separate Linux authorization.

## Initial transport finding

The first authenticated request reached the fixed endpoint and returned HTTP 200. The recorder rejected the nonmatching media type before reading the response body. That run produced no frames, tool calls or tape, and the scheduler detached. The diagnostic recorded neither the header value nor the body, so it cannot identify the response format. The tagged Codex HTTP client requests SSE and parses the body as an event stream, independent of the declared media type. [Sanitized rejection](evidence/followup05-media-rejection.json) · [Codex HTTP endpoint](https://github.com/openai/codex/blob/rust-v0.169.0/codex-rs/codex-api/src/endpoint/responses.rs#L125-L146) · [Codex SSE parser](https://github.com/openai/codex/blob/rust-v0.169.0/codex-rs/codex-api/src/sse/responses.rs#L554-L575)

With the MIME fix, the native client completed its first model request, executed a Bash call, and submitted a second request. The recorder's portable tape exporter rejected the first exchange after delivery. Its diagnostic captured the exception class, which did not identify the exact invariant. We discarded the run and added fixed-category rejection evidence. No model content was recovered from it. [Export rejection](evidence/followup05-export-rejection.json)

The first recovery reached the fixed provider in one POST. The header omitted the media type, and the body supplied 56 valid Responses SSE events, including an executed shell call and a completed response. Publication stopped on a provider-control frame. The recorded category did not identify the subtype or value. We added support for the release's action-bound, typed no-review assessment and an owner-only mode that can preserve a documented presentation event byte-for-byte. The public auditor rejects the entire owner-only archive. [Control rejection](evidence/followup05-control-rejection.json) · [Native handling of action assessments](https://github.com/openai/codex/blob/rust-v0.169.0/codex-rs/codex-api/src/guardian_assessment.rs)

The second recovery delivered 67 frames and Codex executed a shell command. Its recorder rejected moderation data outside the schema it could preserve. The account owner then approved one additional recording using the 12 requests left in the recovery budget, with the original moderation object held in an owner-only directory and only screened aggregates eligible for publication. The recorder checks the original and retained moderation JSON independently when another field in its carrier needs redaction. Unsupported controls can be retained for private inspection. Executable replay requires a separate control check. [Second recovery](evidence/followup05-private-rejection.json) · [Native moderation handling](https://github.com/openai/codex/blob/rust-v0.169.0/codex-rs/core/src/session/turn.rs#L3476-L3512)

## Reproduction

Build the scheduler, sign in to Codex as the ordinary workload user, and create a new owner-only staging directory outside the checkout. Use two physical cores available on the machine. CPU 0 and CPU 10 were selected here. The privileged driver loads sched_ext and launches both Codex and the endpoint as the specified ordinary user.

```bash
make -j4
codex login status
capture_parent=$(mktemp -d)
sudo python3 scripts/run_hosted_replay.py --output "$capture_parent/original" \
  --uid "$(id -u)" --codex "$(command -v codex)" --cpu 0 --server-cpu 10 \
  --model gpt-6.2-sol --task-timeout 160 --max-requests 12 --private-controls
python3 scripts/verify_hosted_replay.py "$capture_parent/original" \
  --private-controls --output "$capture_parent/aggregate.json"
```

The recording command uses the signed-in account and consumes hosted requests. The driver automatically starts the anonymous replay after an accepted recording. For a new replay of an already verified pair, pass `--reference "$capture_parent/original"` and choose a fresh `--output` directory. Keep the tape, streams, workspaces and private controls in owner-only storage. [Replay commands](../README.md#follow-up-05--record-and-replay-hosted-codex) · [Implementation](IMPLEMENTATION_DETAILS.md)
