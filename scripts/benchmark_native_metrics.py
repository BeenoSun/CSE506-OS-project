"""Actual Linux CPU service in a native Codex session's verified local-action phases.

This v3 estimator sees in-process patch work as well as external shell children.
Live process CPU clocks include all the process's threads. /proc stat cutime and
cstime add only CPU handed up by waited children. A live child is counted as
its own process and drops out when its parent reaps it. Session helpers are
included; isolated relays, other agents, the launcher and grader are outside
the native PID tree. SIGCHLD auto-reap or an escaped orphan can lose CPU.
"""

import errno
import json
import os
from pathlib import Path
import time


METHOD = "native_tree_phase_cpu_v1"
ACCOUNTING = "Linux native process tree CPU across verified local action phases"
TICK_NS = 1_000_000_000 // os.sysconf("SC_CLK_TCK")
MAX_PROCESSES = 4096


def _proc_tree(root):
    """Read each distinct process once; Linux children are indexed by parent TID."""
    records, pending = {}, [root]
    while pending:
        pid = pending.pop()
        if pid in records:
            continue
        base = Path("/proc") / str(pid)
        stat = (base / "stat").read_bytes().rsplit(b") ", 1)[1].split()
        # Offsets after comm begin with state (field 3).
        child_ticks = int(stat[13]) + int(stat[14])
        try:
            # Linux MAKE_PROCESS_CPUCLOCK(pid, CPUCLOCK_SCHED), high-resolution
            # thread-group service including worker threads that already exited.
            own_ns = time.clock_gettime_ns((~pid << 3) | 2)
        except OSError as exc:
            if stat[0] != b"Z":
                # Linux can return EINVAL for a now-dead PID's dynamic clock.
                if exc.errno == errno.EINVAL:
                    raise ProcessLookupError("process exited during CPU sampling") from exc
                raise
            own_ns = (int(stat[11]) + int(stat[12])) * TICK_NS
        records[pid] = (int(stat[19]), child_ticks, own_ns)
        if len(records) > MAX_PROCESSES:
            raise ValueError("native PID tree outside supported size")
        for task in (base / "task").iterdir():
            pending.extend(map(int, (task / "children").read_bytes().split()))
    return records


class UnstableNativeTree(ValueError):
    """The two procfs walks could not agree after bounded retries."""


def unavailable_cli_sample(native_pid):
    """Keep real coordinator identity and receipt time, with no inferred CPU value."""
    fields = (Path("/proc") / str(native_pid) / "stat").read_bytes().rsplit(b") ", 1)[1].split()
    if fields[0] in (b"Z", b"X"):
        raise ProcessLookupError("native coordinator already exited")
    return {"unavailable": "unstable_tree", "sample_ns": time.monotonic_ns(),
            "root_pid": native_pid, "root_start_ticks": int(fields[19])}


def sample_tree(native_pid):
    """Snapshot an existing coordinator without signals, ptrace, or kernel probes."""
    if type(native_pid) is not int or native_pid <= 0:
        raise ValueError("invalid native coordinator PID")
    for _ in range(4):
        try:
            first = _proc_tree(native_pid)
            current = _proc_tree(native_pid)
        except (FileNotFoundError, ProcessLookupError):
            continue
        # A disappearing child could have been partially counted at both or at
        # neither end of a walk. Repeat after membership/lifetime or waited CPU changes.
        if ({p: r[:2] for p, r in first.items()} != {p: r[:2] for p, r in current.items()}):
            continue
        observer = current.get(os.getpid())
        return {"sample_ns": time.monotonic_ns(), "root_pid": native_pid,
                "root_start_ticks": current[native_pid][0], "processes": len(current),
                "quantum_ns": TICK_NS, "cpu_ns": sum(r[1] * TICK_NS + r[2] for r in current.values()),
                "observer_cpu_ns": observer[2] if observer and os.getpid() != native_pid else 0}
    raise UnstableNativeTree("could not obtain stable native CPU tree")


