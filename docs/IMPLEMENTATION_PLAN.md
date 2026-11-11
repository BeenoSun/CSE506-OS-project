# Implementation Plan — Current Round

**Goal:** Build and run an initial **agent-aware Linux CPU scheduler** using eBPF `sched_ext`. We are targeting concurrent, independent LLM-driven coding agents under CPU contention.

## Scheduling idea

Coding agents alternate between **local execution** and **remote LLM inference**. CPU scheduling cannot accelerate remote inference, but may delay an agent at the transitions between these stages. Explore lightweight scheduling decisions that use **agent-specific execution information** beyond the ordinary CPU-level signals available to a default scheduler such as EEVDF.

Focus on two situations:

1. **Local → API:** Local execution must finish before the agent can send its next LLM request. Consider whether additional CPU service to relevant local work could help the agent enter remote inference sooner. The scheduler cannot assume it knows the operation's remaining execution time.
2. **API → Local:** An agent receives an LLM response and needs CPU service to resume local work. Consider whether prompt resumption can be improved beyond the normal wakeup responsiveness of Linux.

Treat both as **hypotheses**, not established bottlenecks. For this round, focus on independent agents; do not extend the design to subagent coordination.

## Design and implementation guidance

Briefly investigate feasible agent-state signals and a few simple policies, then **choose and implement the most practical design**. The exact algorithm, queues, priority rules, CPU budgets, and data structures are up to you.

The implementation should:

- Identify what agent-level information is actually observable (e.g., tool boundaries, request/response events, process ownership) and what must be approximated. **Tool hooks do not necessarily expose API boundaries.**
- Use agent-specific state to influence at least one scheduling decision if feasible; a generic priority scheduler alone does not demonstrate the intended idea.
- Make no assumptions about future agent actions or exact tool completion times.
- Limit preferential CPU service so unrelated runnable work can still progress.
- Expose enough counters or logs to verify that custom scheduling callbacks execute and, where implemented, that agent signals change scheduling behavior.

Start with an existing `sched_ext` example if useful, but implement a **genuine modification**. Keep the implementation minimal and modular. If authentic agent-state instrumentation is not immediately feasible, exercise the policy with **explicitly labeled synthetic signals**, and document that limitation rather than presenting it as live integration.

## Environment

Use the dedicated Linux machine. Earlier checks showed kernel `7.0.0-43-generic`, 12 logical CPUs, `CONFIG_SCHED_CLASS_EXT=y`, `CONFIG_BPF_SYSCALL=y`, and BTF support. The reported `/sys/kernel/sched_ext/state=disabled` means no custom scheduler was active at the time. Recheck the environment before building.

## Deliverables for this implementation round

1. **Runnable code:** A custom `sched_ext` scheduler that builds, loads, and executes its own callback(s).
2. **Minimal demonstration:** A small CPU-contention workload, with commands and logs/counters showing the policy running. Capture a **screenshot proving that a custom BPF scheduler callback executed**, as required for the November 13 progress report.
3. **Implementation walkthrough:** Write `docs/IMPLEMENTATION_DETAILS.md` so we can review the design and code together. Explain the implemented architecture and end-to-end control flow (agent/runtime signal → process association → scheduler decision → CPU dispatch), referencing the specific source files and key functions or callbacks. Describe the actual scheduling rule, state maintained, how boosts or preferences are applied and expire (if applicable), fairness safeguards, and important trade-offs. Include a concrete example tracing one scheduling decision, and clearly distinguish implemented behavior from approximations or unfinished components. Keep this technical and reviewable rather than repeating the high-level proposal.
4. **Progress notes:** Update `docs/PROGRESS.md` with the selected design and rationale, implemented files, exact build/run commands, observed results, current limitations, and blockers. Link to the implementation walkthrough for details.

Prioritize a working, verifiable implementation over additional design exploration. Do not spend this round on full benchmark evaluation, extensive measurements, or future extensions.
