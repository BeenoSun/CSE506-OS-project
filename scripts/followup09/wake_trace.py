"""Passive sched_waking, sched_wakeup and sched_switch observation of registered native clients."""
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import time

from analyze_signal_timing import publication_class
from benchmark_wake_observer import FRAME


MAX_TRACE = 256 * 1024 * 1024
MAX_LINE = 32 * 1024
MAX_EVENTS = 1_000_000
TARGETS = 5


def identity(pid):
    proc = Path("/proc") / str(pid)
    owner = proc.stat().st_uid
    ticks = int((proc / "stat").read_bytes().rsplit(b") ", 1)[1].split()[19])
    if type(pid) is not int or pid < 2 or owner == 0 or ticks <= 0:
        raise ValueError("invalid_workload_lifetime")
    return pid, ticks, owner


def program(identities, hz):
    if (len(identities) != TARGETS or len({pid for pid, _, _ in identities}) != TARGETS
            or type(hz) is not int or hz <= 0 or 1_000_000_000 % hz
            or any(any(type(n) is not int or n <= 0 for n in row) for row in identities)):
        raise ValueError("invalid_five_agent_roster")
    tick = 1_000_000_000 // hz
    allow = " || ".join(f"($g == {pid} && $birth == {ticks})" for pid, ticks, _ in identities)
    # The dictionary prints a stack once per observed identifier, rather than symbolizing each wake
    # in the userspace hot path. Concurrent first sightings may each emit a distinct valid ID.
    return f"""
config = {{
    max_map_keys = 32768;
    print_maps_on_exit = 0;
}}
interval:ms:200 /!@ready/ {{ @ready = 1; printf("READY\\n"); }}
interval:s:480 {{ exit(); }}
rawtracepoint:sched_waking {{
    $p = args.p;
    $g = $p->tgid;
    $birth = $p->group_leader->start_boottime / {tick};
    if ({allow}) {{
        $now = nsecs(monotonic);
        $tid = $p->pid;
        $thread = $p->start_boottime;
        $s = kstack(bpftrace, 48);
        $number = @stacks[$s];
        if (!$number) {{
            $number = ($now << 10) | cpu;
            @stacks[$s] = $number;
            printf("S %llu %s\\n", $number, $s);
        }}
        @wakes = count();
        if (@pending[$tid, $thread]) {{ @overwrites = count(); }}
        @pending[$tid, $thread] = $now;
        $w = ((struct task_struct *)curtask)->group_leader;
        printf("W %llu %d %llu %d %llu %d %llu %llu\\n", $now, $g, $birth,
               $tid, $thread, $w->tgid, $w->start_boottime / {tick}, $number);
    }}
}}
rawtracepoint:sched_wakeup {{
    $p = args.p;
    $wake = @pending[$p->pid, $p->start_boottime];
    if ($wake) {{
        @success = count();
        printf("U %llu %d %llu %llu\\n", $wake, $p->pid, $p->start_boottime, nsecs(monotonic));
    }}
}}
rawtracepoint:sched_switch {{
    $p = args.next;
    $wake = @pending[$p->pid, $p->start_boottime];
    if ($wake) {{
        $now = nsecs(monotonic);
        delete(@pending, ($p->pid, $p->start_boottime));
        @runs = count();
        printf("R %llu %d %llu %llu\\n", $wake, $p->pid, $p->start_boottime, $now);
    }}
}}
END {{
    printf("END %llu %llu %llu %llu\\n", (uint64)@wakes, (uint64)@success,
           (uint64)@runs, (uint64)@overwrites);
}}
"""


def trace_record(raw):
    if len(raw) > MAX_LINE:
        raise ValueError("oversize_passive_record")
    if not raw.strip():
        return None
    record = json.loads(raw)
    if not isinstance(record, dict) or not isinstance(record.get("type"), str):
        raise ValueError("unexpected_passive_record")
    return record


