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
