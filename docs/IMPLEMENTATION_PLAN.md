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

---

## Follow-up 02 — Process-Level Scheduling Preference (2026-12-05)

### Background and problem

[Follow-up 01 results](SIGNAL_TIMING_RESULTS.md) demonstrated two real-agent wakeup classifiers that produce verdicts before enqueue. Adopt both as approximate readiness signals:

- **RESPONSE_READY:** TCP-readable epoll wakeup of a registered agent during its model-request phase.
- **REQUEST_READY:** wakeup caused by pipe release on exit of the authenticated PostToolUse helper during the post-tool continuation phase.

The signals need not identify every critical computation or exclude every irrelevant one. TCP streaming may generate multiple signals during a request, and PostToolUse completion misses the initial tool-result handling. We accept these limitations if the resulting policy is sufficiently selective and produces net acceleration.

The existing one-credit policy permits only one preferred admission per signal. A transition can require multiple CPU slices and involve several threads of the same agent process. **Investigate and implement a practical mechanism that preferentially serves these multithreaded transitions without excessive interference with other workloads.**

### Proposed design

Use process-level, phase-driven preference rather than predicting a fixed wall-clock transition duration.

- On either adopted readiness signal, activate preference for the registered agent TGID before the triggering wakeup enqueue.
- While preference is active, allow any thread belonging to that process to enter the preferred queue on enqueue, including wakeups and re-enqueues after slice exhaustion. Do not automatically prioritize tool subprocesses or unrelated process groups.
- Retain the two dispatch queues, alternating dispatch policy, and 2 ms requested time slice initially.
- Repeated signals while preference is active leave it active; they do not accumulate credits or extend an independent budget.
- Deactivate preference at PreToolUse or PreModelRequest, or when the agent stops, fails, exits, or otherwise abandons the relevant transition. A successful PostModelRequest should not by itself end preference before the tool-bound continuation. Handle missing or delayed boundaries and stale process state safely.
- Preference controls future queue admissions; already queued tasks need not be migrated for this course project.

Investigate whether phase-based termination alone is sufficient. In particular, the first TCP signal can occur early in a streamed model response. If necessary, consider a shared per-agent CPU-service budget (or a simple preferred-admission limit) and a safety expiry. Avoid extensive parameter tuning. The agent is free to refine these rules or choose another lightweight solution that addresses the same problem.

### Implementation and preliminary evaluation

Reuse the existing restricted concurrent workloads and Follow-up 01 instrumentation. Integrate the adopted signals into the real scheduling path and validate the selected policy under CPU contention. Preserve the verified synthetic path and historical evidence.

Compare three configurations in a small set of comparable experiments:

1. Custom scheduler with preference disabled (internal control).
2. Single-credit preference using the adopted real-agent signals.
3. Process-level preference using the same signals.

Keep workload configuration and instrumentation comparable across modes. Record actual preference admissions, re-admissions, TIDs, activation/termination events, transition latency proxies, end-to-end task completion time, and competing-worker progress. Distinguish kernel-event detection accuracy from semantic scheduling relevance; use practical phase-level proxies where exact ground truth is unavailable. Check whether overhead and interference outweigh any benefit, and report negative or inconclusive results honestly. These are preliminary design-validation experiments; the full EEVDF comparison will be planned separately.

Write concise results and the recommended policy to `docs/PROCESS_PREFERENCE_RESULTS.md`. Update `docs/IMPLEMENTATION_DETAILS.md` and `docs/PROGRESS.md` for the implemented changes and reproducible evidence. Prioritize a working design within the course-project time budget rather than research-grade completeness.

---

## Follow-up 03 — Transition-Specific Preference Refinement (2026-12-05)

### Motivation

[Follow-up 02](PROCESS_PREFERENCE_RESULTS.md) demonstrated reduced first-wake queue latency and repeated preferred admissions across multiple threads, but not consistent transition or end-to-end speedup. All 38 exploratory process-level activations exhausted their 16-admission allowance. In particular, the allowance can be spent early in a streamed model response, leaving later response processing without preference.

Retain both existing readiness classifiers and the synchronous kernel-side signal delivery. We accept imperfect identification of critical computation. The goal is net acceleration with modest overhead and limited interference, not exact thread-level semantic classification.

### Scheduling refinements

**LLM → Tool.** Accelerate successive bursts of local processing of streamed model output through tool initiation. Each recognized `RESPONSE_READY` indicates potential newly available response-processing work, not necessarily a complete response or tool call.

- On every `RESPONSE_READY`, reset the registered agent's shared remaining admission budget to K; do not accumulate unused credits. Every preferred admission consumes one credit, including repeated admissions of the same TID.
- Budget exhaustion suspends preference until another valid signal arrives. Refresh the safety deadline from the most recent signal rather than the first signal.
- Clear eligibility at PreToolUse, a new PreModelRequest, Stop, failure, exit or abandonment. A successful PostModelRequest alone does not clear remaining preference.

**Tool → LLM.** On `REQUEST_READY`, activate process-level preference without a fixed admission cap. Allow repeated preferred admissions until PreModelRequest or another terminating boundary (including PreToolUse, Stop, failure, exit or abandonment), subject to a safety expiry. The post-tool continuation is typically shorter and the signal more selective; unlike streaming, it cannot rely on successive signals to restore exhausted credits.

For both transitions, preference applies only to threads of the registered coordinator TGID and to future enqueues, including re-enqueues. Retain the two FIFO DSQs, alternating per-CPU dispatch with fallback, and 2 ms requested slices. Do not migrate already queued tasks or introduce queue-length-dependent dispatch. Preserve lifetime and epoch isolation, atomic accounting, and safe cleanup.

Choose reasonable initial K and expiry values (four admissions is an illustrative starting point, not a fixed requirement). Investigate whether the refinements cover later computation without excessive preferred service. Alternative lightweight refinements are welcome if they better satisfy the objective; avoid extensive tuning.

### Validation and queue-length measurements

Reuse the restricted concurrent workloads and the existing comparison harness. Run a small, controlled comparison of the refined policy against preference-off and the previous process-level policy; reuse the single-credit mode as a reference where useful. Keep instrumentation and CPU contention comparable.

- Verify refresh, exhaustion, reactivation, phase termination and expiry behavior. Report preferred admissions, including repeated and sibling-thread admissions, separately for the two transitions.
- Compare preferred and normal queue lengths under the previous and refined policies, including when both queues are nonempty. Report median, p95 and maximum queue lengths. Choose a practical, low-overhead measurement method and briefly explain it.
- Report queue waiting time (including all classified TCP wakes, not just the first), transition latency proxies, task completion time, competing-worker progress and instrumentation cost using the existing evidence where possible. Note whether later response-processing opportunities are still missed and whether increased preference congests the preferred queue.

Write concise results to `docs/PREFERENCE_REFINEMENT_RESULTS.md` and update `docs/IMPLEMENTATION_DETAILS.md` and `docs/PROGRESS.md` with the implemented policy and reproducible evidence. Preserve earlier results and working modes. This round is a focused design validation, not the final EEVDF evaluation. Prioritize course-project completion and report inconclusive or negative findings rather than repeatedly tuning for a positive result.

---

## Follow-up 04 — Application-Level Record and Replay (2026-12-05)

### Goal

Build and validate a reproducible evaluation environment for the real Codex-adapted scheduler. Live LLM inference introduces variation in response timing, model decisions and tool calls, making scheduler comparisons difficult.