def decode(source, target, allowed):
    """Keep only numeric task identities, times and classified stack categories."""
    counts = dict(wakes=0, wakeups=0, switches=0, lost=0, unresolved_stacks=0)
    ready = False
    end = None
    classes = {}
    target_pids = {(pid, ticks) for pid, ticks, _ in allowed}
    for raw in source:
        record = trace_record(raw)
        if record is None:
            continue
        kind, value = record["type"], record.get("data")
        if kind in ("attached_probes", "map"):
            continue
        if kind == "lost_events":
            # A broken observation must not present its surviving latencies as a lossless cohort.
            raise ValueError("passive_kernel_events_lost")
        if kind != "printf" or not isinstance(value, str):
            raise ValueError("unexpected_passive_record")
        fields = value.strip().split()
        if fields == ["READY"]:
            if ready:
                raise ValueError("duplicate_passive_ready")
            ready = True
        elif fields and fields[0] == "S":
            split = value.strip().split(None, 2)
            if len(split) < 2 or not split[1].isdecimal():
                raise ValueError("invalid_stack_record")
            frames = []
            for line in (split[2].splitlines() if len(split) == 3 else []):
                if line.strip():
                    frame = FRAME.fullmatch(line.strip())
                    frames.append(frame[1] if frame else None)
            sid = int(split[1])
            if len(frames) > 48 or sid in classes:
                raise ValueError("invalid_stack_dictionary")
            classes[sid] = publication_class(frames)
            counts["unresolved_stacks"] += int(not frames or None in frames)
            target.write(json.dumps(["S", sid, classes[sid]]) + "\n")
        elif fields and fields[0] in ("W", "U", "R", "END"):
            op = fields[0]
            numbers = fields[1:]
            size = {"W": 8, "U": 4, "R": 4, "END": 4}[op]
            if len(numbers) != size or not all(s.isascii() and s.isdecimal() for s in numbers):
                raise ValueError("invalid_passive_numbers")
            values = list(map(int, numbers))
            if op == "END":
                if end is not None:
                    raise ValueError("duplicate_passive_end")
                end = values
                continue
            if op == "W" and (values[1], values[2]) not in target_pids:
                raise ValueError("unexpected_passive_target")
            count_key = {"W": "wakes", "U": "wakeups", "R": "switches"}[op]
            counts[count_key] += 1
            if counts[count_key] > MAX_EVENTS:
                raise ValueError("passive_event_limit")
            target.write(json.dumps([op, *values], separators=(",", ":")) + "\n")
        else:
            raise ValueError("unrecognized_passive_record")
    if not ready or not end or end[:3] != [counts[k] for k in ("wakes", "wakeups", "switches")]:
        raise ValueError("passive_kernel_count_mismatch")
    return {**counts, "overwritten_wakes": end[3], "distinct_stacks": len(classes)}


class WakeTrace:
    """The coordinator starts this optional observer once all five native clients are gated."""
    def __init__(self, directory, pids, *, service_cpu):
        self.directory, self.pids, self.service_cpu = Path(directory), list(pids), service_cpu
        self.proc = self.errors = None
        self.report = {"ok": False, "reason": "passive_not_started"}

    def __enter__(self):
        try:
            status = self.directory.stat()
            if (os.geteuid() != 0 or status.st_uid or status.st_mode & 0o077
                    or type(self.service_cpu) is not int or self.service_cpu not in os.sched_getaffinity(0)):
                raise ValueError("invalid_passive_placement")
            self.members = [identity(p) for p in self.pids]
            text = program(self.members, os.sysconf("SC_CLK_TCK"))
            raw = self.directory / "passive-bpftrace.ndjson"
            # bpftrace also prints compiler diagnostics to stdout in JSON mode. Its -o
            # stream contains only structured tracer output, including loss reports.
            raw.touch(mode=0o600, exist_ok=False)
            self.errors = (self.directory / "passive-bpftrace.stderr").open("xb")
            self.proc = subprocess.Popen(
                ["/usr/bin/taskset", "-c", str(self.service_cpu), "/usr/bin/bpftrace", "-B", "line",
                 "-f", "json", "-o", str(raw), "-e", text], stdin=subprocess.DEVNULL, stdout=self.errors, stderr=self.errors,
                env={"PATH": "/usr/sbin:/usr/bin", "LC_ALL": "C", "BPFTRACE_COLOR": "never"}, cwd="/",
                start_new_session=True)
            deadline = time.monotonic() + 12
            with raw.open("rb") as check:
                while time.monotonic() < deadline and self.proc.poll() is None:
                    where = check.tell()
                    line = check.readline(MAX_LINE + 1)
                    if len(line) > MAX_LINE:
                        raise ValueError("oversize_passive_record")
                    if line.endswith(b"\n"):
                        record = trace_record(line)
                        if record and record["type"] == "printf" and record.get("data") in ("READY", "READY\n"):
                            if os.sched_getaffinity(self.proc.pid) != {self.service_cpu}:
                                raise ValueError("passive_service_cpu_mismatch")
                            self.report = {"ok": False, "reason": "passive_collecting"}
                            return self
                    else:
                        check.seek(where)
                        time.sleep(.02)
            raise ValueError("passive_attachment_failed")
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            self.report = {"ok": False, "reason": _reason(error)}
            self._stop()
            return self

    def _stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGINT)
            try:
                self.proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        if self.errors:
            self.errors.close()

    def __exit__(self, *exc):
        try:
            live = self.proc is not None and self.proc.poll() is None
            self._stop()
            if self.report["reason"] == "passive_collecting":
                if not live or self.proc.returncode:
                    raise ValueError("passive_collection_interrupted")
                raw = self.directory / "passive-bpftrace.ndjson"
                if raw.stat().st_size > MAX_TRACE:
                    raise ValueError("passive_trace_byte_limit")
                with raw.open("rb") as source, (self.directory / "wake-observer.jsonl").open("x") as out:
                    counters = decode(source, out, self.members)
                self.report = {"ok": True, "service_cpu": self.service_cpu, "members": self.members, **counters}
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            self.report = {"ok": False, "reason": _reason(error)}
        with (self.directory / "wake-observer-status.json").open("x") as out:
            json.dump(self.report, out, sort_keys=True)
        return False