def _stamp(row):
    return row["entry_ns"] if "entry_ns" in row else row["ts_ns"]


def _read_rows(path):
    with path.open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream]


def summarize_native(run_dir, start_ns, end_ns, *, evaluation_cpus=None):
    directory = Path(run_dir)
    try:
        hooks = _read_rows(directory / "hooks.jsonl")
        items = _read_rows(directory / "native-tools.jsonl")
    except (OSError, ValueError, UnicodeError) as exc:
        raise ValueError("native measurement stream unavailable") from exc
    return summarize_rows(hooks, items, start_ns, end_ns, evaluation_cpus=evaluation_cpus)


def _validate_samples(rows, start_ns, end_ns, *, allow_unstable_cli=False):
    identity = None
    for row in rows:
        sample = row.get("native_cpu")
        if not isinstance(sample, dict):
            raise ValueError("missing native CPU sample")
        if "unavailable" in sample:
            if (not allow_unstable_cli or row.get("event") not in ("item.started", "item.completed")
                    or set(sample) != {"unavailable", "root_pid", "root_start_ticks", "sample_ns"}
                    or sample["unavailable"] != "unstable_tree" or identity is None
                    or any(type(sample[k]) is not int for k in ("root_pid", "root_start_ticks", "sample_ns"))
                    or (sample["root_pid"], sample["root_start_ticks"]) != identity[:2]
                    or not start_ns <= row["ts_ns"] <= sample["sample_ns"] <= end_ns):
                raise ValueError("invalid unavailable CLI CPU sample")
            continue
        fields = ("root_pid", "root_start_ticks", "quantum_ns", "processes", "cpu_ns")
        if (any(type(sample.get(k)) is not int for k in fields) or sample["cpu_ns"] < 0
                or any(sample[k] <= 0 for k in fields[:4])):
            raise ValueError("invalid native CPU sample")
        stamp = sample.get("sample_ns", _stamp(row))
        observer = sample.get("observer_cpu_ns", 0)
        if (type(stamp) is not int or not start_ns <= _stamp(row) <= stamp <= end_ns
                or type(observer) is not int or not 0 <= observer <= sample["cpu_ns"]):
            raise ValueError("invalid native sample time or observer service")
        ancestor = row.get("nearest_codex_ancestor")
        if ancestor is not None and (ancestor.get("pid"), ancestor.get("start_ticks")) != (
                sample["root_pid"], sample["root_start_ticks"]):
            raise ValueError("sample does not belong to the native hook's process lifetime")
        current = (sample["root_pid"], sample["root_start_ticks"], sample["quantum_ns"])
        if identity is not None and current != identity:
            raise ValueError("mixed native CPU clock identities")
        identity = current
    if identity is None:
        raise ValueError("empty native CPU trace")
    return identity[2]


def _sample_time(row):
    return row["native_cpu"].get("sample_ns", _stamp(row))


def _window_cpu(opening, closing, hooks, quantum, cpu_count=1):
    # Asynchronous stdout cannot be a definitive end for a missing hook. The
    # synchronous start of the next model or next verified action closes the
    # last action without including time spent waiting on the model.
    begin, end = _sample_time(opening), _sample_time(closing)
    if begin >= end:
        raise ValueError("ambiguous local CPU phase timing")
    if any("cpu_ns" not in row["native_cpu"] for row in (opening, closing)):
        raise ValueError("missing CPU accounting at a required action boundary")
    raw = closing["native_cpu"]["cpu_ns"] - opening["native_cpu"]["cpu_ns"]
    # Kernel cutime and cstime are rounded down independently to user-HZ
    # ticks. Handing a process from a live high-resolution clock to its parent
    # can perturb a short delta. A tree running on N allowed CPUs can use at
    # most N times the elapsed wall time; quantization tolerance stays fixed.
    tolerance = 2 * quantum
    if raw < -tolerance or raw > cpu_count * (end - begin) + tolerance:
        raise ValueError("native CPU change incompatible with the verified CPU capacity")
    overhead = sum(r["native_cpu"].get("observer_cpu_ns", 0) for r in hooks
                   if begin < _sample_time(r) <= end)
    estimate = raw - overhead
    if estimate < -tolerance:
        raise ValueError("measurement overhead exceeds local CPU interval")
    return max(0, estimate), overhead, int(estimate < 0)


