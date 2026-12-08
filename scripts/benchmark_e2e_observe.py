"""Common passive Linux monitoring for all three Follow-up 08 scheduling policies.

Only reads procfs and sched_ext status. Run the sampling thread on a service
CPU. /proc/stat and /proc/schedstat cover all activity on the workload CPUs;
sampled task states and enrollment cover only registered trial trees.
"""

from collections import Counter
import os
from pathlib import Path
import threading
import time


PROC = Path("/proc")
SCX = Path("/sys/kernel/sched_ext")
NATIVE_UTILITIES = frozenset((
    "bash", "sh", "dash", "zsh", "rg", "grep", "sed", "awk", "cat", "ls", "find",
    "head", "tail", "git", "make", "ninja", "cc", "gcc", "g++", "clang", "pytest",
    "xargs", "sort", "cut", "wc", "diff", "patch", "perl", "node", "sleep",
))
HOOK_SCRIPTS = (b"restricted_hook.py", b"codex_hook_probe.py", b"benchmark_native_session.py",
                b"benchmark_e2e_hook", b"benchmark_client.py", b"--hook")
INTERVAL = 0.100
CPU_WINDOW_NS = 5_000_000_000


def cpu_snapshot(cpus, proc=PROC):
    stat = {}
    for line in (proc / "stat").read_text().splitlines():
        fields = line.split()
        if fields and fields[0].startswith("cpu") and fields[0][3:].isdigit():
            cpu = int(fields[0][3:])
            if cpu in cpus:
                # Guest and guest_nice are already included in user and nice.
                ticks = list(map(int, fields[1:9]))
                if len(ticks) != 8:
                    raise ValueError("incomplete CPU time counters")
                stat[cpu] = (sum(ticks), sum(ticks[:3]) + sum(ticks[5:7]))
    if set(stat) != set(cpus):
        raise ValueError("missing workload CPU")
    schedules = {}
    version = None
    try:
        for line in (proc / "schedstat").read_text().splitlines():
            fields = line.split()
            if fields[0] == "version":
                version = int(fields[1])
            elif fields[0].startswith("cpu") and fields[0][3:].isdigit() and len(fields) >= 10:
                schedules[int(fields[0][3:])] = tuple(map(int, fields[7:10]))
    except (FileNotFoundError, PermissionError):
        pass
    if version not in (15, 16, 17):
        schedules = {}
    return {"ns": time.monotonic_ns(), "ticks": stat, "sched": schedules, "schedstat_version": version}


def scheduler_state(root=SCX):
    def field(name):
        try:
            return (root / name).read_text().strip()
        except FileNotFoundError:
            return None

    return {name: field(path) for name, path in (("state", "state"), ("enable_seq", "enable_seq"),
                                                  ("switch_all", "switch_all"), ("ops", "root/ops"))}


def scheduler_matches(before, after, policy):
    if before != after or before["enable_seq"] is None:
        return False
    if policy == "B1":
        return before["state"] == "disabled"
    return (before["state"] == "enabled" and before["ops"] == "agent_demo"
            and before["switch_all"] == "0")


