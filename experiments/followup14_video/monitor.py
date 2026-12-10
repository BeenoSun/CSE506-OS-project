"""Read the original B3 journals on a service-CPU thread and emit screened progress."""
import json
import os
from pathlib import Path
import queue
import select
import stat
import threading
import time


SERVICE_CPUS = (0, 6, 8, 10)
ROSTER = frozenset(("matplotlib__matplotlib-23987", "pytest-dev__pytest-5692",
                    "astropy__astropy-6938", "pytest-dev__pytest-9359", "sympy__sympy-18189"))
# The original loader starts each line with its fixed type field. Skip high-volume
# wake/enqueue timing records before parsing; the monitor never needs their payload.
SCHEDULER_PREFIXES = tuple(b'{"type":"' + k + b'"' for k in
                           (b"attached", b"runtime_marker", b"policy_marker", b"policy_event",
                            b"stats", b"detached", b"policy_accounting", b"wake_classifier_summary"))
POLL_SECONDS = .15
BEAT_NS = 5_000_000_000


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


class JsonlTail:
    """Bounded incremental reader; retain the authorized inode when its directory is renamed."""

    def __init__(self, path, owner, *, prefixes=(), max_line=1 << 20):
        self.path, self.owner = Path(path), owner
        require(self.path.is_absolute() and ".." not in self.path.parts, "invalid journal path")
        self.prefixes, self.max_line = tuple(prefixes), max_line
        self.fd, self.offset, self.pending = None, 0, b""

    def _open(self):
        directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        try:
            directory = os.open("/", directory_flags)
            try:
                for name in self.path.parent.parts[1:]:
                    child = os.open(name, directory_flags, dir_fd=directory)
                    os.close(directory)
                    directory = child
                info = os.fstat(directory)
                require(info.st_uid == self.owner and not info.st_mode & 0o077, "unsafe journal directory")
                fd = os.open(self.path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                             dir_fd=directory)
            finally:
                os.close(directory)
        except FileNotFoundError:
            return
        info = os.fstat(fd)
        if not (stat.S_ISREG(info.st_mode) and info.st_uid == self.owner and info.st_nlink == 1
                and not info.st_mode & 0o077):
            os.close(fd)
            raise ValueError("unsafe journal file")
        self.fd = fd

    def read(self, byte_budget=2 << 20):
        """Yield only complete appended JSON objects; a split line carries into the next read."""
        if self.fd is None:
            self._open()
        if self.fd is None:
            return
        require(os.fstat(self.fd).st_size >= self.offset, "journal truncated")
        while byte_budget > 0:
            data = os.read(self.fd, min(64 << 10, byte_budget))
            if not data:
                break
            self.offset += len(data)
            byte_budget -= len(data)
            *lines, self.pending = (self.pending + data).split(b"\n")
            require(len(self.pending) <= self.max_line, "oversize journal line")
            for line in lines:
                require(len(line) <= self.max_line, "oversize journal line")
                if self.prefixes and not line.startswith(self.prefixes):
                    continue
                try:
                    row = json.loads(line)
                except (UnicodeError, ValueError, RecursionError):
                    raise ValueError("invalid journal record") from None
                require(type(row) is dict, "invalid journal record")
                yield row

    def finish(self):
        """Call once the producer is closed and the caller has drained complete records."""
        require(self.fd is not None and self.offset == os.fstat(self.fd).st_size and not self.pending,
                "missing or incomplete final journal")

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


