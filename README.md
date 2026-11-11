# Agent-aware sched_ext prototype

A small Linux 7.0 eBPF scheduler for the current CSE506 implementation round.
Explicit **synthetic** agent-state events earn a bounded preference in a two-queue
policy. This is a functional prototype, not a demonstrated improvement over EEVDF
or a live LLM integration.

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

## Run and verify

```sh
sudo python3 scripts/run_demo.py --output docs/evidence/my-run
```

Use a fresh output directory for each run. The runner refuses to replace an
existing scheduler. It runs preference-disabled and preference-enabled trials,
each with two synthetic agents and two unrelated CPU workers on one allowed CPU.
Only test workers opt into `SCHED_EXT`; the loader and desktop stay in the fair
class. The runner saves logs, validates callback activity, signals and ordinary
worker progress, then detaches. Its final `result.json` must contain `"ok": true`.

For the progress-report screenshot, run as your desktop user after a passing run:

```sh
python3 scripts/capture_evidence.py docs/evidence/my-run \
  --output docs/evidence/my-run/callback-proof.png
```

This opens and captures an actual GTK/Xwayland window displaying the verified
recorded logs. It requires `python3-gi`, GTK3 and an active desktop session. The
screenshot is a view of recorded evidence, not a live terminal capture.

For manual operation, the loader accepts `--socket PATH --duration SECONDS`
and optional `--no-boost`. Run it with the needed BPF privileges and use
`scripts/workload.py --socket PATH --seconds 6` as the same effective UID.
SIGINT/SIGTERM or the duration limit tears down the BPF link; no maps are pinned.

Read [the implementation walkthrough](docs/IMPLEMENTATION_DETAILS.md) for the
policy, source-level control flow, admission/fairness limits and instrumentation
assumptions. [Progress and evidence](docs/PROGRESS.md) records what was actually
built and run. The [round plan](docs/IMPLEMENTATION_PLAN.md) defines the objectives.
