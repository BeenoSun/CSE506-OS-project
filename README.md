# Agent-aware sched_ext: readiness signals before wakeup

A small Linux 7.0 eBPF scheduler for the CSE506 signal-refinement round.
A separate **synthetic producer** publishes `REQUEST_READY` (required tool results
are available) or `RESPONSE_READY` (simulated model output is available) before
releasing a registered agent blocked on a private pipe. The first matching wakeup
can earn one preferred 2 ms slice. Coarse `LOCAL` and late `RETURN` signals are
rejected. This is a timing demonstration, not a live LLM integration or evidence
of improved coding-agent performance.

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
