# Agent-aware sched_ext: real runtime observation and readiness scheduling

A small Linux 7.0 eBPF scheduler for CSE506. Real Codex `PreModelRequest` and
`PostModelRequest` hooks now publish authenticated observation windows for an
unprivileged Codex process. Kernel instrumentation records its actual thread
wakeups, enqueue decisions and next running callbacks. The prior single-task round verified 189
wake/running pairs across 11 threads. These boundaries do not identify which wake
delivers a usable model response, so this path applies no scheduling preference.

The preserved **synthetic producer** publishes `REQUEST_READY` (required tool results
are available) or `RESPONSE_READY` (simulated model output is available) before
releasing a registered agent blocked on a private pipe. The first matching wakeup
can earn one preferred queue admission with a configured 2 ms slice. Coarse `LOCAL` and late `RETURN` signals are
rejected. This provides a verified scheduling mechanism; no real-agent performance
improvement is claimed.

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

With Codex CLI 0.167.1 already installed and authenticated as your normal user:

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
The kernel policy remains observation-only for real agents. See the progress
record for which trials have actually completed.
