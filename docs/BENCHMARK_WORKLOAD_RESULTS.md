# Follow-up 07 — Benchmark workload selection

**Infrastructure checkpoint, December 6, 2026.** The required model completed a streamed request with standard reasoning and medium effort for $0.000070. On Linux, `make test` passed all 689 tests in 6.837 seconds. Two real native Codex clients completed a synthetic tool workflow, and the official Astropy grader distinguished a working repair from an unrelated change. All 30 benchmark candidates still await recording. The coordinator is awaiting Linux administrator authentication for its first native hosted pilot. [API receipt](evidence/followup07-api-preflight.json) · [Native control](evidence/followup07-native-control.json) · [Grader controls](evidence/followup07-grader-control.json)

## Feasibility and cost

| Check | Observation |
| --- | --- |
| Authenticated model lookup | One GET to `/v1/models/gpt-6.2-sol` returned HTTP 200 and the requested model ID. |
| Direct streamed inference | One POST to `/v1/responses` returned HTTP 200 and nine events through completion. The response reported `gpt-6.2-sol`, `standard`, `medium` and the `default` service tier. |
| Direct inference usage | 10 ordinary input tokens and 5 output tokens, including 0 reasoning tokens. Cache reads and writes were both 0. With a 128-token output cap, the observed token charge was $0.000070 at published rates. |
| Anonymous native client | An explicit CLI configuration key for reasoning mode failed before any request. With the supported effort setting, the client sent `reasoning.effort=medium` and omitted the mode. The local endpoint returned the expected HTTP 400. |
| Grading prerequisites | The initial host inventory found six physical-core sibling groups and sched_ext disabled. Registry metadata identified immutable linux/amd64 images for all 30 candidates. |
| Independent grader controls | On Astropy's base commit, the published reference patch passed 1/1 target and 56/56 maintenance tests. A README-only patch passed 0/1 target and 56/56 maintenance tests and was classified unresolved. An empty diff was classified separately. [Control receipts](evidence/followup07-grader-control.json) |
| Native synthetic control | Two fresh Codex 0.169.0 clients each made two local model requests and executed one real shell command. Both request signatures and the shell results matched. External API calls were zero. [Native control](evidence/followup07-native-control.json) |
| Local grading runtime | A user-owned rootless Docker 29.1.3 daemon ran offline checks of the Astropy and pytest images. Both contained their pinned base commits and a working testbed Python. [Host checks](evidence/followup07-host.json) |

