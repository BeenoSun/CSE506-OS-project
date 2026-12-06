# Agent-aware sched_ext: real runtime observation and readiness scheduling

A small Linux 7.0 eBPF scheduler for CSE506. Codex hooks publish authenticated
phase boundaries for each registered, unprivileged agent. The kernel uses a
thread's wake path to identify TCP readability during a model request or the
completion of a synchronous post-tool hook. The restricted runner can use
either signal to give the agent preferred service. Earlier observation-only
experiments established which signals were available before enqueue.

The preserved **synthetic producer** publishes `REQUEST_READY` (required tool results
are available) or `RESPONSE_READY` (simulated model output is available) before
releasing a registered agent blocked on a private pipe. The first matching wakeup
can earn one preferred queue admission with a configured 2 ms slice. Coarse `LOCAL` and late `RETURN` signals are
rejected. The synthetic demo independently checks signal publication, queue
admission and dispatch.

## Build

On the dedicated Ubuntu host, in its initial PID/time namespaces:

```sh
sudo apt-get update
sudo apt-get install -y build-essential clang llvm libbpf-dev libelf-dev zlib1g-dev pkg-config
# bpftool must also be installed; it was already available on the target machine.
make preflight
make -j2
make test
```

The build generates `vmlinux.h` from `/sys/kernel/btf/vmlinux`, compiles the BPF
object and skeleton, and links `build/scx_agent`. The target kernel must enable
`CONFIG_SCHED_CLASS_EXT`, `CONFIG_BPF_SYSCALL`, and BTF. The kfunc declarations
target Linux 7.0; sched_ext is not a stable cross-version ABI.

## Follow-up 06 — public Responses API pilot

The API pilot runs native Codex on the public intervals repair. Its recording
relay calls the public OpenAI Responses endpoint with a project API key.
Codex and its local tools use an anonymous home. Three authenticated requests
reached the public API. The recorder stopped before it could save a hosted
tape. An offline control reproduced the repair and both kernel readiness
signals through the same client.

