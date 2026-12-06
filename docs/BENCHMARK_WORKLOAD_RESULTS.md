# Follow-up 07 — Benchmark workload selection

**The 40-task SWE-bench Lite draw produced the full ten-workload pool, with five tool-intensive and five transition-intensive trajectories across six repositories.** All ten passed fresh native replay and official grading. The first 30 tasks had filled nine slots. Screening the next ten admitted seven additional recordings, raised the median C cutoff from 3.194% to 3.320%, and filled the remaining slot. No tasks from positions 41–50 were needed. [Frozen selection, recording inventory and receipts](evidence/followup07-stable-home-results.json) · [Preselected reserve](evidence/followup07-reserve-candidates.json)

Eight of the original nine remained selected. In the tool-intensive group, pytest 5495 displaced SymPy 17655. The new cutoff made the previously validated scikit-learn 13779 trajectory eligible for the transition-intensive group. Its C was 3.228% and its F was 27.125/min. Across all 40 tasks, 23 recordings passed workflow checks and official grading. Eleven passed fresh replay, eight diverged and four did not reach replay because higher-ranked eligible trajectories filled the slots. The remaining replay-validated recording, SymPy 17655, remains available in the inventory. [30-task selection](https://github.com/BeenoSun/CSE506-OS-project/blob/4f7ef431d4d684b2fa7f9d921bf0280e819f147d/docs/evidence/followup07-stable-home-results.json) · [40-task selection](evidence/followup07-stable-home-results.json)

The tool-intensive group used **3.946%** of agent wall time as local CPU service at the median, versus **2.822%** for the transition-intensive group. The C ranges were disjoint (3.576–5.515% and 2.463–3.228%). Transition rates overlapped. The tool-intensive group had a median F of 28.525 transitions/min (18.431–33.290), versus 24.929 (23.929–27.125) in the transition-intensive group. The rule ranks F within the below-median-C subset, which in this draw had a lower selected median F than the top-CPU group. [Candidate measurements and group distributions](evidence/followup07-stable-home-results.json)

**The ten selected replays reproduced 117 model requests, 93 shell actions, 14 direct native patch actions, 22,279 streamed frames and all ten independently accepted final patches.** Each replay made zero provider requests. Across the ten tapes, per-task p95 absolute inter-frame gap errors ranged from 0.408 to 0.577 ms. Eighty-eight shell outputs had identical complete hashes. The other five matched across the full output outside 21 verified directory display-time fields and one `/proc` link count. None of the ten selected trajectories relies on clipped-output-only verification. [Paired validation and private tape references](evidence/followup07-stable-home-results.json)

**The strongest selected pair, Matplotlib 23987 and scikit-learn 13779, ran concurrently under EEVDF for 40.516 seconds**, including 39.023 seconds of overlap between their stream spans. The passive kernel observer measured 3,822 TCP-readiness and 13 post-tool wakes for Matplotlib, and 1,511 TCP-readiness and 9 post-tool wakes for scikit-learn. During the overlap the respective counts were 1,243 and 8 for Matplotlib, and 1,511 and 9 for scikit-learn. No events were lost. The concurrent proof identifies the recording digest of each of the ten frozen members. [Kernel observation and selected recording digests](evidence/followup07-stable-home-results.json)

The 40 recordings used **476 settled hosted requests for $3.927602**, comprising 6,947,828 input tokens and 128,589 output tokens. Native task wall time ranged from 31.876 to 143.492 seconds, with median 49.536 seconds. The ten reserve tasks added 116 requests for $0.9320902. Across the direct probe, earlier feasibility profiles and the 40-task cohort, known usage cost **$4.4628783**. One interrupted historical request had no terminal usage receipt, giving a conservative cumulative upper bound of **$13.9286383**. [Cohort usage and round ledger](evidence/followup07-stable-home-results.json)

### Screening and replay exclusions

Seventeen of the 40 recordings were excluded before ranking. Thirteen repairs failed one or more target regressions while passing all maintenance tests. Two of those also had incomplete native tool coverage. Three other repairs passed their target regressions but broke maintenance tests. The remaining SymPy suite reached its 600-second limit before producing per-test counts. Independently accepted repairs could also fail replay. For example, pytest 11148 reproduced eleven exchanges before a model-visible tool result still differed at `input[31]`. Its relay stopped before delivering the next response. [Official grades, exclusions and offline replay evidence](evidence/followup07-stable-home-results.json)

### Prior 30-task results

The original draw had 16 independently accepted recordings. The first replay pass validated six. An investigation of directory display times allowed four more to pass a fresh native replay. Nine met the ranking rules, five tool-intensive and four transition-intensive. Their strongest pair, Matplotlib 23987 and pytest 5692, overlapped for 45.030 seconds, and both produced TCP-readiness and post-tool wakes with zero lost events. The admission receipt preserves the nine-workload ranking and the original below-median cutoff. [Original 30-task checkpoint](https://github.com/BeenoSun/CSE506-OS-project/blob/4f7ef431d4d684b2fa7f9d921bf0280e819f147d/docs/evidence/followup07-stable-home-results.json) · [First-pass aggregate](evidence/followup07-initial-validation.json) · [Directory evidence](evidence/followup07-directory-forensics.json)

### Stable-home feasibility pilot

**The stable-home Matplotlib pilot passed full offline replay, opening the 30-candidate screening round.** Both the hosted recording and the fresh native replay passed the target regression and all 43 maintenance tests with the same 3,246-byte patch. The replay reproduced all 14 model exchanges, 12 shell actions, one direct native patch and 4,520 streamed frames. It made zero provider requests. The p95 inter-frame gap error was 0.412 ms. Frame-delivery lateness at p95 was 0.104 ms during recording and 0.583 ms during replay. The recording lasted 84.638 s, with C = 0.055155 and F = 18.431/min. [Paired grades, stream timings and recording digest](evidence/followup07-stable-home-feasibility.json)

Ten shell outputs matched byte for byte. The other two differed only in eleven directory modification-time fields and one link count displayed for the live `/proc` filesystem. The first two offline attempts stopped after four and five completed exchanges, respectively. The third verified those fields against the paired native outputs, matched every request, re-executed the tools and reproduced the final patch. [Replay verification](evidence/followup07-stable-home-feasibility.json) · [Listing comparison](../scripts/benchmark_listing_match.py)

The other two stable-home pilots passed every maintenance test but failed their target regressions (Astropy 0/1, pytest 0/2). Astropy's action coverage was incomplete. Pytest had complete measurements (C = 0.045889, F = 26.060/min). The three pilot recordings used 34 requests at $0.2977135. Before main screening, the cumulative usage receipts across all acquisition profiles totaled $0.8329898. One missing earlier receipt made the conservative upper bound $10.2987498. The full-cohort receipts and cumulative ledger appear below. [Pilot and cohort receipts](evidence/followup07-stable-home-results.json)

### Earlier native-tools acquisition

The first Matplotlib pilot produced a patch that passed the target regression and all 43 maintenance tests. Native Codex executed 10 shell actions and two native patches. Across 75.953 agent seconds, measured local CPU was 5.490 s, giving C = 0.072276 and F = 18.959 transitions/min. The relay recorded 13 completed requests for $0.1136906. Recording verification accepted all 4,014 frames. The first offline replay delivered no frames because the request fingerprint differed in its environment permissions. The original recording has yet to pass practical replay validation. The Astropy repair failed its target regression and its measurement workflow was incomplete. The pytest repair failed both target regressions, passed all 170 maintenance tests and had complete measurements (C = 0.022989, F = 21.674/min). [Native-tools receipts](evidence/followup07-native-tools-results.json)

In the first native-tools Astropy run, eight matched pre/post hook pairs covered seven Bash actions and one patch, while native CLI events accounted for six shell actions and one patch. The remaining Bash action returned an API tool-result envelope reporting failure, but supplied no native CLI action lifecycle or exit code. The run is excluded from C/F ranking. The independent grade remains valid. [Astropy coverage audit](evidence/followup07-native-tools-astropy-coverage.json)

### Earlier feasibility results

**Initial feasibility checkpoint — foreground-shell profiles.** Neither foreground-shell protocol produced a replay-validated workload. Native Codex ran three distinct SWE-bench Lite pilots and retried Matplotlib once with a foreground-shell restriction. The first Matplotlib patch passed the target regression and all 43 maintenance tests. Its tool trace was incomplete. On the revised attempt, five metered tools completed before the local guard denied an unmeasured native patch action. The client terminated and the recorder saved no complete tape. A separate grade of that workspace found an empty diff and started no official tests. All four runs used `gpt-6.2-sol` with medium effort and standard reasoning. The 27 other candidates were never launched. [Original pilots](evidence/followup07-initial-pilots.json) · [Revised pilot](evidence/followup07-foreground-pilot.json) · [Revised workspace grade](evidence/followup07-foreground-v2-matplotlib-grade.json)

**The first four hosted attempts and the direct probe accounted for $0.2565855 in known API cost.** Across those runs there were 73 Responses POST attempts, including the direct probe. The ledger settled 71 of the 72 native reservations. One interrupted request lacked a terminal usage receipt. Its full reservation raises the conservative cumulative upper bound to $9.7223455. Actual billing for that request remains unknown. [Round ledger](evidence/followup07-foreground-pilot.json) · [Probe receipt](evidence/followup07-api-preflight.json)

The first Astropy patch passed all 56 maintenance tests and failed the target regression. The pytest run completed 35 model exchanges, zero observed tools and an empty patch. Its independent grader stopped before test execution. Without a validated pilot, the selection rules yield no frozen pool, and the concurrent classifier demonstration remains unmeasured. [Astropy grade](evidence/followup07-astropy-recorded-workspace-grade.json) · [pytest grade](evidence/followup07-pytest-recorded-workspace-grade.json)

### Stable private home control

Four fresh clients initialized from the pinned Matplotlib checkout outside `/tmp` generated different helper-directory grants and four different literal environment contexts. Their contexts agreed in a diagnostic comparison after substitution of only the verified helper path. Each helper directory had mode 0700, its lock had mode 0600 and the three expected helper aliases were present. The completed original recording’s helper directory had already been cleaned up. [Production-layout drift evidence](evidence/followup07-native-home-drift.json)

A new acquisition protocol gives Codex a private home in a fixed location. Two fresh native control processes using that layout produced identical permission grants and four matching request fingerprints. Both executed direct and intercepted patches and a shell command. The shell was denied network and private-file access. These controls used zero hosted requests. [Stable-home control](evidence/followup07-stable-native-home-control.json)

## Native tool controls

Two fresh native Codex clients each completed a direct patch, a shell-intercepted patch and a Bash action against four local responses. The action results and final files matched, and the sandbox denied private file access and shell loopback networking. A separate practical matching control accepted changes to the run date and the order of independent permissions, and rejected changes to approvals, filesystem policy, tool arguments and tool results. Both controls used zero provider requests. [Native action control](evidence/followup07-native-tools-control.json) · [Request matching control](evidence/followup07-native-tools-practical-match.json)

## Feasibility and cost

| Check | Observation |
| --- | --- |
| Linux build and tests | `make -j3` found the build current. `taskset -c 5,7 make test` passed all 1,047 tests in 9.242 seconds, with zero skips. The host's sched_ext state was disabled. |
| Authenticated model lookup | One GET to `/v1/models/gpt-6.2-sol` returned HTTP 200 and the requested model ID. |
| Direct streamed inference | One POST to `/v1/responses` returned HTTP 200 and nine events through completion. The response reported `gpt-6.2-sol`, `standard`, `medium` and the `default` service tier. |
| Direct inference usage | 10 ordinary input tokens and 5 output tokens, including 0 reasoning tokens. Cache reads and writes were both 0. With a 128-token output cap, the observed token charge was $0.000070 at published rates. |
| Anonymous native client | An explicit CLI configuration key for reasoning mode failed before any request. With the supported effort setting, the client sent `reasoning.effort=medium` and omitted the mode. The local endpoint returned the expected HTTP 400. |
| Grading prerequisites | The initial host inventory found six physical-core sibling groups and sched_ext disabled. Registry metadata identified immutable linux/amd64 images for all 30 candidates. |
| Independent grader controls | On Astropy's base commit, the published reference patch passed 1/1 target and 56/56 maintenance tests. A README-only patch passed 0/1 target and 56/56 maintenance tests and was classified unresolved. An empty diff was classified separately. [Control receipts](evidence/followup07-grader-control.json) |
| Native synthetic control | Two fresh Codex 0.169.0 clients each made two local model requests and executed one real shell command. Both request signatures and the shell results matched. External API calls were zero. [Native control](evidence/followup07-native-control.json) |
| Passive kernel observer control | Two synthetic local EEVDF sessions each produced eight TCP-readiness and eight helper-exit signatures. The observer captured all 77 kernel wake records with zero losses. The two sessions used zero hosted requests. [Kernel control](evidence/followup07-native-tools-observer-control.json) |
| Local grading runtime | A user-owned rootless Docker 29.1.3 daemon ran all three pinned pilot images with networking disabled and read-only roots. Each contained its base commit. Testbed Python was 3.6.13 for Astropy, 3.11.11 for Matplotlib and 3.9.20 for pytest. [Host checks](evidence/followup07-host.json) |
| Restricted working-shell controls | All three pilot workspaces passed a public test using image-derived Python dependencies. Each also completed a guarded native run with two local model responses and one real shell command. One earlier parallel pytest control failed workflow validation and subsequently passed in isolation. [Working-shell checks](evidence/followup07-working-python.json) |

The API defines `standard` as its default reasoning mode. The benchmark relay makes it explicit before forwarding requests and pins the standard service tier. The direct check used a short fixed prompt. Its token cost cannot predict the cost of solving a SWE-bench issue. [Reasoning modes](https://developers.openai.com/api/docs/guides/reasoning#reasoning-mode) · [Model prices](https://developers.openai.com/api/docs/models/gpt-6.2-sol) · [Host inventory](evidence/followup07-host.json) · [Pinned grading images](evidence/followup07-grader-pins.json)

## Candidate characterization

The initial sample contains five instances per repository from the pinned 300-instance SWE-bench Lite test split. The 40-task extension includes seven each from Matplotlib, pytest, scikit-learn and Sphinx, and six each from Astropy and SymPy. The six repositories contain 162 candidate rows. Within each repository, the sampler orders instance IDs by a seeded SHA-256 digest and breaks ties by instance ID. It takes one row per repository per pass. The inventory records each base commit, dataset row, issue-text digest and image name. [Candidate inventory](evidence/followup07-candidates.json) · [Sampler](../scripts/sample_benchmark_candidates.py)

A dash denotes an unmeasured metric. Both metrics use monotonic wall time from immediately before native Codex starts through observed process termination, including hook and meter overhead. Preparation, independent grading and subsequent replay fall outside that interval.

**C** is tool CPU seconds divided by agent wall seconds. The earlier shell-only profiles measured the user and system CPU time charged to the foreground Bash process and its reaped descendants. The meter adopts orphan descendants. Linux can omit CPU for descendants whose parent explicitly requests automatic child reaping. **F** is the number of changes between completed model and tool phases, divided by agent wall minutes. Consecutive actions of the same type add no transition. In a synthetic control, each of two fresh native clients ran one shell command and crossed both phase boundaries. Their tool CPU times were 24.242 and 26.322 ms. [Native control](evidence/followup07-native-control.json) · [Meter and limitations](IMPLEMENTATION_DETAILS.md#follow-up-07--benchmark-characterization)

The updated `native-tools-v3` protocol also covers direct and shell-intercepted native patches. It estimates the CPU used during each local-action phase from the change in the native Codex process tree's CPU service. This includes native dispatch and helper work during those phases. The meter subtracts observed Python hook CPU. The relay and independent grader run outside the measured tree. Reaped children contribute CPU at 10 ms resolution on this host, which limits precision for short actions. Consecutive native actions form one local batch for counting transitions. The two native-tools acquisitions use the same estimator and have separate cohorts. All protocols share the round budget. [Native CPU measurement](../scripts/benchmark_native_metrics.py) · [Historic pilot receipts](evidence/followup07-initial-pilots.json)

Rank accepted trajectories by descending C for the five tool-intensive slots. For the five transition-intensive slots, rank remaining trajectories strictly below the accepted cohort's median C by descending F. Break ties lexicographically by instance ID. A failed replay drops that trajectory from consideration while retaining the original cohort median. [Ranking implementation](../scripts/select_benchmark_trajectories.py)

### Partial measurements on excluded executions

The completed shell actions supply lower bounds for three excluded executions. Each CPU receipt matches a command digest, action ID and native interval. The transition counts require adjacent, closed model and tool phases. In each original Astropy and Matplotlib run, one allowed tool action never closed, leaving its CPU and transitions unknown. The revised Matplotlib run completed five metered tools before the denied patch action. Its seventh model request lacked a completion event. For pytest the trace contains 35 paired model requests and no observed shell hook or CPU receipt. These partial observations do not enter the eligible distributions or ranking. [Original partial measurements](evidence/followup07-initial-partial-metrics.json) · [Revised Matplotlib partial measurements](evidence/followup07-foreground-v2-partial-metrics.json)

| Instance | Closed shell tools | Observed CPU seconds | Agent seconds | Verified transitions, LLM→tool / tool→LLM | C lower bound | F lower bound per minute |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Astropy 7746, original | 6 | 0.280167 | 51.850227 | 6 / 6 | ≥0.0054033 | ≥13.8861 |
| Matplotlib 23987, original | 5 | 0.468152 | 52.073391 | 5 / 5 | ≥0.0089902 | ≥11.5221 |
| pytest 5221, original | 0 | 0 observed | 68.846247 | 0 / 0 observed | — | — |
| Matplotlib 23987, revised | 5 | 0.567028 | 26.887084 | 5 / 5 | ≥0.0210892 | ≥22.3155 |

<!-- BEGIN measured benchmark results -->

### Reserve admission

| Prior draw | Expanded draw | Prior median C | Prior tool-intensive shortfall | Prior transition-intensive shortfall |
| ---: | ---: | ---: | ---: | ---: |
| 30 | 40 | 0.031939 | 0 | 1 |

The current characterization uses `native-tools-v3-stable-home`. The candidate table and distributions use only this profile. Trial receipts below include earlier protocols, and the shared round ledger covers all requests, including the direct probe.

Of 40 sampled instances, 40 have a screening status receipt. Screening outcomes are 23 accepted, 17 rejected, 0 failed, 0 skipped, 0 pending.

| Draw | SWE-bench Lite instance | Screening | Replay | C | F |
| ---: | --- | --- | --- | ---: | ---: |
| 1 | `astropy__astropy-7746` | rejected (`invalid_native_workflow`) | — | — | — |
| 2 | `matplotlib__matplotlib-23987` | accepted | passed | 0.055155 | 18.431 |
| 3 | `pytest-dev__pytest-5221` | rejected (`unresolved`) | — | 0.045889 | 26.060 |
| 4 | `scikit-learn__scikit-learn-14983` | rejected (`unresolved`) | — | 0.022083 | 21.255 |
| 5 | `sphinx-doc__sphinx-7738` | rejected (`invalid_native_workflow`) | — | — | — |
| 6 | `sympy__sympy-17655` | accepted | passed | 0.033535 | 24.291 |
| 7 | `astropy__astropy-6938` | accepted | passed | 0.039461 | 27.444 |
| 8 | `matplotlib__matplotlib-24970` | rejected (`unresolved`) | — | 0.053332 | 26.352 |
| 9 | `pytest-dev__pytest-7220` | rejected (`unresolved`) | — | 0.029171 | 26.539 |
| 10 | `scikit-learn__scikit-learn-13241` | accepted | failed (`replay_relay_failed`) | 0.042766 | 20.146 |
| 11 | `sphinx-doc__sphinx-8713` | accepted | passed | 0.030940 | 24.929 |
| 12 | `sympy__sympy-18189` | accepted | passed | 0.035762 | 33.290 |
| 13 | `astropy__astropy-12907` | accepted | failed (`replay_relay_failed`) | 0.031167 | 26.208 |
| 14 | `matplotlib__matplotlib-18869` | rejected (`unresolved`) | — | 0.055954 | 17.874 |
| 15 | `pytest-dev__pytest-11148` | accepted | failed (`replay_relay_failed`) | 0.025726 | 21.057 |
| 16 | `scikit-learn__scikit-learn-13779` | accepted | passed | 0.032277 | 27.125 |
| 17 | `sphinx-doc__sphinx-8273` | rejected (`unresolved`) | — | 0.036624 | 24.976 |
| 18 | `sympy__sympy-11870` | rejected (`official_test_timeout`) | — | 0.032956 | 15.889 |
| 19 | `astropy__astropy-14365` | rejected (`unresolved`) | — | 0.045985 | 27.253 |
| 20 | `matplotlib__matplotlib-25433` | accepted | failed (`replay_relay_failed`) | 0.059078 | 24.737 |
| 21 | `pytest-dev__pytest-9359` | accepted | passed | 0.028217 | 24.077 |
| 22 | `scikit-learn__scikit-learn-15535` | accepted | passed | 0.024627 | 23.929 |
| 23 | `sphinx-doc__sphinx-8282` | rejected (`unresolved`) | — | 0.019034 | 17.226 |
| 24 | `sympy__sympy-16106` | rejected (`unresolved`) | — | 0.034982 | 23.010 |
| 25 | `astropy__astropy-14995` | accepted | passed | 0.038631 | 31.354 |
| 26 | `matplotlib__matplotlib-22835` | rejected (`unresolved`) | — | 0.042214 | 16.461 |
| 27 | `pytest-dev__pytest-5692` | accepted | passed | 0.026271 | 26.550 |
| 28 | `scikit-learn__scikit-learn-10297` | accepted | failed (`replay_relay_failed`) | 0.031602 | 24.006 |
| 29 | `sphinx-doc__sphinx-11445` | accepted | failed (`replay_relay_failed`) | 0.030789 | 20.165 |
| 30 | `sympy__sympy-21627` | rejected (`unresolved`) | — | 0.038110 | 21.065 |
| 31 | `astropy__astropy-14182` | accepted | failed (`replay_relay_failed`) | 0.036340 | 20.411 |
| 32 | `matplotlib__matplotlib-25332` | accepted | failed (`replay_relay_failed`) | 0.043081 | 21.937 |
| 33 | `pytest-dev__pytest-5227` | accepted | pending | 0.035077 | 27.696 |
| 34 | `scikit-learn__scikit-learn-10949` | rejected (`unresolved`) | — | 0.027487 | 26.968 |
| 35 | `sphinx-doc__sphinx-10325` | accepted | pending | 0.023618 | 21.736 |
| 36 | `sympy__sympy-12171` | rejected (`unresolved`) | — | 0.050429 | 33.501 |
| 37 | `matplotlib__matplotlib-24334` | rejected (`unresolved`) | — | 0.080065 | 26.040 |
| 38 | `pytest-dev__pytest-5495` | accepted | passed | 0.044899 | 28.525 |
| 39 | `scikit-learn__scikit-learn-11281` | accepted | pending | 0.030481 | 20.288 |
| 40 | `sphinx-doc__sphinx-7975` | accepted | pending | 0.033199 | 28.339 |

### Selection and validation

Pool status is **frozen**. 23 recordings meet both the independent grade and workflow requirements. Replay outcomes are 11 passed, 8 failed, 4 pending.
C among accepted recordings ranges from 0.023618 to 0.059078, with median 0.033199.
F among accepted recordings ranges from 18.431 to 33.290, with median 24.291.

| Category | Ranked trajectories | Shortfall against five |
| --- | --- | ---: |
| Tool-intensive | `matplotlib__matplotlib-23987`, `pytest-dev__pytest-5495`, `astropy__astropy-6938`, `astropy__astropy-14995`, `sympy__sympy-18189` | 0 |
| Transition-intensive | `scikit-learn__scikit-learn-13779`, `pytest-dev__pytest-5692`, `sphinx-doc__sphinx-8713`, `pytest-dev__pytest-9359`, `scikit-learn__scikit-learn-15535` | 0 |

| Category | Selected | Median C (% of agent wall time) | C range (%) | Median F (transitions/min) | F range (transitions/min) |
| --- | ---: | ---: | ---: | ---: | ---: |
| Tool-intensive | 5 | 3.946 | 3.576 – 5.515 | 28.525 | 18.431 – 33.290 |
| Transition-intensive | 5 | 2.822 | 2.463 – 3.228 | 24.929 | 23.929 – 27.125 |

The EEVDF observer measured 40.516 s of task overlap and 39.023 s of overlap between stream spans. It reported zero lost events.

| Concurrent instance | TCP-readable wakes | Post-tool wakes | TCP during overlap | Post-tool during overlap | Post-tool opportunities | Observed helper windows | Native patches |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `matplotlib__matplotlib-23987` | 3822 | 13 | 1243 | 8 | 13 | 13 | 1 |
| `scikit-learn__scikit-learn-13779` | 1511 | 9 | 1511 | 9 | 9 | 9 | 1 |

### Native CPU coverage

Every completed local action in these rows had a measured phase. The two CPU columns use the same process-tree estimator. The last column is the resolution of waited-child CPU accounting.

| Instance | Measured shell actions | Measured patch actions | Shell CPU (s) | Patch CPU (s) | Tick (ms) |
| --- | ---: | ---: | ---: | ---: | ---: |
| `matplotlib__matplotlib-23987` | 12 | 1 | 4.396820 | 0.271381 | 10.000 |
| `pytest-dev__pytest-5221` | 9 | 1 | 1.748378 | 0.364694 | 10.000 |
| `scikit-learn__scikit-learn-14983` | 8 | 2 | 0.835033 | 0.411682 | 10.000 |
| `sympy__sympy-17655` | 13 | 2 | 2.076295 | 0.408684 | 10.000 |
| `astropy__astropy-6938` | 8 | 1 | 1.281011 | 0.271875 | 10.000 |
| `matplotlib__matplotlib-24970` | 6 | 1 | 1.424509 | 0.275511 | 10.000 |
| `pytest-dev__pytest-7220` | 10 | 3 | 0.943360 | 0.771323 | 10.000 |
| `scikit-learn__scikit-learn-13241` | 7 | 1 | 1.772977 | 0.264879 | 10.000 |
| `sphinx-doc__sphinx-8713` | 10 | 1 | 1.117548 | 0.520757 | 10.000 |
| `sympy__sympy-18189` | 11 | 3 | 1.368868 | 0.435862 | 10.000 |
| `astropy__astropy-12907` | 6 | 2 | 0.861437 | 0.280204 | 10.000 |
| `matplotlib__matplotlib-18869` | 8 | 1 | 3.006656 | 0.374206 | 10.000 |
| `pytest-dev__pytest-11148` | 15 | 3 | 1.887870 | 0.751114 | 10.000 |
| `scikit-learn__scikit-learn-13779` | 8 | 1 | 1.022150 | 0.263014 | 10.000 |
| `sphinx-doc__sphinx-8273` | 9 | 2 | 1.250273 | 0.685334 | 10.000 |
| `sympy__sympy-11870` | 16 | 3 | 4.197829 | 0.531144 | 10.000 |
| `astropy__astropy-14365` | 7 | 1 | 1.260044 | 0.359804 | 10.000 |
| `matplotlib__matplotlib-25433` | 10 | 1 | 2.891383 | 0.261107 | 10.000 |
| `pytest-dev__pytest-9359` | 8 | 2 | 0.894186 | 0.512121 | 10.000 |
| `scikit-learn__scikit-learn-15535` | 8 | 1 | 0.843527 | 0.267937 | 10.000 |
| `sphinx-doc__sphinx-8282` | 9 | 2 | 0.758566 | 0.699958 | 10.000 |
| `sympy__sympy-16106` | 9 | 1 | 1.544689 | 0.279616 | 10.000 |
| `astropy__astropy-14995` | 10 | 2 | 1.472461 | 0.301772 | 10.000 |
| `matplotlib__matplotlib-22835` | 8 | 1 | 2.500782 | 0.268849 | 10.000 |
| `pytest-dev__pytest-5692` | 9 | 1 | 0.837819 | 0.349577 | 10.000 |
| `scikit-learn__scikit-learn-10297` | 7 | 2 | 1.015920 | 0.405803 | 10.000 |
| `sphinx-doc__sphinx-11445` | 10 | 1 | 1.321602 | 0.693774 | 10.000 |
| `sympy__sympy-21627` | 15 | 2 | 3.286844 | 0.403807 | 10.000 |
| `astropy__astropy-14182` | 12 | 2 | 2.585266 | 0.405817 | 10.000 |
| `matplotlib__matplotlib-25332` | 8 | 1 | 1.861425 | 0.259559 | 10.000 |
| `pytest-dev__pytest-5227` | 9 | 2 | 0.793160 | 0.878589 | 10.000 |
| `scikit-learn__scikit-learn-10949` | 7 | 1 | 0.721614 | 0.256836 | 10.000 |
| `sphinx-doc__sphinx-10325` | 14 | 1 | 1.289616 | 0.666239 | 10.000 |
| `sympy__sympy-12171` | 9 | 3 | 1.640823 | 0.526759 | 10.000 |
| `matplotlib__matplotlib-24334` | 7 | 2 | 2.884303 | 0.436338 | 10.000 |
| `pytest-dev__pytest-5495` | 9 | 1 | 1.520268 | 0.368527 | 10.000 |
| `scikit-learn__scikit-learn-11281` | 7 | 1 | 0.925272 | 0.517095 | 10.000 |
| `sphinx-doc__sphinx-7975` | 9 | 1 | 1.008470 | 0.397334 | 10.000 |

### Recording inventory

The counts come from the independently graded recording. A passed replay matched the model requests, executed actions, shell exit codes, streamed frames and final patch. The private references below are relative to `/var/lib/cse506-followup07/protocols/native-tools-v3-stable-home`.

| Instance | Replay | Independent grades passed | Model requests | Tool calls | Frames | Record / replay p95 frame lateness (ms) | Recording SHA-256 | Private reference |
| --- | --- | ---: | ---: | ---: | ---: | ---: | --- | --- |
| `matplotlib__matplotlib-23987` | passed | 2 | 14 | 13 | 4520 | 0.104 / 0.583 | `f0db3efb1982a5d70cd50ef9db1615c47615d958a9d60f778e148a234a77b25a` | `tasks/matplotlib__matplotlib-23987/record-relay/tape.json` |
| `sympy__sympy-17655` | passed | 2 | 16 | 15 | 2593 | 0.095 / 0.668 | `94fbd2fe813e9eb1f7803f99f49f94bd2e64145879437e4e51f1c16127cdcdeb` | `tasks/sympy__sympy-17655/record-relay/tape.json` |
| `astropy__astropy-6938` | passed | 2 | 10 | 9 | 1966 | 0.098 / 0.578 | `a2117d9eac211ef19c6d9e3774abfc547c151e605609a15fa30086d142edf1d8` | `tasks/astropy__astropy-6938/record-relay/tape.json` |
| `scikit-learn__scikit-learn-13241` | failed | 1 | 9 | 8 | 1974 | — | `b7c4e6027bf5e10d0304ebe0c531aebf805b41707e124de52b3ac821748f0ccf` | — |
| `sphinx-doc__sphinx-8713` | passed | 2 | 12 | 11 | 2340 | 0.096 / 0.609 | `1ea5105e39537d3328d70bc6bb024c925c2ab43f580773a86728eb5a8ce64e31` | `tasks/sphinx-doc__sphinx-8713/record-relay/tape.json` |
| `sympy__sympy-18189` | passed | 2 | 15 | 14 | 2054 | 0.096 / 0.649 | `122d6729804af9499849697743d73d4c76739f6a2d61dfc0e46494599b25540b` | `tasks/sympy__sympy-18189/record-relay/tape.json` |
| `astropy__astropy-12907` | failed | 1 | 9 | 8 | 1637 | — | `b1b5fc973796e366d88e56b61f16a7e45cefec7c9ee93e647bc6eb5192487583` | — |
| `pytest-dev__pytest-11148` | failed | 1 | 19 | 18 | 3806 | — | `b99171dc0a4e31fcdbd77bf36b09556f08de31eb2a90933ec0f0b50def40b6f1` | — |
| `scikit-learn__scikit-learn-13779` | passed | 2 | 10 | 9 | 1867 | 0.094 / 0.584 | `38caafe118314e52a67109e8add73bbe3f96c0a266d74df1e9ce93fc06f8e619` | `tasks/scikit-learn__scikit-learn-13779/record-relay/tape.json` |
| `matplotlib__matplotlib-25433` | failed | 1 | 12 | 11 | 2322 | — | `0983343cca43535d78277735ea45885b249f87679c9a05723ef7c79b9a54d53e` | — |
| `pytest-dev__pytest-9359` | passed | 2 | 11 | 10 | 1870 | 0.093 / 0.669 | `1405d083be17adc586d39733164ead5b6c05e181a2da6bfde53f0ba03e2499cd` | `tasks/pytest-dev__pytest-9359/record-relay/tape.json` |
| `scikit-learn__scikit-learn-15535` | passed | 2 | 10 | 9 | 1942 | 0.099 / 0.570 | `729cc98ba55b5ec2ae3ad80fe3d01b84ec795094ca5761630cd23a1fff40dd50` | `tasks/scikit-learn__scikit-learn-15535/record-relay/tape.json` |
| `astropy__astropy-14995` | passed | 2 | 13 | 12 | 1744 | 0.101 / 0.588 | `7cba9467e26f053f5f0462d37b3ff3c9b806aaa827b694cbb7d52472966d6554` | `tasks/astropy__astropy-14995/record-relay/tape.json` |
| `pytest-dev__pytest-5692` | passed | 2 | 11 | 10 | 2049 | 0.091 / 0.647 | `3e2afcff33de7c86e1ea4aa0cd16e3417e4c7b83a2bba4f014f712ecbd9bcd6c` | `tasks/pytest-dev__pytest-5692/record-relay/tape.json` |
| `scikit-learn__scikit-learn-10297` | failed | 1 | 10 | 9 | 2296 | — | `b284205740f800e8bf165e0bbebb4cb9c09470b7eb310693df9d0ade59418f46` | — |
| `sphinx-doc__sphinx-11445` | failed | 1 | 12 | 11 | 2471 | — | `edd9df3b37fab997939395fd447eecdcba5cbae8facaf410b3a223ac455982c8` | — |
| `astropy__astropy-14182` | failed | 1 | 15 | 14 | 3917 | — | `2d67db109694597a2c78e0dca7152ac46df110cb96fc66f4cb6365289d7fb93d` | — |
| `matplotlib__matplotlib-25332` | failed | 1 | 10 | 9 | 2082 | — | `68a99cfb8816329f93181fe599ba82adab1b8e73f2e0b056b70547d809cb4c42` | — |
| `pytest-dev__pytest-5227` | pending | 1 | 12 | 11 | 2227 | — | `fdcc439186c5dcd013343dc1d728b1d71b4e30d7282a68e3ec6abd98dfce93af` | — |
| `sphinx-doc__sphinx-10325` | pending | 1 | 16 | 15 | 3789 | — | `0b3387caa2b39bd25843b62efa79676b69b66a9e01ddeb4180ba9a9e039a79e2` | — |
| `pytest-dev__pytest-5495` | passed | 2 | 11 | 10 | 1927 | 0.098 / 0.596 | `5cf380d6261e34106a5997d530d46bcf54062183d250dc82a1aab7a2b057542f` | `tasks/pytest-dev__pytest-5495/record-relay/tape.json` |
| `scikit-learn__scikit-learn-11281` | pending | 1 | 9 | 8 | 2655 | — | `8938ee73bd8c809d3080e04ef09abd747b2345aa739fd23460ffcdc6556c687f` | — |
| `sphinx-doc__sphinx-7975` | pending | 1 | 11 | 10 | 1950 | — | `9aecf265e2be670cb3d53dadc05c4c7cb80b9033df5d1b49805ca9965d4a5448` | — |

| Instance | Shell actions | Direct native patches | Intercepted native patches |
| --- | ---: | ---: | ---: |
| `matplotlib__matplotlib-23987` | 12 | 1 | 0 |
| `sympy__sympy-17655` | 13 | 2 | 0 |
| `astropy__astropy-6938` | 8 | 1 | 0 |
| `scikit-learn__scikit-learn-13241` | 7 | 1 | 0 |
| `sphinx-doc__sphinx-8713` | 10 | 1 | 0 |
| `sympy__sympy-18189` | 11 | 3 | 0 |
| `astropy__astropy-12907` | 6 | 2 | 0 |
| `pytest-dev__pytest-11148` | 15 | 3 | 0 |
| `scikit-learn__scikit-learn-13779` | 8 | 1 | 0 |
| `matplotlib__matplotlib-25433` | 10 | 1 | 0 |
| `pytest-dev__pytest-9359` | 8 | 2 | 0 |
| `scikit-learn__scikit-learn-15535` | 8 | 1 | 0 |
| `astropy__astropy-14995` | 10 | 2 | 0 |
| `pytest-dev__pytest-5692` | 9 | 1 | 0 |
| `scikit-learn__scikit-learn-10297` | 7 | 2 | 0 |
| `sphinx-doc__sphinx-11445` | 10 | 1 | 0 |
| `astropy__astropy-14182` | 12 | 2 | 0 |
| `matplotlib__matplotlib-25332` | 8 | 1 | 0 |
| `pytest-dev__pytest-5227` | 9 | 2 | 0 |
| `sphinx-doc__sphinx-10325` | 14 | 1 | 0 |
| `pytest-dev__pytest-5495` | 9 | 1 | 0 |
| `scikit-learn__scikit-learn-11281` | 7 | 1 | 0 |
| `sphinx-doc__sphinx-7975` | 9 | 1 | 0 |

| Instance | Exact shell output digests | Listing actions verified | Changed display-time fields | Actions with verified /proc links | Changed /proc link-count fields |
| --- | ---: | ---: | ---: | ---: | ---: |
| `matplotlib__matplotlib-23987` | 10 | 2 | 11 | 1 | 1 |
| `sympy__sympy-17655` | 11 | 2 | 5 | 0 | 0 |
| `astropy__astropy-6938` | 7 | 1 | 2 | 0 | 0 |
| `sphinx-doc__sphinx-8713` | 10 | 0 | 0 | 0 | 0 |
| `sympy__sympy-18189` | 11 | 0 | 0 | 0 | 0 |
| `scikit-learn__scikit-learn-13779` | 8 | 0 | 0 | 0 | 0 |
| `pytest-dev__pytest-9359` | 7 | 1 | 3 | 0 | 0 |
| `scikit-learn__scikit-learn-15535` | 8 | 0 | 0 | 0 | 0 |
| `astropy__astropy-14995` | 9 | 1 | 5 | 0 | 0 |
| `pytest-dev__pytest-5692` | 9 | 0 | 0 | 0 | 0 |
| `pytest-dev__pytest-5495` | 9 | 0 | 0 | 0 | 0 |

| Instance | Directory actions with full outputs matched outside time fields | Directory actions checked on model-visible output only |
| --- | ---: | ---: |
| `sympy__sympy-17655` | 1 | 1 |
| `astropy__astropy-6938` | 1 | 0 |
| `pytest-dev__pytest-9359` | 1 | 0 |
| `astropy__astropy-14995` | 1 | 0 |
| `pytest-dev__pytest-5495` | 0 | 0 |

The round ledger includes 1 direct probe and 581 native request reservations. Terminal usage receipts cover 580 native reservations. Unsettled reservations total 1. The combined cost at published rates is $4.4628783 to $13.9286383, including the $0.00007 probe once. The upper bound retains the full reservation for each missing receipt.

### Trial receipts

Each row reports one attempt. A replay-only retry can reuse an earlier recording. The round total comes from the shared ledger. Token columns cover only settled recording receipts. A dash marks unavailable data.

| Batch | Instance | Screening | Replay | Agent seconds | Provider POSTs | Settled receipts | Input tokens | Output tokens | Tool calls | Official patch grade |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `foreground-shell-v1` 1 | `astropy__astropy-7746` | rejected (`local_tool_guard_rejected`) | — | 51.850 | 13 | 13 | 157203 | 2041 | 6 | unresolved |
| `foreground-shell-v1` 1 | `matplotlib__matplotlib-23987` | rejected (`local_tool_guard_rejected`) | — | 52.073 | 17 | 17 | 193361 | 2015 | 5 | accepted |
| `foreground-shell-v1` 1 | `pytest-dev__pytest-5221` | rejected (`no_observed_tools`) | — | 68.846 | 35 | 35 | 238946 | 1560 | 0 | empty_patch |
| `foreground-shell-v2` 1 | `matplotlib__matplotlib-23987` | failed (`recording_relay_failed`) | — | 26.887 | 7 | 6 | 54222 | 1384 | 5 | — |
| `native-tools-v3` 1 | `astropy__astropy-7746` | rejected (`invalid_native_workflow`) | — | 48.344 | 9 | 9 | 116886 | 3003 | 7 | unresolved |
| `native-tools-v3` 1 | `matplotlib__matplotlib-23987` | accepted | failed (`replay_relay_failed`) | 75.953 | 13 | 13 | 184981 | 4570 | 12 | accepted |
| `native-tools-v3` 1 | `pytest-dev__pytest-5221` | rejected (`unresolved`) | — | 55.365 | 11 | 11 | 122628 | 2666 | 10 | unresolved |
| Earlier 1 (offline replay) | `matplotlib__matplotlib-23987` | accepted | failed (`replay_relay_failed`) | 12.548 | 0 | — | — | — | 4 | — |
| Earlier 1 (offline replay) | `sympy__sympy-17655` | accepted | failed (`replay_relay_failed`) | 24.742 | 0 | — | — | — | 7 | — |
| Earlier 1 (offline replay) | `astropy__astropy-6938` | accepted | failed (`replay_relay_failed`) | 12.545 | 0 | — | — | — | 5 | — |
| Earlier 1 (offline replay) | `pytest-dev__pytest-11148` | accepted | failed (`replay_relay_failed`) | 23.067 | 0 | — | — | — | 7 | — |
| Earlier 1 (offline replay) | `pytest-dev__pytest-9359` | accepted | failed (`replay_relay_failed`) | 10.333 | 0 | — | — | — | 4 | — |
| Earlier 1 (offline replay) | `astropy__astropy-14995` | accepted | failed (`replay_relay_failed`) | 15.651 | 0 | — | — | — | 5 | — |
| Earlier 1 (offline replay) | `scikit-learn__scikit-learn-10297` | accepted | failed (`replay_relay_failed`) | 5.615 | 0 | — | — | — | 2 | — |
| Earlier 2 (offline replay) | `matplotlib__matplotlib-23987` | accepted | failed (`replay_relay_failed`) | 15.818 | 0 | — | — | — | 5 | — |
| Earlier 2 (offline replay) | `sympy__sympy-17655` | accepted | failed (`replay_relay_failed`) | 30.490 | 0 | — | — | — | 8 | — |
| Current | `astropy__astropy-7746` | rejected (`invalid_native_workflow`) | — | 51.474 | 9 | 9 | 113520 | 3246 | 7 | unresolved |
| Current | `matplotlib__matplotlib-23987` | accepted | passed | 84.638 | 14 | 14 | 216607 | 5473 | 13 | accepted |
| Current | `pytest-dev__pytest-5221` | rejected (`unresolved`) | — | 46.047 | 11 | 11 | 132662 | 2529 | 10 | unresolved |
| Current | `scikit-learn__scikit-learn-14983` | rejected (`unresolved`) | — | 56.457 | 11 | 11 | 132194 | 3195 | 10 | unresolved |
| Current | `sphinx-doc__sphinx-7738` | rejected (`invalid_native_workflow`) | — | 42.716 | 12 | 12 | 165956 | 2004 | 10 | unresolved |
| Current | `sympy__sympy-17655` | accepted | passed | 74.102 | 16 | 16 | 288042 | 4402 | 15 | accepted |
| Current | `astropy__astropy-6938` | accepted | passed | 39.353 | 10 | 10 | 108637 | 2263 | 9 | accepted |
| Current | `matplotlib__matplotlib-24970` | rejected (`unresolved`) | — | 31.876 | 8 | 8 | 84453 | 1839 | 7 | unresolved |
| Current | `pytest-dev__pytest-7220` | rejected (`unresolved`) | — | 58.781 | 14 | 14 | 211957 | 3346 | 13 | unresolved |
| Current | `scikit-learn__scikit-learn-13241` | accepted | failed (`replay_relay_failed`) | 47.652 | 9 | 9 | 108793 | 2682 | 8 | accepted |
| Current | `sphinx-doc__sphinx-8713` | accepted | passed | 52.951 | 12 | 12 | 176628 | 2795 | 11 | accepted |
| Current | `sympy__sympy-18189` | accepted | passed | 50.465 | 15 | 15 | 194704 | 2512 | 14 | accepted |
| Current | `astropy__astropy-12907` | accepted | failed (`replay_relay_failed`) | 36.629 | 9 | 9 | 110733 | 2052 | 8 | accepted |
| Current | `matplotlib__matplotlib-18869` | rejected (`unresolved`) | — | 60.422 | 10 | 10 | 114481 | 3689 | 9 | unresolved |
| Current | `pytest-dev__pytest-11148` | accepted | failed (`replay_relay_failed`) | 102.580 | 19 | 19 | 404722 | 5760 | 18 | accepted |
| Current | `scikit-learn__scikit-learn-13779` | accepted | passed | 39.816 | 10 | 10 | 116245 | 2140 | 9 | accepted |
| Current | `sphinx-doc__sphinx-8273` | rejected (`unresolved`) | — | 52.851 | 12 | 12 | 151857 | 3203 | 11 | unresolved |
| Current | `sympy__sympy-11870` | rejected (`official_test_timeout`) | — | 143.492 | 20 | 20 | 418201 | 7479 | 19 | unresolved (recording suite timed out at 600 s) |
| Current | `astropy__astropy-14365` | rejected (`unresolved`) | — | 35.225 | 9 | 9 | 103046 | 1857 | 8 | unresolved |
| Current | `matplotlib__matplotlib-25433` | accepted | failed (`replay_relay_failed`) | 53.361 | 12 | 12 | 180664 | 2946 | 11 | accepted |
| Current | `pytest-dev__pytest-9359` | accepted | passed | 49.840 | 11 | 11 | 149138 | 2569 | 10 | accepted |
| Current | `scikit-learn__scikit-learn-15535` | accepted | passed | 45.133 | 10 | 10 | 133661 | 2449 | 9 | accepted |
| Current | `sphinx-doc__sphinx-8282` | rejected (`unresolved`) | — | 76.629 | 12 | 12 | 183103 | 5106 | 11 | unresolved |
| Current | `sympy__sympy-16106` | rejected (`unresolved`) | — | 52.150 | 11 | 11 | 150539 | 2946 | 10 | unresolved |
| Current | `astropy__astropy-14995` | accepted | passed | 45.927 | 13 | 13 | 161278 | 2199 | 12 | accepted |
| Current | `matplotlib__matplotlib-22835` | rejected (`unresolved`) | — | 65.610 | 10 | 10 | 122448 | 3889 | 9 | unresolved |
| Current | `pytest-dev__pytest-5692` | accepted | passed | 45.198 | 11 | 11 | 135236 | 2511 | 10 | accepted |
| Current | `scikit-learn__scikit-learn-10297` | accepted | failed (`replay_relay_failed`) | 44.989 | 10 | 10 | 124397 | 2642 | 9 | accepted |
| Current | `sphinx-doc__sphinx-11445` | accepted | failed (`replay_relay_failed`) | 65.458 | 12 | 12 | 183184 | 3547 | 11 | accepted |
| Current | `sympy__sympy-21627` | rejected (`unresolved`) | — | 96.842 | 18 | 18 | 421232 | 5992 | 17 | unresolved |
| Current | `astropy__astropy-14182` | accepted | failed (`replay_relay_failed`) | 82.309 | 15 | 15 | 283375 | 4837 | 14 | accepted |
| Current | `matplotlib__matplotlib-25332` | accepted | failed (`replay_relay_failed`) | 49.233 | 10 | 10 | 142864 | 2762 | 9 | accepted |
| Current | `pytest-dev__pytest-5227` | accepted | pending | 47.659 | 12 | 12 | 150552 | 2498 | 11 | accepted |
| Current | `scikit-learn__scikit-learn-10949` | rejected (`unresolved`) | — | 35.597 | 9 | 9 | 111945 | 2064 | 8 | unresolved |
| Current | `sphinx-doc__sphinx-10325` | accepted | pending | 82.811 | 16 | 16 | 306616 | 5231 | 15 | accepted |
| Current | `sympy__sympy-12171` | rejected (`unresolved`) | — | 42.983 | 13 | 13 | 139808 | 2078 | 12 | unresolved |
| Current | `matplotlib__matplotlib-24334` | rejected (`unresolved`) | — | 41.474 | 10 | 10 | 104420 | 2274 | 9 | unresolved |
| Current | `pytest-dev__pytest-5495` | accepted | passed | 42.068 | 11 | 11 | 142198 | 2295 | 10 | accepted |
| Current | `scikit-learn__scikit-learn-11281` | accepted | pending | 47.320 | 9 | 9 | 121509 | 3009 | 8 | accepted |
| Current | `sphinx-doc__sphinx-7975` | accepted | pending | 42.345 | 11 | 11 | 146223 | 2279 | 10 | accepted |

<!-- END measured benchmark results -->

The revised foreground-shell control used two fresh native processes. Each completed two real shell commands with two CPU receipts and three local model responses. A third client attempted an intercepted patch action. The guard denied it before it opened a meter slot or changed the workspace. All three controls used zero hosted requests. [Foreground-shell control](evidence/followup07-foreground-control.json)

### Diagnostic replay

A fresh native client attempted to replay the original Matplotlib recording offline. Its first request differed at `input[2]`, the only mismatching signature field identified. The relay delivered zero frames and made zero upstream requests. With no replayed stream, frame timing, tool execution and replay acceptance could not be validated. Fresh control traces identify that position as a user-role environment-context item. An offline comparison tested all 120 orderings of five disjoint filesystem grants in a reconstructed environment item. None reproduced the recorded digest. The differing subfield remains undetermined. [Screened replay check](evidence/followup07-foreground-pilot.json) · [Environment comparison](evidence/followup07-environment-comparison.json)

### Earlier foreground-shell blocker

For Astropy and Matplotlib, a permitted shell request invoked the native patch helper. Codex intercepted the action before normal Bash completion, leaving one open meter slot and incomplete tool CPU measurements. The revised prompt specified foreground shell edits, and the revised guard denied intercepted patches before allocating a meter slot. On the hosted retry the model still chose that path. The final request stream ended with a broken pipe after the client was killed. Six revised requests returned receipts, and the seventh is the outstanding reservation. [Astropy audit](evidence/followup07-astropy-native-audit.json) · [Revised receipt](evidence/followup07-foreground-pilot.json)

The updated plan calls for measuring ordinary native patch operations and validating practical request matching with the same model and reasoning settings. In the native-tools profile, the original candidate draw and selection rules apply. Its own pilot receipts determine whether screening can proceed. [Follow-up 07 requirements](IMPLEMENTATION_PLAN.md#follow-up-07--benchmark-workload-selection-and-trace-acquisition-2026-12-06)

## Reproduction

To regenerate the published table offline, use the retained screened snapshot for the native-tools profile. The command reads the JSON and writes the evidence section to standard output.

```sh
python3 scripts/report_benchmark_workloads.py --snapshot docs/evidence/followup07-stable-home-results.json
```

### Run on the prepared laptop

The configured machine runs Ubuntu 26.04.1 on x86-64 with EEVDF, sched_ext disabled, Codex CLI 0.169.0 at `/opt/cse506-offline/bin/codex`, a root-only project API credential and a login-user rootless Docker grader. The native binary's SHA-256 is `b452ca20f838a8855a88a41050ee4a694033fff4ea3ecdad5633e6e0e8d13f2b`. The coordinator needs an administrator handoff to separate native and relay identities, hand off the credential, and attach the passive observer. Native execution and grading run without root. [Host checks](evidence/followup07-host.json) · [Grader preflight](evidence/followup07-native-tools-grader-preflight.json) · [Coordinator](../scripts/run_benchmark_cohort.py)

From the laptop's project login, start or reuse the private Docker daemon. The shell function below uses absolute paths so it works with graphical administrator authentication. The previous Matplotlib recording, its failed replay and the successful stable-home control are prerequisites for `--recapture`. One call starts the bounded recapture and, if pilot validation succeeds, continues screening and selection. The command can incur API charges. [Recapture checks](../scripts/benchmark_recapture.py)

```sh
cd /home/sun/Documents/osproject/CSE506-OS-project
project_dir="$PWD"
grader_dir="$HOME/.cache/cse506-followup07/grader"
eval "$(scripts/start_benchmark_docker.sh)"
benchmark_round() {
  pkexec /usr/bin/python3 -I "$project_dir/scripts/run_benchmark_cohort.py" \
    --phase native-round --uid "$(id -u)" --workers 3 --timeout 1200 \
    --grader-python "$grader_dir/venv/bin/python" --harness-source "$grader_dir/harness" "$@"
}
benchmark_round --recapture matplotlib__matplotlib-23987
```

After a stop, `benchmark_round` in the same shell resumes from the private spool. Once the stable-home recapture receipt exists, the driver selects that cohort automatically. For a local verification failure on an existing tape, `benchmark_round --retry INSTANCE_ID` reruns that candidate's validation offline, then resumes the remaining round, which can include paid screening. [Resume logic](../scripts/run_benchmark_cohort.py)

If the finished draw leaves either category short, `benchmark_round --reserve-through 40` or `benchmark_round --reserve-through 50` admits the next prefix of the preselected reserve. Admission checks the previous frozen ranking and its shortfall, source/image readiness for the new rows, the pinned manifest digests and the unchanged CPU lanes. It archives the previous snapshot, selection and available concurrent proof, then recalculates the median across the expanded cohort. The cost ledger spans the entire round. [50-instance reserve](evidence/followup07-reserve-candidates.json) · [Admission checks](../scripts/benchmark_reserve.py)

The login user can read the screened snapshot at `/var/lib/cse506-followup07/reports/status.json`. Each protocol also retains its own snapshot under `protocols/PROFILE/reports/status.json` relative to the spool. For a successful replay, the inventory links the recording digest to `tasks/INSTANCE_ID/record-relay/tape.json` relative to the applicable protocol directory. The recorder keeps the tape private. This command regenerates the measured section from the live screened export.

```sh
python3 scripts/report_benchmark_workloads.py /var/lib/cse506-followup07/reports/status.json \
  --update docs/BENCHMARK_WORKLOAD_RESULTS.md
```

### Rebuild prerequisites on a fresh host

Use the project login on x86-64 Linux with CPython 3.14 and the native Codex binary identified above. The coordinator expects a rootless Docker socket at `/run/user/UID/cse506-followup07/docker.sock`. The observed environment used cgroup v2, a user systemd session, Ubuntu's `uidmap`, `rootlesskit` and `slirp4netns`, and `bpftrace` for the concurrent kernel observer. The private engine was assembled by downloading the distribution's signed-repository packages `docker.io=29.1.3-0ubuntu4.1`, `containerd=2.2.2-0ubuntu1.2` and `runc=1.4.0-0ubuntu1`, verifying their repository digests and using `dpkg-deb --extract` under `~/.local/share/cse506-followup07/docker/distribution`. The private engine directory has mode 0700. Rootless mappings must cover the largest owner IDs in the pins. The Matplotlib archive required container UID 197609 and GID 197121 on this host. [Host setup evidence](evidence/followup07-host.json) · [Daemon launcher](../scripts/start_benchmark_docker.sh)

Create the durable harness and virtual environment under the login's cache. The grader checks the harness commit and pulls linux/amd64 images by digest. The preflight confirmed all 74 locked dependency versions, the three cached pilot images, and the official test expectations for all 30 candidates. [Hashed Python dependencies](../requirements/followup07-grader-linux-cp314.txt) · [Initial grading pins](evidence/followup07-grader-pins.json) · [Reserve grading pins](evidence/followup07-reserve-grader-pins.json)

```sh
grader_dir="$HOME/.cache/cse506-followup07/grader"
install -d -m 700 "$grader_dir"
git clone https://github.com/SWE-bench/SWE-bench.git "$grader_dir/harness"
git -C "$grader_dir/harness" checkout 726c5461e2ef52d83cf1ea2107870a8bb3328d57
python3.14 -m venv "$grader_dir/venv"
"$grader_dir/venv/bin/python" -m pip install --only-binary=:all: --require-hashes \
  -r requirements/followup07-grader-linux-cp314.txt
python3 scripts/prepare_benchmark_sources.py --first 1 --last 30
python3 scripts/prepare_benchmark_sources.py --reserve-through 40 --first 31 --last 40
```

Reproduce the public sample from the pinned dataset and compare it with the published inventory. The sampler's offline alternative accepts `--parquet PATH`, verifies its SHA-256 and requires PyArrow. On a fresh host, configure the root-only project key once with `sudo /usr/bin/python3 -I scripts/configure_api_key.py`; the launcher then hands it only to the recording relay. Start the initial cohort with `benchmark_round` as defined above. [Source preparation](../scripts/prepare_benchmark_sources.py) · [Credential setup](../scripts/configure_api_key.py)

```sh
python3 scripts/sample_benchmark_candidates.py --count 30 --output /tmp/followup07-candidates.json
cmp docs/evidence/followup07-candidates.json /tmp/followup07-candidates.json
python3 scripts/sample_benchmark_candidates.py --count 50 --output /tmp/followup07-reserve-candidates.json
cmp docs/evidence/followup07-reserve-candidates.json /tmp/followup07-reserve-candidates.json
```
