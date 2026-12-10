"""Measure only the interval spanning the five gated native agents in Follow-up 13."""
from contextlib import ExitStack
import os
from pathlib import Path
import signal
import time
from uuid import uuid4

from followup09.archive import read_rows
from overhead_taskstats import HookExits

SYSFS = Path("/sys/fs/cgroup")
STATS_SETTING = Path("/proc/sys/kernel/bpf_stats_enabled")


def check(value, message):
    if not value:
        raise ValueError(message)


def membership(pid):
    rows = Path(f"/proc/{pid}/cgroup").read_text().splitlines()
    path, = (r[3:] for r in rows if r.startswith("0::/"))
    return SYSFS / path.lstrip("/")


def cpu_stat(group):
    values = dict(line.split() for line in (group / "cpu.stat").read_text().splitlines())
    return {k: int(values[k]) for k in ("usage_usec", "user_usec", "system_usec")}


def snapshot(arm, sequence):
    import json
    arm.process.send_signal(signal.SIGUSR1)
    deadline = time.monotonic() + 3
    with arm.log.open() as stream:
        while time.monotonic() < deadline and arm.process.poll() is None:
            pos = stream.tell()
            line = stream.readline()
            if line.endswith("\n"):
                if '"overhead_snapshot"' in line:
                    row = json.loads(line)
                    if row["sequence"] == sequence:
                        return row
            else:
                stream.seek(pos)
                time.sleep(.002)
    raise TimeoutError("loader did not acknowledge CPU snapshot")


class Measurement:
    def __init__(self, uid, cpus):
        self.uid, self.cpus = uid, cpus
        self.group = self.listener = None
        self.error = None
        self.resources = ExitStack()

    def __enter__(self):
        self.prior_stats = int(STATS_SETTING.read_text())
        return self

    def begin(self, slots, arm, excluded_pids):
        pids = [s.child.proc.pid for s in slots]
        parents = {membership(pid) for pid in pids}
        check(len(parents) == 1 and len(set(pids)) == 5, "unexpected gated agent cgroups")
        self.group = parents.pop() / ("cse506-fu13-" + uuid4().hex)
        self.group.mkdir(mode=0o755)
        self.resources.callback(self.group.rmdir)
        for pid in pids:
            tasks = Path(f"/proc/{pid}/task")
            check(len(list(tasks.iterdir())) == 1 and not (tasks / str(pid) / "children").read_text().strip(),
                  "agent already forked before cgroup enrollment")
            (self.group / "cgroup.procs").write_text(str(pid))
        check(set(map(int, (self.group / "cgroup.procs").read_text().split())) == set(pids),
              "cgroup membership differs from gated native roster")
        check(all(membership(pid) != self.group for pid in excluded_pids), "service inside agent group")
        try:
            self.listener = self.resources.enter_context(HookExits(self.cpus, self.uid))
        except OSError as exc:
            self.error = f"taskstats errno {exc.errno}"
        self.initial = cpu_stat(self.group)
        self.first = snapshot(arm, 1)

    def end(self, slots, arm):
        last = snapshot(arm, 2)
        final = cpu_stat(self.group)
        check((self.group / "cgroup.events").read_text().splitlines().count("populated 0") == 1,
              "live descendant after last native exit")
        cpu_us = {k: final[k] - v for k, v in self.initial.items()}
        check(min(cpu_us.values()) >= 0 and cpu_us["usage_usec"] > 0
              and abs(cpu_us["usage_usec"] - cpu_us["user_usec"] - cpu_us["system_usec"]) <= 5,
              "agent tree user/system accounting does not reconcile")
        # Drain buffered final task exits before attributing short-lived hooks.
        self.resources.close()
        self.group = None
        hooks = []
        for slot in slots:
            rows = read_rows(slot.active / "hooks.jsonl", self.uid)
            check(rows and all(r["uid"] == self.uid and r["nearest_codex_ancestor"]["pid"] == slot.child.proc.pid
                               and set(r["affinity"]) == set(self.cpus) for r in rows), "invalid hook ownership")
            hooks.extend(rows)
        check(len({r["pid"] for r in hooks}) == len(hooks), "hook PID reuse or duplicate receipt")
        checkpoint = sum(r["hook_cpu_checkpoint_ns"] for r in hooks)
        user_us = system_us = None
        if self.listener:
            try:
                times = [self.listener.usage(r["pid"], r["ppid"]) for r in hooks]
                user_us, system_us = map(sum, zip(*times))
                check((user_us + system_us) * 1000 >= .99 * checkpoint, "exit CPU below hook checkpoints")
            except ValueError as exc:
                self.error = str(exc)
                user_us = system_us = None
        usage_ns = checkpoint if user_us is None else (user_us + system_us) * 1000
        measured = dict(n=len(hooks), method="process_clock_checkpoint" if user_us is None else "taskstats_exit",
                        taskstats_error=self.error, user_us=user_us, system_us=system_us, cpu_ns=usage_ns,
                        checkpoint_ns=checkpoint, validation_tree_ns=sum(r["validation_tree_cpu_ns"] for r in hooks),
                        notify_ns=sum(r["notify_cpu_ns"] for r in hooks))
        return dict(cgroup_before=self.initial, cgroup_after=final, cgroup_delta_us=cpu_us,
                    enrolled=5, empty_at_end=True, excluded_services=True, hooks=measured,
                    wait4_us=[s.child.wait_cpu_us for s in slots], snapshots=[self.first, last],
                    stats_setting_before=self.prior_stats, stats_setting_after=int(STATS_SETTING.read_text()))

    def __exit__(self, *exc):
        self.resources.close()
