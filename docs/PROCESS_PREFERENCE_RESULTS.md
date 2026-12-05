# Follow-up 02 — Process-level scheduling preference

**Keep real-agent preference off by default.** Both policies shortened the initial wait for CPU. Keeping the whole process preferred after that wake did not consistently shorten the transition or the coding task. Single-credit remains a useful opt-in mode for testing first-wake latency.

## What ran

Each trial ran two independent Codex CLI 0.169.0 agents repairing the same Python intervals and ledger fixtures on one CPU, alongside two ordinary CPU workers. All modes used the Follow-up 01 classifier. A TCP-readable epoll wake during inference provided `RESPONSE_READY`. A pipe release on exit of the authenticated PostToolUse helper provided the later `REQUEST_READY`. One credit serves just the triggering wake. Process mode admits subsequent enqueues of any thread in the registered TGID until a boundary, 16 admissions, or five seconds. Repeated signals do not replenish the budget. The two dispatch queues alternate when both have eligible work and request 2 ms slices. [Implementation and commands](IMPLEMENTATION_DETAILS.md)

## Six-trial comparison

The second block reversed the first block's mode order. The table reports medians over signaled, tool-bound model windows (B) and signaled, next-request continuation windows (A). Queue wait is the first classified wake's enqueue to its first running callback. Transition time starts at that classification and ends at the next relevant hook's entry. It includes runtime and remote work that CPU scheduling cannot control. [Per-trial evidence, sample counts and definitions](evidence/followup02-comparison.json)

| Measure | Preference off | Single credit | Process |
| --- | ---: | ---: | ---: |
| First queue wait, B | 5.104 ms | 1.132 ms | 1.609 ms |
| Signal to next tool, B | 1.969 s | 1.807 s | 2.096 s |
| First queue wait, A | 5.481 ms | 0.046 ms | 0.049 ms |
| Signal to next model request, A | 211.3 ms | 249.5 ms | 205.3 ms |
| Pair completion, blocks 1 / 2 | 41.782 / 38.303 s | 38.573 / 42.268 s | 37.380 / 43.215 s |
| Actual preferred admissions | 0 | 473 | 608 |

Process mode finished 4.402 s ahead of control in the first block and 4.912 s behind in the second. Identical prompts and starting code produced 8–10 accepted tools and 1,515–1,729 output tokens per pair. The two competing workers together received 88.49–89.44% of one CPU. Replay matched 1,255 of 1,279 eligible TCP wakes and all 49 helper-exit wakes, with zero unexpected verdicts. Of the TCP labels, 123 were in terminal model windows. Kernel detection was accurate against its path rule, while usefulness for a subsequent tool remained uncertain. [Batch configuration](evidence/followup02/batch.json) · [Acceptance and integrity checks](evidence/followup02-integrity.json)

**The process policy served multiple threads.** All 38 activations reached the shared cap, accounting for 570 admissions after the first. Each activation served 2–5 TIDs. In 275 cases the admitted TID differed from the one that activated preference. Trial 4 recorded a non-wakeup admission for TID 62551, the 14th admission of continuation window 10, about 97.9 ms after activation. Its flags were zero. The trace establishes a re-enqueue. The exact descheduling reason is unobserved. [Trial 4 verification](evidence/followup02/trial-4-process/verification.json)

The cap limits preference during long streams, but can spend the allowance early. In trial 3 it took a median 149 ms to spend all 16 admissions, while the median time to the next tool was 2.173 s. Giving earlier CPU service to an executor thread does not identify which later work is critical. [Trial 3 evidence](evidence/followup02/trial-3-process/verification.json) · [Prior phase-duration measurements](evidence/followup02-design-baseline.json)

## Confirmation on the final build

Review of the host kernel revealed that a deleted BPF hash entry's storage could be reused while an earlier callback was finishing. The final build gives each transition its own counters until detach. Revoking preference removes the TGID's current eligibility. An in-flight admission can then spend only its original allowance. We ran a fresh three-mode block on this build and analyzed it separately. [Implementation](IMPLEMENTATION_DETAILS.md) · [Linux hash storage](https://github.com/gregkh/linux/blob/v7.0.14/kernel/bpf/hashtab.c#L892-L898) · [Confirmation comparison](evidence/followup02-confirmation-comparison.json)

| Final-build measure | Off | Single | Process |
| --- | ---: | ---: | ---: |
| First queue wait, B / A | 4.849 / 5.537 ms | 1.215 / 0.047 ms | 1.459 / 0.058 ms |
| Signal to next tool, B | 2.058 s | 2.182 s | 2.006 s |
| Signal to next request, A | 209.4 ms | 207.1 ms | 221.6 ms |
| Pair completion | 38.919 s | 42.190 s | 41.261 s |
| Combined worker CPU share during measured loops | 88.66% | 89.81% | 88.97% |

Process mode made 320 preferred admissions across 20 activations. All 20 served multiple TIDs, and 144 admissions went to a sibling of the activating thread. Single mode made 258 admissions on the triggering TIDs. The median measured wake-instrumentation interval was 3.39–3.57 µs across the three modes. It covers only the timed observer work within a wake. The final block confirms faster first service and shows no end-to-end benefit for these workloads. [Final process trace audit](evidence/followup02-confirmation/trial-3-process/verification.json) · [Build and test evidence](PROGRESS.md)
