# Implementation Plan — Real Coding-Agent Integration

**Goal:** Extend the working `agent_demo` `sched_ext` prototype to use **actual agent-runtime information**, rather than only synthetic readiness events. Start with **Codex**; consider Claude Code only if it offers a simpler, better-supported integration. Preserve the existing tested synthetic demonstration as a fallback for the November 13 progress report.

## Focus

Coding agents alternate between local work and remote LLM inference. We want agent-specific scheduling decisions at two transitions:

1. **B — API response → local execution (first priority):** Identify which real agent is awaiting a model response and which process/thread can act on it. Explore how to supply a useful scheduling signal **before the relevant CPU dispatch**. Check actual model-request hooks, app-server/runtime events, and wakeup behavior. A response-completion hook or arbitrary process wakeup is **not automatically early enough or specific enough**.
2. **A — local execution → next API request:** Find a selective signal for work that can soon advance the agent to its next model request. Do not reintroduce the coarse `LOCAL` boost or assume remaining runtime is known.

You may choose different instrumentation or heuristics if they address these problems more effectively. Prefer a simple, practical integration over sophisticated prediction or interception. Do not force a synthetic producer into the real execution path.

## Implementation guidance

- **Authorized:** Run a small number of bounded real Codex tasks and API requests on this Linux host; inspect the agent's own process/thread activity; add temporary project-scoped instrumentation.
- Map **logical agent/request → Linux process/thread** reliably, noting asynchronous runtimes, streaming, unrelated wakeups, and helper-hook processes. Explain exactly what is observed versus inferred.
- Feed verified signals into the existing userspace-controller/BPF-map architecture, or justify a cleaner alternative. Ensure any boost can affect the intended scheduling event and that other work still progresses.
- Keep real agents unprivileged. Do not alter global agent installations, authentication configuration, or credentials without separate approval. Do not commit secrets, prompts containing private data, or raw API responses.
- If authentic pre-wakeup identification is not feasible, document why and retain the working synthetic mechanism. Do not claim real integration on the basis of simulated events.

## Deliverables — this round only

1. **Code + focused demonstration:** Implement and test the feasible real-agent integration, showing the actual event source, target PID/TID, signal-publication time, wakeup/enqueue time, and first running time when observable.
2. **Technical walkthrough:** Update `docs/IMPLEMENTATION_DETAILS.md` with precise instrumentation, scheduling logic, key functions/files, and one concrete execution trace.
3. **Progress record:** Update `docs/PROGRESS.md` with what worked, commands, evidence, limitations, and blockers. Preserve the verified BPF callback screenshot and existing evidence.

Prioritize verifiable progress and the upcoming progress-report deadline. No full benchmarking or unrelated extensions in this round.
