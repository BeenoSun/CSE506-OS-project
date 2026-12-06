"""Corroborate both replay readiness signals with the captured kernel wake paths."""
from collections import Counter

from analyze_signal_timing import (
    causal_frames, index_windows, publication_class, verify_online_pairs, verify_paths,
)
from verify_real_demo import only, require
from wake_publications import verify_publications
from wake_roles import WakeRoleIndex


SIGNALS = {1: "response_ready", 2: "request_ready"}


def _empty_signal():
    return {"classified_wakes": 0, "matching_unlabelled_wakes": 0, "example": None}


def _endpoint_context(enqueue, identity):
    if identity is None:
        return "unavailable"
    if isinstance(identity, int):
        return "endpoint_pid_only" if enqueue["waker_pid"] == identity else "other_context"
    return ("endpoint_lifetime" if (enqueue["waker_pid"], enqueue["waker_start_ticks"])
            == tuple(identity) else "other_context")


def audit_replay_kernel(rows, agents, endpoints=None):
    """Summarize independently verified kernel wake pairs by coordinator lifetime.

    The restricted trial verifier authenticates the phase hooks separately.
    endpoints maps a coordinator PID to its server PID or (PID, start ticks).
    The kernel's current task can be interrupted while it processes TCP input.
    Even an exact server-lifetime match alone does not identify a packet.
    """
    attached = only(rows, "attached")
    require(attached.get("partial") is True and attached.get("classify_wakes") is True
            and attached.get("boosts_enabled") is False, "expected partial scheduler and real wake classifier")
    stacks, pairs, _ = verify_paths(rows)
    diagnostics = only(rows, "wake_classifier_summary")
    verify_online_pairs(pairs, diagnostics)
    publications = verify_publications(rows, pairs, stacks, diagnostics)
    classes = {sid: publication_class(row["frames"]) for sid, row in stacks.items()}
    require(all(classes[sid] == row["class_id"] for sid, row in publications.items()),
            "a published class disagrees with its kernel stack")
    roles, windows = WakeRoleIndex(agents), index_windows(agents)
    results = {}
    for agent in agents:
        start = only(agent["tasks"], "task_start")
        require(start["pid"] not in results, "duplicate replay target")
        results[start["pid"]] = {
            "task_id": start["task_id"], "pid": start["pid"], "start_ticks": start["start_ticks"],
            "response_ready": _empty_signal(), "request_ready": _empty_signal(),
            "tcp_waker_context": Counter(), "tcp_receive_softirq_wakes": 0,
        }
    for pair in sorted(pairs, key=lambda p: p["enqueue"]["waking_ns"]):
        enq, run = pair["enqueue"], pair["running"]
        pid, wid, sid = enq["pid"], enq["window_id"], enq["wake_stack_id"]
        window = windows[wid]
        require(pid in results and window["pid"] == pid, "wake attributed to another coordinator")
        signal = classes.get(sid, 0)
        if signal == 1 and window["phase"] != "model":
            signal = 0
        if signal == 2 and not (window["phase"] == "continuation" and window["open"]["event"] == "PostToolUse"
                                and roles.classify(enq)["role"] == "opening_hook_helper"):
            signal = 0
        flag = enq["wake_candidate"]
        require(not flag or flag == signal, "observed wake signal outside its kernel path or hook lifetime")
        if not signal:
            continue
        result = results[pid]
        cohort = result[SIGNALS[signal]]
        if not flag:
            cohort["matching_unlabelled_wakes"] += 1
            continue
        pub = publications.get(sid)
        require(pub and pub["class_id"] == flag and pub["update_begin_ns"] <= enq["wake_stack_done_ns"],
                "wake classification preceded class publication")
        cohort["classified_wakes"] += 1
        frames = stacks[sid]["frames"]
        if signal == 1:
            context = _endpoint_context(enq, (endpoints or {}).get(pid))
            result["tcp_waker_context"][context] += 1
            result["tcp_receive_softirq_wakes"] += int("net_rx_action" in causal_frames(frames))
        if cohort["example"] is None:
            cohort["example"] = {
                "seq": enq["seq"], "window_id": wid, "target_tid": enq["tid"], "stack_id": sid,
                "frames": frames, "opener_event": window["open"]["event"],
                "opener_pid": window["open"]["pid"],
                "opener_start_ticks": window["open"]["ancestors"][0]["start_ticks"],
                "waker_pid": enq["waker_pid"], "waker_tid": enq["waker_tid"],
                "waker_start_ticks": enq["waker_start_ticks"], "waking_ns": enq["waking_ns"],
                "classification_done_ns": enq["wake_stack_done_ns"], "enqueue_ns": enq["ts_ns"],
                "running_ns": run["ts_ns"],
            }
    for result in results.values():
        result["both_signals_observed"] = all(result[name]["classified_wakes"] > 0 for name in SIGNALS.values())
    require(bool(results), "no replay target lifetimes")
    return {"both_signals_for_every_agent": all(r["both_signals_observed"] for r in results.values()),
            "agents": sorted(results.values(), key=lambda r: r["task_id"])}
