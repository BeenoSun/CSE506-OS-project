"""A fixed, post-launch EEVDF pressure window, independent of full-run correctness."""
from hashlib import sha256
import os
from pathlib import Path
import time

from benchmark_budget import encode_request
from benchmark_e2e_git_metadata import PROOF as GIT_PROOF, verified_git_exchanges
from benchmark_e2e_observe import cpu_snapshot, pressure_summary, scheduler_matches, scheduler_state
from benchmark_protocol import NATIVE_PROFILE
from benchmark_tape import read_tape_with_digest
from replay_http_treatment import treatment_digest
from replay_tape import frame_bytes
from verify_real_demo import read_jsonl


DURATION_NS = 12_000_000_000
# A delayed sampler cannot substitute a materially longer or later interval.
CLOCK_TOLERANCE_NS = 100_000_000


class WindowError(ValueError):
    """Only fixed reasons raised by this module enter the public report."""


def need(condition, reason):
    if not condition:
        raise WindowError(reason)


def _live_members(pids, cpus):
    from benchmark_e2e_policy import verify_task
    members = []
    for pid in pids:
        parts = (Path("/proc") / str(pid) / "stat").read_bytes().rsplit(b") ", 1)[1].split()
        need(parts[0] not in (b"Z", b"X") and verify_task(pid, "B1", cpus)["ok"], "window_member_unavailable")
        members.append((pid, int(parts[19])))
    return members


def sample_window(cpus, service_cpu, pids):
    """Run on a dedicated service thread, in parallel with the real native reapers."""
    os.sched_setaffinity(0, {service_cpu})
    need(os.sched_getaffinity(0) == {service_cpu} and os.sched_getscheduler(0) == os.SCHED_OTHER,
         "window_sampler_placement")
    before = scheduler_state()
    members = _live_members(pids, cpus)
    begin = cpu_snapshot(cpus)
    deadline = begin["ns"] + DURATION_NS
    while (remaining := deadline - time.monotonic_ns()) > 0:
        time.sleep(remaining / 1e9)
    end = cpu_snapshot(cpus)
    need(members == _live_members(pids, cpus), "window_member_lifetime_changed")
    return begin, end, before, scheduler_state()


def _int(x):
    return type(x) is int and x >= 0


def initial_exchange(row, exchange, workspace, head):
    """Authenticate the initial request, optional Git proof and actual delivered SSE stream."""
    ordinary = {"type", "mode", "index", "request_ns", "headers_ns", "complete_ns", "frames",
                "serving_tid", "cpu_affinity", "request_sha256", "request_components",
                "http_safety_treatment_sha256", GIT_PROOF}
    need(not set(row) - ordinary and row["index"] == 0 and
         row["request_sha256"] == sha256(encode_request(exchange["request"])).hexdigest() and
         row["request_components"] == exchange["request_components"], "initial_request_unverified")
    git = verified_git_exchanges([exchange], [row], workspace, head, True)
    expected = list(frame_bytes(exchange))
    observed = row["frames"]
    limit = row["complete_ns"] - row["request_ns"]
    last = row["headers_ns"]
    need(_int(last) and exchange["headers_ns"] <= last <= limit and expected and
         len(observed) == len(expected), "initial_stream_unverified")
    for (offset, data), frame in zip(expected, observed):
        stamp = frame.get("actual_ns")
        need(set(frame) == {"target_ns", "actual_ns", "sha256"} and frame["target_ns"] == offset and
             frame["sha256"] == sha256(data).hexdigest() and _int(stamp) and max(last, offset) <= stamp <= limit,
             "initial_stream_unverified")
        last = stamp
    treatment = exchange.get("http_safety_treatment")
    need(row.get("http_safety_treatment_sha256") == (treatment_digest(treatment) if treatment else None),
         "initial_stream_unverified")
    return git