Adopt the application-level record-and-replay methodology of [Mahimahi (USENIX ATC 2015)](https://www.usenix.org/conference/atc15/technical-session/presentation/netravali) and [Vroom (SIGCOMM 2017)](https://doi.org/10.1145/3098822.3098851): control external interactions while preserving actual client execution. Adapt this principle to streamed LLM responses rather than replaying OS-level thread activity.

### Requirements

1. **Recording:** Record actual model interactions from successful Codex coding tasks, preserving response contents, request association and relative streaming timing. Use disposable workloads and exclude credentials and unrelated private data from retained artifacts.
2. **Replay:** Run real Codex against the recorded model responses, reproducing their streaming timing relative to each corresponding request. Earlier submission of a subsequent request should allow its response to arrive earlier. Keep replay infrastructure from materially interfering with the measured CPU resources.
3. **Workload consistency:** Restore the initial workspace for each run, preserve model decisions, and execute local tools normally. Verify that request and tool-call sequences remain comparable to the recording and that the coding task passes independent acceptance. Detect unexpected divergence rather than silently supplying mismatched responses.
4. **Replay fidelity and scheduler compatibility:** Check response timing, local execution characteristics and repeatability against the recorded live workload. Verify that both existing readiness signals are generated through actual kernel events during replay. If a narrowly scoped adaptation is needed, explain and validate it. Do not substitute artificial readiness signals for the real collection mechanism.

### Implementation and deliverables

Choose whichever recording, replay and validation methods best meet these goals with modest engineering effort. Existing Codex tracing facilities, configurable model endpoints and mock-server infrastructure may be useful starting points, but no specific implementation is required.

Start with a single existing coding task to establish feasibility, then demonstrate concurrent replay of independent agents. Preserve the Follow-up 03 scheduler policy and existing live workload infrastructure.

Write concise findings, validation evidence, limitations and reproduction instructions to `docs/REPLAY_RESULTS.md`. Update `docs/IMPLEMENTATION_DETAILS.md` and `docs/PROGRESS.md` as appropriate.

This round focuses on a working, validated replay infrastructure. Final workload selection, scheduler baselines, metrics and experiment scale will be decided separately. Prioritize practical fidelity and course-project completion over exact packet-level reproduction.

---

## Follow-up 05 — Hosted Codex Trace Acquisition (2026-12-06)

### Goal

[Follow-up 04](REPLAY_RESULTS.md) validated application-level replay using a local model after hosted trace acquisition encountered an approval restriction. For the final evaluation, we want traces from normal Codex executions using hosted OpenAI models rather than a small local model.

Investigate and implement a practical way to acquire these traces and replay them through our existing infrastructure. Preserve the recording, replay fidelity, workload consistency and scheduler compatibility requirements of Follow-up 04. The local-model results remain useful as feasibility evidence.

### Investigation

Choose the most practical supported recording and authentication approach. Native Codex tracing (see [rollout trace documentation](https://github.com/openai/codex/blob/main/codex-rs/rollout-trace/README.md)) is one possible starting point, not a required solution. Establish whether the chosen method retains sufficient streamed-response content and timing.

**Human-assisted verification and authorization are available.** If a step requires user verification, sign-in, an approved permission grant, or another legitimate account-owner action, report the specific blocker and what the user needs to review or do through the supported workflow. The user can assist with these steps. Preserve existing security controls and keep credentials and sensitive raw traces out of the repository. Do not work around a denied approval.

Validate the approach with at least one successful hosted-model recording and corresponding real Codex replay before expanding acquisition to the final benchmark workloads. Report the outcome, remaining blockers, and reproduction instructions in `docs/HOSTED_REPLAY_RESULTS.md`; update the implementation and progress documentation as needed. Do not silently substitute local-model recordings. Keep the investigation focused on practical course-project completion.

### Update — One additional hosted recording attempt (2026-12-06)

The account owner authorizes one additional hosted recording attempt with up to 12 model requests using the latest corrected implementation. Obtain one successful hosted-model recording and validate its corresponding replay. Make necessary technical refinements while preserving existing security and provider safety controls and keeping sensitive data private.

Human-assisted verification, authentication or approval is available if needed. Update `docs/HOSTED_REPLAY_RESULTS.md` with the outcome. If the attempt fails, identify the exact blocker and recommend the most practical next step. Do not launch further hosted recording attempts without fresh approval.

---

## Follow-up 06 — API-Based Codex Trace Acquisition (2026-12-06)

### Goal

[Follow-up 05](HOSTED_REPLAY_RESULTS.md) established connectivity to the ChatGPT-specific Codex backend, but six attempts produced no accepted recording because of recorder compatibility issues. Stop pursuing that recording interface for now. Use the documented public OpenAI Responses API with the real Codex CLI to obtain reproducible hosted-model traces for the final evaluation.

### Investigation and validation

- Retain native Codex prompt construction, tool definitions, agent loop and real local tool execution. Select a capable hosted OpenAI model supported by the installed CLI and API account. Do not substitute a local model or build a separate agent.
- Reuse the existing recording and replay infrastructure where practical. Choose the specific implementation freely, guided by the official [Codex authentication documentation](https://developers.openai.com/codex/auth/) and [Responses streaming event reference](https://developers.openai.com/api/reference/resources/responses/streaming-events). Preserve the fidelity and scheduler compatibility requirements of Follow-up 04, as well as all applicable provider safety, tool permission and approval controls. Treat unsupported safety-related events as blockers rather than removing or weakening them.
- Establish feasibility with one successful API-backed recording and corresponding real Codex replay on an existing coding task. Verify the recorded response timing, workload consistency, independent task acceptance and both readiness signals. Do not expand to benchmark acquisition until this pilot is validated.
- The account owner can assist with secure API-key configuration, sign-in, verification and approvals. Explain any required action without requesting credentials in chat or committing them to the repository. Keep credentials inaccessible to workload tools and sensitive raw traces in private storage. The initial pilot has a $10 API spending budget; monitor usage, bound requests and token consumption conservatively, and stop before exceeding the budget or seek approval if additional spending is required. Offline replay should not consume API inference credits.

Write concise results, reproduction instructions, usage/cost and any remaining blockers to `docs/API_REPLAY_RESULTS.md`. Update implementation and progress documentation as needed. Preserve existing evidence and the Follow-up 03 scheduler. If this approach proves impractical, report the blocker promptly so we can proceed with an alternative evaluation rather than spend excessive time on acquisition infrastructure.

### Update — Practical replay fidelity and fair comparison (2026-12-06)

[Follow-up 06 results](API_REPLAY_RESULTS.md) show that public API authentication and streaming connectivity work, but the recorder rejects response metadata before a complete recording is obtained. Reconsider the recording and replay design rather than continuing to patch individual schema errors.

**Our primary objective is a fair scheduler comparison with sufficiently representative Codex workloads, not exact reproduction of every hosted-service detail.** Preserve real-world fidelity wherever practical, especially when it is inexpensive to do so.

- Retain real Codex execution, actual model-generated decisions and local tool execution, equivalent replay inputs across scheduler configurations, and representative streamed-response timing and naturally generated readiness signals.
- Exact packet boundaries, byte-for-byte request matching, identical thread execution, and complete reproduction of unrelated provider metadata are not required. Preserve readily available information; reasonable normalization or omission of demonstrably behaviorally irrelevant metadata is acceptable. Investigate unknown fields in proportion to their relevance. Preserve applicable provider safety, verification, approval and tool-permission controls; unresolved safety-relevant semantics remain blockers.
- Choose the simplest practical approach. Existing Codex replay tools such as [cs-vcr](https://github.com/codesweep-ai/vcr), or separating private acquisition from offline interpretation and validation, are possible starting points rather than prescribed methods. Keep credentials and sensitive traces private, and retain independent checks of replay eligibility. Existing tools may need adaptation to reproduce representative streaming timing.
- Demonstrate a successful hosted-model recording and replay using an existing task. Check comparable local execution, both readiness signals, representative streaming behavior and repeatability. Briefly document material differences from live execution rather than requiring exact fidelity.

Keep the investigation focused and within the existing API pilot budget and authorization. Update `docs/API_REPLAY_RESULTS.md` with the outcome, limitations and any remaining blockers. Do not expand to benchmark acquisition until feasibility is established.

---

## Follow-up 07 — Benchmark Workload Selection and Trace Acquisition (2026-12-06)

### Goal

[Follow-up 06](API_REPLAY_RESULTS.md) validated hosted-model recording and offline replay with native Codex. Prepare a fixed, diverse pool of real-world coding-agent workloads for the final scheduler comparison. Select workloads based on measured execution characteristics, not scheduler speedups.

### Candidate screening and selection

Use established benchmark instances from [SWE-bench Lite](https://www.swebench.com/lite.html) and/or [SWE-bench Multilingual](https://www.swebench.com/multilingual). Start with 30 distinct candidate tasks selected through a reproducible sampling procedure across suitable repositories. Reuse benchmark environments and prioritize practical setup, while allowing sufficient diversity in local tool execution. Expand toward 50 candidates if needed.

Run native Codex with a capable hosted OpenAI API model, recording its response streams during screening for subsequent replay. Use EEVDF and consistent model, reasoning, workload restrictions and CPU allocation settings for characterization. Parallel screening is acceptable on separate CPU resources so that uncontrolled contention does not determine the workload categories. Use `gpt-6.2-sol` with medium reasoning effort and standard reasoning mode. First validate model compatibility with the recorder and replay, and check task success, runtime and cost on a few benchmark instances. If GPT-6.2 Sol with medium reasoning effort and standard reasoning mode proves infeasible, stop Follow-up 07 and report the blocker, feasibility results and any required user action. Do not switch models or reasoning settings, or proceed with the main screening pool, without explicit user approval. Use one fixed model and reasoning configuration throughout the final characterization cohort; do not mix results from different configurations. Record the actual model identifier and effective reasoning settings. Choose the specific measurement methods freely.

Compute two metrics for each candidate execution:

- **Tool CPU intensity (C):** cumulative CPU time consumed by local tools and their descendants divided by agent task wall-clock time. Count actual CPU service, not tool elapsed time; exclude recorder and independent acceptance-test work.
- **Transition frequency (F):** number of application-level LLM-to-tool and tool-to-LLM transitions divided by agent task wall-clock time in minutes. Count actual workflow transitions, not individual TCP readiness signals.

Use the agent execution interval for both denominators, excluding environment preparation and independent benchmark grading. Classify recorded execution trajectories rather than assuming the task itself always exhibits a particular workload type.

Among valid, independently accepted candidate recordings, select:

- **Tool-intensive:** the five tasks with the highest C.
- **Transition-intensive:** the five tasks with the highest F among those with C below the eligible pool's median, excluding any already selected tool-intensive tasks.

Use a reproducible tie-breaking rule. Report the distributions of C and F, candidate identities, screening outcomes and exclusion reasons. If the initial pool lacks enough valid or meaningfully contrasting workloads, expand screening or report the shortfall. Avoid choosing tasks based on the comparative performance of our scheduler.

### Replay validation and deliverables

Validate each selected trajectory through a fresh native Codex replay from its original workspace, checking comparable model decisions, actual tool execution, representative streaming timing and independent benchmark acceptance. Use Follow-up 06's practical fidelity requirements; preserve all applicable provider safety, approval and tool-permission controls. Keep credentials and sensitive raw traces private.

Demonstrate concurrent replay of selected workloads with independent workspaces and sessions, and verify that both readiness classifiers work on actual kernel events. A small feasibility run is sufficient. If a selected workload fails replay validation, record the failure and use the next eligible candidate under the same ranking rule. Freeze the final workload pool before comparative evaluation.

Write concise findings to `docs/BENCHMARK_WORKLOAD_RESULTS.md`, including the characterization table for all candidates, the final selection and its justification, recording/replay validation, usage and cost, limitations and reproduction instructions. Provide reproducible benchmark environments and a workload inventory referencing the validated private recordings. Update implementation and progress documentation as appropriate.

### Resource budget and scope

Aim for four hours of elapsed time and $60 of API usage, with approximately three parallel screening runs and a 20-minute per-task timeout as initial settings. These are planning guidelines rather than strict experimental cutoffs. Reasonable overruns, including total API spending of $80–90 for this round, are acceptable if needed to obtain a sufficiently diverse and validated pool. Monitor consumption and avoid unnecessary runs; seek approval before materially exceeding the agreed budget.

The target is ten distinct workloads (five of each type). Prioritize course-project completion and report a smaller validated pool if necessary. This is workload preparation, not the final EEVDF comparison. Leave specific concurrent workload mixes, CPU allocations, repetition counts and presentation of comparative results to the final evaluation plan.

### Update — Native tool support and practical replay matching (2026-12-06)

[Feasibility results](BENCHMARK_WORKLOAD_RESULTS.md) establish GPT-6.2 Sol API access and an independently correct Matplotlib repair, but no replay-validated benchmark workload. The blockers are incomplete accounting of native patch operations and a recording/replay environment-context mismatch. Continue with the same required model and reasoning configuration.

- Support ordinary native Codex tool execution, including direct and intercepted `apply_patch` actions, rather than force shell-only editing for the sake of CPU accounting. Approximate tool CPU accounting is acceptable if measured consistently across candidates and sufficiently informative for workload classification. Briefly document measurement coverage and limitations; preserve the definitions of C and F as far as practical.
- Apply the practical replay fidelity requirements from Follow-up 06 to request matching. Tolerate verified irrelevant environment differences and other nonessential variation, while preserving comparable model decisions, tool execution, and benchmark acceptance. Retain all applicable safety, verification, approval and tool-permission controls.
- Choose the specific remedies freely. Reuse existing pilot evidence and recordings where useful. Validate recording, measurement and replay on a small number of benchmark tasks before resuming the main screening pool. If feasibility is established, continue the original selection and validation plan within its agreed resource budget; otherwise report the remaining blocker.

Keep the model, characterization rules, workload restrictions (apart from the unnecessary shell-only limitation), and screening targets unchanged.

---

## Follow-up 08 — End-to-End Performance Evaluation (2026-12-06)

### Goal

Compare end-to-end agent performance using the ten frozen, replay-validated workloads from [Follow-up 07](BENCHMARK_WORKLOAD_RESULTS.md) and the unchanged Follow-up 03 scheduler.

### Experimental settings

- **Workload compositions:** tool-intensive only, transition-intensive only, and mixed. Cover all ten trajectories where practical, with comparable concurrency across compositions. Independent copies in separate workspaces, processes and replay sessions are allowed.
- **Contention:** characterize candidate settings under EEVDF using CPU utilization, runnable pressure/queue length and scheduling delay, or equivalent measurements. Prefer natural contention among agents and tools; vary concurrency and shared CPU allocation, adding ordinary CPU-intensive workers if needed. Select and freeze two distinguishable contention levels before comparing policies; a third is optional. Choose methods and settings freely.
- **Policies:** B1 — default EEVDF without design-specific hooks or instrumentation; B2 — custom scheduler with preference disabled; B3 — custom scheduler with refined preference enabled. Use comparable instrumentation for B2/B3 and common measurement mechanisms for all three.
- **Repetitions:** initially three per composition, contention level and policy (54 trials for two levels). Adjust scale for feasibility and document changes. Use offline replay only.

Match workload instances, initial workspaces, tapes, CPU allocation, background load and launch procedure across policies. Isolate replay services from workload CPUs. Verify scheduling-class enrollment of agents, tools and competing workers ([sched_ext documentation](https://docs.kernel.org/scheduler/sched-ext.html)), replay consistency, correctness and scheduler cleanup. Balance or randomize policy order; report failed/divergent runs. Preserve existing security controls. Do not tune the scheduler or select workloads/settings based on measured speedups.

### Metrics and figure

- **Individual completion time:** agent launch to completion, including replayed model waits and applicable scheduler overhead. Normalize by the median B1 time for the matching agent instance, composition and contention setting.
- **Makespan:** first agent launch to last agent completion. Normalize by the median B1 makespan for the matching setting.
- Report raw times, fixed normalization references, sample counts and geometric means of normalized individual times. Retain per-agent and per-trial data, including workload type in mixed runs, and replay/correctness status.

Produce one publication-ready figure with three subfigures (one per composition), comparing all policies across contention levels on a shared normalized-time scale:

- Tukey-style boxplots for individual completion times.
- Adjacent diamonds for median makespan, with min–max whiskers or individual repetition values.
- EEVDF reference line at 1.0 and a clear legend.

### Deliverables

Write `docs/END_TO_END_RESULTS.md` with contention characterization, experimental settings, results, validation, limitations and reproduction commands. Save reproducible data, plotting code and figure outputs; update progress and implementation documentation as needed. Describe workload categories as relative, since tool CPU intensity is low and transition frequencies overlap. Report negative or inconclusive results. Defer detailed transition, overhead and interference analysis to later follow-ups.

### Update — Replay reliability (2026-12-06)

[Follow-up 08 results](END_TO_END_RESULTS.md) contain 19 failed trials out of 54, primarily due to local tool-result mismatches. Investigate the replay failures, prioritizing pytest 9359 and Matplotlib 23987.

- Identify the causes of divergence and improve replay reliability. Choose practical remedies freely; tolerate verified behaviorally irrelevant differences, but preserve real local tool execution, equivalent workloads, correctness checks and all applicable safety and permission controls.
- Validate the fixes under concurrent execution. Retain the frozen workload pool, contention settings and scheduler policies. Rerun affected comparisons using the same corrected replay protocol across B1/B2/B3; repeat previously successful trials where necessary to maintain comparability. Use offline replay only.
- Report remaining failures, validation rates by policy, and updated completion-time and makespan results and figures in `docs/END_TO_END_RESULTS.md`. Preserve original evidence and document protocol changes. Prioritize practical reliability over exhaustive fidelity; report unresolved limitations rather than silently excluding divergent runs.

### Update — Heavy CPU contention (2026-12-06)

Retain the existing low and higher-load settings, relabeling the latter as moderate. Add a third, genuinely high-contention setting.

- Characterize stronger background CPU demand under EEVDF, targeting sustained utilization near 90–100% of the allocated CPUs together with substantial runnable pressure and scheduling delay. Report both full-run and active-window measurements. Choose and freeze the setting independently of B2/B3 performance.
- Keep the frozen trajectories, five-agent rosters, two workload CPUs, scheduler policies and corrected replay protocol unchanged. Adjust background worker demand as needed. Run all three compositions and policies with three repetitions (27 additional trials), using offline replay only.
- Extend the existing figure and results in `docs/END_TO_END_RESULTS.md` to cover low, moderate and high contention. Preserve earlier measurements, apply the same normalization and validation rules, and report failures and limitations.

---

## Follow-up 09 — Scheduling Effectiveness and High-Contention Evaluation (2026-12-07)

### High-contention evaluation

Resolve the remaining replay failures from [Follow-up 08](END_TO_END_RESULTS.md), including irrelevant tool-output timing, date and ordering differences. Choose practical remedies freely while preserving real tool execution, equivalent workloads, correctness and existing safety and permission controls.

Require successful full five-agent concurrent replay validation under the frozen high-contention setting before launching another comparative campaign. Check each workload composition and the custom scheduler's compatibility. If validation remains unsuccessful, stop the full high-contention campaign and report the blocker; continue feasible diagnostic measurements at moderate contention.

Retain the ten frozen trajectories, five-agent rosters, two workload CPUs, four continuous background workers and unchanged scheduler policies. Complete the 27 high-contention trials (three compositions × three policies × three repetitions) using a consistent corrected replay protocol. Preserve earlier results; check comparability with low/moderate runs and repeat them only if necessary. Retain the clean B1 baseline and Follow-up 08 completion-time and makespan definitions. Use offline replay only.

### Scheduling and transition measurements

Reuse existing measurements and new high-contention runs wherever comparable. For additional diagnostic runs, prioritize the mixed roster under high contention and include moderate/low contention as practical. Target three repetitions per diagnostic setting; adjust scope to available time. Compare B2/B3, and include EEVDF with equivalent passive diagnostic instrumentation if practical. Keep diagnostic runs separate from clean end-to-end baseline measurements.

Collect the following:

- **Wakeup-to-running latency:** elapsed time from a qualifying thread wakeup to its first subsequent execution, separately for RESPONSE_READY and REQUEST_READY. Include all classified wakeups, not just preferred admissions or the first TCP wake. Use consistent classification and timing boundaries across policies; see [Linux wakeup latency measurement](https://docs.kernel.org/trace/histogram.html).
- **M1 (response-to-tool):** first response event sent by the replay endpoint to initiation of the corresponding first local tool.
- **M2 (post-response):** response completion event sent by the replay endpoint to initiation of that tool. Report early tool starts separately rather than treating them as positive post-response latency. See [Responses streaming events](https://developers.openai.com/api/reference/resources/responses/streaming-events).
- **M3 (tool-to-request):** completion of the last tool in a consecutive local-tool batch to receipt of the next model request at the replay endpoint.
- **Supporting measurements:** preferred and normal queue lengths (including when both are nonempty), preferred admission coverage for classified wakeups, and CPU contention. Retain background-worker CPU service and progress counters for later interference analysis.

Use actual event timestamps and consistent tool lifecycle boundaries (document any hook-based proxies). Match events to their agent and request/tool phase; do not condition transition measurements on successful preference admission. M2 and M3 are primary transition metrics; M1 provides streaming context. Choose measurement methods freely, validate coverage, and report unmatched events, trace losses and excluded transitions. Retain raw per-event/per-agent/per-trial data with sample counts and median/p95 summaries by policy, contention and workload composition.

### Deliverables

Update `docs/END_TO_END_RESULTS.md` and its data with the high-contention outcomes. Write `docs/SCHEDULING_EFFECTIVENESS_RESULTS.md` with the diagnostic settings, measurements, validation, limitations and reproduction commands. Preserve original evidence and report failed trials. Prioritize data collection; defer final figure design and detailed overhead/interference analysis.

### Update — Fixed-trajectory workload replay (2026-12-07)

**Goal:** reproduce comparable computational workloads across scheduler policies, not identical tool outputs or logically adaptive model decisions. Minimize changes to the existing replay pipeline; reuse the frozen recordings, native Codex runtime, workspaces, streaming mechanism and scheduler.

- Serve the recorded model responses in order, triggered by the corresponding actual requests, preserving relative streaming timing. Execute the recorded local tools normally. Keep checks on request/turn sequence, tool identities and arguments, and non-output request fields.
- Remove textual tool-output fingerprint equality as a requirement for both online request matching and offline acceptance, including earlier results repeated in conversation history. Do not require byte-level reconstruction or new output-specific normalization rules. Ordinary output differences alone must not stop replay.
- Verify actual tool execution, completion and matching exit statuses or equivalent native action outcomes. Retain the existing accepted final-patch check and detect material workload divergence. Use readily available workload measurements for sanity checks, not exact CPU-time or duration equality. Do not substitute recorded outputs for real tool execution. Preserve all safety, authorization, approval and tool-permission checks; this relaxation applies only to ordinary tool-output content, not safety-relevant controls or execution failures.
- Choose the simplest implementation and validation methods freely. Test the revised protocol on a small concurrent high-contention run before proceeding with the existing qualification gate and comparative experiments. Use one consistent protocol across policies; preserve earlier evidence and document remaining limitations.

Continue the original Follow-up 09 measurements and deliverables once qualification succeeds. If it remains blocked, report the specific blocker rather than undertake a major redesign.

---

## Follow-up 10 — Live End-to-End Performance Evaluation (2026-12-08)

### Goal

Evaluate whether the controlled replay results under low and moderate contention generalize to live Codex execution with genuine remote inference and adaptive tool decisions.

### Experimental settings

- Use the existing five-agent mixed roster, fresh independent workspaces and two shared workload CPUs. Retain Follow-up 08's low contention (no background workers) and moderate contention (four synchronized workers, 10 ms active per 40 ms period).
- Compare B1 (default EEVDF without design-specific instrumentation) and B3 (unchanged refined scheduler). Verify scheduler enrollment, CPU affinity and naturally generated readiness signals under B3. Keep all other settings and common measurements consistent; isolate supporting services from workload CPUs.
- Use native Codex with the public OpenAI API, `gpt-6.2-sol`, medium reasoning effort and standard mode. Validate the configuration in a small pilot; report blockers rather than silently switching models. Preserve credential isolation and existing safety and permission controls. No replay matching or complete response recording is required. Choose the simplest supported implementation.
- Run ten paired blocks per contention level, one B1 and one B3 trial per block, balancing policy order (40 trials, 200 agent executions). Use consistent timeout and inference limits. Target $40 in API usage; reasonable overruns up to $60 are acceptable. Monitor costs and seek approval before materially exceeding this budget.

### Measurements and deliverables

Collect individual completion times and makespans using Follow-up 08's timing definitions, plus independent SWE-bench correctness grades, model request counts, token usage, tool counts, tool CPU time and remote response durations. Exclude preparation and grading from timed intervals. Do not require matching trajectories or patches across live executions.

Report all attempted trials, failures and timeouts, distinguishing execution completion from task correctness. Report timing distributions, success rates and uncertainty across paired trial blocks; treat concurrent agents within a trial as dependent observations. Retain raw per-agent/per-trial measurements, configuration and usage receipts. Do not selectively rerun or exclude results based on measured performance.

Write `docs/LIVE_EVALUATION_RESULTS.md` with findings, limitations, cost and reproduction instructions. Preserve earlier evidence, including the high-contention replay results. Prioritize data collection and defer final figure design.

### Update — Live high-contention evaluation (2026-12-08)

Extend the completed live evaluation to the frozen high-contention setting from Follow-ups 08–09: five mixed-roster agents and four continuous CPU workers sharing two workload CPUs. Retain B1/B3, the model and reasoning settings, existing execution limits, measurement definitions and independent grading. Run ten balanced paired blocks (20 additional trials, 100 agent executions). Verify actual sustained CPU pressure.

Reuse the live evaluation pipeline and retain the original trials. Monitor API costs and relay admission delays, including delays from outstanding budget reservations. Keep the original $40 target and $60 ceiling for cumulative Follow-up 10 spending; seek approval before exceeding the ceiling. Report any material protocol differences rather than silently combining incomparable results.

Extend `docs/LIVE_EVALUATION_RESULTS.md` and its evidence with the new timing, correctness, uncertainty and contention measurements. Preserve earlier results and report all outcomes.

---

## Follow-up 11 — Mechanism Ablation and Parameter Sensitivity (2026-12-08)

### Goal

Characterize the contribution of each readiness mechanism and sensitivity to response admission budget and CPU time slice. Preserve the original scheduler configuration and results; this is design characterization, not retrospective tuning.

### Experimental settings

Use the frozen five-agent mixed roster, fixed-trajectory offline replay from Follow-up 09, two shared workload CPUs and the existing moderate/high contention settings. Run three repetitions per configuration and load, with balanced or randomized order and consistent instrumentation.

- **Signal ablation (24 trials):** evaluate neither (B2), RESPONSE_READY only, REQUEST_READY only, and both (B3) under moderate and high contention. Keep both signal classifiers and measurements active; disable only the corresponding preference. Use the default response budget of 4 and 2 ms slice. Verify that the neither/both variants retain the original B2/B3 behavior.
- **Response budget (12 additional trials):** with both preferences enabled, evaluate budgets of 1 and 8 under moderate and high contention, using the budget-4 B3 runs above as the reference. Preserve REQUEST_READY semantics, expiration and dispatch policy. The current packed response-state balance is only three bits and has an expiry sentinel; validate any representation change, including accounting and trace verification. If supporting 8 requires disproportionate changes, report the limitation and propose an alternative rather than silently changing the sweep.
- **Time slice (12 additional trials):** under high contention, evaluate B2 and B3 with requested slices of 1 and 4 ms, using the 2 ms runs above as references. Apply the same slice to normal and preferred queues and all enrolled workload tasks. Keep the default preference budgets, expiration and dispatch policy fixed. Verify effective execution granularity and collect context-switch/dispatch counts where readily available.

Target 48 trials, reusing the shared reference cells. Implement only necessary configuration changes; validate effective settings, default behavior, replay comparability, scheduler enrollment and cleanup. Preserve existing workload and safety controls. Report invalid or incomplete trials and any deviations. Use no paid inference.

### Measurements and deliverables

Reuse Follow-ups 08–09 measurement infrastructure: individual completion time, makespan, wakeup-to-running latency for both signals, M2/M3 transition latency, queue depths, preference admission counts/coverage, CPU contention and background-worker CPU service/progress. Report sample counts, distributions or median/p95 as appropriate, and per-trial variation. Compare signal effects and interactions, response-budget sensitivity and B2/B3 differences at each slice length.

Write `docs/DESIGN_SENSITIVITY_RESULTS.md` with results, validation, limitations and reproduction instructions; retain underlying data and update implementation/progress documentation as needed. Choose engineering methods freely and avoid extensive new instrumentation. Defer figure design.

---

## Follow-up 12 — Joint Queue Occupancy (2026-12-09)

### Goal

Measure the paired lengths of the normal and preferred dispatch queues to determine how often preferential scheduling encounters a shorter preferred queue. Existing marginal histograms cannot recover this joint distribution.

### Experimental settings and measurements

- Run B3 on the frozen five-agent mixed roster with two shared workload CPUs, low and moderate contention, and three validated fixed-trajectory replay trials per load (six trials total). Keep default scheduler parameters, workload settings and safety controls unchanged. Use no paid inference.
- Extend the existing dispatch-time queue sampler to accumulate joint counts for the two queue lengths using the same pair of reads. Use lightweight, bounded, verifier-compatible aggregation rather than recording every observation. Preserve the existing marginal measurements and scheduler behavior. Keep implementation changes minimal.
- For each load and trial, retain the total valid dispatch samples, both-nonempty count, joint histogram conditioned on both queues being nonempty, and exact counts of preferred length less than, equal to, and greater than normal length. Compute the last three counts before any overflow binning. Choose a compact integer-bin representation with explicit overflow handling; do not discard large queue lengths.
- Verify the joint counts against the both-nonempty total and corresponding marginal histograms (accounting for binning), and check replay validity, enrollment, cleanup and measurement errors. The two queue reads are successive, not atomic, and the samples are dispatch-weighted, not time-weighted. Report any instrumentation or protocol differences from earlier runs; keep these new measurements separate from the archived experiments.

Write a concise results report with per-trial and pooled counts, proportions, validation, reproduction instructions and retained data for Preparation 02 in `RESULTS_PREPARATION_PLAN.md`. Choose engineering details freely. Do not undertake a major redesign.

Completed December 9. All six trials and 30 client replays validated. The controller recorded 170,756 both-nonempty observations, reconciled per-CPU joint counts and both marginals, and verified detachment after each trial. [Per-trial results, data and reproduction](figures/scheduling-effectiveness/joint-statistics.md)

---

## Follow-up 13 — Scheduler Overhead (2026-12-09)

### Goal

Quantify the CPU cost of operating our final scheduler relative to the local computation of the agent workload, and identify its major kernel-side and user-space cost components. This is a resource-cost characterization, not a measurement of incremental scheduler overhead relative to EEVDF or of the slowdown caused by our design.

### Experimental settings

- Run three new validated B3 trials using the frozen five-agent mixed-workload roster, fixed-trajectory offline replay, two shared workload CPUs, and the existing moderate-contention setting (four duty-cycled workers). Keep both readiness preferences enabled, response admission budget 4, configured slice 2 ms, and all other policy, workload and safety settings unchanged. Reuse existing recordings and infrastructure; no B1/B2 reruns or paid inference.
- Preserve the scheduler's functional behavior, including lifecycle notifications, wakeup classification (including learning previously unseen stacks), state management and preferential dispatch. Disable purely experimental instrumentation where practical, such as queue-depth sampling and diagnostic event logging that is not needed for classification or correctness validation. Retain required safety, replay and policy validation. Do not change functional behavior merely to obtain a smaller cost. If functional and experimental work cannot readily be separated, retain and explicitly identify the combined measured cost. Document measurement-only changes and validate the resulting configuration; keep these trials separate from earlier end-to-end comparisons.

### CPU accounting and normalization

- The reference is aggregate CPU time (user plus system) of all five native agent process trees, covering all threads and actual local tools and their descendants over their execution lifetimes. Exclude remote inference/waiting time, background contention workers, replay services, grading and experiment-only helpers, and scheduler-specific support work where it can be separately attributed. Use reliable lifetime CPU accounting (e.g., dedicated cgroup v2 CPU counters, including exited descendants); verify the accounting scope, inheritance, timing boundaries and units. See [Linux cgroup v2 CPU accounting](https://docs.kernel.org/admin-guide/cgroup-v2.html).
- For every component, report its CPU time and 100 × component CPU time / aggregate agent workload CPU time. Use a common denominator within each trial; report the per-trial values and the pooled ratio of summed component times to summed workload CPU times across the three valid trials. Also retain workload makespan and raw CPU totals. This ratio describes computational resource cost, not percentage wall-clock slowdown.
- Account for overlap: hook processes may be included in the agent tree, BPF programs execute in kernel contexts that may already be charged to an agent or helper, and loader/helper measurements may contain both user and system CPU. Avoid double-counting across numerator components, and remove identifiable scheduler/measurement costs from the workload reference without subtracting costs outside that reference. Do not blindly subtract all BPF runtime from process CPU totals. Document residual accounting overlap or uncertainty when precise attribution is impractical; label the actual denominator and any inclusive estimates accurately. Prioritize defensible aggregate measurements over exact attribution at disproportionate engineering cost.

### Kernel-side components

Measure CPU time and invocation counts for the attached BPF programs, preferably using per-program runtime statistics (run_time_ns and run_cnt via BPF_ENABLE_STATS and program-info snapshots). Verify that the host supports meaningful runtime counters for each relevant program type, including struct_ops. Take deltas over the measured workload interval; identify the actual program IDs, exclude unrelated programs and one-time setup/teardown from steady-state accounting, and restore the statistics setting afterward. Acknowledge timing/accounting overhead introduced by measurement itself. See [Linux eBPF runtime statistics](https://docs.kernel.org/userspace-api/ebpf/syscall.html).

Group measured program costs by function, following the actual implementation:

- Readiness detection: the sched_waking program (runtime_waking), including relevant wake classification and preference activation/refresh.
- Enqueue: agent_enqueue, including preference eligibility, admission-budget handling and queue insertion.
- Dispatch: agent_dispatch and agent_select_cpu, including queue selection and CPU selection.
- Other callbacks: process-exit cleanup, running callback and any remaining measured functional BPF programs.

Use nonoverlapping program groups; distinguish embedded diagnostic work when possible. If counters are unsupported or incomplete, use a practical validated alternative or explicitly report the missing coverage, not zero cost.

### User-space components

Measure CPU consumption of the scheduler-specific lifecycle-hook helpers and controller/loader, including short-lived helper processes and required system-call work. Prefer existing OS CPU accounting or lightweight CPU-clock measurements. Separate the following functional components where reliable:

- Lifecycle hooks: hook startup/execution and scheduler-related lifecycle notification and communication on the agent side.
- State management: controller-side notification handling, BPF map updates, preference-state management and periodic maintenance.
- Stack classification: user-space resolution/classification of newly observed wakeup stacks and publication of classifications to the kernel.
- Other: remaining necessary support work (including unavoidable functional event consumption/communication).

Avoid overlapping nested timing scopes and reconcile the component breakdown with independently measured process/helper totals where possible. Exclude purely experimental validation/diagnostic work where practical; shared hook or loader costs may be reported inclusively with clear boundaries. Preserve the actual classification and notification pipeline.

### Figure and deliverables

- Produce a compact single-column figure with two horizontal stacked bars (kernel-side and user-space), on the same absolute percentage axis relative to aggregate agent workload CPU time. Directly label the segments (short external labels and leader lines when necessary) and annotate each total percentage at the end of its bar. No separate legend or internal title. Combine negligible components into Other where useful, retaining their separate raw measurements. Do not normalize each bar to 100%.
- Write `docs/OVERHEAD_RESULTS.md` with the experimental setup, measurement boundaries/methods, raw and normalized component costs, per-trial and pooled results, accounting validation, residual overlaps, instrumentation limitations, replay correctness and reproduction instructions. Retain reproducible data, plotting code, a vector PDF and preview under `docs/figures/overhead/`. Record any unsupported counters, incomplete attribution or invalid trials explicitly; do not invent values or represent unsupported measurements as zero.
- Verify the same frozen workload trajectory, accepted patches, enrollment/affinity, moderate CPU pressure, functional readiness/admission behavior and clean scheduler detachment. Keep earlier experiments and figures unchanged. Choose engineering details freely; this is a small final-report experiment, not a major profiling or scheduler redesign.

Completed December 9. Three first-attempt B3 trials passed with 15 accepted patches and measured all six steady-state BPF programs. [Overhead results and reproduction](OVERHEAD_RESULTS.md) · [Single-column figure](figures/overhead/overhead.pdf) · [Screened measurements](figures/overhead/data.json)

### Update — Isolated scheduler-only overhead measurement (2026-12-09)

The completed [FU13 measurements](OVERHEAD_RESULTS.md) found BPF CPU cost of 5.79% and inclusive user-space support cost of 89.70% relative to the measured workload reference. The lifecycle helpers dominate the latter because the same Python processes perform scheduler notifications and experiment-specific validation, guards and receipt logging. The notification-only timer omits helper initialization and other necessary scheduler work. Neither the inclusive helper total nor the notification-only time isolates the cost of deploying our scheduler.

- Create a separate, measurement-specific copy or isolated variant of the existing scheduler and its supporting lifecycle/loader code. Preserve the original implementation, build targets, evaluation pipeline, completed trials and published results. Use a distinct build, campaign identity and evidence directory; do not overwrite the original FU13 archive. This variant is exclusively for overhead testing, not a replacement design or a new end-to-end performance comparison.
- Separate the scheduler-required lifecycle processing from experiment-only processing so their CPU costs can be measured independently. Include the full cost of the scheduler-specific helpers (startup, required input parsing, identity/authentication checks, lifecycle state handling, notifications and termination), not merely the time spent sending messages. Exclude replay-only checks, diagnostic sampling, receipt generation and other purely experimental work. Apply the same principle to loader and kernel observation paths; preserve the event delivery and stack learning required by the actual scheduler. Retain required workload validation, guards and safety controls in a separately accounted experimental path. Choose the implementation details freely; independently measurable helpers are one possible approach, not a prescribed architecture. Avoid optimizing or replacing functional scheduler code merely to reduce the reported cost.
- Preserve the original scheduling semantics, including both readiness classifiers, lifecycle boundaries, agent identity, response budget, request continuation, expiry and two-queue dispatch. In particular, REQUEST_READY recognizes the authenticated PostToolUse helper's exit-related wakeup; splitting helpers must not substitute an unrelated process exit or activate preference while an experimental hook is still preventing the relevant agent continuation. Check the pinned Codex runtime's actual hook behavior and validate event ordering, identity, functional stack learning, preference activation/revocation and admissions for both readiness types before accepting measurements. Report any unavoidable semantic or implementation differences; if equivalent behavior cannot be demonstrated without disproportionate changes, report the blocker rather than presenting the variant as equivalent.
- Run three new validated B3 mixed-workload fixed-trajectory replay trials under the same moderate contention, five-agent roster, CPU allocation, default response budget of 4 and 2 ms slice. Reuse FU13's measurement infrastructure and lifetime accounting (including short-lived helpers via [Linux taskstats](https://docs.kernel.org/accounting/taskstats.html) and per-program [BPF runtime statistics](https://docs.kernel.org/userspace-api/ebpf/syscall.html#bpf-enable-stats)). Recompute both kernel-side and user-space component costs and the workload reference from these same trials; do not mix the original BPF measurements with the new user-space measurements. Reconcile the agent-tree CPU accounting with scheduler-specific and experiment-only helpers, avoid double-counting, and document residual overlap in kernel/process accounting and unavoidable instrumentation cost. Keep the original normalization and pooled/per-trial reporting conventions. No B1/B2 reruns, paid inference or additional parameter sweeps.
- Extend `docs/OVERHEAD_RESULTS.md` with the revised measurement boundaries, implementation differences, functional validation, raw CPU costs, normalized per-component and pooled results, remaining attribution limitations and reproducibility instructions. Preserve the original inclusive measurements and figure; publish the revised data, plotting code, compact two-horizontal-bar vector PDF and preview in a separate documented subdirectory (e.g., `docs/figures/overhead/isolated/`). Use the previously agreed direct segment labels and common percentage axis. If the revised attribution and functional validation are satisfactory, prefer these results in the paper, explicitly identifying the measurement-only variant rather than claiming the measured helper costs belong to the original end-to-end binary. Keep the effort focused on defensible accounting rather than a major implementation redesign.

**Completed.** All three fresh isolated trials passed on their first attempt. The preferred paper figure uses the new trial clocks for both layers. [Results, checks and reproduction](OVERHEAD_RESULTS.md#isolated-scheduler-overhead--follow-up-13-update) · [Isolated vector figure](figures/overhead/isolated/overhead.pdf)

---

## Follow-up 14 — Video Demonstration Preparation (2026-12-10)

### Goal

Prepare a short, reproducible working demonstration for the final course-project video. Show the real Codex workload progressing and our workflow-aware scheduler making decisions in the Linux kernel, rather than waiting silently for an end-of-run report. This is a functional demonstration, not a new performance comparison or scheduler optimization.

### Workload and execution

- Reuse the original B3 scheduler and existing validated fixed-trajectory offline replay pipeline: five concurrent Codex agents from the frozen mixed SWE-bench roster, two workload CPUs (2 and 4), and moderate contention (four workers active for 10 ms of each 40 ms period). Retain both readiness preferences, response admission budget 4, 2 ms slice, existing lifecycle semantics, and all safety, sandbox, authorization and replay/correctness checks. Use no remote model requests or paid inference.
- Provide one documented command to launch the complete demo on the prepared measurement machine, including normal attachment, workload launch, progress output, verification and cleanup. Keep any expensive build, workspace/cache preparation or other prerequisites outside the recorded run where practical, and document them separately. Use a fresh demonstration run with separate output/evidence; do not change or overwrite previous experiments or replace the original scheduler with the overhead-only variant.
- Aim for a live demonstration lasting about 90 seconds of workload execution and comfortably within a two-minute recording slot including launch and cleanup. Measure the actual elapsed time in a rehearsal; report any preparation or verification stage that prevents meeting this target. Do not truncate the workload, skip required validation or present an incomplete run as successful to meet the recording target.

### Essential live terminal output

Use simple, readable timestamped terminal lines; no dashboard, GUI, progress animation or elaborate visualization is needed. Show only essential information derived from the actual current run.

- At initialization: scheduler name and verified attachment state, B3 workload configuration, CPU allocation and offline-replay mode. At each agent launch: a stable short agent ID, SWE-bench task ID and actual PID where available.
- Approximately every five seconds: elapsed time, number of active/completed agents, cumulative readiness counts for RESPONSE_READY and REQUEST_READY, and cumulative normal-queue and preferred-queue admissions. Use the existing classified wakeup or policy activation/refresh events as appropriate; explicitly identify what the readiness counts represent (including repeated response refreshes if counted). Admission counts must be actual custom-queue enqueue events, not unique threads or dispatch calls. Verify the mapping against the existing terminal counters.
- Print selected genuine workflow events as they occur (e.g., model request initiation, local tool start/completion, agent exit); when reliably matched, show representative readiness/preference events with the associated agent. Rate-limit or aggregate high-frequency events instead of flooding the terminal. Do not infer a causal match from nearby timestamps alone. Distinguish a native process exit from successful replay/patch validation.
- At completion: per-agent execution times, five-agent makespan, actual replay verification and final patch outcomes, zero outbound requests if verified, and clean scheduler detachment. Display failures or unavailable evidence explicitly; never fabricate progress, reuse old measurements as live output, or claim validation before it finishes.

### Monitor isolation and reliability

Implement the display primarily as a passive, asynchronous consumer of existing loader statistics/policy events, agent lifecycle/tool journals and replay progress. Avoid new kernel instrumentation, changes to scheduling decisions, or extra synchronous work on agent/hook/loader hot paths. Read appended records incrementally, handle partial records and buffering safely, and do not let terminal printing block the producer processes. Run the monitor on the existing service CPUs (0, 6, 8, 10) with the ordinary fair scheduling policy, outside the custom scheduler's enrolled workload. Verify affinity/class isolation and the actual scheduler name/state through the available sysfs interfaces (see [Linux sched_ext documentation](https://docs.kernel.org/scheduler/sched-ext.html)). Residual indirect interference is acceptable for this demonstration; do not treat its timing as new controlled evaluation evidence.

Preserve the original protected logs and normal privilege boundaries. Display only screened identifiers, status and counters; do not expose credentials, prompts, full model responses, tool arguments/results, sensitive paths or unrestricted private journals. Handle interruption/failure with the existing cleanup mechanisms and confirm that the demo does not leave its scheduler, workers or agents running.

### Rehearsal and deliverables

Implement the minimal launcher/monitor, run one complete rehearsal on the prepared host, and check real incremental output during execution, both readiness types, nonzero preferred admissions, replay/patch validation, no outbound inference and detachment. Confirm the monitor does not join the custom scheduler or workload CPUs. Fix practical demonstration blockers only; avoid new experimental sweeps or major engineering. If rehearsal fails, report the failure and what is still needed.

Write concise instructions and rehearsal results to `docs/VIDEO_DEMO.md`: exact preparation/launch commands, expected terminal output structure, a screened example of actual rehearsal output, measured initialization/workload/verification/cleanup durations, checks and any limitations. Keep demo code and screened evidence in clearly documented paths without modifying prior artifacts.

For the recorded demonstration, the presenter will narrate four major points only: (1) attach the scheduler and launch five concurrent agents on two CPUs under moderate contention; (2) explain that recorded LLM responses are replayed while native agents and local tools execute normally; (3) point to the actual readiness and admission counters to demonstrate preferential scheduling; (4) show agent completion, verified replay/patch outcomes and scheduler detachment. The single B3 demo does not establish a speedup over EEVDF. Quantitative comparisons belong in the report or final presentation slide. No need to prepare slides or record/upload the Zoom video in this implementation task.

**Completed December 10.** The full original-B3 rehearsal took 112.21 s including launch and exit, with a 91.33 s five-agent makespan. All five patches, the live readiness and admission counters, zero outbound requests and clean detachment verified. [Presenter guide](VIDEO_DEMO.md) · [Screened terminal transcript](evidence/followup14/terminal.txt) · [Rehearsal receipt](evidence/followup14/summary.json)

---

## Follow-up 15 — Source Code Release Preparation (2026-12-10)

### Goal

Prepare the existing private repository for public release as the source-code artifact accompanying the final CSE506 report. Make it easy for the instructor and other readers to understand, inspect and build the evaluated scheduler. This is a focused release audit and documentation task, not a new experiment, a repository redesign, or authorization to publish.

### Pre-publication audit

- Audit the actual repository contents and complete history of all branches and tags that would become publicly accessible, including historical/deleted files, commit metadata, Git LFS objects and any nested archives where applicable. Use a local secret scanner (e.g., Gitleaks with redacted output and full-history coverage) and targeted inspection of filenames, source, configuration, logs, receipts, figures and experimental evidence. Check for API keys, tokens, passwords, private keys, credentials in URLs, private LLM recordings or raw prompts/responses, tool outputs, personal identifiers, private machine/account details and unrelated confidential material. Distinguish ordinary author attribution and harmless examples from genuinely sensitive information. Review ignore rules and ensure private recordings, credentials and raw local artifacts cannot be accidentally staged. Do not upload the repository to an external scanning service.
- Review other GitHub surfaces that would become public, where accessible: pull requests, issues and comments, Actions logs/artifacts, releases/assets, wikis and discussions. Report which surfaces and refs were checked, whether any exist, and any access/coverage limitations. See [GitHub repository visibility](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/managing-repository-settings/setting-repository-visibility) and [sensitive-data removal guidance](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/removing-sensitive-data-from-a-repository).
- Check for third-party code/data or artifacts that should not be redistributed. Preserve the existing GPLv2 license and required third-party notices. Report any unresolved distribution concerns.
- Treat confirmed sensitive data as a release blocker. Never include secret values or private content in committed audit reports, terminal examples, or other shared evidence. Recommend credential revocation/rotation if appropriate. Ordinary safe documentation and ignore-rule improvements are allowed, but do not force-push, rewrite/delete historical commits or refs, delete remote logs/artifacts, rotate credentials, or change repository visibility without separate owner approval. If a history cleanup or a clean public snapshot is needed, describe the options and their implications, including preservation of commit-pinned experimental references.

### Reader-facing documentation

- Refine the root README into a concise project entry point: problem and design overview, pointer to the final evaluated original B3 implementation (not the isolated overhead-only variant), main source directories, supported kernel/dependencies, build/test commands, demonstration instructions, and links to the detailed implementation and evaluation results. Use the actual validated commands and identify the specific versions/requirements of the tested host. Distinguish the synthetic smoke test, the five-agent offline replay demo, and the experiments; do not imply that a fresh public clone alone can reproduce the full measured workloads if private inputs are required.
- Document which prerequisites and artifacts are public and which remain private (including the existing response tapes, local SWE-bench caches and prior accepted-patch inputs as applicable). Explain what an external reader can actually build/run from the released code, what requires extra setup or new recordings, and where to find the screened evidence and figures. Preserve the detailed historical documentation and all original experiment results. Reorganize or link existing material rather than remove reproducibility details.
- Verify the README against the current files and commands, check relative links and the existing build/smoke-test path where practical, and review the intended release diff. No paid inference, new performance trials, or major implementation changes.

### Deliverables and publication gate

Commit only safe documentation/ignore-rule improvements and a concise, sanitized release-readiness summary (e.g., `docs/RELEASE_READINESS.md`) if safe to retain publicly. Report the reviewed commit and refs, audit methods/coverage, findings by category (without sensitive values), fixes made, tested commands, remaining limitations and an explicit recommendation: ready for public release, or blocked pending specific remediation. Keep detailed sensitive findings in a protected local report outside the repository and provide only redacted references when needed.

Do not make the repository public in this task. The owner will review the results, resolve any blockers, approve the visibility change, and then verify the repository link from an unauthenticated browser before inserting it in the paper. Keep this final preparation proportional to a course-project submission.

**Audit completed December 10. Publication is blocked.** The reviewed build, synthetic smoke test and unit suite passed. Historical evidence exposes private machine and account details. The owner must select and review a sanitized release candidate. [Release-readiness summary](RELEASE_READINESS.md)