The API defines `standard` as its default reasoning mode. The benchmark relay makes it explicit before forwarding requests and pins the standard service tier. The direct check used a short fixed prompt. Its token cost cannot predict the cost of solving a SWE-bench issue. [Reasoning modes](https://developers.openai.com/api/docs/guides/reasoning#reasoning-mode) · [Model prices](https://developers.openai.com/api/docs/models/gpt-6.2-sol) · [Host inventory](evidence/followup07-host.json) · [Pinned grading images](evidence/followup07-grader-pins.json)

## Candidate characterization

The sample contains five instances per repository from the pinned 300-instance SWE-bench Lite test split. The six repositories contain 162 candidate rows. Within each repository, the sampler orders instance IDs by a seeded SHA-256 digest and breaks ties by instance ID. It takes one row per repository per pass. The inventory records each base commit, dataset row, issue-text digest and image name. [Candidate inventory](evidence/followup07-candidates.json) · [Sampler](../scripts/sample_benchmark_candidates.py)

A dash denotes an unmeasured metric. Both metrics use monotonic wall time from immediately before native Codex starts through observed process termination, including hook and meter overhead. Preparation, independent grading and subsequent replay fall outside that interval.

**C** is the user and system CPU time charged to the foreground Bash process and its reaped descendants, divided by agent wall seconds. The meter adopts orphan descendants. Linux can omit CPU for descendants whose parent explicitly requests automatic child reaping. **F** is the number of changes between completed model and tool phases, divided by agent wall minutes. Consecutive actions of the same type add no transition. In a synthetic control, each of two fresh native clients ran one shell command and crossed both phase boundaries. Their tool CPU times were 24.242 and 26.322 ms. [Native control](evidence/followup07-native-control.json) · [Meter and limitations](IMPLEMENTATION_DETAILS.md#follow-up-07--benchmark-characterization)

Rank accepted trajectories by descending C for the five tool-intensive slots. For the five transition-intensive slots, rank remaining trajectories strictly below the accepted cohort's median C by descending F. Break ties lexicographically by instance ID. A failed replay drops that trajectory from consideration while retaining the original cohort median. [Ranking implementation](../scripts/select_benchmark_trajectories.py)

<!-- BEGIN measured benchmark results -->

| Draw | SWE-bench Lite instance | Screening outcome | C | F |
| ---: | --- | --- | ---: | ---: |
| 1 | `astropy__astropy-7746` | Pilot drawn | — | — |
| 2 | `matplotlib__matplotlib-23987` | Pilot drawn | — | — |
| 3 | `pytest-dev__pytest-5221` | Pilot drawn | — | — |
| 4 | `scikit-learn__scikit-learn-14983` | Awaiting pilot validation | — | — |
| 5 | `sphinx-doc__sphinx-7738` | Awaiting pilot validation | — | — |
| 6 | `sympy__sympy-17655` | Awaiting pilot validation | — | — |
| 7 | `astropy__astropy-6938` | Awaiting pilot validation | — | — |
| 8 | `matplotlib__matplotlib-24970` | Awaiting pilot validation | — | — |
| 9 | `pytest-dev__pytest-7220` | Awaiting pilot validation | — | — |
| 10 | `scikit-learn__scikit-learn-13241` | Awaiting pilot validation | — | — |
| 11 | `sphinx-doc__sphinx-8713` | Awaiting pilot validation | — | — |
| 12 | `sympy__sympy-18189` | Awaiting pilot validation | — | — |
| 13 | `astropy__astropy-12907` | Awaiting pilot validation | — | — |
| 14 | `matplotlib__matplotlib-18869` | Awaiting pilot validation | — | — |
| 15 | `pytest-dev__pytest-11148` | Awaiting pilot validation | — | — |
| 16 | `scikit-learn__scikit-learn-13779` | Awaiting pilot validation | — | — |
| 17 | `sphinx-doc__sphinx-8273` | Awaiting pilot validation | — | — |
| 18 | `sympy__sympy-11870` | Awaiting pilot validation | — | — |
| 19 | `astropy__astropy-14365` | Awaiting pilot validation | — | — |
| 20 | `matplotlib__matplotlib-25433` | Awaiting pilot validation | — | — |
| 21 | `pytest-dev__pytest-9359` | Awaiting pilot validation | — | — |
| 22 | `scikit-learn__scikit-learn-15535` | Awaiting pilot validation | — | — |
| 23 | `sphinx-doc__sphinx-8282` | Awaiting pilot validation | — | — |
| 24 | `sympy__sympy-16106` | Awaiting pilot validation | — | — |
| 25 | `astropy__astropy-14995` | Awaiting pilot validation | — | — |
| 26 | `matplotlib__matplotlib-22835` | Awaiting pilot validation | — | — |
| 27 | `pytest-dev__pytest-5692` | Awaiting pilot validation | — | — |
| 28 | `scikit-learn__scikit-learn-10297` | Awaiting pilot validation | — | — |
| 29 | `sphinx-doc__sphinx-11445` | Awaiting pilot validation | — | — |
| 30 | `sympy__sympy-21627` | Awaiting pilot validation | — | — |

### Selection and replay

At this checkpoint there are zero native benchmark recording attempts, independently accepted trajectories, validated replays or selected workloads. All five slots in each category remain open. The C and F distributions and concurrent classifier counts require benchmark execution. The direct inference probe accounts for the round's entire measured cost of $0.000070.

<!-- END measured benchmark results -->

As a separate environment check, the native shell sandbox ran one public Astropy test with Python 3.6.13 and one public pytest test with Python 3.9.20. Both used read-only dependencies from the pinned instance images. The characterization coordinator uses the same host Python profile for all candidates. [Working Python controls](evidence/followup07-working-python.json)

## Reproduction

On the prepared laptop, one authenticated coordinator process runs the remaining round, starting with the three prospective pilots. The paid screening phase requires successful native feasibility and replay validation. This command uses the existing grader installation and a 20-minute native timeout per instance. The installed passwordless offline replay command applies to the earlier intervals fixture. [Coordinator](../scripts/run_benchmark_cohort.py)

```sh
cd /home/sun/Documents/osproject/CSE506-OS-project
sudo /usr/bin/python3 -I scripts/run_benchmark_cohort.py --phase round --workers 3 --timeout 1200 \
  --grader-python /tmp/cse506-f07-grader-venv/bin/python \
  --harness-source /tmp/cse506-followup07-pinned-harness
```

The coordinator publishes its screened snapshot at `/var/lib/cse506-followup07/reports/status.json`. For each verified recording, the inventory contains its SHA-256 and private reference under `/var/lib/cse506-followup07/tasks/<instance_id>/record-relay/tape.json`.

From the repository root, reproduce the public sample and check it against the retained inventory. The sampler verifies the dataset revision before using network data. Its offline alternative accepts `--parquet PATH`, verifies the file's SHA-256 and requires PyArrow.

```sh
python3 scripts/sample_benchmark_candidates.py --count 30 --output /tmp/followup07-candidates.json
cmp docs/evidence/followup07-candidates.json /tmp/followup07-candidates.json
```

To refresh the measured results, give the reporter the coordinator's screened status snapshot. It contains current status, earlier attempts and the round-wide budget. The reporter retains the sampler's draw order and ranks only the current independently accepted trajectories. [Results reporter](../scripts/report_benchmark_workloads.py)

```sh
python3 scripts/report_benchmark_workloads.py /var/lib/cse506-followup07/reports/status.json \
  --update docs/BENCHMARK_WORKLOAD_RESULTS.md
```

On x86-64 Linux with CPython 3.14, install the pinned harness dependencies into a virtual environment. The official harness runs in a separate grading step with the instance image and expected tests pinned to the dataset. [Grader](../scripts/benchmark_grader.py) · [Hashed dependencies](../requirements/followup07-grader-linux-cp314.txt)

```sh
git clone https://github.com/SWE-bench/SWE-bench.git "$harness"
git -C "$harness" checkout 726c5461e2ef52d83cf1ea2107870a8bb3328d57
python3.14 -m venv "$grader_venv"
"$grader_venv/bin/python" -m pip install --only-binary=:all: --require-hashes -r requirements/followup07-grader-linux-cp314.txt
```

On this machine, restart the installed rootless grading daemon as the login user after logging in. The script reuses the daemon if it is already active, verifies rootless operation, and prints its client settings. [Grader launcher](../scripts/start_benchmark_docker.sh)

```sh
eval "$(scripts/start_benchmark_docker.sh)"
```

Prepare the pinned base workspaces as the login user, then start the coordinator with the verified native binary, private credential and rootless grader available on this host. The command below sends billable requests. It checks pilot feasibility before starting the main pool, limits screening to three lanes and bounds native execution to 20 minutes per instance. After grading it attempts offline validation of ranked recordings. [Environment preparation](../scripts/prepare_benchmark_sources.py) · [Coordinator](../scripts/run_benchmark_cohort.py)

```sh
python3 scripts/prepare_benchmark_sources.py --first 1 --last 30
sudo /usr/bin/python3 -I scripts/run_benchmark_cohort.py --phase round --workers 3 --timeout 1200 \
  --grader-python "$grader_venv/bin/python" --harness-source "$harness"
```

On the configured host, the first command below checks model visibility. The second sends one billable request. Both emit screened JSON to standard output. The grader pins record the dataset revision, official harness commit, task base commits and per-platform image digests. [Metadata probe](../scripts/probe_benchmark_model.py) · [Inference probe](../scripts/probe_benchmark_responses.py) · [Grading pins](evidence/followup07-grader-pins.json)

```sh
sudo python3 -I scripts/probe_benchmark_model.py
sudo python3 -I scripts/probe_benchmark_responses.py
```
