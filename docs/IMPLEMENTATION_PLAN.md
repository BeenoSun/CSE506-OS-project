# Implementation Plan — Workflow-Aware Linux Scheduler

**Project:** CSE 506 Operating Systems (Fall 2026)  
**Near-term milestone:** Progress report due **Friday, November 13, 2026**  
**Status:** Initial research/implementation brief; design choices are intentionally open.

## 1. Objective and hypothesis

Investigate whether **agent-specific runtime information** can improve Linux CPU scheduling for **multiple concurrent LLM-driven coding-agent workflows** under CPU contention, compared with the default Linux **EEVDF** scheduler.

Coding agents alternate between **local execution** (tools, result processing, request preparation) and **remote LLM inference**. A CPU scheduler cannot speed up remote inference itself, but local scheduling delays may postpone when an agent sends the next API request or resumes work after a response. Our initial hypothesis is that these **local–remote transition periods** offer useful opportunities for agent-aware scheduling.

This is a hypothesis to implement and test, **not** an established claim that API boundaries are the dominant bottleneck. The initial policy should be simple, adaptive, and feasible within the course timeline.

## 2. Initial scheduling opportunities

Focus on **independent concurrent agents**, one task per agent. Defer subagent scheduling and complicated process-dependency graphs.

### A. Local execution → remote LLM request

An agent has local work to finish before it can issue its next LLM request. Under CPU contention, scheduling delay may postpone the request and the agent's next reasoning round.

Explore whether the scheduler can recognize and preferentially serve **local work likely to enable a near-term transition**, without assuming it knows an operation's exact remaining runtime.

Possible information sources to investigate (not mandatory design choices):
- Agent-reported operation type or planned command.
- Prior observations of similar commands/operations.
- CPU service already consumed, runnable delay, or other kernel observations.
- Signals that the agent is waiting for a specific local operation.

Be explicit about what is genuinely observable, what is only estimated, and the limitations of each approximation.

### B. Remote LLM response → local execution

After a remote LLM response arrives, the agent must regain CPU service to process the response and initiate its next local step. Under contention, that resumption may be delayed.

Explore whether the transition can be recognized and whether a **short-lived scheduling intervention** adds value beyond the wakeup responsiveness EEVDF already provides.

Do **not** presume that an agent previously doing heavy CPU work is necessarily penalized when it wakes, or that a normal sleeping process needs CPU time while the API request is outstanding.

## 3. Design exploration: decisions left to the coding agents

Investigate the most practical and elegant way to implement these opportunities using **Linux eBPF `sched_ext`**. Recommend a minimal design, explain its trade-offs, and implement it. The policy is **not** required to use any predetermined number of queues, priority formula, threshold, or CPU-time budget.

The design exploration should address:

1. **Available signals:** What information can be observed from the agent runtime, local processes, and the kernel? How can local processes be associated with their originating agent? Determine whether API request/response boundaries can actually be observed; tool-use hooks are not automatically API-boundary hooks.
2. **Scheduling decisions:** Which runnable processes should receive preferential CPU service, under what conditions, and for how long? Why should those decisions affect agent progress? Consider bounded or otherwise starvation-safe treatment of competing work.
3. **Feasibility:** What is the smallest implementation that can run and demonstrate a genuinely custom scheduling decision by November 13? Prefer a testable simple heuristic over an elaborate estimator or fragile instrumentation.

Requirements for the selected design:
- Use **agent-specific information** in at least the intended policy (not merely a generic short-job heuristic). Explain exactly what new information the policy uses beyond ordinary per-process CPU observations.
- Do not rely on oracle knowledge of future LLM decisions, tool completion times, or remaining work.
- Preserve progress for unrelated runnable tasks; avoid unbounded starvation.
- Make scheduling decisions observable with counters, traces, or logs so that behavior can be validated.
- Distinguish real agent instrumentation from synthetic or manually injected test signals.

**Suggested approach, not a requirement:** Explore short-lived preference around workflow transitions. Compare alternatives briefly; choose a feasible one rather than spending excessive time surveying schedulers.

## 4. Implementation environment

Target the dedicated Linux machine and a **custom `sched_ext` BPF scheduler**. Use existing kernel/sched-ext examples as reference implementations where helpful; modify them to implement our own scheduling behavior.

Earlier environment checks on the machine reported:
- Kernel: `7.0.0-43-generic`
- `CONFIG_SCHED_CLASS_EXT=y`, `CONFIG_BPF_SYSCALL=y`, and `CONFIG_DEBUG_INFO_BTF=y`
- `/sys/kernel/btf/vmlinux` present; 12 logical CPUs reported
- `/sys/kernel/sched_ext/state` reported `disabled` (not evidence that the feature is unavailable)

Reconfirm the environment on the actual host before building. Keep build/run steps reproducible, and do not commit credentials, API keys, or private agent traces.

## 5. Priorities and deliverables

### Priority 1 — Working custom scheduler (required for progress report)

- Implement and load **our own** `sched_ext` policy, not just run an unchanged sample.
- Verify that its custom callback(s) execute using a small controlled workload.
- Capture **a screenshot showing evidence of the scheduler callback running** (course progress-report requirement).
- Record the precise commands, kernel/build details, and any failure/recovery observations.

If agent instrumentation is not ready, demonstrate the scheduling mechanism with explicit test signals and label the demonstration accordingly. Do not claim such a demonstration is live-agent integration.

### Priority 2 — Minimal agent-aware behavior

- Select a feasible source or interface for agent-state/transition signals.
- Connect at least one signal to a real scheduling-policy decision if feasible.
- Provide a minimal CPU-contention demonstration that shows **when** the policy activates and what it changes.
- Keep the interface modular so signal detection can improve later without rewriting the scheduler.

### Priority 3 — Progress report (due November 13)

Prepare a **submittable draft**, at most **3 pages** in the assigned OSDI/USENIX format, covering:
- Updated scheduling hypothesis and selected policy.
- Implementation architecture and what actually runs.
- The **required callback-execution screenshot**.
- Any preliminary evidence available, plus concrete limitations and remaining work.

The report must clearly separate **implemented**, **demonstrated**, and **planned** components. Full comparative evaluation is not required for this milestone.

### Priority 4 — Preliminary measurement (only after the above)

If time remains, compare EEVDF with our policy under controlled CPU contention. Candidate observations include transition-related runnable waiting time, agent/tool progress, and scheduler overhead. If real-agent measurements are not yet possible, use controlled workloads transparently. Avoid claiming end-to-end improvements without measurements.

## 6. How agents should report progress in this repository

Please keep work inspectable and incremental:
- Put runnable scheduler code and build/run instructions in the repository (directory layout is your choice).
- Maintain `docs/PROGRESS.md` with the **chosen design**, reason for choosing it, files changed, executed commands, observed output, unresolved issues, and next steps.
- Store small scripts and reproducible test procedures alongside the implementation; put concise evidence/results in `experiments/` if helpful.
- Make frequent coherent commits so the work can be reviewed and resumed.

Start by exploring feasible options **briefly**, then implement and verify the smallest credible design. The immediate success condition is a **working custom scheduler with verifiable callback execution and a truthful, submittable progress report**—not a completed research evaluation.