def summarize_rows(hooks, items, start_ns, end_ns, *, evaluation_cpus=None):
    """Validate CPU coverage for every real local Codex item and compute C/F."""
    from benchmark_native_actions import execution_spans

    if type(start_ns) is not int or type(end_ns) is not int or not 0 < start_ns < end_ns:
        raise ValueError("invalid native lifetime")
    cpu_count = 1
    if evaluation_cpus is not None:
        if (not isinstance(evaluation_cpus, tuple) or not evaluation_cpus
                or any(type(cpu) is not int or cpu < 0 for cpu in evaluation_cpus)
                or evaluation_cpus != tuple(sorted(set(evaluation_cpus)))
                or not hooks or any(h.get("affinity") != list(evaluation_cpus)
                                    or not all(type(v) is int for v in h["affinity"]) for h in hooks)):
            raise ValueError("native hook affinity differs from the configured evaluation CPU set")
        cpu_count = len(evaluation_cpus)
    quantum = _validate_samples([*hooks, *items], start_ns, end_ns, allow_unstable_cli=evaluation_cpus is not None)
    spans = execution_spans(items, hooks, start_ns, end_ns)
    if not spans:
        raise ValueError("no verified native tool action")
    batches = []
    for span in spans:
        if not batches or batches[-1][0]["after_model"] is not span["after_model"]:
            batches.append([])
        batches[-1].append(span)
    cpu = {"command_execution": 0, "file_change": 0}
    counts = dict.fromkeys(cpu, 0)
    returns = overhead = clamped = 0
    for batch in batches:
        # A direct patch can produce genuine file_change items without *any*
        # Pre/PostToolUse. In that case bracket the first action by the
        # preceding model completion. For multiple tools in one model gap a
        # matched PreToolUse (or actual item.started) partitions their service.
        boundaries = [s["pre_tool"] or (s["after_model"] if i == 0 else s["start"])
                      for i, s in enumerate(batch)]
        end_of_batch = batch[-1]["before_model"]
        boundaries.append(end_of_batch)
        returns += end_of_batch["event"] == "PreModelRequest"
        for index, span in enumerate(batch):
            service, observer, rounded = _window_cpu(boundaries[index], boundaries[index + 1],
                                                     hooks, quantum, cpu_count)
            kind = span["start"]["kind"]
            cpu[kind] += service
            counts[kind] += 1
            overhead += observer
            clamped += rounded
    wall_ns = end_ns - start_ns
    tool_cpu = sum(cpu.values())
    result = {"method": METHOD, "accounting": ACCOUNTING, "tool_cpu_ns": tool_cpu, "wall_ns": wall_ns,
            "tool_calls": len(spans), "measured_actions": len(spans),
            "shell_actions": counts["command_execution"], "patch_actions": counts["file_change"],
            "shell_cpu_ns": cpu["command_execution"], "patch_cpu_ns": cpu["file_change"],
            "hook_cpu_deducted_ns": overhead, "cpu_rounding_clamps": clamped,
            "cpu_resolution_ns": quantum, "llm_to_tool": len(batches), "tool_to_llm": returns,
            "C": tool_cpu / wall_ns, "F": (len(batches) + returns) * 60_000_000_000 / wall_ns}
    if evaluation_cpus is not None:
        result["unavailable_cli_cpu_samples"] = sum("unavailable" in row["native_cpu"] for row in items)
    return result