def pressure_summary(begin, end, samples, period=INTERVAL):
    wall = end["ns"] - begin["ns"]
    if wall <= 0 or begin["ticks"].keys() != end["ticks"].keys():
        raise ValueError("inconsistent observation interval")
    cpus = sorted(begin["ticks"])
    by_cpu = {}
    total_ticks = total_busy = 0
    host_wait_advanced = any(c in end["sched"] and v[1] < end["sched"][c][1]
                             for c, v in begin["sched"].items())
    complete = (begin["schedstat_version"] == end["schedstat_version"]
                and all(c in begin["sched"] and c in end["sched"] for c in cpus))
    sums = [0, 0, 0]
    for cpu in cpus:
        total, busy = [y - x for x, y in zip(begin["ticks"][cpu], end["ticks"][cpu])]
        if min(total, busy) < 0 or busy > total:
            raise ValueError("nonmonotonic CPU time counters")
        total_ticks += total
        total_busy += busy
        delta = None
        if cpu in begin["sched"] and cpu in end["sched"]:
            delta = [y - x for x, y in zip(begin["sched"][cpu], end["sched"][cpu])]
            complete = complete and min(delta) >= 0
            sums = [a + b for a, b in zip(sums, delta)]
        by_cpu[str(cpu)] = {"total_ticks": total, "busy_ticks": busy,
                            "busy_fraction": busy / total if total else None,
                            "runtime_ns": delta[0] if delta else None,
                            "waiting_ns": delta[1] if delta else None,
                            "timeslices": delta[2] if delta else None}
    # The scheduler statistics sysctl can be zero while these basic kernel
    # counters continue advancing. Do not present unsupported zeros as delay.
    counters_ok = bool(complete and host_wait_advanced and sums[0] and sums[2])
    clip = [(ts, run) for ts, run in samples if begin["ns"] <= ts <= end["ns"]]
    covered = excess = runnable = 0
    for i, (ts, run) in enumerate(clip):
        if run is None:
            continue
        next_ns = clip[i + 1][0] if i + 1 < len(clip) else end["ns"]
        dt = min(next_ns - ts, round(2 * period * 1e9))
        covered += dt
        runnable += dt * run
        excess += dt * max(0, run - len(cpus))
    fallback_ok = covered >= 0.8 * wall
    if not counters_ok:
        for row in by_cpu.values():
            row.update(runtime_ns=None, waiting_ns=None, timeslices=None)
    return {"start_ns": begin["ns"], "end_ns": end["ns"], "elapsed_ns": wall,
            "method": "workload_cpu_proc_stat_and_schedstat", "workload_cpus": cpus,
            "busy_ticks": total_busy, "total_ticks": total_ticks,
            "busy_fraction": total_busy / total_ticks if total_ticks else None,
            "schedstat_version": begin["schedstat_version"], "counters_available": counters_ok,
            "host_wait_counter_advanced": host_wait_advanced, "sample_count": len(clip),
            "waiting_ns": sums[1] if counters_ok else None, "timeslices": sums[2] if counters_ok else None,
            "mean_waiting_per_cpu": sums[1] / (wall * len(cpus)) if counters_ok else None,
            "mean_runqueue_delay_ns": sums[1] / sums[2] if counters_ok else None,
            "sampled_excess_runnable_per_cpu": excess / (covered * len(cpus)) if fallback_ok else None,
            "sampled_runnable_per_cpu": runnable / (covered * len(cpus)) if fallback_ok else None,
            "runnable_sample_coverage": covered / wall, "runnable_fallback_available": fallback_ok, "per_cpu": by_cpu}


def _stat(pid):
    fields = (PROC / str(pid) / "stat").read_bytes().rsplit(b") ", 1)[1].split()
    return fields[0], int(fields[19])


def _executable(pid):
    return os.path.basename(os.readlink(PROC / str(pid) / "exe")).removesuffix(" (deleted)")


def _descendant_role(pid):
    """Only count recognizable external utilities as tool enrollment witnesses."""
    exe = _executable(pid)
    if exe not in NATIVE_UTILITIES and not exe.startswith(("python", "pypy")):
        return "helper"
    with (PROC / str(pid) / "cmdline").open("rb") as stream:
        args = stream.read(8192)
    if any(marker in args for marker in HOOK_SCRIPTS):
        return "helper"
    return "tool"


