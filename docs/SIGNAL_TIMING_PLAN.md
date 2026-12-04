# Investigation Plan — Timely Scheduling Signals for Real Agents

## Background and problem

Read [IMPLEMENTATION_DETAILS.md](IMPLEMENTATION_DETAILS.md) and [PROGRESS.md](PROGRESS.md), including the existing synthetic scheduler, real Codex phase hooks, and `sched_waking` instrumentation. The synthetic readiness mechanism works, but real-agent preference is still disabled.

We target two transitions:

- **LLM → tool:** useful model response data becomes available, and the agent needs CPU time to process it and advance toward local tool execution (`RESPONSE_READY`).
- **Tool → LLM:** the required tool results become available, and the agent needs CPU time to process them and advance toward its next remote request (`REQUEST_READY`).

Ideally, the signal is available to the scheduler before the relevant thread's wakeup enqueue, so that the thread can receive preferred service. Existing completion hooks may execute only after the relevant thread has already received CPU time. An active model/tool phase alone is not enough to identify a useful wakeup.

**Investigation question:** Can we generate sufficiently selective, timely scheduling signals for these two transitions in real Codex workloads, with low runtime overhead and modest engineering effort?

## Candidate directions

These are starting ideas, not prescribed solutions.

- **Network readiness:** examine the TCP/socket/epoll path that wakes a thread when model response data becomes available. Determine whether the relevant connection or readiness event can be identified. Streaming and encrypted traffic mean that network readiness is not necessarily semantic response completion.
- **Tool completion:** examine subprocess exit, parent notification, pipe/PTY EOF, or other completion paths used by Codex. For example, `sched_process_exit` may provide an early indication for a registered tool process; distinguish actual tool completion from intermediate child exits and incomplete output collection.
- **Common wakeup instrumentation:** build on the existing `tp_btf/sched_waking` observer. Combine agent phase state with wakeup provenance (e.g., relevant kernel call paths or runtime information) to identify promising wakeups. The awakened task's TID is available, but its semantic role is not automatically known. Prefer lightweight filtering and direct BPF map/task-storage communication when feasible.
- **Alternative approaches:** investigate other practical mechanisms, including lightweight runtime instrumentation or changes to the hook/scheduling interface, if they better address the timing problem. A synchronous hook continuation may offer a later opportunity, but it must be distinguished from the initial transition wakeup.

Linux source reference: [`try_to_wake_up()` and `trace_sched_waking()`](https://code.googlesource.com/linux/torvalds/linux/+/33e83ffe4c57132c73b7d3fb7919006c5296c496/kernel/sched/core.c). Verify actual paths on the project's installed kernel and Codex version.

## Investigation and deliverable

Reuse the existing restricted, concurrent Codex workloads and trace infrastructure. Inspect the actual event paths and use a small number of targeted experiments to assess promising solutions. Prototype lightweight instrumentation where useful.

For each transition, report:
- The observed path from operation completion/readiness to subsequent agent execution, and the proposed signal source.
- Whether the signal is available before the scheduling decision it targets, how it is associated with the agent/thread, and what false positives or missed opportunities remain.
- Estimated or measured overhead and implementation effort, with the supporting trace evidence.
- A recommended practical implementation (or a clear explanation if no sufficiently useful approach is feasible).

Write concise findings to `docs/SIGNAL_TIMING_RESULTS.md`. The focus of this round is selecting and validating a feasible signal-generation approach, not a full performance evaluation or a scheduler redesign. Keep the working synthetic path intact and avoid enabling real preference on unvalidated signals.

This is a course project with a limited time budget. A useful approximation under our restricted workload setting is acceptable; exact semantic identification and universal coverage are not required. Prefer simple solutions and report partial success separately for the two transitions rather than pursuing an expensive perfect solution.