def _reason(error):
    msg = str(error)
    return msg if msg.isidentifier() and len(msg) < 64 else type(error).__name__


def _hook_rows(path, owner):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != owner or info.st_size > 16 * 1024 * 1024:
            raise ValueError("passive_hook_file_identity")
        return [json.loads(line) for line in stream if line.strip()]


def phase_windows(hooks, agent, roster):
    """Conservative hook-write to next hook-entry intervals shared by B1, B2 and B3."""
    pid, ticks, owner = roster
    start, end = agent["started_ns"], agent["finished_ns"]
    previous = start
    key = None
    for row in hooks:
        entry, written = row["entry_ns"], row["write_ns"]
        ancestor, helper = row["nearest_codex_ancestor"], row["ancestors"][0]
        if (not start <= previous <= entry <= written <= end or not row["valid_json"]
                or (ancestor["pid"], ancestor["start_ticks"], ancestor["uid"]) != (pid, ticks, owner)
                or ancestor["exe"] != "codex" or ancestor not in row["ancestors"][1:]
                or (helper["pid"], helper["uid"]) != (row["pid"], owner) or helper["start_ticks"] <= 0):
            raise ValueError("unverified_passive_hook_lifetime")
        if key is None:
            key = row["session_id"]
        if not key or row["session_id"] != key:
            raise ValueError("passive_hook_session_changed")
        previous = written
    windows = []
    excluded = 0
    model_index = -1
    for i, row in enumerate(hooks):
        event = row["event"]
        if event == "PreModelRequest":
            model_index += 1
        if event not in ("PreModelRequest", "PostToolUse"):
            continue
        next_row = hooks[i + 1] if i + 1 < len(hooks) else {}
        guard = row["guard"]
        if (not next_row or guard.get("decision") == "deny" or guard["violations"] or
                guard["model_overlap"] or guard["tool_overlap"] or guard["phase_overlap"]):
            excluded += 1
            continue
        if event == "PreModelRequest":
            if next_row["event"] != "PostModelRequest" or row["request_key"] != next_row["request_key"]:
                excluded += 1
                continue
            phase, opener = "RESPONSE_READY", None
        else:
            if (i == 0 or not row.get("tool_response_present") or next_row["event"] not in
                    ("PreToolUse", "PreModelRequest") or model_index < 0 or hooks[i-1]["event"] != "PreToolUse"
                    or not row.get("tool_key") or hooks[i-1].get("tool_key") != row["tool_key"]):
                excluded += 1
                continue
            helper = row["ancestors"][0]
            phase, opener = "REQUEST_READY", (helper["pid"], helper["start_ticks"])
        windows.append((row["write_ns"], next_row["entry_ns"], phase, i, model_index, opener, next_row["event"]))
    return windows, excluded


