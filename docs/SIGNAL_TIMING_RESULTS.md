# Follow-up 01 — Which wakes can the scheduler identify in time?

On Ubuntu Linux 7.0.0-43-generic (7.0.14) and Codex CLI 0.169.0, the scheduler identified two opportunities before enqueue. One thread was waking for TCP input. The other was resuming after its synchronous PostToolUse helper exited. Neither establishes what the executor will do next. **Retain both as observation-only signals.**

## Live confirmation before enqueue

After two diagnostic trials, we fixed the rules and ran a fresh ledger and C ring-buffer pair. With `--classify-wakes`, the loader classifies each new stack once per attachment. At subsequent `sched_waking` events, BPF looks up the class, checks the authenticated phase and stores the verdict on the target TID. The continuation rule also checks the opening helper's PID and start time. [Implementation](IMPLEMENTATION_DETAILS.md) · [Live analysis and example sequences](evidence/followup01-online-analysis.json)

| Fixed live rule | Eligible wakes labeled | Windows hit | Median lead before enqueue |
| --- | ---: | ---: | ---: |
| Model phase and TCP data readable via epoll | 180 / 184 | 11 / 11 model windows | 1.463 µs |
| Continuation phase and the authenticated PostToolUse helper releases a pipe on exit | 7 / 7 | 7 / 9 continuation windows | 2.044 µs |

Replay checked all 3,230 wake/run pairs. All 187 labels matched the observed kernel path and required identity. Four TCP wakes occurred before their stack classes were learned. The TCP rule also labeled 21 wakes in the two terminal model windows. [Prospective trace](evidence/followup01-online/scheduler.jsonl)

## What the first two instrumented trials found

Each trial ran two coding agents and two competing workers on one CPU. The table covers 6,684 matched wake/run pairs, counting candidates between the opening hook's write and the closing hook's entry. [Python pair](evidence/followup01-paths-1-analysis.json) · [C/Python pair](evidence/followup01-paths-2-analysis.json)

| Candidate | Wakes selected inside phase | Windows with a candidate | What the next event established |
| --- | ---: | ---: | --- |
| TCP data readable via epoll during inference | 382 / 4,882 | 23 / 23 | All 19 tool-bound and all four terminal responses matched |
| A descendant exits and releases a pipe during a tool | 17 / 1,203 | 14 / 19 | Ten of 15 Bash calls and all four patches matched before CLI result receipt |
| The exact PostToolUse helper exits and releases a pipe | 15 / 467 | 15 / 19 | All 15 continuations subsequently entered PreModelRequest |

**LLM → tool.** On this host the observed IPv6 receive path was `tcp_rcv_established → tcp_data_queue → tcp_data_ready → sock_def_readable → ep_poll_callback → try_to_wake_up(target)`. In trial 1, sequence 133 captured that path for agent 16644, TID 16649, 2.004 µs before enqueue. The TID ran 3.706 ms later. All 81 complete model-window samples found one established TCP socket in the agent's epoll read set. Two such samples bracketed 264 of 382 wakes. Socket identity at each wake and the meaning of encrypted bytes remain unknown. Streaming produces repeated wakes, and an already-runnable reader can receive data without a wake. [Kernel TCP receive](https://github.com/gregkh/linux/blob/v7.0.14/net/ipv4/tcp_input.c#L5267-L5271) · [Readability callback](https://github.com/gregkh/linux/blob/v7.0.14/net/core/sock.c#L3410-L3421) · [epoll callback](https://github.com/gregkh/linux/blob/v7.0.14/fs/eventpoll.c#L1189-L1267)

**Tool → LLM.** The recurring exit path was `do_exit → task_work_run → __fput → pipe_release → ep_poll_callback → try_to_wake_up(target)`. In Python trial window 15, a nested Bash process wrote to a pipe, then a wrapper sampled as `codex` exited and woke TID 16647 (sequence 1141), 30.3 ms before the CLI reported command completion. Three patches produced intermediate exits 310–325 ms before result receipt. PreToolUse helpers also produced this path. Pipe release cannot establish that all output has arrived. [Linux pipe release](https://github.com/gregkh/linux/blob/v7.0.14/fs/pipe.c#L679-L696) · [Python trial trace](evidence/followup01-paths-1/scheduler.jsonl)

In the same example, authenticated PostToolUse helper 17038 later exited and woke TID 16647 again (sequence 1165). It ran 193.5 ms before the next PreModelRequest. Four of 19 continuations had no observed wake from their helper. Use that identity for the later continuation. Identifying the initial result would require a runtime event tied to the specific tool operation.

## Cost and scope

Across instrumented runs, identity checks, ancestry and stack capture took 3.26–3.41 µs median. The live verdict was included in its 3.38 µs median and 9.40 µs p95. The enqueue timestamp precedes queue selection. The implementation reuses one tracepoint, adds up to 768 KiB of stack frames and 8 KiB of class values, and emits 88-byte records. Optional one-second socket sampling took 2.4–2.5 ms median elapsed per scan. Separate model executions and partial timing intervals prevent isolating a latency benefit. [Measured costs and definitions](evidence/followup01-observer-cost.json) · [Kernel wake placement](https://github.com/gregkh/linux/blob/v7.0.14/kernel/sched/core.c)
