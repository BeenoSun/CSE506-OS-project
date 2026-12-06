# Follow-up 04 — record and replay of real Codex coding tasks

**All six fresh Codex replay sessions passed independent acceptance.** Two solo trials and two paired trials reproduced the recorded commands, exit statuses and final files. Across 4,666 replayed stream events, the median absolute timing error was 0.150 ms, p95 was 0.245 ms and the maximum was 3.234 ms. Both concurrent pairs ran after the inference engine exited. [Independent verification](evidence/followup04-verification.json) · [Engine shutdown](evidence/followup04-engine-stop.json)

## Experiment

Two genuine local Qwen3.5-4B recordings drove Codex CLI 0.169.0 through real shell commands and independently accepted repairs. Each agent changed only its implementation and left both supplied test files intact. Neither added the requested extra regression test. A changed first request on the intervals tape was rejected with HTTP 409 before the endpoint sent a frame or advanced its cursor. [Divergence evidence](evidence/followup04-divergence.json)

| Recording | Model requests | SSE frames | Response bytes | Shell commands | Task wall |
| --- | ---: | ---: | ---: | ---: | ---: |
| Merge intervals | 4 | 565 | 113,441 | 3 | 190.783 s |
| Aggregate CSV ledger | 11 | 1,203 | 241,334 | 10 | 452.283 s |

The retained recordings include the failing tests and subsequent fixes. Intervals' shell exits were `1,0,0` and ledger's were `1,0,1,0,1,0,1,0,0,0`. The grading fixtures and model-facing tool calls are available with the [workload definitions](../scripts/restricted_workloads.py) and [recorded tapes](evidence/followup04/tapes).

For each replay we restore the fixture, start a fresh Codex process and execute the shell tools. The endpoint matches each request against its corresponding recording, then schedules the recorded SSE frames from that request's arrival time. Client work between requests can therefore move the next response earlier or later. Two ordinary workers share CPU 0 with the agent processes. The endpoints run on CPU 10 and the recording engine uses separate cores. The captured scheduling policy uses the two existing readiness classifiers and Follow-up 03's refined admissions. [Host settings and model provenance](evidence/followup04-local-model.json) · [Implementation](IMPLEMENTATION_DETAILS.md) · [Plan](IMPLEMENTATION_PLAN.md)

## Timing, contention and kernel events

| Trial | Intervals wall / tool spans (s) | Ledger wall / tool spans (s) | Workers' shared CPU | TCP / post-tool wakes |
| --- | ---: | ---: | ---: | ---: |
| Record intervals | 190.783 / 1.616 | — | 98.98% | 501 / 3 |
| Replay intervals 1 | 190.164 / 1.500 | — | 99.21% | 486 / 1 |
| Replay intervals 2 | 189.907 / 1.430 | — | 99.21% | 480 / 3 |
| Record ledger | — | 452.283 / 6.556 | 98.80% | 1,040 / 9 |
| Replay pair 1 | 190.261 / 1.554 | 450.672 / 5.534 | 98.78% | 1,545 / 13 |
| Replay pair 2 | 190.413 / 1.436 | 450.872 / 5.446 | 98.82% | 1,546 / 13 |

Tool spans sum elapsed time from pre-tool to post-tool hooks. Worker share combines the two ordinary workers' CPU time over their shared busy-loop interval, including the ledger-only tail. The two pair runs lasted 450.672 and 450.874 s, and the clients overlapped for 190.261 and 190.411 s. All six client wall times were within 0.46% of the corresponding solo recording. The median absolute difference for the 32 paired tool spans was 55 ms and the maximum was 559 ms. [Batch manifest and raw evidence](evidence/followup04) · [Verified timings](evidence/followup04-verification.json)

All 38 replayed HTTP exchanges matched their own request and response. Their 4,666 frame flushes delivered 936,432 response bytes. Inter-frame gap error was 0.021 ms median and 0.268 ms p95. In pair 1, the final ledger POST arrived 1.705 s earlier relative to the session's first POST than in the original recording. Its first frame also arrived 1.705 s earlier. Each replay endpoint consumed 0.037–0.043% of one core on CPU 10 over its lifetime.