def session_window(slot, bounds, rows, exchanges):
    begin, end = bounds
    started, finished = slot.child.started_ns, slot.child.finished_ns
    need(_int(started) and _int(finished) and started <= begin < end <= finished,
         "native_lifetime_did_not_cover_window")
    first, final = rows[0], rows[-1]
    need(first["type"] == "server_start" and first.get("source") == "tape" and
         first.get("instance") == slot.paths.instance and first.get("workflow_profile") == NATIVE_PROFILE and
         first.get("model") == "gpt-6.2-sol" and first.get("effort") == "medium" and
         first.get("reasoning_mode") == "standard" and
         final["type"] == "summary" and all(row.get("mode") == "replay" for row in rows) and
         _int(final.get("outbound_post_attempts")) and final["outbound_post_attempts"] == 0 and
         all("api_usage" not in row and "api_request" not in row and "api_budget" not in row for row in rows),
         "offline_session_unverified")
    need(_int(first.get("monotonic_ns")) and _int(final.get("monotonic_ns")) and
         first["monotonic_ns"] <= started <= finished <= final["monotonic_ns"] and
         all(first.get(k) == final.get(k) and _int(first.get(k)) for k in
             ("pid", "uid", "start_ticks", "scheduler_policy")) and first["uid"] > 0 and
         first["scheduler_policy"] == 0 and first.get("cpu_affinity") == final.get("cpu_affinity") == [slot.service_cpu],
         "relay_lifetime_unverified")
    count = rejected = admitted = 0
    verified_git = None
    previous = started
    for row in rows[1:-1]:
        need(row.get("index") == count, "invalid_relay_sequence")
        need("outbound_post_attempts" not in row or (_int(row["outbound_post_attempts"])
             and row["outbound_post_attempts"] == 0), "offline_session_unverified")
        if row["type"] == "divergence":
            timestamp = row.get("rejected_ns")
            need(_int(timestamp) and previous <= timestamp <= final["monotonic_ns"], "rejection_time_unverified")
            need(timestamp > end, "request_rejected_by_window_end")
            rejected += 1
            continue
        need(row["type"] == "exchange" and rejected == 0 and count < len(exchanges), "invalid_relay_sequence")
        arrival, header, complete = (row.get(k) for k in ("request_ns", "headers_ns", "complete_ns"))
        need(all(_int(x) for x in (arrival, header, complete)) and
             previous <= arrival <= arrival + header <= complete <= finished and
             row.get("serving_tid") == first["pid"] and row.get("cpu_affinity") == [slot.service_cpu],
             "invalid_exchange_time")
        if arrival + header <= end:
            admitted += 1
            if count == 0:
                verified_git = initial_exchange(row, exchanges[0], slot.paths.workspace, slot.head)
        previous = complete
        count += 1
    need(_int(final.get("requests")) and _int(final.get("errors")) and final["requests"] == count and
         final["errors"] == rejected and final.get("expected") == len(exchanges), "invalid_relay_sequence")
    need(admitted > 0 and verified_git is not None, "no_validated_initial_exchange_by_window_end")
    return {"instance_id": slot.paths.instance, "admitted_before_end": admitted,
            "verified_initial_exchange": True, "verified_initial_git": bool(verified_git),
            "zero_outbound": True, "native_covered_window": True}


def window_receipt(capture, observer, report, slots, name, worker_count):
    result = {"eligible": False, "duration_ns": DURATION_NS, "agents": []}
    try:
        if isinstance(capture, WindowError):
            raise capture
        need(capture is not None and observer is not None, "window_not_captured")
        begin, end, before, after = capture
        start, stop = begin["ns"], end["ns"]
        result.update(start_ns=start, end_ns=stop, elapsed_ns=stop - start)
        need(DURATION_NS <= stop - start <= DURATION_NS + CLOCK_TOLERANCE_NS, "window_elapsed_outside_tolerance")
        need(scheduler_matches(before, after, "B1"), "window_scheduler_unverified")
        need(slots and all(s.child and _int(s.child.started_ns) for s in slots) and
             0 <= start - max(s.child.started_ns for s in slots) <= CLOCK_TOLERANCE_NS, "window_start_not_aligned")
        obs, policy = report.get("observer") or {}, report.get("policy_evidence") or {}
        need(not report.get("infrastructure_error") and obs.get("ok") is True and
             obs.get("policy") == "B1" and obs["enrollment"]["ok"] is True and
             policy.get("policy") == "B1" and policy.get("design_hooks_enabled") is False and
             policy.get("cleanup_ok") is True and policy["before"] == policy["active"] == policy["after"] and
             policy["before"]["state"] == "disabled" and policy["before"]["enable_seq"] == before["enable_seq"] and
             set(report["cleanup"]) == {s.paths.instance for s in slots} and all(report["cleanup"].values()),
             "trial_enrollment_or_cleanup_unverified")
        workers = report["background"]
        need(len(workers) == worker_count and all(
            w["enrollment"]["ok"] is True and w["policy"] == 0 and w["stopped_by_driver"] is True and
            w["cpu_ns"] > 0 and w["iterations"] > 0 and w["started_ns"] <= start < stop <= w["finished_ns"]
            for w in workers), "worker_window_unverified")
        pressure = pressure_summary(begin, end, observer.samples, observer.interval)
        need(pressure["sample_count"] > 0 and pressure["busy_fraction"] is not None and
             (pressure["counters_available"] or pressure["runnable_fallback_available"]), "window_pressure_unverified")
        result["pressure"] = pressure
        for slot in slots:
            exchanged, digest = read_tape_with_digest(slot.paths.tape, slot.paths.instance,
                                                      workflow_profile=NATIVE_PROFILE)
            need(digest == slot.stamp, "frozen_tape_changed")
            rows = read_jsonl(slot.paths.task / (name + "-relay/journal.jsonl"))
            result["agents"].append(session_window(slot, (start, stop), rows, exchanged))
        result.update(eligible=True, reason="verified_calibration_window")
    except WindowError as exc:
        result["reason"] = str(exc)
    except (OSError, ValueError, TypeError, RuntimeError, KeyError, IndexError):
        result["reason"] = "window_evidence_unverified"
    return result
