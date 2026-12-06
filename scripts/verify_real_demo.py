#!/usr/bin/env python3
"""Validate real Codex request-window observations, not response-ready timing.

The evidence joins authenticated controller markers, sanitized synchronous hook
metadata, kernel wake/enqueue/running pairs, and unprivileged task identities.
It cannot authenticate invented logs or identify a network response's final
byte, a logical future becoming ready, or a response-caused wake from these
records. Hook helpers themselves can cause wakes inside an observed window.
"""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re
import sys

COUNTERS = ("init", "exit", "select_cpu", "enqueue", "dispatch", "running",
            "normal_enqueue", "boost_request_ready", "boost_response_ready", "expired",
            "no_credit", "id_mismatch", "normal_dispatch", "boost_dispatch",
            "fairness_turn", "wake_observed", "nonwake", "trace_dropped",
            "runtime_wake", "runtime_running", "runtime_trace_dropped",
            "runtime_budget_exhausted")
POLICY_EVENT_COUNTERS = {"activate": "policy_activations", "admit": "policy_admissions",
                         "budget": "policy_budget", "expire": "policy_expired", "exit": "policy_exit"}
POLICY_COUNTERS = (*POLICY_EVENT_COUNTERS.values(), "policy_dropped")
REFINED_COUNTERS = ("policy_refreshes", "policy_conflicts")
ENABLED_REAL_POLICIES = ("single", "process", "refined")
REAL_POLICIES = ("off", *ENABLED_REAL_POLICIES)
LOSS_COUNTERS = ("runtime_trace_dropped", "runtime_budget_exhausted", "trace_dropped")
HOOK_FIELDS = {"type", "schema_version", "synthetic", "entry_ns", "parsed_ns", "write_ns",
               "pid", "ppid", "uid", "euid", "event", "valid_json", "input_too_large",
               "input_fields", "request_key", "session_id", "turn_id", "agent_id",
               "agent_type", "model", "status", "error_present", "ancestors",
               "nearest_codex_ancestor", "bridge"}
BRIDGE_FIELDS = {"status", "action", "target_pid", "request_key", "send_ns", "ack_ns",
                 "window_id", "published_ns", "committed_ns"}
ANCESTOR_FIELDS = {"pid", "ppid", "start_ticks", "exe", "uid", "unavailable"}
RUNTIME_WINDOW_NS = 120_000_000_000


class EvidenceError(ValueError):
    def __init__(self, message, **details):
        super().__init__(message)
        self.details = details


def require(condition, message, **details):
    if not condition:
        raise EvidenceError(message, **details)


def integer(value, minimum=0):
    return type(value) is int and minimum <= value < 1 << 64


