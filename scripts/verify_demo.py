#!/usr/bin/env python3
"""Check recorded first-wakeup timing and policy evidence, not a speedup claim.

This verifies consistency of captured logs; it cannot authenticate invented logs.
The kernel run and retained source hashes remain necessary evidence provenance.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

PHASES = ("REQUEST_READY", "RESPONSE_READY")
COUNTERS = ("init", "exit", "select_cpu", "enqueue", "dispatch", "running",
            "normal_enqueue", "boost_request_ready", "boost_response_ready", "expired",
            "no_credit", "id_mismatch", "normal_dispatch", "boost_dispatch",
            "fairness_turn", "wake_observed", "nonwake", "trace_dropped")


class EvidenceError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise EvidenceError(message)


def integer(value):
    return isinstance(value, int) and not isinstance(value, bool)


def read_jsonl(path):
    rows = []
    for number, line in enumerate(Path(path).read_text().splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise EvidenceError(f"{path}:{number}: invalid JSON: {exc}") from exc
        require(isinstance(row, dict), f"{path}:{number}: expected JSON object")
        rows.append(row)
    require(rows, f"empty log: {path}")
    return rows


def verify(scheduler, workload, no_boost=False):
    require(not any(r.get("type") == "error" for r in scheduler + workload), "error record found")
    attached = [r for r in scheduler if r.get("type") == "attached"]
    require(len(attached) == 1 and attached[0].get("name") == "agent_demo", "missing custom attachment")
    require(attached[0].get("boosts_enabled") is (not no_boost), "boost mode mismatch")
    detached = [r for r in scheduler if r.get("type") == "detached"]
    require(len(detached) == 1 and detached[0].get("normal") is True and
            detached[0].get("exit_code") == 0, "missing graceful detach")
    snapshots = [r.get("stats") for r in scheduler if r.get("type") == "stats"]
    require(snapshots, "missing BPF counter snapshots")
    previous = dict.fromkeys(COUNTERS, 0)
    for snapshot in snapshots:
        require(isinstance(snapshot, dict), "stats must be an object")
        for key in COUNTERS:
            value = snapshot.get(key)
            require(integer(value) and value >= previous[key], f"invalid or decreasing counter: {key}")
        previous = snapshot
    counters = snapshots[-1]
    for key in ("init", "exit", "enqueue", "dispatch", "running", "normal_enqueue", "normal_dispatch"):
        require(counters[key] > 0, f"no observed custom callback/queue activity: {key}")
    require(counters["id_mismatch"] == 0, "process association mismatch observed")
    require(counters["trace_dropped"] == 0, "kernel trace loss prevents timing verification")
    boosts = counters["boost_request_ready"] + counters["boost_response_ready"]
    require(counters["enqueue"] == counters["normal_enqueue"] + boosts,
            "enqueue classification accounting mismatch")
    require(counters["boost_dispatch"] == boosts, "preferred admissions did not all dispatch")
    if no_boost:
        require(boosts == 0, "disabled policy still boosted")
    else:
        for key in ("boost_request_ready", "boost_response_ready", "fairness_turn"):
            require(counters[key] > 0, f"missing observed preference/fairness: {key}")

    starts = [r for r in workload if r.get("type") == "start"]
    summaries = [r for r in workload if r.get("type") == "summary"]
    require(len(starts) == len(summaries) == 1, "missing or repeated workload start/summary")
    start, summary = starts[0], summaries[0]
    require(start.get("synthetic") is True and summary.get("synthetic") is True and
            summary.get("ok") is True, "workload not successful and explicitly synthetic")
    require(start.get("scheduler") == "agent_demo", "workload did not observe custom scheduler")
    producer = start.get("producer_pid")
    require(integer(producer) and producer > 0, "missing producer identity")
    for key in ("agents", "workers"):
        require(integer(start.get(key)) and start[key] > 0 and summary.get(key) == start[key],
                f"invalid population: {key}")
    require(integer(start.get("cpu")) and start["cpu"] >= 0 and summary.get("cpu") == start["cpu"],
            "invalid contention CPU")
    workers = [r for r in workload if r.get("type") == "worker"]
    total = start["agents"] + start["workers"]
    require(len(workers) == total and summary.get("completed_workers") == total,
            "not all workers completed")
    agents, seen = {}, set()
    kinds = Counter()
    for worker in workers:
        pid, kind = worker.get("pid"), worker.get("kind")
        require(integer(pid) and pid > 0 and pid not in seen and pid != producer,
                "invalid, duplicated, or producer worker identity")
        seen.add(pid)
        require(kind in ("agent", "background"), "invalid worker kind")
        kinds[kind] += 1
        require(worker.get("completed") is True and worker.get("synthetic") is True,
                "worker incomplete or not synthetic")
        require(worker.get("policy") == 7 and worker.get("cpu") == start["cpu"],
                "worker did not join shared-CPU SCHED_EXT contention")
        require(integer(worker.get("rounds")) and worker["rounds"] > 0 and
                integer(worker.get("cpu_ns")) and worker["cpu_ns"] > 0,
                "worker made no measured CPU progress")
        require(worker.get("controller_socket") is False,
                "target used controller ACK path rather than separate producer")
        events = worker.get("events")
        require(isinstance(events, dict), "missing worker event counts")
        for phase in PHASES:
            expected = worker["rounds"] if kind == "agent" else 0
            require(integer(events.get(phase)) and events[phase] == expected, "worker event count mismatch")
        if kind == "agent":
            agents[pid] = worker
    require(kinds["agent"] == start["agents"] and kinds["background"] == start["workers"],
            "worker kind counts differ from declared population")

    # Match accepted producer publications to target releases, not helper PIDs.
    event_rows = [r for r in scheduler if r.get("type") == "event"]
    publications = {}
    commands = Counter()
    for event in event_rows:
        pid, phase, status = event.get("pid"), event.get("phase"), event.get("result")
        require(integer(pid) and pid in agents and event.get("owner_pid") == producer,
                "controller event has wrong target or producer identity")
        commands[(pid, phase)] += 1
        if phase in PHASES:
            require(status == "OK", "readiness publication was not accepted")
            eid = event.get("event_id")
            require(integer(eid) and eid > 0 and eid not in publications, "invalid or duplicate event ID")
            publications[eid] = event
        elif phase in ("REGISTER", "CLEAR"):
            require(status == "OK", "registration/cleanup failed")
        else:
            require(phase in ("LOCAL", "RETURN") and status == "ERR unsupported event" and
                    event.get("event_id") == 0, "coarse or unknown signal was not rejected")
    for pid in agents:
        for phase in ("REGISTER", "CLEAR", "LOCAL", "RETURN"):
            require(commands[(pid, phase)] == 1, f"missing or repeated {phase} control for {pid}")
        for phase in PHASES:
            require(commands[(pid, phase)] == agents[pid]["events"][phase], "publication/worker counts differ")
    rejected = Counter((r.get("pid"), r.get("phase")) for r in workload
                       if r.get("type") == "rejected" and r.get("result") == "ERR unsupported event")
    require(rejected == Counter({(pid, phase): 1 for pid in agents for phase in ("LOCAL", "RETURN")}),
            "coarse signal rejection was not observed by producer")

    traces = {}
    for trace in (r for r in scheduler if r.get("type") == "trace"):
        eid, kind = trace.get("event_id"), trace.get("kind")
        require(integer(eid) and eid in publications and kind in ("enqueue", "running"),
                "unassociated or invalid kernel trace")
        require((eid, kind) not in traces, "duplicate first-wake/first-running trace")
        traces[(eid, kind)] = trace
    phase_stages = {(pid, phase): [] for pid in agents for phase in PHASES}
    for row in (r for r in workload if r.get("type") == "stage"):
        stage_phase = {"tool_results_ready": "REQUEST_READY", "request_submitted": "RESPONSE_READY"}.get(row.get("stage"))
        if stage_phase:
            key = (row.get("pid"), stage_phase)
            require(key in phase_stages and integer(row.get("ts_ns")) and row["ts_ns"] > 0,
                    "invalid agent progress-stage provenance")
            require(row.get("round") == len(phase_stages[key]), "progress stages lost or repeated a round")
            phase_stages[key].append(row["ts_ns"])
    for (pid, _), stages in phase_stages.items():
        require(len(stages) == agents[pid]["rounds"], "progress-stage count differs from completed rounds")
    stage_offsets = Counter()
    releases, phase_counts, examples = {}, Counter(), {}
    ordinary = Counter()
    for release in (r for r in workload if r.get("type") == "release"):
        pid, phase, eid = release.get("pid"), release.get("phase"), release.get("event_id")
        require(pid in agents and release.get("synthetic") is True, "invalid release target")
        for key in ("blocked_observed_ns", "wake_before_ns", "wake_after_ns", "evidence_ns", "fd"):
            require(integer(release.get(key)) and release[key] >= 0, f"invalid release field: {key}")
        require(release["blocked_observed_ns"] <= release["wake_before_ns"] <= release["wake_after_ns"],
                "target block/release order is invalid")
        if phase not in PHASES:
            require(phase in ("ORDINARY", "TEARDOWN") and eid == 0,
                    "coarse or unsupported release received an event")
            ordinary[(pid, phase)] += 1
            continue
        require(integer(eid) and eid in publications and eid not in releases, "missing/duplicate publication release")
        releases[eid] = release
        stage_key = (pid, phase)
        offset = stage_offsets[stage_key]
        require(offset < len(phase_stages[stage_key]), "release has no agent progress-stage evidence")
        stage_ns = phase_stages[stage_key][offset]
        stage_offsets[stage_key] += 1
        require(release["evidence_ns"] == stage_ns if phase == "REQUEST_READY" else
                release["evidence_ns"] > stage_ns, "readiness provenance does not match agent progress stage")
        event = publications[eid]
        require(event.get("pid") == pid and event.get("phase") == phase, "event/release target or phase mismatch")
        for key in ("published_ns", "committed_ns", "deadline_ns"):
            require(integer(event.get(key)) and event[key] > 0 and release.get(key) == event[key],
                    f"publication/release metadata mismatch: {key}")
        require(release["evidence_ns"] <= event["published_ns"] and
                release["blocked_observed_ns"] <= event["published_ns"] <= event["committed_ns"] <=
                release["wake_before_ns"], "signal was not published before target release")
        require((eid, "enqueue") in traces and (eid, "running") in traces,
                "missing first-wake or first-running trace")
        enqueue, running = traces[(eid, "enqueue")], traces[(eid, "running")]
        for trace in (enqueue, running):
            require(trace.get("pid") == pid and trace.get("tid") == pid and trace.get("phase") == phase,
                    "kernel trace has wrong target, thread or phase")
            require(integer(trace.get("ts_ns")) and trace["ts_ns"] > 0, "invalid kernel timestamp")
            require(trace.get("boosted") is (not no_boost), "wrong first-wake scheduling decision")
        require(integer(enqueue.get("enq_flags")) and enqueue["enq_flags"] & 1,
                "observed enqueue was not a wakeup")
        require(release["wake_before_ns"] <= enqueue["ts_ns"] <= running["ts_ns"],
                "kernel decision preceded intended release or running preceded enqueue")
        require(enqueue["ts_ns"] < event["deadline_ns"], "first wake missed signal expiry")
        phase_counts[phase] += 1
        examples.setdefault(phase, {"pid": pid, "event_id": eid, "published_ns": event["published_ns"],
                                   "committed_ns": event["committed_ns"], "wake_before_ns": release["wake_before_ns"],
                                   "enqueue_ns": enqueue["ts_ns"], "running_ns": running["ts_ns"],
                                   "boosted": not no_boost})
    require(set(releases) == set(publications) and len(traces) == 2 * len(publications),
            "unmatched publication, release or trace")
    require(ordinary == Counter({(pid, phase): 1 for pid in agents for phase in ("ORDINARY", "TEARDOWN")}),
            "missing ordinary or cleanup gate release")
    require(counters["wake_observed"] == len(publications), "first-wake counter does not match traced events")
    for phase, key in (("REQUEST_READY", "boost_request_ready"), ("RESPONSE_READY", "boost_response_ready")):
        require(phase_counts[phase] > 0, f"no verified {phase} event")
        require(counters[key] == (0 if no_boost else phase_counts[phase]), "preferred admission/event counts differ")
    return {"ok": True, "synthetic": True, "boosts_enabled": not no_boost,
            "cpu": start["cpu"], "completed_workers": total, "events_checked": len(publications),
            "phase_events": dict(phase_counts), "timing_examples": examples, "stats": counters,
            "claim": "producer publication precedes target wake enqueue and first running; no speedup claim"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scheduler", required=True)
    parser.add_argument("--workload", required=True)
    parser.add_argument("--no-boost", action="store_true")
    args = parser.parse_args()
    try:
        result = verify(read_jsonl(args.scheduler), read_jsonl(args.workload), args.no_boost)
    except (EvidenceError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