The pilot requests `gpt-5.4-mini` and permits up to 12 paid attempts across
restarts. At standard text rates, reserving the model's full context and
4,096 output tokens for every request bounds the pilot at $3.821184 within
the authorized $10. The driver records actual usage whenever the API returns it.
[Pilot results and reproduction](docs/API_REPLAY_RESULTS.md) ·
[OpenAI model pricing](https://developers.openai.com/api/docs/models/gpt-5.4-mini)

## Follow-up 05 — record and replay hosted Codex

The hosted runner starts a signed-in Codex on the public `intervals` repair.
After an accepted recording it starts an anonymous Codex in a fresh workspace
and serves the recorded responses over loopback. Six hosted attempts produced
no accepted tape. In the latest attempt Codex received 58 frames and ran a
shell command. The recorder then rejected provider moderation metadata
while exporting the first exchange.
[Hosted replay results](docs/HOSTED_REPLAY_RESULTS.md)

For an authorized new acquisition, run from the repository root as the
ordinary account owner. Check `codex login status` first. Complete any required
sign-in or account verification through the Codex CLI. The hosted request
includes the public fixture prompt, native instructions, tool definitions and
local tool output. Linux `sudo` authorizes the scheduler attachment separately.
The final pilot had a limit of 12 outgoing hosted requests and 160 seconds per
task. It used one request. Repeating the recording needs fresh account-owner
authorization. The relay enforces the configured request cap before contacting
the provider.
[Codex authentication](https://developers.openai.com/codex/auth/)

```sh
pilot_private=$(mktemp -d)
sudo python3 scripts/run_hosted_replay.py --output "$pilot_private/original" \
  --uid "$(id -u)" --codex "$(command -v codex)" --cpu 0 --server-cpu 10 \
  --model gpt-6.2-sol --task-timeout 160 --max-requests 12 --private-controls
python3 scripts/verify_hosted_replay.py "$pilot_private/original" --private-controls \
  --output "$pilot_private/aggregate.json"
```

To repeat only the scheduler replay, set `reference` to the directory
containing an accepted original owner-only `batch.json`. Keep it under an
ordinary-user-owned private parent outside the repository. The runner verifies
the reference before executing recorded tool calls and inherits its model,
timeout and request cap. Replay uses a fresh Codex home without a login.

```sh
reference="$pilot_private/original"
replay_private=$(mktemp -d)
sudo python3 scripts/run_hosted_replay.py --reference "$reference" \
  --output "$replay_private/replay" --uid "$(id -u)" \
  --codex "$(command -v codex)" --cpu 0 --server-cpu 10 --private-controls
python3 scripts/verify_hosted_replay.py "$replay_private/replay" \
  --reference "$reference" --private-controls --output "$replay_private/aggregate.json"
```

The `--private-controls` mode withholds the entire recording and replay
archives. Only the verifier's aggregate report is eligible for publication
after review. The owner's permission to keep original moderation JSON on this
machine does not authorize its use as an offline decision. See the results for
the outcome of the independent replay checks.
[Implementation and screening](docs/IMPLEMENTATION_DETAILS.md#follow-up-05--hosted-codex-acquisition)

## Follow-up 04 — replay real Codex coding tasks

Both genuine Qwen3.5-4B recordings passed independent acceptance. Intervals
used four model turns and three local shell calls. Ledger used eleven turns
and ten shell calls.
Each replay restores the public fixture, starts a fresh Codex CLI for each
agent and executes the recorded tool calls locally. A complete batch
includes two single-agent intervals replays and two concurrent intervals/ledger
replays. A fresh replay from accepted tapes needs the built scheduler and
Codex CLI 0.169.0. Each model stream is served locally without an inference
process or model login. [Replay findings and evidence](docs/REPLAY_RESULTS.md)

From the repository root, replay the published batch into a fresh directory.
The CPU numbers below match the evaluation host.

```sh
recorded=docs/evidence/followup04
replayed=/tmp/cse506-new-replay
sudo python3 scripts/run_replay_trials.py --tapes-from "$recorded/tapes" \
  --output "$replayed" --uid "$(id -u)" --codex "$(command -v codex)" \
  --cpu 0 --server-cpu 10 --task-timeout 480
python3 scripts/verify_replay.py "$replayed" --reference "$recorded" \
  --output "$replayed-verification.json"
```

To capture fresh responses with the local model, use the Qwen3.5-4B Q4_K_M
weights and a Linux x64 CPU build of llama.cpp b13024. Keep the executable
and libraries together under the extracted `llama-b13024` directory. The
affinity values below are for the evaluation host. CPU 0 runs the clients and
competing workers, CPU 10 serves the recording and replay endpoints, and CPUs
2, 4, 6 and 8 each use a separate physical core for inference.
[Qwen weights](https://huggingface.co/ggml-org/Qwen3.5-4B-GGUF/blob/main/Qwen3.5-4B-Q4_K_M.gguf) · [llama.cpp release](https://github.com/ggml-org/llama.cpp/releases/tag/b13024)

```sh
server=/path/to/llama-b13024/llama-server
weights=/path/to/Qwen3.5-4B-Q4_K_M.gguf
recorded=/tmp/cse506-new-recording
taskset -c 2,4,6,8 "$server" --model "$weights" --alias qwen3.5-4b-local \
  --host 127.0.0.1 --port 18434 --offline --no-webui --no-ui-mcp-proxy \
  --threads 4 --threads-batch 4 --parallel 1 --ctx-size 16384 --jinja \
  --reasoning off --chat-template-kwargs '{"enable_thinking":false}' \
  --temp 0.7 --top-p 0.8 --top-k 20 --min-p 0 --presence-penalty 1.5 --repeat-penalty 1 --seed 42 &
inference_pid=$!
curl -fsS --retry 60 --retry-all-errors --retry-delay 1 http://127.0.0.1:18434/health
sudo python3 scripts/run_replay_trials.py --output "$recorded" --uid "$(id -u)" \
  --codex "$(command -v codex)" --cpu 0 --server-cpu 10 --task-timeout 480 \
  --model qwen3.5-4b-local --local-model-pid "$inference_pid" \
  --local-upstream http://127.0.0.1:18434/v1/responses
kill "$inference_pid"
python3 scripts/verify_replay.py "$recorded" --output "$recorded-verification.json"
```

If an earlier batch detached after the intervals recording and both solo
replays passed, those three stages can be verified and reused. With the same
scheduler build and a running local model, set `inference_pid` to that
model server's PID and resume into a fresh directory.
The runner uses the earlier workload and server CPUs, then records ledger
and runs the two concurrent replays.

```sh
previous=/path/to/finished-earlier-batch
resumed=/tmp/cse506-new-resumed-batch
sudo python3 scripts/resume_replay_trials.py --from-batch "$previous" \
  --output "$resumed" --uid "$(id -u)" --codex "$(command -v codex)" \
  --local-upstream http://127.0.0.1:18434/v1/responses \
  --local-model-pid "$inference_pid" --task-timeout 480
python3 scripts/resume_replay_trials.py --verify-origins --output "$resumed"
python3 scripts/verify_replay.py "$resumed" --output "$resumed-verification.json"
```

The local-model profile adds `test_replay_contract.py` to both public coding
fixtures. Intervals uses `replay-public-contract-v1`. Ledger uses
`replay-ledger-json-object-v2`, which checks that the CLI emits a JSON
object with sorted keys and integer-cent balances. Each model-generated
repair changed only its implementation file. Neither agent added regression
tests. A supplemental large-amount check found a one-cent error in the
recorded ledger. [Precision check](docs/evidence/followup04-ledger-precision.json)
During local recording the model sees a single required
`cmd` string for `exec_command`. The real Codex client executes the command.
The runner automatically selects `--replay-trace` so long request
windows can retain up to 32,768 wake enqueues. The ordinary trace limit is
2,048 per window. The controller's 120-second observation lease applies in
both cases. Verification reports any time beyond the lease separately.

The authenticated Codex HTTPS backend is an optional recording source. The
local-inference measurements used the anonymous loopback backend. The
implementation notes describe which response fields survive export, what the
timing measures and how to distinguish scripted controls in the evidence.
[Implementation and provenance](docs/IMPLEMENTATION_DETAILS.md) · [Progress](docs/PROGRESS.md)

## Follow-up 03 — scheduling streamed responses and tool continuations

After building, run the restricted two-agent benchmark from the repository
root with your authenticated CLI and a fresh output directory. The refinement
profile compares `off`, the earlier `process` policy and `refined`, then repeats
the modes in reverse order. Each trial pins two coding agents and two competing
workers to one CPU. All six sample both dispatch queues. The batch ends with
the synthetic regression.

```sh
batch=docs/evidence/my-refinement-batch
sudo python3 scripts/run_preference_trials.py --comparison refinement --output "$batch" \
  --uid "$(id -u)" --codex "$(command -v codex)"
python3 scripts/verify_process_preference.py "$batch/trial-3-refined"
python3 scripts/compare_process_preference.py "$batch" --output "$batch/comparison.json"
```

The two Python analysis commands also run offline on a saved batch. Each
qualifying TCP wake resets a shared allowance of four preferred admissions
and refreshes its one-second expiry. A qualifying post-tool helper wake opens
a one-second continuation with no admission cap. The comparison reports queue
waits and the depths of both queues at dispatch, including samples when both
held waiting tasks. [Refinement results](docs/PREFERENCE_REFINEMENT_RESULTS.md) · [Implementation details](docs/IMPLEMENTATION_DETAILS.md) · [Progress](docs/PROGRESS.md)

## Follow-up 02 — compare real-agent scheduling policies

After building, run the final confirmation from the repository root with your
authenticated CLI and a fresh output directory. One block runs three two-agent
trials under CPU contention, followed by a synthetic regression. All three
scheduling modes use the same wake classifier and hook instrumentation.

```sh
batch=docs/evidence/my-policy-confirmation
sudo python3 scripts/run_preference_trials.py --blocks 1 --output "$batch" \
  --uid "$(id -u)" --codex "$(command -v codex)"
python3 scripts/verify_process_preference.py "$batch/trial-3-process"
python3 scripts/compare_process_preference.py "$batch" --output "$batch/comparison.json"
```

The exploratory run used six trials on an earlier build. The confirmation uses
separate, bounded counters for each scheduling transition. Use `--blocks 2`
for the full six-trial order on the current build. [Exploratory build](https://github.com/BeenoSun/CSE506-OS-project/commit/9e529334c20aef4315e7a59ca57acb3cd8392fe5) · [Exploratory comparison](docs/evidence/followup02-comparison.json)

To run one pair, pass `--real-policy off`, `single` or `process` to the
restricted runner shown below. `off` uses the ordinary queue. `single` tests
one preferred admission per eligible signal. `process` allows other threads
of the same registered agent and later enqueues to receive preferred service. The
scheduler requests a 2 ms slice and gives ordinary work the first dispatch
attempt after a preferred dispatch. [Process preference results](docs/PROCESS_PREFERENCE_RESULTS.md) ·
[Implementation details](docs/IMPLEMENTATION_DETAILS.md) · [Progress](docs/PROGRESS.md)

## Follow-up 01 — reproduce real-agent wake timing

The December experiment used Codex CLI 0.169.0. The restricted runner launches
two coding agents as your normal user under CPU contention. `--classify-wakes`
captures kernel wake paths. Before the target thread’s enqueue, it can label TCP
readability during a model request or exit of the authenticated `PostToolUse`
helper during a continuation. A label requires a previously
classified stack ID. Both agents use the ordinary queue throughout the trial.
[Signal timing results](docs/SIGNAL_TIMING_RESULTS.md)

After building, run from the repository root with your authenticated CLI and a
fresh output directory.

```sh
trial=docs/evidence/my-wake-paths
sudo python3 scripts/run_restricted_demo.py --output "$trial" \
  --uid "$(id -u)" --codex "$(command -v codex)" \
  --workloads intervals ledger --classify-wakes
python3 scripts/verify_restricted_demo.py "$trial"
python3 scripts/analyze_signal_timing.py "$trial"
```

For path capture alone, use `--wake-paths` in place of `--classify-wakes`.
The verifier checks workload acceptance, phase integrity, matched wake/run
pairs, worker progress and scheduler cleanup. The timing analysis reports which
kernel paths preceded enqueue, which threads ran, and how often each candidate
occurred before a tool, a model request or a terminal response. Both commands
also accept a saved instrumented trial directory for offline review.

## Earlier single-agent Codex observation

The single-agent round verified 189 wake/running pairs across 11 threads.
It used Codex CLI 0.167.1 authenticated as the normal user.

```sh
sudo python3 scripts/run_real_demo.py --output docs/evidence/my-real-run \
  --uid "$(id -u)" --codex "$(command -v codex)"
python3 scripts/verify_real_demo.py \
  --scheduler docs/evidence/my-real-run/scheduler.jsonl \
  --hooks docs/evidence/my-real-run/hooks.jsonl \
  --tasks docs/evidence/my-real-run/tasks.jsonl
```

The root runner loads BPF and drops privileges for Codex and two competing CPU
workers. It runs one public, bounded coding question in a fresh temporary project,
with a read-only sandbox and reviewed hooks supplied for that invocation only.
It does not change global agent installations or authentication configuration.
The runner uses Codex's one-invocation hook-trust override for these inline hooks;
inspect `codex_command()` before running it. Raw prompts from private work and
model responses are not retained. Use a fresh output directory; the verifier must
report `ok: true`, separately from the runner's task/cleanup result. The current
observer rejects overlapping request windows in one process and caps each window
at 2,048 wake pairs and 120 seconds.

## Synthetic scheduling demonstration

```sh
sudo python3 scripts/run_demo.py --output docs/evidence/my-run
```

Use a fresh output directory for each run. The runner refuses to replace an
existing scheduler. It runs preference-disabled and preference-enabled trials,
each with two synthetic agents and two unrelated CPU workers on one allowed CPU.
Only test workers opt into `SCHED_EXT`; the loader and desktop stay in the fair
class. The runner verifies each target's publication → pipe release → BPF wakeup
enqueue → first running sequence, phase-specific decisions and unrelated-worker
progress, then detaches. Its final `result.json` must contain `"ok": true`. The
procfs blocked-read check currently supports x86_64 and needs host privileges.
The target never contacts the controller or wakes on its acknowledgement; only
the separate producer uses that socket.

For the progress-report screenshot, run as your desktop user after a passing run:

```sh
python3 scripts/capture_evidence.py docs/evidence/my-run \
  --output docs/evidence/my-run/callback-proof.png
```

This opens and captures an actual GTK/Xwayland window displaying the verified
recorded logs. It requires `python3-gi`, GTK3 and an active desktop session. The
screenshot displays recorded evidence and example timing chains. The original
round's screenshot and raw logs remain in `docs/evidence/`.

For manual operation, the loader accepts `--socket PATH --duration SECONDS`
and optional `--no-boost`. Run it with the needed BPF privileges and use
`scripts/workload.py --socket PATH --seconds 6` as the same effective UID. Its
producer registers its direct children; helper PIDs are not silently treated as
the target agent.
SIGINT/SIGTERM or the duration limit tears down the BPF link; no maps are pinned.

Read [the implementation walkthrough](docs/IMPLEMENTATION_DETAILS.md) for the
policy, source-level control flow, admission/fairness limits and instrumentation
assumptions. [Progress and evidence](docs/PROGRESS.md) records what was actually
built and run. The [round plan](docs/IMPLEMENTATION_PLAN.md) defines the objectives.

## Restricted concurrent coding experiments

The November round completed five concurrent pairs (ten accepted coding tasks),
with three complete published-window trials totaling 9,215 wake/running pairs.
It adds disposable Python/C repair tasks, a supported-tool guard,
per-agent model/tool/continuation observation windows, and independent acceptance
tests. Each trial runs two unprivileged Codex agents alongside two CPU workers:

```sh
sudo python3 scripts/run_restricted_demo.py \
  --output docs/evidence/my-restricted-trial --uid "$(id -u)" \
  --codex "$(command -v codex)" --workloads intervals ledger
python3 scripts/verify_restricted_demo.py docs/evidence/my-restricted-trial
```

Repeat in fresh directories with `ledger ringbuffer` and `intervals ringbuffer`
to vary the concurrent mix and exercise each task twice. Native subagents and
web/apps/plugins are disabled; tool commands use the workspace-write sandbox
with network access disabled. A hook rejects overlapping supported tools and
obvious detached shell commands. General shell background prevention is not
fully enforceable through this interface, and model hooks cannot veto overlapping
requests; the verifier checks observed activity and reports the remaining limits.
The November trials observed all real agents in the ordinary queue. See the
progress record for the completed trials.