The existing classifiers observed 4,057 TCP-readable epoll wakes and 30 authenticated post-tool helper-exit wakes across replay. All 4,057 TCP wakes occurred inside the corresponding HTTP exchange and matched the serving endpoint's PID and process start time. Both signals were observed in every replayed agent. The refined scheduler recorded 52,288 matched wake/run pairs and 16,712 preferred admissions in replay. No replay reached the 32,768-event observation cap. In each intervals session, one long response exceeded the separate 120-second kernel lease by 2.519–2.562 s through the controller's closing commit. The number of wakes in those tails is unknown. The application tape includes the entire response. [Per-window coverage and example kernel stacks](evidence/followup04-verification.json)

## Scope of the results

Meeting the benchmark's held-out checks establishes a repeatable workload for scheduler experiments. The generated ledger converts decimal input to binary floating point. A post-recording check of `90071992547409.93` dollars found a one-cent overcount. The archive preserves that code and its original acceptance result. [Additional precision check](evidence/followup04-ledger-precision.json)

Each endpoint sends application events over real loopback TCP. The kernel may coalesce writes or wake different client threads between trials. The normal 120-second BPF observation lease also bounds the window in which a TCP wake can be classified. These measurements cover this CLI, kernel and two local-model tasks under the refined policy. An end-to-end speedup comparison against another scheduler requires a separate experiment.

## Reproduce a replay

On the project Linux host, build with `make` and use the Codex CLI version above. The harness needs root to attach sched_ext; it launches Codex, each endpoint, each tool and the competing workers as the supplied ordinary user. The output path must be new. Replay requires only the saved recordings.

```sh
recorded="$PWD/docs/evidence/followup04"
out="/tmp/followup04-replay-$(date +%s)"
sudo python3 scripts/run_replay_trials.py --tapes-from "$recorded/tapes" \
  --output "$out" --uid "$(id -u)" --codex "$(command -v codex)" \
  --cpu 0 --server-cpu 10 --task-timeout 480
python3 scripts/verify_replay.py "$out" --reference "$recorded" \
  --output "$out-verification.json"
```

The [README](../README.md) gives the separate fresh-recording command and engine flags. The checked-in evidence can also be verified offline with `python3 scripts/verify_replay.py "$recorded"`. Neither offline verification nor replay invokes inference.

## Control and rejected recordings

In a network namespace containing only loopback, real Codex executed four scripted shell calls per fixture, including an initial failing test, a file edit and a passing test. Across six replayed agents, all 30 requests, 150 stream events and 24 tool calls matched. The maximum absolute difference between the requested event deadline and the server's completed write was 0.942 ms. On those replays, kernel tracing identified 158 TCP readiness wakes and 19 authenticated post-tool helper wakes. The workload decisions in this control came from a script. [Independent control verification](evidence/followup04-scripted-control.json)

Two earlier Qwen3-4B recordings failed. One repeated the same read command and never repaired the fixture. That run exposed the old trace cap and an ordinary worker lifetime limit. The second recording collected 7,306 wake/run pairs without exhausting the revised cap, but the CLI never completed its first tool call. The local Qwen adapter now exposes the shell command as its sole required argument and uses native client defaults for execution. [First attempt](evidence/followup04-first-attempt.json) · [Second attempt](evidence/followup04-second-attempt.json)

Qwen3.5 initially rejected the native client's leading developer messages. The local adapter preserves their text and order in the system slot that the model template accepts. A subsequent seven-command repair failed independent acceptance because it mutated the caller's input and shortened nested intervals. The successful recording starts with added public tests for documented behavior. The held-out validator remained identical across attempts. [Template diagnostic](evidence/followup04-template-attempt.json) · [Rejected repair](evidence/followup04-model-quality.json)

The first ledger recording reached its 480-second limit during request nine. The edited CLI still returned a JSON array of pairs. We retained the accepted intervals recording and its two successful replays byte-for-byte, including their original acquisition manifest. The ledger retry uses a separate public fixture version that checks the JSON object type before checking key order. The original held-out program is unchanged. [Ledger timeout](evidence/followup04-ledger-timeout.json)