def read_jsonl(path):
    rows = []
    for number, line in enumerate(Path(path).read_text().splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except (ValueError, UnicodeError) as exc:
            # Do not echo possibly sensitive input on a parse failure.
            raise EvidenceError(f"invalid JSON at record {number}") from exc
        require(isinstance(row, dict), f"expected JSON object at record {number}")
        rows.append(row)
    require(rows, "empty evidence log")
    return rows


def only(rows, kind):
    matches = [r for r in rows if r.get("type") == kind]
    require(len(matches) == 1, f"missing or repeated {kind} record")
    return matches[0]


def verify_real_accounting(scheduler, real_policy=None):
    """Reconcile every enqueue, preference trace and final loader counter snapshot."""
    attached = only(scheduler, "attached")
    require(real_policy is None or real_policy in REAL_POLICIES, "unknown real preference mode")
    sampled = attached.get("queue_depths", False)
    require(type(sampled) is bool and (not sampled or real_policy is not None),
            "invalid queue sampling mode for this attachment")
    if real_policy is None:
        require("real_policy" not in attached, "unexpected preference-mode attachment")
        require(not any(r.get("type") in ("policy_event", "policy_accounting", "policy_marker", "queue_depths", "queue_depth_cpu")
                        for r in scheduler), "preference records in historical observation")
    else:
        require(attached.get("real_policy") == real_policy and attached.get("boosts_enabled") is False
                and attached.get("wake_paths") is True and attached.get("classify_wakes") is True,
                "real preference mode or instrumentation differs from attachment")
    if real_policy == "refined":
        require(integer(attached.get("policy_expiry_ns")) and attached["policy_expiry_ns"] == 1_000_000_000
                and integer(attached.get("policy_response_budget")) and attached["policy_response_budget"] == 4
                and "policy_request_budget" in attached and attached["policy_request_budget"] is None
                and "policy_admission_limit" not in attached, "invalid refined policy limits")
    else:
        require("policy_response_budget" not in attached and "policy_request_budget" not in attached,
                "unexpected refined limits in historical policy mode")

    required = COUNTERS
    if real_policy is not None:
        required += POLICY_COUNTERS
    if sampled or real_policy == "refined":
        required += REFINED_COUNTERS
    inactive = set(POLICY_COUNTERS + REFINED_COUNTERS) - set(required)
    counters = dict.fromkeys(required, 0)
    snapshots = [r.get("stats") for r in scheduler if r.get("type") == "stats"]
    require(snapshots, "missing kernel counter snapshots")
    for snapshot in snapshots:
        require(isinstance(snapshot, dict), "invalid kernel counter snapshot")
        for key in inactive:
            require(integer(snapshot.get(key, 0)) and snapshot.get(key, 0) == 0,
                    "unexpected real preference counter in historical policy mode")
        for key in required:
            require(integer(snapshot.get(key)) and snapshot[key] >= counters[key],
                    f"invalid or decreasing counter: {key}")
        counters = snapshot
    for key in ("init", "exit", "enqueue", "dispatch", "running", "normal_enqueue", "normal_dispatch"):
        require(counters[key] > 0, f"missing scheduler activity: {key}")
    require(all(counters[key] == 0 for key in ("boost_request_ready", "boost_response_ready", "wake_observed",
                                              "id_mismatch")), "real trial recorded a synthetic grant or wake")
    losses = {key: counters[key] for key in LOSS_COUNTERS}
    if real_policy is not None:
        losses["policy_dropped"] = counters["policy_dropped"]
    if sampled or real_policy == "refined":
        losses["policy_conflicts"] = counters["policy_conflicts"]
    require(not any(losses.values()), "trace loss or exhausted observation budget", observation_complete=False, **losses)
    admissions = counters.get("policy_admissions", 0)
    require(counters["enqueue"] == counters["normal_enqueue"] + admissions and
            counters["boost_dispatch"] <= admissions, "real enqueue or preferred dispatch accounting mismatch")
    if real_policy is not None:
        event_counters = dict(POLICY_EVENT_COUNTERS)
        if real_policy == "refined":
            event_counters["refresh"] = "policy_refreshes"
        else:
            require(counters.get("policy_refreshes", 0) == 0, "refreshed budget outside refined policy mode")
        events = Counter()
        for row in (r for r in scheduler if r.get("type") == "policy_event"):
            kind = row.get("kind")
            require(isinstance(kind, str) and kind in event_counters, "unexpected preference event kind")
            if real_policy == "refined":
                require(all(integer(row.get(k)) for k in ("revision", "remaining_before", "remaining_after", "signal_ns")),
                        "incomplete refined preference event")
            events[kind] += 1
        require(all(events[kind] == counters[key] for kind, key in event_counters.items()),
                "preference event counts differ from kernel counters")
        require(real_policy != "off" or not events, "preference activity in control mode")
        accounting = only(scheduler, "policy_accounting")
        totals = {"enqueues": counters["enqueue"], "accounted_enqueues": counters["enqueue"],
                  "policy_admissions": admissions, "traced_admissions": admissions}
        require(accounting.get("complete") is True and
                all(integer(accounting.get(k)) and accounting[k] == v for k, v in totals.items()),
                "final loader preference accounting differs from trace and kernel counters")
    return counters


def verify_tasks(tasks):
    start, result = only(tasks, "run_start"), only(tasks, "run_result")
    uid, cpu = start.get("uid"), start.get("cpu")
    require(start.get("synthetic") is False and integer(uid, 1) and integer(cpu),
            "real run must use a non-root target UID and valid CPU")
    require(start.get("runner_uid") == start.get("runner_euid") == 0 and
            start.get("loader_uid") == start.get("loader_euid") == 0 and
            integer(start.get("loader_pid"), 1), "missing privileged loader identity")
    require(result.get("ok") is True and result.get("state_after") == "disabled",
            "real run incomplete or scheduler not disabled afterward")
    targets, ids = {}, set()
    for row in (r for r in tasks if r.get("type") == "task_start"):
        pid, task_id = row.get("pid"), row.get("task_id")
        require(integer(pid, 1) and pid not in targets and integer(task_id) and task_id not in ids,
                "invalid or repeated task identity")
        require(row.get("uid") == row.get("euid") == uid and row.get("policy") == 7 and
                row.get("cpu") == cpu, "real agent is root or did not join SCHED_EXT contention")
        require(integer(row.get("start_ticks"), 1) and integer(row.get("ts_ns"), 1),
                "missing target process lifetime identity")
        targets[pid] = row
        ids.add(task_id)
    require(targets and len(targets) == start.get("tasks_requested") == result.get("task_count"),
            "completed task population differs from requested population")
    completed, sampled = set(), set()
    for row in (r for r in tasks if r.get("type") == "task_result"):
        pid = row.get("pid")
        require(pid in targets and pid not in completed and row.get("task_id") == targets[pid]["task_id"],
                "task result has foreign or repeated identity")
        require(row.get("returncode") == 0 and row.get("timed_out") is False and
                row.get("completed") is True, "real task did not complete")
        require(integer(row.get("started_ns"), 1) and integer(row.get("finished_ns"), 1) and
                row["started_ns"] <= targets[pid]["ts_ns"] <= row["finished_ns"],
                "invalid task lifetime ordering")
        counts = row.get("event_counts")
        require(isinstance(counts, dict) and integer(counts.get("turn.completed"), 1) and
                counts.get("turn.failed", 0) == 0, "no successful real Codex turn observed")
        completed.add(pid)
    require(completed == set(targets), "missing task completion record")
    for row in (r for r in tasks if r.get("type") == "process_snapshot"):
        pid = row.get("pid")
        require(pid in targets and row.get("task_id") == targets[pid]["task_id"],
                "process snapshot has foreign target")
        threads = row.get("threads")
        require(isinstance(threads, list) and threads, "empty target thread snapshot")
        tids = set()
        for thread in threads:
            tid = thread.get("tid")
            require(integer(tid, 1) and tid not in tids and
                    thread.get("uid") == thread.get("euid") == uid and thread.get("policy") == 7,
                    "target thread is root or outside SCHED_EXT")
            tids.add(tid)
            if tid == pid:
                require(thread.get("start_ticks") == targets[pid]["start_ticks"],
                        "snapshot process lifetime mismatch")
        require(pid in tids, "snapshot missing target main thread")
        sampled.add(pid)
    require(sampled == set(targets), "missing live target thread observation")
    background = [r for r in tasks if r.get("type") == "background"]
    require(len(background) == 2 and len(background) == result.get("background_count"),
            "ordinary worker population mismatch")
    seen = set(targets)
    for row in background:
        pid = row.get("pid")
        require(integer(pid, 1) and pid not in seen and row.get("uid") == row.get("euid") == uid and
                row.get("policy") == 7 and row.get("cpu") == cpu,
                "invalid ordinary worker identity or scheduling policy")
        require(row.get("completed") is True and row.get("returncode") == 0 and integer(row.get("rounds"), 1) and
                integer(row.get("cpu_ns"), 1), "ordinary worker made no measured CPU progress")
        seen.add(pid)
    return uid, cpu, targets, sum(r["cpu_ns"] for r in background), len(background)


def verify(scheduler, hooks, tasks):
    require(all(isinstance(r, dict) for r in scheduler + hooks + tasks), "non-object evidence record")
    require(not any(r.get("type") == "error" for r in scheduler + hooks + tasks), "error record found")
    uid, cpu, targets, worker_cpu, worker_count = verify_tasks(tasks)
    attached, detached = only(scheduler, "attached"), only(scheduler, "detached")
    require(attached.get("name") == "agent_demo", "missing custom scheduler attachment")
    require(detached.get("normal") is True and detached.get("exit_code") == 0,
            "missing graceful scheduler detach")
    counters = verify_real_accounting(scheduler)

    watches, windows = {}, {}
    for row in (r for r in scheduler if r.get("type") == "runtime_marker"):
        action, pid = row.get("action"), row.get("target_pid")
        require(row.get("result") == "OK" and row.get("boosted") is False,
                "runtime controller rejected a marker or applied a boost")
        require(pid in targets and row.get("start_ticks") == targets[pid]["start_ticks"],
                "controller marker has foreign target or stale process lifetime")
        if action == "WATCH":
            require(pid not in watches and row.get("sender_uid") == 0 and integer(row.get("sender_pid"), 1),
                    "invalid privileged WATCH registration")
            watches[pid] = row
            continue
        require(action in ("BEGIN", "END") and pid in watches and row.get("sender_uid") == uid,
                "unregistered or privileged hook marker")
        window_id = row.get("window_id")
        require(integer(window_id, 1), "invalid runtime window identity")
        require(isinstance(row.get("request_key"), str) and re.fullmatch(r"[0-9a-f]{64}", row["request_key"]),
                "invalid logical request hash")
        require(all(integer(row.get(key), 1) for key in ("sender_pid", "hook_entry_ns", "published_ns", "committed_ns"))
                and row["hook_entry_ns"] <= row["published_ns"] <= row["committed_ns"],
                "invalid controller publication ordering")
        window = windows.setdefault(window_id, {})
        require(action not in window, "repeated runtime window marker")
        window[action] = row
    require(set(watches) == set(targets) and windows, "missing WATCH or request windows")
    previous_end = dict.fromkeys(targets, 0)
    for window in sorted(windows.values(), key=lambda w: w.get("BEGIN", {}).get("committed_ns", 0)):
        require(set(window) == {"BEGIN", "END"}, "unclosed or missing request window")
        begin, end = window["BEGIN"], window["END"]
        require(all(begin[key] == end[key] for key in ("target_pid", "request_key", "start_ticks")),
                "request window identity changed")
        pid = begin["target_pid"]
        require(previous_end[pid] <= begin["committed_ns"] <= end["hook_entry_ns"] <= end["committed_ns"],
                "overlapping or reversed request windows")
        previous_end[pid] = end["committed_ns"]

    paired_hooks = {}
    for row in hooks:
        require(set(row) <= HOOK_FIELDS, "hook record contains non-allowlisted raw fields")
        require(row.get("type") == "codex_hook" and row.get("schema_version") == 1 and
                row.get("synthetic") is False and row.get("valid_json") is True and
                row.get("input_too_large") is False, "invalid or synthetic Codex hook metadata")
        require(row.get("uid") == row.get("euid") == uid, "hook helper must be unprivileged target user")
        event = row.get("event")
        require(event in ("PreModelRequest", "PostModelRequest"), "unexpected Codex hook event")
        action = "BEGIN" if event == "PreModelRequest" else "END"
        bridge = row.get("bridge")
        require(isinstance(bridge, dict) and set(bridge) <= BRIDGE_FIELDS and bridge.get("status") == "ok",
                "missing successful authenticated hook bridge")
        window_id = bridge.get("window_id")
        require(window_id in windows and (window_id, action) not in paired_hooks,
                "hook has foreign or repeated request window")
        marker = windows[window_id][action]
        pid = marker["target_pid"]
        require(bridge.get("action") == action and bridge.get("target_pid") == pid and
                row.get("pid") == marker["sender_pid"] and row.get("entry_ns") == marker["hook_entry_ns"] and
                row.get("request_key") == bridge.get("request_key") == marker["request_key"] and
                all(bridge.get(key) == marker[key] for key in ("published_ns", "committed_ns")),
                "hook/controller identity or publication mismatch")
        times = [row.get("entry_ns"), row.get("parsed_ns"), bridge.get("send_ns"),
                 bridge.get("published_ns"), bridge.get("committed_ns"), bridge.get("ack_ns"), row.get("write_ns")]
        require(all(integer(t, 1) for t in times) and times == sorted(times), "invalid hook/bridge timestamp ordering")
        ancestors = row.get("ancestors")
        require(isinstance(ancestors, list) and ancestors and isinstance(ancestors[0], dict) and
                ancestors[0].get("pid") == row["pid"],
                "missing hook process ancestry")
        require(all(isinstance(p, dict) and set(p) <= ANCESTOR_FIELDS for p in ancestors),
                "ancestor contains non-allowlisted fields")
        position = next((i for i, p in enumerate(ancestors) if p.get("pid") == pid), None)
        require(position is not None and position > 0, "target is not a hook ancestor")
        chain = ancestors[:position + 1]
        require(all(p.get("uid") == uid and integer(p.get("start_ticks"), 1) for p in chain) and
                all(child.get("ppid") == parent.get("pid") for child, parent in zip(chain, chain[1:])),
                "hook ancestry is discontinuous or crosses target UID")
        require(chain[-1].get("exe") == "codex" and chain[-1].get("start_ticks") == targets[pid]["start_ticks"],
                "hook target executable or process lifetime mismatch")
        nearest = row.get("nearest_codex_ancestor")
        require(isinstance(nearest, dict) and set(nearest) <= ANCESTOR_FIELDS and
                nearest == next((p for p in ancestors[1:] if p.get("exe") == "codex"), None),
                "nearest Codex ancestor metadata mismatch")
        if action == "END":
            require(row.get("status") in ("completed", "failed", "cancelled"), "missing model request outcome")
        paired_hooks[(window_id, action)] = row
    require(len(paired_hooks) == 2 * len(windows), "missing actual PreModelRequest/PostModelRequest hook pair")
    require({windows[w]["END"]["target_pid"] for w, action in paired_hooks
             if action == "END" and paired_hooks[(w, action)]["status"] == "completed"} == set(targets),
            "not every real target completed a model request")

    traces = defaultdict(dict)
    for row in (r for r in scheduler if r.get("type") == "runtime_trace"):
        window_id, seq, kind = row.get("window_id"), row.get("seq"), row.get("kind")
        require(window_id in windows and integer(seq, 1) and kind in ("enqueue", "running"),
                "unassociated runtime trace")
        require(kind not in traces[seq], "duplicate runtime trace sequence/kind")
        require(row.get("pid") == windows[window_id]["BEGIN"]["target_pid"] and
                all(integer(row.get(k), 1) for k in ("pid", "tid", "ts_ns", "waking_ns")) and
                all(integer(row.get(k)) for k in ("waker_pid", "waker_tid")),
                "runtime trace has foreign target or missing wake provenance")
        require(row.get("boosted") is False and integer(row.get("enq_flags")) and row["enq_flags"] & 1,
                "runtime trace was boosted or was not a wakeup")
        traces[seq][kind] = row
    require(traces, "no actual target wake/running observations")
    pairs_by_window = defaultdict(list)
    for pair in traces.values():
        require(set(pair) == {"enqueue", "running"}, "missing runtime enqueue/running pair")
        enqueue, running = pair["enqueue"], pair["running"]
        require(all(enqueue[key] == running[key] for key in ("window_id", "seq", "pid", "tid", "waking_ns",
                                                           "waker_pid", "waker_tid", "enq_flags")),
                "runtime pair has inconsistent process/thread/waker identity")
        window = windows[enqueue["window_id"]]
        # Publication is visible during the map-update syscall, before its
        # userspace committed timestamp. A BPF callback that obtained the map
        # value before END can finish after deletion under RCU. Do not invent
        # a post-syscall visibility boundary or reject those in-flight records.
        # The kernel checks its own 120-second observation lease; wake context
        # must still follow publication and precede enqueue and first running.
        published = window["BEGIN"]["published_ns"]
        require(published <= enqueue["waking_ns"] < published + RUNTIME_WINDOW_NS and
                enqueue["waking_ns"] <= enqueue["ts_ns"] <= running["ts_ns"],
                "runtime wake/enqueue/running order violates publication or lease")
        pairs_by_window[enqueue["window_id"]].append(pair)
    require(counters["runtime_wake"] == counters["runtime_running"] == len(traces),
            "runtime counters do not match complete trace pairs")
    require(set(pairs_by_window) == set(windows), "request window has no observed target wake")
    observations, totals, tids = [], Counter(), set()
    for window_id, window in sorted(windows.items()):
        pre, post = paired_hooks[(window_id, "BEGIN")], paired_hooks[(window_id, "END")]
        pairs = sorted(pairs_by_window[window_id], key=lambda pair: pair["enqueue"]["ts_ns"])
        target_pid = window["BEGIN"]["target_pid"]
        helpers = {p["pid"] for p in pre["ancestors"][:next(i for i, p in enumerate(pre["ancestors"]) if p["pid"] == target_pid)]}
        counts = Counter()
        for pair in pairs:
            enq, running = pair["enqueue"], pair["running"]
            tids.add((target_pid, enq["tid"]))
            counts["pre_hook_pid_context_matches"] += int(enq["waker_pid"] == pre["pid"])
            counts["pre_hook_chain_context_matches"] += int(enq["waker_pid"] in helpers)
            counts["enqueue_before_pre_hook_write_pairs"] += int(enq["ts_ns"] < pre["write_ns"])
            counts["enqueue_before_post_hook_pairs"] += int(enq["ts_ns"] < post["entry_ns"])
            counts["running_before_post_hook_pairs"] += int(running["ts_ns"] < post["entry_ns"])
            counts["waking_before_begin_commit_pairs"] += int(enq["waking_ns"] < window["BEGIN"]["committed_ns"])
            counts["enqueue_before_begin_commit_pairs"] += int(enq["ts_ns"] < window["BEGIN"]["committed_ns"])
            counts["waking_after_end_commit_pairs"] += int(enq["waking_ns"] > window["END"]["committed_ns"])
            counts["enqueue_after_end_commit_pairs"] += int(enq["ts_ns"] > window["END"]["committed_ns"])
            counts["running_after_end_commit_pairs"] += int(running["ts_ns"] > window["END"]["committed_ns"])
        totals.update(counts)
        first = pairs[0]
        observations.append({"window_id": window_id, "target_pid": target_pid,
                             "pairs": len(pairs), "pre_hook_pid": pre["pid"], "post_hook_pid": post["pid"],
                             "post_status": post["status"], "post_hook_entry_ns": post["entry_ns"],
                             "first_pair": {"seq": first["enqueue"]["seq"], "tid": first["enqueue"]["tid"],
                                            "waking_ns": first["enqueue"]["waking_ns"],
                                            "enqueue_ns": first["enqueue"]["ts_ns"], "running_ns": first["running"]["ts_ns"],
                                            "waker_pid": first["enqueue"]["waker_pid"],
                                            "waker_tid": first["enqueue"]["waker_tid"]}, **counts})
    return {"ok": True, "synthetic": False, "observation_complete": True,
            "real_response_wakeup_identified": False, "real_boosts_applied": False, "speedup_claim": False,
            "cpu": cpu, "uid": uid, "task_count": len(targets), "ordinary_workers": worker_count,
            "ordinary_worker_cpu_ns": worker_cpu, "request_windows": len(windows),
            "wake_running_pairs": len(traces), "unique_target_tids": len(tids), "windows": observations,
            "stats": counters, **totals, **{key: counters[key] for key in LOSS_COUNTERS},
            "claim": "real Codex hook windows are associated with verified SCHED_EXT target wakes; waker execution context and local activity do not identify response completion"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scheduler", required=True)
    parser.add_argument("--hooks", required=True)
    parser.add_argument("--tasks", required=True)
    args = parser.parse_args()
    try:
        result = verify(read_jsonl(args.scheduler), read_jsonl(args.hooks), read_jsonl(args.tasks))
    except (EvidenceError, OSError) as exc:
        print(json.dumps({"ok": False, "observation_complete": False,
                          "real_response_wakeup_identified": False, "error": str(exc),
                          **getattr(exc, "details", {})}, sort_keys=True))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
