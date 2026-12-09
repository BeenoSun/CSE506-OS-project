"""Recover observed, phase-classified wakeups from the frozen Follow-up 03 loader."""
from collections import Counter

PHASE = {1: "RESPONSE_READY", 2: "REQUEST_READY"}


def need(condition):
    if not condition:
        raise ValueError("invalid scheduler archive")


def integer(n):
    return type(n) is int and n >= 0


def queue_histogram(row):
    last = row["last_bin"]
    need(integer(last) and last <= 128)
    result = {k: row[k] for k in ("samples", "both_nonempty", "read_errors", "last_bin")}
    need(all(integer(v) for v in result.values()))
    for label, total in (("all", row["samples"]), ("both", row["both_nonempty"])):
        result[label] = {}
        for queue in ("normal", "preferred"):
            bins = row[label][queue]
            need(len(bins) == last + 1 and all(integer(n) for n in bins) and sum(bins) == total)
            result[label][queue] = bins
    result["max"] = {mode: {queue: row["max"][mode][queue] for queue in ("normal", "preferred")}
                     for mode in ("all", "both")}
    need(all(integer(v) for d in result["max"].values() for v in d.values()))
    return result


def scheduler_rows(stream, trial):
    """Pair every captured classified enqueue, including normal-queue admissions."""
    arm = trial["policy_evidence"]
    by_pid = {a["pid"]: a for a in trial["agents"] if "pid" in a}
    pairs, windows, totals = {}, {}, Counter()
    unpublished, not_classified = {}, Counter()
    queue, final = None, None
    policy_events = [] if trial.get("sensitivity") else None
    for row in stream:
        kind = row["type"]
        if kind == "runtime_trace":
            boundary = row["kind"]
            need(boundary in ("enqueue", "running"))
            totals[boundary] += 1
            candidate = row["wake_candidate"]
            if not candidate:
                if boundary == "enqueue":
                    not_classified[(row["wake_stack_id"], row["window_id"], row["waker_pid"],
                                    row["waker_start_ticks"])] += 1
                continue
            need(candidate in PHASE)
            key = row["seq"]
            need(integer(key) and key > 0)
            pair = pairs.setdefault(key, {})
            need(boundary not in pair)
            pair[boundary] = row
        elif kind == "policy_event" and policy_events is not None:
            policy_events.append({k: row[k] for k in ("kind", "window_id", "pid", "tid", "candidate", "activation_ns",
                                  "ts_ns", "waking_ns", "enq_flags", "revision", "ordinal", "remaining_before",
                                  "remaining_after", "signal_ns")})
        elif kind == "runtime_marker" and row.get("action") == "BEGIN" and row.get("result") == "OK":
            wid = row["window_id"]
            need(wid not in windows)
            windows[wid] = row
        elif kind == "queue_depths":
            need(queue is None)
            queue = queue_histogram(row)
        elif kind == "wake_class_publication":
            stack, cls = row["stack_id"], row["class_id"]
            need(integer(stack) and cls in PHASE and stack not in unpublished)
            unpublished[stack] = cls
        elif kind == "stats":
            final = row["stats"]
    need(queue and final and final == arm["final_stats"])
    need(all(queue[k] == arm["queue_depths"][k] for k in ("samples", "both_nonempty", "read_errors", "max")))
    events = []
    phases = {p: {"classified": 0, "matched": 0, "preferred": 0} for p in PHASE.values()}
    counter = {k: 0 for k in ("classified_enqueues", "matched", "unmatched_running", "orphan_running", "invalid")}
    for seq, pair in sorted(pairs.items()):
        if "enqueue" not in pair:
            counter["orphan_running"] += 1
            continue
        enq = pair["enqueue"]
        wid, pid, tid = (enq[k] for k in ("window_id", "pid", "tid"))
        phase = PHASE[enq["wake_candidate"]]
        agent, start = by_pid.get(pid), windows.get(wid)
        wake, enqueue = enq["waking_ns"], enq["ts_ns"]
        preferred = enq["boosted"]
        need(type(preferred) is bool)
        counter["classified_enqueues"] += 1
        phases[phase]["classified"] += 1
        phases[phase]["preferred"] += int(preferred)
        if not (agent and start and start["target_pid"] == pid and
                start["phase"] == (1 if phase == "RESPONSE_READY" else 3) and
                start["published_ns"] <= wake <= enqueue and integer(tid) and tid > 0 and
                integer(enq["enq_flags"]) and enq["enq_flags"] & 1 and
                agent["started_ns"] <= wake <= agent["finished_ns"]):
            counter["invalid"] += 1
            continue
        event = {"instance_id": agent["instance_id"], "phase": phase, "pid": pid, "tid": tid,
                 "window_id": wid, "seq": seq, "waking_ns": wake, "enqueue_ns": enqueue,
                 "preferred": preferred, "running_ns": None, "latency_ns": None}
        if "running" not in pair:
            counter["unmatched_running"] += 1
        else:
            run = pair["running"]
            if (any(enq[k] != run[k] for k in ("window_id", "pid", "tid", "waking_ns", "boosted", "wake_candidate"))
                    or not enqueue <= run["ts_ns"] <= agent["finished_ns"]):
                counter["invalid"] += 1
                continue
            event.update(running_ns=run["ts_ns"], latency_ns=run["ts_ns"] - wake)
            counter["matched"] += 1
            phases[phase]["matched"] += 1
        events.append(event)
    counter.update(unclassified_enqueues=totals["enqueue"] - counter["classified_enqueues"],
                   observed_enqueues=totals["enqueue"], observed_runs=totals["running"])
    for k in ("runtime_budget_exhausted", "runtime_trace_dropped", "runtime_wake", "runtime_running",
              "policy_dropped", "trace_dropped"):
        need(integer(final[k]))
        counter[k] = final[k]
    summary = arm["wake_classifier_summary"]
    need(phases["RESPONSE_READY"]["classified"] == summary["tcp_candidates"]
         and phases["REQUEST_READY"]["classified"] == summary["exit_pipe_candidates"])
    cold = Counter()
    for (stack, wid, waker_pid, ticks), n in not_classified.items():
        window = windows.get(wid, {})
        cls = unpublished.get(stack)
        if stack < 0:
            cold["missing_stack_or_error"] += n
        elif cls is None:
            cold["no_class_published_for_stack"] += n
        elif cls == 1 and window.get("phase") == 1:
            cold["late_RESPONSE_READY"] += n
        elif (cls == 2 and window.get("phase") == 3 and ticks > 0 and
              (waker_pid, ticks) == (window.get("opener_pid"), window.get("opener_start_ticks"))):
            cold["late_REQUEST_READY"] += n
        else:
            cold["stack_does_not_match_phase_or_opener"] += n
    return {"status": "observed", "wake_events": events, "coverage": counter,
            "phase_counts": phases, "queue_depths": queue, "zero_candidate_retrospective": dict(cold),
            "policy_accounting": arm["policy_accounting"], "classifier": summary,
            "observations_per_window": arm["observations_per_window"],
            **({"sensitivity_events": policy_events} if policy_events is not None else {})}