def export_wakes(directory, hook_paths, agents):
    """Join offline; usable pre-divergence phases of a failed agent remain measurable."""
    from bisect import bisect_right
    from collections import Counter
    directory = Path(directory)
    status_file = directory / "wake-observer-status.json"
    if not status_file.is_file():
        return {"schema": 1, "ok": False, "reason": "passive_observer_receipt_missing", "coverage": {}, "events": []}
    status = json.loads(status_file.read_bytes())
    report = {"schema": 1, "ok": False, "observer": status, "coverage": {}, "events": []}
    if not status["ok"]:
        return dict(report, reason=status["reason"])
    try:
        roster = {p: (p, t, u) for p, t, u in status["members"]}
        if (len(agents) != len(roster) or {a["pid"] for a in agents} != roster.keys()
                or set(hook_paths) != {a["instance_id"] for a in agents}):
            raise ValueError("unmatched_passive_roster")
        window_lookup, names, coverage = {}, {}, Counter()
        for a in agents:
            instance, pid = a["instance_id"], a["pid"]
            r = roster[pid]
            try:
                hooks = _hook_rows(hook_paths[instance], r[2])
                windows, excluded = phase_windows(hooks, a, r)
            except (OSError, AttributeError, KeyError, IndexError, ValueError, TypeError):
                coverage["unverified_hook_agents"] += 1
                windows, excluded = [], 0
            window_lookup[pid] = windows
            names[pid] = instance
            coverage["phase_windows"] += len(windows)
            coverage["excluded_hook_windows"] += excluded
        stacks, wakes, successful, running = {}, {}, {}, {}
        with (directory / "wake-observer.jsonl").open() as f:
            for line in f:
                op, *data = json.loads(line)
                if op == "S":
                    sid, label = data
                    if sid in stacks or label not in (0, 1, 2):
                        raise ValueError("passive_invalid_stack_class")
                    stacks[sid] = label
                elif op == "W":
                    ns, pid, birth, tid, thread, waker, waker_ticks, sid = data
                    k = (ns, tid, thread)
                    if (roster[pid][1] != birth or min(ns, pid, tid, thread) <= 0 or k in wakes):
                        raise ValueError("passive_wake_identity_mismatch")
                    wakes[k] = (pid, waker, waker_ticks, sid)
                elif op in ("U", "R"):
                    ns, tid, thread, target_ns = data
                    k = (ns, tid, thread)
                    mapping = successful if op == "U" else running
                    if target_ns < ns or k in mapping:
                        raise ValueError("passive_duplicate_or_invalid_pair")
                    mapping[k] = target_ns
                else:
                    raise ValueError("passive_unknown_event")
        if not (successful.keys() <= wakes.keys() and running.keys() <= wakes.keys()
                and [len(wakes), len(successful), len(running)] == [status[x] for x in ("wakes", "wakeups", "switches")]):
            raise ValueError("passive_event_set_mismatch")
        coverage.update({"all_waking_events": len(wakes), "all_without_wakeup": len(wakes)-len(successful),
                         "all_without_switch": len(wakes)-len(running), "classified_wakes": 0,
                         "classified_without_wakeup": 0, "classified_without_switch": 0,
                         "classified_matched": 0, "excluded_unknown_stack": 0,
                         "outside_phase_windows": 0, "nonmatching_path_or_opener": 0})
        if any(running[k] < successful[k] for k in running.keys() & successful.keys()):
            raise ValueError("passive_running_precedes_wakeup")
        for k, (pid, waker, waker_ticks, sid) in sorted(wakes.items()):
            ns, tid, thread = k
            windows = window_lookup[pid]
            index = bisect_right(windows, ns, key=lambda a: a[0])-1
            if index < 0 or ns >= windows[index][1]:
                coverage["outside_phase_windows"] += 1
                continue
            start, end, phase, ordinal, model_index, opener, next_event = windows[index]
            if sid not in stacks:
                coverage["excluded_unknown_stack"] += 1
                continue
            if (stacks[sid] != (1 if phase == "RESPONSE_READY" else 2) or
                    opener is not None and opener != (waker, waker_ticks)):
                coverage["nonmatching_path_or_opener"] += 1
                continue
            coverage["classified_wakes"] += 1
            wakeup, run = successful.get(k), running.get(k)
            coverage["classified_without_wakeup"] += int(wakeup is None)
            coverage["classified_without_switch"] += int(run is None)
            paired = wakeup is not None and run is not None
            coverage["classified_matched"] += int(paired)
            report["events"].append(dict(instance_id=names[pid], phase=phase, phase_index=ordinal,
                                         model_index=model_index, next_hook=next_event,
                                         phase_start_ns=start, phase_end_ns=end, target_pid=pid,
                                         target_start_ticks=roster[pid][1], tid=tid, thread_start_boottime_ns=thread,
                                         waking_ns=ns, wakeup_ns=wakeup, running_ns=run,
                                         latency_ns=run-wakeup if paired else None,
                                         waking_to_running_ns=run-ns if run is not None else None))
        report.update(ok=True, coverage=dict(coverage))
    except (OSError, ValueError, AttributeError, IndexError, KeyError, TypeError) as error:
        report.update(events=[], reason=_reason(error))
    return report
