# Implementation Plan — Restricted Real-Agent Workflow

**Goal:** Build on the working `agent_demo` scheduler and real Codex request-window instrumentation to investigate **agent-aware scheduling for practical, sequential coding agents**. Keep the verified synthetic scheduler and evidence intact for the November 13 progress report.

## Initial workload restrictions

Run **multiple independent Codex agents** concurrently, with each agent still able to inspect/edit code, compile, test, debug, and iterate. For each individual agent:

- **No subagents.**
- **At most one outstanding remote LLM request** at a time (multiple sequential reasoning rounds are allowed).
- **Sequential foreground tool calls:** wait for one tool result before launching the next tool. A single tool (e.g., `make -j8`) may still use multiple CPU processes internally.
- **No agent-initiated detached/background work.**
- **No unrelated external API/web/MCP requests during the experiment;** remote LLM inference remains allowed. Preinstall or otherwise prepare source code and dependencies as needed.

**First check how to enforce and verify these restrictions in the installed Codex version.** Use supported settings and a controlled runtime/workspace where possible; distinguish enforced constraints from prompt-only instructions. Do not assume a single logical request means a single Linux thread. If a restriction is infeasible, document it instead of claiming it holds.

## Scheduling questions

Use the simpler, but real, agent workflow to investigate:

1. **B — Model response → local execution (first priority):** Determine whether request state plus available runtime/kernel information can identify the task that should receive CPU service **before its relevant execution resumes**. The previous real run observed 189 wake/run pairs across 11 threads but could not associate a specific wakeup with useful response processing. Do not boost arbitrary wakeups merely because a request is active.
2. **A — Local work → next model request:** Identify selective, practical evidence that useful remaining local work could soon enable the next remote inference request. Avoid the old blanket `LOCAL` preference and do not presume remaining tool runtime is known.

You may investigate and choose an alternative lightweight implementation if it addresses these questions better. **Only enable a real-agent scheduling preference when the timing and process association support it.** Otherwise retain observation-only behavior and explain the missing information.

## Real-agent experiments

Codex is **authorized to run multiple real coding-agent experiments** to inform the design, not just one minimal demonstration. Choose several practical, multi-round coding tasks involving code edits, builds, tests or debugging; vary the concurrent agent mix and repeat runs when needed to understand scheduling behavior. Explore and compare candidate signals or heuristics based on observed traces, then implement the most promising feasible design. **Do not stop at a single inconclusive run.**

Use disposable workspaces and existing credentials; keep execution time, API usage and system load reasonable and controlled. Record the tested configuration, observed signals, and failures. Do not change global agent installations, authentication, or unrelated files.

## This round's work and deliverables

1. **Verify and exercise the restricted setting:** Run representative **real tool-using coding agents under CPU contention**, with enough varied/repeated experiments to assess candidate scheduling opportunities. Record what restrictions were enforced and which were only requested or inferred.
2. **Implement a feasible refinement:** Adapt the existing hook/controller/BPF pipeline if useful; preserve safe scheduling behavior and unrelated-worker progress. Keep Codex unprivileged, use project-scoped instrumentation, and do not alter global installations or credentials.
3. **Provide reviewable evidence:** Record agent/request identity, relevant PID/TID, event timing, wakeup/enqueue/running observations, and whether any real preference was applied. Do not infer response completion from an arbitrary wakeup or claim performance gains without measurement.
4. **Update documentation:** Explain the chosen design and code-level flow in `docs/IMPLEMENTATION_DETAILS.md`; update `docs/PROGRESS.md` with commands, results, limitations, and blockers. Preserve the existing callback screenshot and synthetic evidence.

Prioritize a working, truthful implementation and the **November 13 progress report**. Focus experimentation on choosing and validating the scheduling design rather than a full benchmark campaign; no subagent support or unrelated extensions in this round.

---

## Follow-up 01 — Timely Scheduling Signals for Real Agents (2026-12-04)

### Background and problem

Read [IMPLEMENTATION_DETAILS.md](IMPLEMENTATION_DETAILS.md) and [PROGRESS.md](PROGRESS.md), including the existing synthetic scheduler, real Codex phase hooks, and `sched_waking` instrumentation. The synthetic readiness mechanism works, but real-agent preference is still disabled.

We target two transitions:

- **LLM → tool:** useful model response data becomes available, and the agent needs CPU time to process it and advance toward local tool execution (`RESPONSE_READY`).
- **Tool → LLM:** the required tool results become available, and the agent needs CPU time to process them and advance toward its next remote request (`REQUEST_READY`).

Ideally, the signal is available to the scheduler before the relevant thread's wakeup enqueue, so that the thread can receive preferred service. Existing completion hooks may execute only after the relevant thread has already received CPU time. An active model/tool phase alone is not enough to identify a useful wakeup.

**Investigation question:** Can we generate sufficiently selective, timely scheduling signals for these two transitions in real Codex workloads, with low runtime overhead and modest engineering effort?

### Candidate directions

These are starting ideas, not prescribed solutions.

- **Network readiness:** examine the TCP/socket/epoll path that wakes a thread when model response data becomes available. Determine whether the relevant connection or readiness event can be identified. Streaming and encrypted traffic mean that network readiness is not necessarily semantic response completion.
- **Tool completion:** examine subprocess exit, parent notification, pipe/PTY EOF, or other completion paths used by Codex. For example, `sched_process_exit` may provide an early indication for a registered tool process; distinguish actual tool completion from intermediate child exits and incomplete output collection.
- **Common wakeup instrumentation:** build on the existing `tp_btf/sched_waking` observer. Combine agent phase state with wakeup provenance (e.g., relevant kernel call paths or runtime information) to identify promising wakeups. The awakened task's TID is available, but its semantic role is not automatically known. Prefer lightweight filtering and direct BPF map/task-storage communication when feasible.
- **Alternative approaches:** investigate other practical mechanisms, including lightweight runtime instrumentation or changes to the hook/scheduling interface, if they better address the timing problem. A synchronous hook continuation may offer a later opportunity, but it must be distinguished from the initial transition wakeup.

Linux source reference: [`try_to_wake_up()` and `trace_sched_waking()`](https://code.googlesource.com/linux/torvalds/linux/+/33e83ffe4c57132c73b7d3fb7919006c5296c496/kernel/sched/core.c). Verify actual paths on the project's installed kernel and Codex version.

### Investigation and deliverable

Reuse the existing restricted, concurrent Codex workloads and trace infrastructure. Inspect the actual event paths and use a small number of targeted experiments to assess promising solutions. Prototype lightweight instrumentation where useful.

For each transition, report:
- The observed path from operation completion/readiness to subsequent agent execution, and the proposed signal source.
- Whether the signal is available before the scheduling decision it targets, how it is associated with the agent/thread, and what false positives or missed opportunities remain.
- Estimated or measured overhead and implementation effort, with the supporting trace evidence.
- A recommended practical implementation (or a clear explanation if no sufficiently useful approach is feasible).

Write concise findings to `docs/SIGNAL_TIMING_RESULTS.md`. The focus of this round is selecting and validating a feasible signal-generation approach, not a full performance evaluation or a scheduler redesign. Keep the working synthetic path intact and avoid enabling real preference on unvalidated signals.

This is a course project with a limited time budget. A useful approximation under our restricted workload setting is acceptable; exact semantic identification and universal coverage are not required. Prefer simple solutions and report partial success separately for the two transitions rather than pursuing an expensive perfect solution.
