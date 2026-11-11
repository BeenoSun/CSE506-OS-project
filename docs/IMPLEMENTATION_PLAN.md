# Implementation Plan — Signal and Scheduling Policy Refinement

**Goal:** Refine the existing `agent_demo` `sched_ext` prototype so that its scheduling preferences are triggered by **useful, timely agent-specific evidence**, rather than simply by coarse execution phases. Keep the working implementation as a starting point and preserve its verifiable callback execution.

## Research focus

Concurrent coding agents alternate between local execution and remote LLM inference. We are investigating whether CPU contention delays the transitions **local work → next API request** (A) and **API response → resumed local work** (B). These are optimization hypotheses, not established bottlenecks. Focus on independent agent processes, not subagents.

The first prototype already supports synthetic `LOCAL`, `WAIT`, and `RETURN` signals through a userspace controller and BPF map, plus a bounded two-queue preference policy. The scheduling mechanism works, but **the current signals do not yet identify the intended opportunities accurately enough**. Address the two concerns below.

## Concern A — `LOCAL` is too coarse

**Problem:** The current workload sends `LOCAL` **at the start of local CPU work**. That does not mean the agent is close to finishing its work or issuing its next LLM request. Many local operations may be long-running, nonblocking, or otherwise unlikely to benefit meaningfully from a temporary boost. Boosting all `LOCAL` processes adds noise and can delay other agents.

**Explore ways to select more promising local work**, using evidence available *before* a useful scheduling decision. Possible directions include:
- Whether the operation is required before the next model request, combined with a lightweight estimate of its cost (command characteristics, prior similar executions, or runtime observations).
- More specific agent-runtime events indicating that required tool results are ready and the agent is preparing its next model request.
- Other inexpensive signals that better indicate a near-term chance to advance the workflow.

These are **suggestions, not required mechanisms**. Do not infer exact remaining execution time from CPU time already consumed, and do not assume the agent knows its future actions. If useful signals cannot be observed reliably, prefer a conservative decision over an indiscriminate `LOCAL` boost.

## Concern B — `RETURN` arrives too late

**Problem:** The current synthetic agent sends `RETURN` only **after its sleep has ended and the process has already been scheduled**. The preference therefore cannot reduce the initial runnable delay following the response becoming available; it can only affect a subsequent enqueue or wakeup (possibly the event-acknowledgment handshake).

**Explore how to make useful information available before the first relevant CPU dispatch.** Possible directions include:
- Record a distinctive *waiting for model response* state **before** the agent blocks, then conditionally favor the relevant task during its next appropriate wakeup/enqueue path.
- Investigate whether Codex model-request lifecycle hooks or another runtime interface can distinguish remote model waiting from ordinary sleeps. Verify their actual timing and semantics; a tool-use hook is not necessarily an API-boundary hook.
- If needed, investigate how network/socket activity could be associated with the correct receiving process or thread, without assuming every packet or wakeup means a complete LLM response.

Again, **you may choose a better approach**. Take care with asynchronous runtimes, streamed responses, unrelated wakeups, and helper-hook PIDs that differ from the actual agent process. Avoid expensive or fragile interception merely to force a precise API-boundary signal. If authentic observation is not feasible this round, demonstrate a **correctly timed synthetic pre-wakeup signal** and explicitly document what remains unverified.

## Design and implementation guidance

Briefly compare practical approaches to **both concerns**, select a simple design that best addresses them, and implement the feasible improvement(s). You have discretion over the signals, data structures, scheduling algorithm, queue policy, and priority bounds. Do **not** feel constrained to preserve the original `LOCAL`/`RETURN` protocol or two-queue policy if a cleaner solution is justified.

- The policy should exploit information specific to an agent's progress, not merely generic process wakeups or CPU usage.
- A boost must be **timely enough to affect the intended scheduling opportunity**. Clearly distinguish a signal sent before scheduling from one emitted only after the process has resumed.
- Do not rely on oracle knowledge of remaining tool runtime, future actions, or exact network-response completion.
- Ensure unrelated runnable work can continue making progress.
- Preserve a safe, runnable `sched_ext` prototype, and make the effects of each relevant signal/decision visible in counters, timestamps, or traces.
- Keep verified behavior separate from inference or approximation. A working synthetic demonstration is useful but is **not** evidence of improvement in real coding-agent performance.

**Environment:** Dedicated Ubuntu host with kernel `7.0.0-43-generic`, BTF and `sched_ext` support (verify locally before running). Preserve the existing code, evidence, and build/run reproducibility where possible.

## Deliverables for this refinement round

1. **Refined implementation:** Updated policy and signal handling (as feasible) that builds and runs; preserve the successful custom BPF callback demonstration required for the November 13 progress report.
2. **Focused validation:** For each addressed concern, show a minimal example or trace that demonstrates *when* the signal becomes available, *which process* it identifies, and *which scheduling decision* changes. State whether the signal is real or synthetic, and whether it acts before the relevant wakeup or only afterward.
3. **Detailed walkthrough:** Update `docs/IMPLEMENTATION_DETAILS.md` with the chosen rationale, architecture, source files and key functions, signal timing, process identity mapping, scheduling rule, safeguards, and a concrete execution example. Explain any unresolved issue explicitly so we can review the design and code together.
4. **Progress record:** Update `docs/PROGRESS.md` with what was actually implemented, exact commands, test evidence, results, and remaining blockers. Retain or refresh the callback-execution screenshot if needed.

**Priority:** A credible improvement in the signal/scheduling logic and a working, clearly documented prototype. Do not start a broad benchmark campaign or unrelated extensions in this round. If one concern proves infeasible with accessible information, document the evidence and limitation instead of implementing a misleading substitute.