def workflow_event(source, row, agent_pid, uid, *, birth=None):
    """Project a verified, current-agent journal envelope to one fixed public label."""
    if source == "hooks":
        ancestor = row.get("nearest_codex_ancestor") or {}
        guard = row.get("guard") or {}
        require(row.get("type") == "codex_hook" and row.get("valid_json") is True
                and row.get("synthetic") is False and row.get("uid") == row.get("euid") == uid
                and ancestor.get("pid") == agent_pid and ancestor.get("exe") == "codex"
                and ancestor.get("uid") == uid and type(ancestor.get("start_ticks")) is int
                and ancestor["start_ticks"] > 0 and (birth is None or birth == ancestor["start_ticks"]),
                "native hook identity mismatch")
        require(guard.get("violations") == [] and guard.get("decision") != "deny", "native hook rejected")
        return "model request initiated" if row.get("event") == "PreModelRequest" else None
    require(source == "tools", "unknown workflow source")
    identity = row.get("native_cpu") or {}
    require(identity.get("root_pid") == agent_pid and type(identity.get("root_start_ticks")) is int
            and identity["root_start_ticks"] > 0 and (birth is None or birth == identity["root_start_ticks"]),
            "native tool identity mismatch")
    kind, event = row.get("kind"), row.get("event")
    require(kind in ("command_execution", "file_change") and event in ("item.started", "item.completed"),
            "unknown native tool record")
    tool = "shell" if kind == "command_execution" else "patch"
    if event == "item.started":
        return "local " + tool + " started"
    label = "local " + tool + " completed"
    if row.get("status") == "failed":
        return label + " (reported failure)"
    if tool == "shell" and type(row.get("exit_code")) is int and row["exit_code"] != 0:
        return label + " (nonzero exit)"
    return label


