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


def _native_groups(record, hooks, task):
    """Use the accepted tape's decisions to identify the final action in each round."""
    from benchmark_native_metrics import summarize_rows

    items, groups = record["native_tools"], record["tool_groups"]
    summarize_rows(hooks, items, *task)
    completed = [item for item in items if item["event"] == "item.completed"]
    calls = [call for group in groups for call in group]
    require(len(groups) == len(record["model_call_ids"]) == sum(h["event"] == "PreModelRequest" for h in hooks)
            and len(calls) == len(completed) == record["native"]["tool_calls"],
            "recorded model decisions disagree with native action count")
    for group, decisions in zip(groups, record["model_call_ids"], strict=True):
        ordered = iter(decisions)
        require(all(call["call_id_sha256"] in ordered for call in group),
                "executed actions disagree with their model round or order")
    for call, item in zip(calls, completed, strict=True):
        require(call["actual_kind"] in {"command_execution", "file_change"} and
                item["kind"] == call["actual_kind"],
                "recorded model decision disagrees with native action type")
    return groups


def _lifecycle(record):
    native = record["native"]
    require(record.get("validated") is True and native.get("ok") is True,
            "each native replay must first pass independent validation")
    task = _span(native.get("started_ns"), native.get("finished_ns"))
    stream = _span(record.get("stream_start_ns"), record.get("stream_end_ns"))
    require(task[0] <= stream[0] and stream[1] <= task[1], "stream outside native lifetime")
    hooks = record["hooks"]
    groups = None
    if native.get("workflow_profile") == "native-tools-v3":
        groups = _native_groups(record, hooks, task)
    else:
        _hook_sequence(hooks, *task)
    leader = hooks[0]["nearest_codex_ancestor"]
    target = (native["pid"], leader["start_ticks"])
    require(all(integer(value, 1) for value in target), "invalid native process lifetime")
    session = hooks[0]["session_id"]
    require(isinstance(session, str) and session, "missing native session")

    windows = []
    opening = None
    previous = task[0]
    model_round = -1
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
            model_round += 1
            opening = (write, 1, None)
        elif event == "PostToolUse":
            if groups is not None:
                require(0 <= model_round < len(groups) and
                        hook["tool_use_id"] in record["model_call_ids"][model_round],
                        "post-tool helper refers to a different model decision or round")
            # An intercepted patch may emit no post hook. A preceding shell's
            # helper can wake Codex to start that patch, not to resume the LLM.
            # Use the model's verified call order; CLI delivery times can lag.
            if groups is None or (groups[model_round] and
                                  groups[model_round][-1]["call_id_sha256"] == hook["tool_use_id"] ==
                                  record["model_call_ids"][model_round][-1]):
                opening = (write, 2, (helper["pid"], helper["start_ticks"]))
    coverage = {}
    if groups is not None:
        coverage = {"native_patch_actions": sum(item["event"] == "item.completed" and
                                                item["kind"] == "file_change" for item in record["native_tools"]),
                    "post_tool_opportunities": sum(bool(group) for group in groups[:-1]),
                    "post_tool_helper_windows": sum(signal == 2 for _, _, signal, _ in windows)}
    return task, stream, target, session, windows, coverage


def summarize_concurrent(records, wakes, observer):
    """Return only cohort identifiers, overlap durations and classified wake counts."""
    require(len(records) == 2 and observer.get("ok") is True and
            integer(observer.get("lost_events")) and observer["lost_events"] == 0,
            "two independently observed, lossless replay sessions are required")
    profiles = {r["native"].get("workflow_profile") for r in records}
    require(len(profiles) == 1, "replayed agents used different workflow profiles")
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
            task, stream, target, session, windows, coverage = _lifecycle(record)
        except (AttributeError, KeyError, IndexError, TypeError) as exc:
            raise ValueError("incomplete native lifecycle evidence") from exc
        require(session not in sessions and all(t[0] != target[0] for t in targets),
                "native process or session was shared")
        sessions.add(session)
        tasks.append(task)
        streams.append(stream)
        reports[instance] = dict(instance_id=instance, tcp_readable_wakes=0, post_tool_wakes=0,
                                 tcp_readable_wakes_during_overlap=0, post_tool_wakes_during_overlap=0,
                                 **coverage)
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
    both = all(row["tcp_readable_wakes"] and row["post_tool_wakes"] for row in reports.values())
    require(both or profiles == {"native-tools-v3"}, "a replay lacks a classified TCP or post-tool kernel wake")
    return {"ok": both, **({} if both else {"reason": "missing_readiness_signal"}),
            "concurrent_task_overlap_ns": common_end - common_start,
            "concurrent_stream_span_overlap_ns": stream_end - stream_start, "lost_events": 0,
            "agents": [reports[k] for k in sorted(reports)]}
