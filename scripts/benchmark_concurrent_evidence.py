"""Join two independently validated native SWE-bench replays to passive kernel wakes."""
from bisect import bisect_right
from pathlib import PurePosixPath

from analyze_signal_timing import publication_class
from benchmark_tape import INSTANCE
from replay_local_checks import _hook_sequence
from verify_real_demo import integer, require


def _span(start, end):
    require(integer(start, 1) and integer(end, start + 1), "invalid monotonic interval")
    return start, end


def _intersection(spans):
    start, end = max(s[0] for s in spans), min(s[1] for s in spans)
    require(start < end, "replay sessions lack a common interval")
    return start, end


def _lifecycle(record):
    native = record["native"]
    require(record.get("validated") is True and native.get("ok") is True,
            "each native replay must first pass independent validation")
    task = _span(native.get("started_ns"), native.get("finished_ns"))
    stream = _span(record.get("stream_start_ns"), record.get("stream_end_ns"))
    require(task[0] <= stream[0] and stream[1] <= task[1], "stream outside native lifetime")
    hooks = record["hooks"]
    _hook_sequence(hooks, *task)
    leader = hooks[0]["nearest_codex_ancestor"]
    target = (native["pid"], leader["start_ticks"])
    require(all(integer(value, 1) for value in target), "invalid native process lifetime")
    session = hooks[0]["session_id"]
    require(isinstance(session, str) and session, "missing native session")

    windows = []
    opening = None
    previous = task[0]
    for hook in hooks:
        nearest = hook["nearest_codex_ancestor"]
        ancestors = hook["ancestors"]
        helper = ancestors[0]
        require(nearest.get("exe") == "codex" and nearest in ancestors[1:] and
                (nearest.get("pid"), nearest.get("start_ticks")) == target and
                hook.get("session_id") == session and helper.get("pid") == hook.get("pid") and
                integer(helper.get("pid"), 1) and integer(helper.get("start_ticks"), 1),
                "hook lifetime or session differs from its native coordinator")
        entry, write = hook["entry_ns"], hook["write_ns"]
        require(integer(write, entry) and previous <= entry <= write <= task[1],
                "unordered hook timestamps")
        previous = write
        event = hook["event"]
        # Synchronous hook execution makes write..next entry a conservative window.
        # A second tool closes the previous continuation before a model can resume.
        if opening is not None:
            start, signal, opener = opening
            if (signal, event) in ((1, "PostModelRequest"), (2, "PreModelRequest")):
                windows.append((start, entry, signal, opener))
            opening = None
        if event == "PreModelRequest":
            opening = (write, 1, None)
        elif event == "PostToolUse":
            opening = (write, 2, (helper["pid"], helper["start_ticks"]))
    return task, stream, target, session, windows


def summarize_concurrent(records, wakes, observer):
    """Return only cohort identifiers, overlap durations and classified wake counts."""
    require(len(records) == 2 and observer.get("ok") is True and
            integer(observer.get("lost_events")) and observer["lost_events"] == 0,
            "two independently observed, lossless replay sessions are required")
    tasks, streams, workspaces, sessions, targets = [], [], [], set(), {}
    reports = {}
    for record in records:
        instance = record.get("instance_id")
        require(isinstance(instance, str) and INSTANCE.fullmatch(instance) and instance not in reports,
                "expected two distinct benchmark instances")
        path = PurePosixPath(record["workspace"])
        require(path.root == "/" and ".." not in path.parts and
                all(not path.is_relative_to(p) and not p.is_relative_to(path) for p in workspaces),
                "expected separate absolute workspaces")
        workspaces.append(path)
        try:
            task, stream, target, session, windows = _lifecycle(record)
        except (AttributeError, KeyError, IndexError, TypeError) as exc:
            raise ValueError("incomplete native lifecycle evidence") from exc
        require(session not in sessions and all(t[0] != target[0] for t in targets),
                "native process or session was shared")
        sessions.add(session)
        tasks.append(task)
        streams.append(stream)
        reports[instance] = dict(instance_id=instance, tcp_readable_wakes=0, post_tool_wakes=0,
                                 tcp_readable_wakes_during_overlap=0, post_tool_wakes_during_overlap=0)
        targets[target] = (windows, reports[instance])

    common_start, common_end = _intersection(tasks)
    stream_start, stream_end = _intersection(streams)
    wake_count = 0
    for wake in wakes:
        wake_count += 1
        identity = (wake.get("target_pid"), wake.get("target_start_ticks"))
        require(all(integer(v) for v in identity), "invalid target identity in observer output")
        if identity not in targets:
            continue
        when, frames = wake.get("waking_ns"), wake.get("frames")
        waker = (wake.get("waker_pid"), wake.get("waker_start_ticks"))
        require(integer(when, 1) and all(integer(v) for v in waker) and isinstance(frames, list)
                and all(s is None or isinstance(s, str) for s in frames), "invalid kernel wake")
        windows, report = targets[identity]
        pos = bisect_right(windows, when, key=lambda window: window[0]) - 1
        if pos < 0:
            continue
        _, close, expected, opener = windows[pos]
        if when >= close or (opener is not None and waker != opener) or publication_class(frames) != expected:
            continue
        counter = "tcp_readable_wakes" if expected == 1 else "post_tool_wakes"
        report[counter] += 1
        if common_start <= when < common_end:
            report[counter + "_during_overlap"] += 1
    for key in ("wake_events", "kernel_wake_events"):
        if key in observer:
            require(integer(observer[key]) and observer[key] == wake_count,
                    "wake records disagree with observer count")
    require(all(row["tcp_readable_wakes"] and row["post_tool_wakes"] for row in reports.values()),
            "a replay lacks a classified TCP or post-tool kernel wake")
    return {"ok": True, "concurrent_task_overlap_ns": common_end - common_start,
            "concurrent_stream_span_overlap_ns": stream_end - stream_start, "lost_events": 0,
            "agents": [reports[k] for k in sorted(reports)]}
