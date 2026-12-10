# Workflow-aware scheduling for coding agents on Linux

A coding agent can be runnable again as soon as a model response arrives or a local tool finishes. Under CPU contention, the time it spends waiting to run can delay its next action. This CSE506 project uses Linux `sched_ext` to give those wakeups a short scheduling preference. The report compares Linux EEVDF (B1), the custom scheduler with preference off (B2), and the same scheduler with preference on (B3). [End-to-end results and figures](docs/figures/end-to-end/README.md)

## The evaluated scheduler

Start with **B3 at commit `9d2bd66`**, the original implementation used for the end-to-end evaluation and video demo. The userspace loader authenticates agent lifecycle notifications. Within an open phase, the kernel recognizes a learned wake path for a model socket becoming readable (`RESPONSE_READY`) or an authenticated post-tool helper exiting (`REQUEST_READY`). Eligible enqueues enter a preferred dispatch queue. Each qualifying response wake refreshes four admissions, a tool continuation opens a one-second preference window, and the scheduler requests 2 ms slices. The normal queue gets the first dispatch opportunity after a preferred dispatch. [Evaluated BPF callbacks](https://github.com/BeenoSun/CSE506-OS-project/blob/9d2bd66b0773977395d56948ef1464b68d4b0d29/src/scx_agent.bpf.c) · [Evaluated loader and controller](https://github.com/BeenoSun/CSE506-OS-project/tree/9d2bd66b0773977395d56948ef1464b68d4b0d29/src) · [Implementation walkthrough](docs/IMPLEMENTATION_DETAILS.md)

| Where to look | What it contains |
|---|---|
| [src/](src) | BPF scheduler, userspace loader, control protocol and later measurement patches. |
| [scripts/](scripts) | Synthetic workload, Codex lifecycle hooks, native replay, patch verification and results analysis. The [policy builder](scripts/benchmark_e2e_policy.py) pins the original B3 sources and build digests. |
| [tests/](tests) | Unprivileged Linux tests for the scheduler contracts, replay and analysis. |
| [experiments/](experiments) | Five-agent video launcher and the separate Follow-up 13 variant used for isolated overhead accounting. |
| [docs/evidence/](docs/evidence) and [docs/figures/](docs/figures) | Recorded evidence, aggregate data, paper figures and their rendering instructions. |

## Build and test

The measurement host ran Ubuntu 26.04.1 LTS on x86-64, kernel `7.0.0-43-generic`, with Clang 21.1.8, GCC 15.2.0, bpftool 7.7.0, libbpf 1.6.3 and Python 3.14.4. The BPF callbacks target the Linux 7.0 sched_ext interfaces. The build reads kernel type information from `/sys/kernel/btf/vmlinux`. The host enabled `CONFIG_SCHED_CLASS_EXT`, `CONFIG_BPF_SYSCALL`, `CONFIG_BPF_JIT` and `CONFIG_DEBUG_INFO_BTF`. Run host checks and tests as an ordinary user from the repository root. [Build rules](Makefile) · [Host preflight](scripts/preflight.py)

```sh
sudo apt-get install -y build-essential clang llvm bpftool libbpf-dev libelf-dev zlib1g-dev pkg-config git python3 python3-venv
make preflight
make -j2
```

The current tree builds `build/scx_agent`, used by the synthetic smoke test. Tests use local loopback sockets. The full 1,432-test suite, including figure rendering, passed on a fresh checkout with the following Python dependencies.

```sh
test_env=$(mktemp -d)
python3 -m venv "$test_env"
. "$test_env/bin/activate"
python3 -m pip install 'matplotlib==3.11.2' 'numpy==2.5.5'
make test
```

To build the **original B3 source** in its own directory, use a checkout with the original Git history. These commands produce `$b3_dir/build/scx_agent`.

```sh
b3_dir=$(mktemp -d)
git archive 9d2bd66b0773977395d56948ef1464b68d4b0d29 Makefile src | tar -x -C "$b3_dir"
make -C "$b3_dir" -j2
```

For measurement, `python3 scripts/benchmark_e2e_policy.py --build-frozen` also checks each source against the recorded manifest, builds in the measurement cache and checks the executable's SHA-256. A different checkout path, compiler or kernel BTF can change that digest. The prepared-laptop demo uses its own preparation command below. [Original source manifest](docs/evidence/followup03/trial-3-refined/source-sha256.json)

## Run the demonstrations

**Synthetic smoke test.** A compatible Linux host can run both preference-disabled and preference-enabled trials using generated agents and CPU workers. It needs host BPF privileges, the initial PID and time namespaces, and an available sched_ext attachment. No Codex installation, recordings or account is needed. The runner uses a fresh output directory, verifies kernel admissions and dispatches, and detaches. A passing `result.json` contains `"ok": true`. [Smoke-test runner](scripts/run_demo.py) · [Independent verifier](scripts/verify_demo.py)

```sh
smoke_dir=$(mktemp -d)
sudo python3 scripts/run_demo.py --output "$smoke_dir/run"
cat "$smoke_dir/run/result.json"
```

**Five-agent offline replay.** On the prepared measurement laptop, run the following as the ordinary project user. Preparation checks the CPU layout, the frozen Codex CLI 0.169.0 executable and the B3 digest. Five native agents then execute local tools on CPUs 2 and 4 while recorded model responses arrive over loopback. The live monitor shows readiness and queue admissions, followed by per-agent patch checks and scheduler detachment. [Presenter guide and rehearsal](docs/VIDEO_DEMO.md) · [Screened terminal transcript](docs/evidence/followup14/terminal.txt)

```sh
./experiments/followup14_video/demo --prepare
sudo -v
./experiments/followup14_video/demo
```

The repository contains the scheduler, runners, workload-selection manifest, public fixture examples, aggregate measurements and plotting data. The five-agent SWE-bench replay also needs five private response tapes, local source caches at the recorded revisions, prior accepted patches and grading receipts. The frozen client is supplied separately. A new installation can build the scheduler, run the synthetic smoke test and redraw figures from the checked-in data. Acquiring and grading new task recordings is a separate workflow. [Workload selection and acquisition](docs/BENCHMARK_WORKLOAD_RESULTS.md) · [Results and reproduction](docs/END_TO_END_RESULTS.md) · [Release-readiness audit](docs/RELEASE_READINESS.md)

## Experiment results and reproduction

- **Application performance.** Fixed-trajectory replays and fresh live-model trials compare the three scheduling policies. [Replay evaluation](docs/END_TO_END_RESULTS.md) · [Live evaluation](docs/LIVE_EVALUATION_RESULTS.md) · [Paper figures and data](docs/figures/end-to-end/README.md)
- **Scheduler behavior.** The queue and latency results explain what happens at a wakeup. The ablations vary phase preference, response budget and time slice. [Scheduling effectiveness](docs/SCHEDULING_EFFECTIVENESS_RESULTS.md) · [Design sensitivity](docs/DESIGN_SENSITIVITY_RESULTS.md)
- **CPU cost.** Separate measurements cover in-kernel work and userspace lifecycle support. The isolated variant is used for the overhead breakdown. [Overhead results and figure](docs/OVERHEAD_RESULTS.md)

<a id="follow-up-05--record-and-replay-hosted-codex"></a>

The historical guide retains the earlier synthetic, local-model and real-agent recipes, including the hosted recording commands. [Historical experiment guide](docs/HISTORICAL_EXPERIMENTS.md) · [Hosted recording and replay](docs/HISTORICAL_EXPERIMENTS.md#follow-up-05--record-and-replay-hosted-codex) · [Progress log](docs/PROGRESS.md)

The project’s scheduler source is licensed under GPL version 2. The figure font permissions and upstream scheduler attribution accompany the release. [Project license](LICENSE) · [Third-party notices](docs/THIRD_PARTY_NOTICES.md)