class TrialObserver:
    def __init__(self, workload_cpus, policy, *, monitor_cpu=None, interval=INTERVAL):
        self.cpus = frozenset(workload_cpus)
        if not self.cpus or policy not in ("B1", "B2", "B3") or not 0.02 <= interval <= 2:
            raise ValueError("invalid trial observer settings")
        if monitor_cpu is None:
            services = sorted(os.sched_getaffinity(0) - self.cpus)
            monitor_cpu = services[0] if services else None
        if monitor_cpu is None or monitor_cpu in self.cpus:
            raise ValueError("observer requires an off-workload CPU")
        self.policy, self.monitor_cpu, self.interval = policy, monitor_cpu, interval
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.roots, self.observations, self.last_check = {}, {}, {}
        self.samples, self.errors = [], []
        self.cpu_checkpoints = None
        self.sampler_cpu_ns = 0
        self.monitor_enrollment = None
        self.report = self.begin = self.end = None

    def _add(self, kind, label, pid, cpus, supervisor):
        expected = frozenset(self.cpus if cpus is None else cpus)
        if not expected or (kind == "service" and expected & self.cpus):
            raise ValueError("invalid participant CPU allocation")
        if kind != "service" and not expected <= self.cpus:
            raise ValueError("participant outside workload CPUs")
        label = str(label)
        if type(pid) is not int or pid <= 0 or not label:
            raise ValueError("invalid participant")
        key = (kind, label)
        start = _stat(pid)[1]
        with self.lock:
            if key in self.roots:
                raise ValueError("participant already registered")
            self.roots[key] = (pid, start, expected, supervisor)

    def add_agent(self, slot, pid, *, supervisor=False, cpus=None):
        self._add("agent", slot, pid, cpus, supervisor)

    def add_worker(self, label, pid, *, cpus=None):
        self._add("worker", label, pid, cpus, False)

    def add_service(self, label, pid, *, cpus=None):
        self._add("service", label, pid, cpus if cpus is not None else (self.monitor_cpu,), False)

    def __enter__(self):
        self.begin_interval()
        self.thread = threading.Thread(target=self._loop, name="e2e-proc-observer", daemon=True)
        self.thread.start()
        return self

    def begin_interval(self):
        if self.end is not None:
            raise RuntimeError("trial observation already ended")
        self.before = scheduler_state()
        self.begin = cpu_snapshot(self.cpus)

    def end_interval(self):
        if self.end is None:
            self.end = cpu_snapshot(self.cpus)
            self.after = scheduler_state()
            self.stop.set()

    def _observe_thread(self, kind, label, role, pid, tid, start, expected, now):
        from benchmark_e2e_policy import verify_task

        key = (kind, label, role, tid, start)
        if now - self.last_check.get(key, -10**12) < 1_000_000_000:
            return
        witness = verify_task(tid, self.policy, expected, service=kind == "service")
        if _stat(tid)[1] != start:
            return
        self.last_check[key] = now
        group = self.observations.setdefault((kind, label, role),
                    {"thread_ids": set(), "process_ids": set(), "checks": 0, "invalid_checks": 0,
                     "policy_counts": Counter(), "examples": [], "mismatches": []})
        group["thread_ids"].add((tid, start))
        group["process_ids"].add(pid)
        group["checks"] += 1
        group["policy_counts"][str(witness["policy"])] += 1
        entry = {"pid": pid, "tid": tid, "start_ticks": start, **witness}
        if not witness["ok"]:
            group["invalid_checks"] += 1
            if len(group["mismatches"]) < 3:
                group["mismatches"].append(entry)
        elif len(group["examples"]) < 2:
            group["examples"].append(entry)

    def _tree(self, kind, label, root, now):
        pid, started, expected, supervisor = root
        try:
            if _stat(pid)[1] != started:
                return 0, 0
        except (FileNotFoundError, ProcessLookupError):
            return 0, 0
        # Track process ancestry, never the entire host's process table.
        pending, seen = [(pid, "supervisor" if supervisor else kind)], set()
        runnable = workload_threads = 0
        while pending:
            leader, role = pending.pop()
            if leader in seen:
                continue
            seen.add(leader)
            try:
                if role == "agent" and _executable(leader) != "codex":
                    # Gated pre-exec launcher. Its future exec shares the PID.
                    role = "launcher"
                tasks = list((PROC / str(leader) / "task").iterdir())
                for task in tasks:
                    try:
                        tid = int(task.name)
                        state, start = _stat(tid)
                        if state == b"Z":
                            continue
                        if role not in ("launcher", "supervisor"):
                            if kind != "service":
                                workload_threads += 1
                                runnable += state == b"R"
                            self._observe_thread(kind, label, role, leader, tid, start, expected, now)
                        if kind == "service":
                            continue
                        for child in map(int, (task / "children").read_bytes().split()):
                            try:
                                if kind == "worker":
                                    child_role = "worker"
                                elif role in ("supervisor", "launcher"):
                                    child_role = "agent" if _executable(child) == "codex" else "launcher"
                                else:
                                    child_role = _descendant_role(child)
                                pending.append((child, child_role))
                            except (FileNotFoundError, ProcessLookupError, PermissionError):
                                continue
                    except (FileNotFoundError, ProcessLookupError):
                        continue
            except (FileNotFoundError, ProcessLookupError):
                continue
        return runnable, workload_threads

    def _loop(self):
        initial = time.thread_time_ns()
        try:
            from benchmark_e2e_policy import verify_task

            os.sched_setaffinity(0, {self.monitor_cpu})
            self.monitor_enrollment = verify_task(threading.get_native_id(), self.policy,
                                                  {self.monitor_cpu}, service=True)
            if not self.monitor_enrollment["ok"]:
                raise RuntimeError("sampling thread class or affinity mismatch")
            generation = None
            while not self.stop.is_set():
                now = time.monotonic_ns()
                if self.begin["ns"] != generation:
                    generation = self.begin["ns"]
                    next_checkpoint = generation + CPU_WINDOW_NS
                    self.observations.clear()
                    self.last_check.clear()
                if self.cpu_checkpoints is not None and now >= next_checkpoint:
                    checkpoint = cpu_snapshot(self.cpus)
                    self.cpu_checkpoints.append(checkpoint)
                    next_checkpoint = checkpoint["ns"] + CPU_WINDOW_NS
                with self.lock:
                    roots = list(self.roots.items())
                counts = [self._tree(kind, label, member, now) for (kind, label), member in roots]
                self.samples.append((now, sum(r for r, _ in counts) if any(n for _, n in counts) else None))
                self.stop.wait(max(0.001, self.interval - (time.monotonic_ns() - now) / 1e9))
        except (OSError, ValueError, RuntimeError, ImportError) as exc:
            self.errors.append(type(exc).__name__)
        finally:
            self.sampler_cpu_ns = time.thread_time_ns() - initial

    def __exit__(self, *_):
        self.end_interval()
        self.thread.join()
        groups, complete = [], True
        for (kind, label), member in self.roots.items():
            observed = {}
            for (family, tag, role), source in self.observations.items():
                if (family, tag) != (kind, label):
                    continue
                observed[role] = {"observed_threads": len(source["thread_ids"]),
                                  "observed_processes": len(source["process_ids"]),
                                  **{k: v for k, v in source.items() if k not in ("thread_ids", "process_ids")}}
                complete &= source["invalid_checks"] == 0
            complete &= kind in observed
            groups.append({"kind": kind, "label": label, "pid": member[0], "start_ticks": member[1],
                           "expected_cpus": sorted(member[2]), "roles": observed})
        any_tools = any("tool" in g["roles"] for g in groups if g["kind"] == "agent")
        scheduler_ok = scheduler_matches(self.before, self.after, self.policy)
        pressure = pressure_summary(self.begin, self.end, self.samples, self.interval)
        if self.cpu_checkpoints is not None:
            bounds = [self.begin, *(p for p in self.cpu_checkpoints if self.begin["ns"] < p["ns"] < self.end["ns"]), self.end]
            pressure["windows"] = [pressure_summary(left, right, self.samples, self.interval)
                                   for left, right in zip(bounds, bounds[1:])]
        self.report = {"policy": self.policy, "monitor_cpu": self.monitor_cpu,
                       "sample_period_ms": self.interval * 1000, "sampler_thread_cpu_ns": self.sampler_cpu_ns,
                       "monitor_enrollment": self.monitor_enrollment, "observer_errors": self.errors, "pressure": pressure,
                       "scheduler": {"before": self.before, "after": self.after, "ok": scheduler_ok},
                       "enrollment": {"groups": groups, "external_tool_observed": any_tools,
                                      "coverage": "Sampled live thread lifetimes; short-lived children may be missed.",
                                      "ok": bool(complete and any_tools)},
                       "ok": bool(scheduler_ok and complete and any_tools and not self.errors
                                  and pressure["busy_fraction"] is not None)}