class LiveMonitor:
    def __init__(self, trial_dir, roster, active_dirs, uid, service_cpus, emit, *, start_ns=None):
        from scheduler_feed import SchedulerFeed

        require(frozenset(roster) == ROSTER and len(roster) == 5 and set(active_dirs) == ROSTER
                and tuple(sorted(service_cpus)) == SERVICE_CPUS, "unexpected demo configuration")
        self.roster, self.uid, self.emit = tuple(roster), uid, emit
        self.start_ns = time.monotonic_ns() if start_ns is None else start_ns
        self.labels = {task: f"A{n}" for n, task in enumerate(roster, 1)}
        self.feed = SchedulerFeed()
        self.loader = JsonlTail(Path(trial_dir) / "scheduler.jsonl", 0, prefixes=SCHEDULER_PREFIXES)
        self.tools = {task: {name: JsonlTail(Path(path) / filename, uid)
                             for name, filename in (("hooks", "hooks.jsonl"), ("tools", "native-tools.jsonl"))}
                      for task, path in active_dirs.items()}
        self.registrations = queue.SimpleQueue()
        self.participants, self.pid_to_task, self.pidfds = {}, {}, {}
        self.attachment = self.placement = None
        self.attached_ns = self.detached_ns = None
        self.next_beat, self.samples = None, []
        self.workflow_examples, self.readiness_examples = {}, {}
        self.close_requested = threading.Event()
        self.thread = threading.Thread(target=self._run, name="video-monitor", daemon=True)
        self.error = None

    def _say(self, message):
        from output import stamp

        self.emit(stamp(self.start_ns, message))

    def start(self):
        self.thread.start()
        return self

    __enter__ = start

    def launched(self, task, pid, started_ns):
        """Called once per agent, from the coordinator after its genuine gated start handshake."""
        require(task in self.labels and type(pid) is int and pid > 1 and type(started_ns) is int
                and self.start_ns <= started_ns <= time.monotonic_ns(), "invalid native launch")
        self.registrations.put((task, pid, started_ns))

    def _register(self):
        while True:
            try:
                task, pid, started = self.registrations.get_nowait()
            except queue.Empty:
                return
            require(task not in self.participants and pid not in self.pid_to_task, "duplicate native launch")
            # Pin this lifetime before reading procfs. Later authentication also checks the WATCH birth.
            fd = os.pidfd_open(pid)
            self.pidfds[fd] = task
            proc = Path("/proc") / str(pid)
            birth = int((proc / "stat").read_bytes().rsplit(b")", 1)[1].split()[19])
            require(proc.stat().st_uid == self.uid and birth > 0, "native launch identity mismatch")
            self.participants[task] = dict(pid=pid, start_ticks=birth, started_ns=started, announced=False,
                                          exit_observed_ns=None, model_requests=0, tool_completions=0)
            self.pid_to_task[pid] = task

    def _announce_launches(self):
        for task in self.roster:
            agent = self.participants.get(task)
            if not agent or agent["announced"] or agent["pid"] not in self.feed.watches:
                continue
            require(self.feed.watches[agent["pid"]] == agent["start_ticks"], "watched native birth differs")
            self._say(f"{self.labels[task]} launched  {task}  PID {agent['pid']}")
            agent["announced"] = True

    def _observe_attachment(self):
        from benchmark_e2e_observe import scheduler_state
        from benchmark_e2e_policy import verify_task

        host = scheduler_state()
        require(host["state"] == "enabled" and host["ops"] == "agent_demo" and host["switch_all"] == "0",
                "attested original scheduler unavailable")
        tid = threading.get_native_id()
        placement = verify_task(tid, "B3", list(SERVICE_CPUS), service=True)
        require(placement["ok"], "monitor outside required fair service placement")
        self.attachment, self.placement = host, dict(placement, tid=tid)
        self.attached_ns = time.monotonic_ns()
        self._say("B3 attached  agent_demo  partial sched_ext enabled  workload CPUs 2,4  five offline agents")
        self._say("Four contention workers  10/40 ms  slice 2 ms  response budget 4  both preferences enabled")
        self._say("Monitor SCHED_OTHER on CPUs 0,6,8,10  ext.enabled=0")
        self._say("Readiness counts activations and response refreshes. Queue counts are cumulative kernel admissions.")

    def _scheduler(self):
        for row in self.loader.read():
            representative = self.feed.consume(row)
            if row.get("type") == "attached" and self.feed.attached:
                self._observe_attachment()
            if row.get("type") == "runtime_marker" and row.get("action") == "WATCH":
                self._announce_launches()
            if row.get("type") == "detached" and self.detached_ns is None:
                self.detached_ns = time.monotonic_ns()
            if representative:
                pid, mode, kind = (representative[k] for k in ("pid", "readiness", "kind"))
                task = self.pid_to_task.get(pid)
                if not task or not self.participants[task]["announced"]:
                    continue
                require(self.participants[task]["start_ticks"] == representative["start_ticks"]
                        and mode in ("RESPONSE_READY", "REQUEST_READY") and kind in ("activate", "refresh"),
                        "invalid representative readiness event")
                key = (mode, kind)
                if key not in self.readiness_examples:
                    self.readiness_examples[key] = self.labels[task]
                    action = "activated" if kind == "activate" else "refreshed"
                    self._say(f"{self.labels[task]} {mode}  preference {action}  window {representative['window_id']}")

    def _workflow(self):
        for task, agent in self.participants.items():
            if not agent["announced"]:
                continue
            for name, tail in self.tools[task].items():
                for row in tail.read():
                    label = workflow_event(name, row, agent["pid"], self.uid, birth=agent["start_ticks"])
                    if label is None:
                        continue
                    if label == "model request initiated":
                        agent["model_requests"] += 1
                    elif name == "tools" and row["event"] == "item.completed":
                        agent["tool_completions"] += 1
                    if label not in self.workflow_examples:
                        self.workflow_examples[label] = self.labels[task]
                        self._say(f"{self.labels[task]} {label}")

    def _exits(self):
        if not self.pidfds:
            return
        poll = select.poll()
        for fd in self.pidfds:
            poll.register(fd, select.POLLIN)
        for fd, _ in poll.poll(0):
            task = self.pidfds[fd]
            if not self.participants[task]["announced"]:
                continue
            self.participants[task]["exit_observed_ns"] = time.monotonic_ns()
            del self.pidfds[fd]
            os.close(fd)
            self._say(f"{self.labels[task]} native process exited  replay and patch checks pending")

    def _progress(self):
        now = time.monotonic_ns()
        launched = [a for a in self.participants.values() if a["announced"]]
        if not launched:
            return
        if self.next_beat is None:
            self.next_beat = min(a["started_ns"] for a in launched) + BEAT_NS
        exited = sum(a["exit_observed_ns"] is not None for a in launched)
        if now < self.next_beat or exited == 5:
            return
        self.next_beat += (1 + (now - self.next_beat) // BEAT_NS) * BEAT_NS
        counts = self.feed.snapshot()
        active = len(launched) - exited
        self.samples.append(dict(monotonic_ns=now, active=active, native_exited=exited, **counts))
        def count(key):
            return "pending" if counts[key] is None else str(counts[key])
        self._say(f"active {active}/5  native exits {exited}/5  RESPONSE_READY {count('response_ready')}"
                  f"  REQUEST_READY {count('request_ready')}  normal {count('normal_admissions')}"
                  f"  preferred {count('preferred_admissions')}")

    def _poll(self):
        self._register()
        self._scheduler()
        self._announce_launches()
        self._workflow()
        self._exits()
        self._progress()

    def _run(self):
        try:
            os.sched_setaffinity(0, SERVICE_CPUS)
            os.sched_setscheduler(0, os.SCHED_OTHER, os.sched_param(0))
            while not self.close_requested.is_set():
                self._poll()
                self.close_requested.wait(POLL_SECONDS)
            # Native processes and loader have finished on the validated finish() path.
            # Drain any buffered output through the same verified file descriptors.
            self._poll()
            while self.loader.fd is not None and self.loader.offset < os.fstat(self.loader.fd).st_size:
                self._poll()
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, IndexError) as exc:
            # Never export exception messages containing protected paths, bytes or private keys.
            frame = exc.__traceback__
            site = "monitor"
            while frame:
                module = Path(frame.tb_frame.f_code.co_filename).stem
                if module in ("monitor", "scheduler_feed"):
                    site = f"{module}:{frame.tb_lineno}"
                frame = frame.tb_next
            self.error = site
            self._say("Live monitor evidence unavailable at " + site)
        finally:
            for fd in self.pidfds:
                os.close(fd)
            self.pidfds.clear()

    def _join(self):
        self.close_requested.set()
        if self.thread.ident is not None:
            self.thread.join(timeout=12)
            require(not self.thread.is_alive(), "live monitor failed to finish")

    def close(self):
        self._join()
        self.loader.close()
        for tails in self.tools.values():
            for tail in tails.values():
                tail.close()

    def __exit__(self, *_):
        self.close()

    def finish(self, raw):
        """Validate final monitor totals independently against the protected trial receipt."""
        self._join()
        try:
            require(not self.error, "live monitor evidence unavailable at " + str(self.error))
            self.loader.finish()
            counters = self.feed.finish(raw["policy_evidence"])
            require(self.placement and self.placement["ok"] and self.attached_ns and self.detached_ns,
                    "missing live attachment or monitor placement proof")
            require(set(self.participants) == ROSTER and set(self.feed.watches) == set(self.pid_to_task),
                    "native roster or authenticated watches incomplete")
            for task, agent in self.participants.items():
                for tail in self.tools[task].values():
                    tail.finish()
                records = [r for r in raw["agents"] if r["instance_id"] == task]
                require(len(records) == 1, "wrong verification roster")
                row = records[0]
                require(agent["announced"] and agent["exit_observed_ns"] and agent["pid"] == row["pid"]
                        and agent["started_ns"] == row["started_ns"] and agent["model_requests"] == row["model_requests"]
                        and agent["tool_completions"] == row["tool_calls"], "monitor and native receipts disagree")
            require(any(s["active"] > 0 and s["preferred_admissions"] and s["response_ready"] and s["request_ready"]
                        for s in self.samples) and "model request initiated" in self.workflow_examples
                    and any(k.endswith(" started") for k in self.workflow_examples)
                    and any(" completed" in k for k in self.workflow_examples)
                    and {m for m, _ in self.readiness_examples} == {"RESPONSE_READY", "REQUEST_READY"},
                    "missing live progress or workflow evidence")
            first = min(r["started_ns"] for r in raw["agents"])
            last = max(r["finished_ns"] for r in raw["agents"])
            instants = [first, *(s["monotonic_ns"] for s in self.samples if first < s["monotonic_ns"] < last), last]
            return dict(ok=True, placement=self.placement, attachment=self.attachment, counters=counters,
                        heartbeat_interval_ns=BEAT_NS, max_progress_gap_ns=max(b - a for a, b in zip(instants, instants[1:])),
                        attached_observed_ns=self.attached_ns, detached_observed_ns=self.detached_ns,
                        progress_samples=self.samples, agents={self.labels[t]: a for t, a in self.participants.items()},
                        workflow_examples=self.workflow_examples,
                        readiness_examples={f"{m} {k}": v for (m, k), v in self.readiness_examples.items()})
        finally:
            self.close()
