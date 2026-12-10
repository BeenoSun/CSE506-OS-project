# Follow-up 14 — Live scheduler demonstration

From the project root on the prepared measurement laptop, launch the complete demonstration with one command.

```sh
./experiments/followup14_video/demo
```

Watch the terminal through `Demo verified.` and a successful exit. Each invocation creates a fresh five-agent run. Ctrl-C requests cancellation and cleanup. [Launcher](../experiments/followup14_video/demo) · [Authenticated controller](../experiments/followup14_video/run.py)

## Before recording

Run these in the same terminal you will record, as the ordinary project user.

```sh
./experiments/followup14_video/demo --prepare
sudo -v
```

Preparation checks the frozen roster, CPU topology, existing Codex executable and original B3 loader. It builds the pinned loader if its cache is missing. The demonstration uses the existing local SWE-bench repositories, five private response tapes and their previously graded patches. The launcher rechecks the protected inputs and restores fresh workspaces on each run. A current sudo ticket lets the presenter start immediately. The desktop PolicyKit dialog handles authentication when a ticket is unavailable. [Preparation](../experiments/followup14_video/prepare.py) · [Frozen replay and grading pipeline](../scripts/benchmark_e2e_native.py)

## What to narrate

1. **Attach and launch.** Point out the verified `agent_demo` attachment and the five task IDs and native PIDs. The original B3 scheduler uses CPUs 2 and 4, a 2 ms slice and a response budget of four admissions. Four background workers contend for those CPUs for 10 ms in each 40 ms period.
2. **Explain the workload.** The language-model responses come from local recordings. The five Codex processes, shell commands and patch operations execute on the laptop. The terminal shows representative native model and tool events while they occur.
3. **Read the counters.** Each progress line shows active and exited agents, readiness events, and admissions to the two dispatch queues. `RESPONSE_READY` counts first activations **plus subsequent TCP response refreshes**. `REQUEST_READY` counts first activations from the authenticated post-tool continuation. `normal` and `preferred` count actual enqueue operations while B3 is attached, including those for enrolled contention workers. A task can be enqueued many times. The latest periodic kernel snapshots supply the live counts, and the drained loader counters verify their final partition. [Counter mapping](../experiments/followup14_video/scheduler_feed.py) · [Original enqueue callback](https://github.com/BeenoSun/CSE506-OS-project/blob/9d2bd66b0773977395d56948ef1464b68d4b0d29/src/scx_agent.bpf.c#L740-L753)
4. **Show completion.** A native exit line means that process has finished. Wait for the separate replay and patch verdicts, zero outbound requests, makespan and confirmed detachment. Patch acceptance uses the original benchmark check against the exact patch with a prior official SWE-bench pass. The report contains the controlled performance comparisons. [Patch verifier](../scripts/benchmark_e2e_grade.py) · [Performance results](END_TO_END_RESULTS.md)

The monitor reads appended records through the original journal file descriptors. It matches representative readiness events to a registered agent by PID, birth time, authenticated phase opener and window ID. It verifies its own ordinary fair scheduling class and service-CPU affinity while the scheduler is attached. A separate writer delivers the screened terminal lines so a slow display cannot stall the agents or loader. [Monitor](../experiments/followup14_video/monitor.py) · [Terminal output](../experiments/followup14_video/output.py) · [Linux sched_ext status interfaces](https://docs.kernel.org/scheduler/sched-ext.html)

## Rehearsal on December 10, 2026

The first run finished in **112.21 seconds from command invocation to exit**, leaving 7.79 seconds in the two-minute slot. The authenticated controller took 108.41 seconds through transcript close. The five native agents overlapped for this single B3 demonstration. [Screened result](evidence/followup14/summary.json) · [Independent terminal timing](evidence/followup14/terminal-timing.json)

| Measured phase | Seconds |
|---|---:|
| Launcher and administrator handoff through controller entry | 3.75 |
| Initialization through first native start | 10.78 |
| Five-agent workload, first start through last native exit | 91.33 |
| Replay, patch and monitor verification | 3.56 |
| Receipt gathering, detachment, workspace and process cleanup | 2.73 |
| Other controller work, final output and return to caller | 0.06 |
| **Whole command** | **112.21** |

All five patches were accepted. The verifier matched 61 recorded model requests, 48 shell exits and 8 native patch actions. Outbound requests were zero. The loader recorded 61 first response activations and 9,638 response refreshes, plus 54 request activations. Its 84,558 normal and 23,442 preferred admissions reconciled to **108,000 enqueues**. Of the preferred admissions, 21,057 occurred in response windows and 2,385 in request windows. The scheduler detached and all 20 tracked processes exited, including all five agents and all four contention workers.

A separate reader received all 18 progress updates before the last native exit. The longest gap between successive progress lines was 5.04 seconds, and the complete terminal stream matched the saved transcript byte for byte. These selected lines came from that rehearsal. [Full terminal transcript](evidence/followup14/terminal.txt)

```text
[+  4.99s] B3 attached  agent_demo  partial sched_ext enabled  workload CPUs 2,4  five offline agents
[+ 10.86s] A3 launched  astropy__astropy-6938  PID 1991577
[+ 12.67s] A5 model request initiated
[+ 13.42s] A3 RESPONSE_READY  preference activated  window 4
[+ 15.41s] A3 local shell started
[+ 15.87s] A3 REQUEST_READY  preference activated  window 8
[+ 15.87s] active 5/5  native exits 0/5  RESPONSE_READY 362  REQUEST_READY 1  normal 16571  preferred 648
[+ 56.49s] A3 native process exited  replay and patch checks pending
[+108.41s] A3 native time=45.56s  replay=verified  patch=accepted
[+108.41s] Reconciled kernel totals: RESPONSE_READY 9699  REQUEST_READY 54  normal 84558  preferred 23442.
[+108.41s] Scheduler detached; sched_ext=disabled. All tracked agent, worker and service processes exited.
```

For a new recording, `/var/lib/cse506-followup14/latest.json` identifies the finished session. Its screened `terminal.txt` and `summary.json` are under `/var/lib/cse506-followup14/runs/<session_id>/`.
