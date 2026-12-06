#!/usr/bin/env python3
"""Verify restricted real coding-agent traces without inferring response readiness.

This checks retained evidence consistency, not the authenticity of arbitrary
input logs. Kernel wake context is not semantic network-response attribution.
"""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re
import sys

from verify_real_demo import (ANCESTOR_FIELDS, BRIDGE_FIELDS, COUNTERS, ENABLED_REAL_POLICIES, HOOK_FIELDS, REAL_POLICIES,
                              EvidenceError, integer, only, read_jsonl, require,
                              verify_real_accounting, verify_tasks)
from restricted_config import config_arguments, hosted_tool_settings

SHA256 = re.compile(r"[0-9a-f]{64}\Z")
PHASES = ("model", "tool", "continuation", "overlap")
LEASE_NS = 120_000_000_000
EXTRA_HOOK_FIELDS = {"tool_key", "tool_use_id", "tool_name", "command_sha256",
                     "tool_response_present", "guard", "activity", "bridges", "phase_before"}
POLICY_BRIDGE_FIELDS = {"action", "target_pid", "request_key", "boundary", "status", "send_ns",
                        "ack_ns", "sequence", "published_ns", "committed_ns"}


def hash_json(value):
    import hashlib
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                    ensure_ascii=True).encode()).hexdigest()


def verify_acceptance(agent, uid):
    result, fixture = agent["acceptance"], agent["fixture"]
    require(result.get("ok") is True and result.get("uid") == result.get("euid") == uid,
            "independent acceptance did not pass unprivileged")
    require(result.get("name") == fixture.get("name") and
            result.get("name") in ("intervals", "ledger", "ringbuffer"), "fixture identity mismatch")
    before, after = fixture.get("source_sha256"), result.get("implementation_sha256")
    implementation = fixture.get("implementation_files")
    require(isinstance(before, dict) and isinstance(after, dict) and
            isinstance(implementation, list) and implementation and set(after) == set(implementation),
            "missing fixture source provenance")
    require(all(isinstance(value, str) and SHA256.fullmatch(value)
                for value in list(before.values()) + list(after.values())), "invalid fixture source hash")
    changed = sorted(path for path in implementation if before.get(path) != after[path])
    require(changed and changed == sorted(result.get("changed_implementation", [])),
            "no independently accepted implementation change")
    checks = result.get("checks")
    require(isinstance(checks, list) and checks and any(c.get("kind") == "acceptance" for c in checks),
            "missing independent acceptance check")
    require(all(c.get("ok") is True and c.get("returncode") == 0 and c.get("timed_out") is False
                for c in checks), "independent acceptance check failed")
    return {"workload": result["name"], "changed_implementation": changed,
            "acceptance_checks": len(checks)}


def verify_kernel(scheduler, real_policy=None):
    attached, detached = only(scheduler, "attached"), only(scheduler, "detached")
    require(attached.get("name") == "agent_demo" and attached.get("boosts_enabled") is False,
            "restricted trial must use agent_demo with synthetic grants disabled")
    require(detached.get("normal") is True and detached.get("exit_code") == 0,
            "scheduler did not detach gracefully")
    return verify_real_accounting(scheduler, real_policy)


def verify_markers(scheduler, targets, uid, *, replay_model_leases=False):
    watches, windows = {}, {}
    for row in (r for r in scheduler if r.get("type") == "runtime_marker"):
        pid, action = row.get("target_pid"), row.get("action")
        require(row.get("result") == "OK" and row.get("boosted") is False,
                "controller rejected a phase marker")
        require(pid in targets and row.get("start_ticks") == targets[pid]["start_ticks"],
                "phase marker target lifetime mismatch")
        if action == "WATCH":
            require(pid not in watches and row.get("sender_uid") == 0 and integer(row.get("sender_pid"), 1),
                    "invalid privileged target registration")
            watches[pid] = row
            continue
        require(action in ("BEGIN", "END") and pid in watches and row.get("sender_uid") == uid,
                "unregistered or privileged phase marker")
        wid = row.get("window_id")
        require(integer(wid, 1) and isinstance(row.get("request_key"), str) and
                SHA256.fullmatch(row["request_key"]), "invalid phase window identity")
        require(all(integer(row.get(key), 1) for key in
                    ("sender_pid", "hook_entry_ns", "published_ns", "committed_ns")) and
                row["hook_entry_ns"] <= row["published_ns"] <= row["committed_ns"],
                "invalid phase publication interval")
        window = windows.setdefault(wid, {})
        require(action not in window, "duplicate phase marker")
        window[action] = row
    require(set(watches) == set(targets) and windows, "missing registered targets or phase windows")
    last_end = dict.fromkeys(targets, 0)
    for window in sorted(windows.values(), key=lambda w: w.get("BEGIN", {}).get("committed_ns", 0)):
        require(set(window) == {"BEGIN", "END"}, "unclosed phase window")
        begin, end = window["BEGIN"], window["END"]
        require(all(begin[key] == end[key] for key in ("target_pid", "request_key", "start_ticks")),
                "phase window identity changed")
        pid = begin["target_pid"]
        require(last_end[pid] <= begin["published_ns"] <= begin["committed_ns"] <= end["published_ns"],
                "overlapping controller windows for a target")
        require(end["committed_ns"] <= begin["published_ns"] + LEASE_NS or
                (replay_model_leases and begin.get("phase") == 1),
                "phase outlived the BPF observation lease")
        last_end[pid] = end["committed_ns"]
    return windows


def lease_coverage(scheduler):
    """Describe lease time in authenticated controller windows; overlaps across agents count separately.

    BEGIN publication and END commit are the outer bounds on actual map residency.
    observed_ns denotes time inside the lease, not a count of observed events.
    """
    begins = {r["window_id"]: r for r in scheduler
              if r["type"] == "runtime_marker" and r["action"] == "BEGIN"}
    ends = {r["window_id"]: r for r in scheduler
            if r["type"] == "runtime_marker" and r["action"] == "END"}
    require(begins and begins.keys() == ends.keys(), "incomplete window markers in lease coverage")
    windows = []
    enqueues = Counter(r["window_id"] for r in scheduler if r["type"] == "runtime_trace" and r["kind"] == "enqueue")
    for wid, begin in sorted(begins.items()):
        end = ends[wid]
        start_ns, end_ns = begin["published_ns"], end["committed_ns"]
        deadline = start_ns + LEASE_NS
        require(start_ns <= begin["committed_ns"] <= end["published_ns"] <= end_ns, "invalid lease window")
        windows.append({"window_id": wid, "pid": begin["target_pid"], "phase": begin.get("phase"),
                        "begin_ns": start_ns, "end_ns": end_ns, "deadline_ns": deadline,
                        "hook_interval_ns": end["hook_entry_ns"] - begin["hook_entry_ns"],
                        "closing_hook_entry_ns": end["hook_entry_ns"], "end_publication_ns": end["published_ns"],
                        "unobserved_before_closing_hook_ns": max(0, end["hook_entry_ns"] - deadline),
                        "unobserved_before_end_publication_ns": max(0, end["published_ns"] - deadline),
                        "observed_ns": min(end_ns, deadline) - start_ns,
                        "unobserved_ns": max(0, end_ns - deadline), "retained_enqueue_count": enqueues[wid]})
    missing = sum(w["unobserved_ns"] for w in windows)
    return {"complete": missing == 0, "lease_ns": LEASE_NS, "windows": windows,
            "unobserved_ns": missing, "observed_ns": sum(w["observed_ns"] for w in windows)}


def verify_pairs(scheduler, windows, stats, real_policy=None, *, replay_model_leases=False):
    traces = defaultdict(dict)
    admissions = defaultdict(list)
    for i, row in enumerate(scheduler):
        if row.get("type") == "policy_event" and row.get("kind") == "admit":
            require(all(integer(row.get(k)) for k in ("pid", "tid", "ts_ns", "waking_ns", "enq_flags")),
                    "invalid preferred admission identity or timestamp")
            admissions[row["pid"], row["tid"], row["enq_flags"]].append((i, row))
    for row in (r for r in scheduler if r.get("type") == "runtime_trace"):
        wid, seq, kind = row.get("window_id"), row.get("seq"), row.get("kind")
        require(wid in windows and integer(seq, 1) and kind in ("enqueue", "running"),
                "unassociated kernel phase trace")
        require(kind not in traces[seq], "duplicate kernel phase trace")
        require(row.get("pid") == windows[wid]["BEGIN"]["target_pid"] and
                all(integer(row.get(k), 1) for k in ("tid", "ts_ns", "waking_ns")) and
                all(integer(row.get(k)) for k in ("waker_pid", "waker_tid")),
                "kernel phase trace target or provenance mismatch")
        require(type(row.get("boosted")) is bool and (not row["boosted"] or real_policy in ENABLED_REAL_POLICIES)
                and integer(row.get("enq_flags")) and row["enq_flags"] & 1,
                "phase trace has an invalid preference decision or is not a wakeup enqueue")
        traces[seq][kind] = row
    require(traces, "missing live target wake/running pairs")
    by_window = defaultdict(list)
    races = Counter()
    matched_admissions = set()
    for pair in traces.values():
        require(set(pair) == {"enqueue", "running"}, "incomplete kernel phase trace pair")
        enq, run = pair["enqueue"], pair["running"]
        require(all(enq[key] == run[key] for key in
                    ("window_id", "seq", "pid", "tid", "waking_ns", "waker_pid", "waker_tid", "enq_flags", "boosted")),
                "kernel phase pair identity mismatch")
        window = windows[enq["window_id"]]
        begin, end = window["BEGIN"], window["END"]
        require(begin["published_ns"] <= enq["waking_ns"] < begin["published_ns"] + LEASE_NS and
                enq["waking_ns"] <= enq["ts_ns"] <= run["ts_ns"], "invalid phase wake/run ordering")
        if replay_model_leases:
            # Enqueue emits after its in-kernel eligibility check. We cannot independently
            # time that check if emission straddles expiry, so decline that pair.
            require(enq["ts_ns"] < begin["published_ns"] + LEASE_NS,
                    "replay enqueue record reaches or exceeds BPF observation lease")
        # The admission callback runs before the in-window trace is emitted. A
        # zero admission waking_ns can occur across a phase change. Off-window
        # enqueues and slice re-enqueues have no corresponding runtime pair.
        matches = [i for i, event in admissions[enq["pid"], enq["tid"], enq["enq_flags"]]
                   if enq["waking_ns"] <= event["ts_ns"] <= enq["ts_ns"] and
                   event["waking_ns"] in (0, enq["waking_ns"])]
        require(len(matches) == int(enq["boosted"]) and not matched_admissions.intersection(matches),
                "runtime wake preference decision differs from preferred admission evidence")
        matched_admissions.update(matches)
        races["waking_before_begin_commit"] += int(enq["waking_ns"] < begin["committed_ns"])
        races["enqueue_before_begin_commit"] += int(enq["ts_ns"] < begin["committed_ns"])
        races["waking_after_end_commit"] += int(enq["waking_ns"] > end["committed_ns"])
        races["enqueue_after_end_commit"] += int(enq["ts_ns"] > end["committed_ns"])
        races["running_after_end_commit"] += int(run["ts_ns"] > end["committed_ns"])
        by_window[enq["window_id"]].append(pair)
    require(stats["runtime_wake"] == stats["runtime_running"] == len(traces),
            "runtime counters differ from retained complete pairs")
    for pairs in by_window.values():
        pairs.sort(key=lambda p: p["enqueue"]["ts_ns"])
    return by_window, dict(races)


def hook_identity(row, target, uid, real_policy=None):
    allowed = (HOOK_FIELDS - {"bridge"}) | EXTRA_HOOK_FIELDS
    if real_policy is not None:
        allowed.add("policy_bridge")
    require(set(row) <= allowed,
            "hook contains a non-allowlisted field")
    require(row.get("type") == "codex_hook" and row.get("schema_version") == 1 and
            row.get("synthetic") is False and row.get("valid_json") is True and
            row.get("input_too_large") is False and row.get("uid") == row.get("euid") == uid,
            "invalid or privileged hook identity")
    require(isinstance(row.get("request_key"), str) and SHA256.fullmatch(row["request_key"]),
            "missing logical request identity")
    times = [row.get("entry_ns"), row.get("parsed_ns"), row.get("write_ns")]
    require(all(integer(t, 1) for t in times) and times == sorted(times), "invalid hook timestamps")
    ancestors = row.get("ancestors")
    require(isinstance(ancestors, list) and ancestors and
            all(isinstance(p, dict) and set(p) <= ANCESTOR_FIELDS for p in ancestors),
            "invalid hook ancestry metadata")
    pid = target["pid"]
    position = next((i for i, p in enumerate(ancestors) if p.get("pid") == pid), None)
    require(position is not None and position > 0 and ancestors[0].get("pid") == row.get("pid"),
            "hook is not a target descendant")
    chain = ancestors[:position + 1]
    require(all(p.get("uid") == uid and integer(p.get("start_ticks"), 1) for p in chain) and
            all(child.get("ppid") == parent.get("pid") for child, parent in zip(chain, chain[1:])),
            "hook ancestry crosses UID or is discontinuous")
    require(chain[-1].get("exe") == "codex" and chain[-1].get("start_ticks") == target["start_ticks"],
            "hook target lifetime or executable mismatch")
    nearest = next((p for p in ancestors[1:] if p.get("exe") == "codex"), None)
    require(row.get("nearest_codex_ancestor") == nearest, "nearest Codex ancestor mismatch")


def verify_hooks(hooks, target, uid, windows, paired, real_policy=None):
    require(hooks, "missing real coding-agent hooks")
    model, tool, continuation = None, None, False
    phase, active_window, sequence = None, None, 0
    starts = Counter()
    denials = Counter()
    tool_names = Counter()
    requests, tools_completed = [], []
    previous_write = 0
    stop_count = 0
    for index, row in enumerate(hooks, start=1):
        hook_identity(row, target, uid, real_policy)
        require(row["write_ns"] >= previous_write, "hook log does not follow serialized state order")
        previous_write = row["write_ns"]
        event = row.get("event")
        require(event in ("PreModelRequest", "PostModelRequest", "PreToolUse", "PostToolUse", "Stop"),
                "unexpected or subagent hook event")
        require(row.get("phase_before") == phase, "hook phase-before state mismatch")
        guard = row.get("guard")
        require(isinstance(guard, dict) and set(guard) ==
                {"decision", "reason", "model_overlap", "tool_overlap", "phase_overlap", "violations"},
                "invalid tool guard metadata")
        require(guard.get("violations") == [], "hook reports a workflow violation")
        require(guard.get("model_overlap") is False, "overlapping model requests")
        if event == "PreToolUse":
            require(guard.get("tool_overlap") is (tool is not None), "tool overlap flag mismatch")
        else:
            require(guard.get("tool_overlap") is False, "unexpected tool overlap flag")
        if event in ("PreToolUse", "PostToolUse"):
            # Missing identity is permitted only for a rejected attempt, which
            # never opens a tool interval and may have no PostToolUse.
            if guard.get("decision") != "deny":
                require(all(isinstance(row.get(k), str) and SHA256.fullmatch(row[k])
                            for k in ("tool_key", "tool_use_id")), "missing accepted tool identity")
            if "command_sha256" in row:
                require(SHA256.fullmatch(row["command_sha256"]), "invalid command metadata hash")
            require(type(row.get("tool_response_present")) is bool, "missing tool response metadata")
        if event == "PreModelRequest":
            require(model is None and guard.get("decision") == "observe", "overlapping accepted model attempts")
            model = row
            starts["models"] += 1
            continuation = False
        elif event == "PostModelRequest":
            require(model is not None and model["request_key"] == row["request_key"] and
                    model["entry_ns"] <= row["entry_ns"] and
                    row.get("status") in ("completed", "failed", "cancelled"), "unmatched model outcome")
            requests.append((model, row))
            model = None
        elif event == "PreToolUse":
            decision = guard.get("decision")
            require(decision in ("allow", "deny"), "invalid tool guard decision")
            if decision == "allow":
                require(tool is None and guard.get("reason") == "ok" and
                        row.get("tool_name") in ("Bash", "apply_patch", "update_plan"),
                        "overlapping or disallowed accepted tool")
                tool = row
                continuation = False
                starts["tools"] += 1
                tool_names[row["tool_name"]] += 1
            else:
                reason = guard.get("reason")
                require(isinstance(reason, str) and re.fullmatch(r"[a-z_]{1,80}", reason) and reason != "ok",
                        "invalid rejected-tool reason")
                denials[reason] += 1
        elif event == "PostToolUse":
            require(tool is not None and all(tool[k] == row.get(k) for k in
                    ("tool_key", "tool_use_id", "tool_name")) and
                    tool["entry_ns"] <= row["entry_ns"], "unmatched accepted tool outcome")
            tools_completed.append((tool, row))
            tool = None
            continuation = True
        else:
            require(model is None and tool is None, "stop with outstanding work")
            continuation = False
            stop_count += 1
        if event != "PreToolUse":
            require(guard.get("decision") == "observe" and guard.get("reason") == "ok",
                    "unexpected non-tool guard decision")
        desired = ("overlap" if model and tool else "model" if model else "tool" if tool
                   else "continuation" if continuation else None)
        require(guard.get("phase_overlap") is bool(model and tool), "phase overlap flag mismatch")
        expected = []
        if desired != phase:
            if phase:
                expected.append(("END", phase, active_window))
            if desired:
                expected.append(("BEGIN", desired, None))
        bridges = row.get("bridges")
        require(isinstance(bridges, list) and len(bridges) == len(expected), "missing or extra phase transitions")
        previous_ack = row["parsed_ns"]
        if real_policy is not None:
            policy = row.get("policy_bridge")
            require(isinstance(policy, dict) and set(policy) == POLICY_BRIDGE_FIELDS and
                    policy["status"] == "ok" and policy["action"] == "POLICY" and
                    integer(policy["sequence"], 1) and policy["sequence"] == index and
                    policy["target_pid"] == target["pid"] and isinstance(policy["request_key"], str) and
                    SHA256.fullmatch(policy["request_key"]) and isinstance(policy["boundary"], str),
                    "invalid authenticated policy bridge")
            times = [previous_ack, policy["send_ns"], policy["published_ns"], policy["committed_ns"],
                     policy["ack_ns"], row["write_ns"]]
            require(all(integer(t, 1) for t in times) and times == sorted(times), "invalid policy bridge ordering")
            previous_ack = policy["ack_ns"]
        for bridge, (action, tag, closing_id) in zip(bridges, expected):
            require(isinstance(bridge, dict) and set(bridge) <= BRIDGE_FIELDS | {"phase"} and
                    bridge.get("status") == "ok" and bridge.get("action") == action and
                    bridge.get("phase") == tag and bridge.get("target_pid") == target["pid"],
                    "invalid authenticated phase bridge")
            wid = bridge.get("window_id")
            require(wid in windows and (wid, action) not in paired, "foreign or duplicate phase bridge")
            marker = windows[wid][action]
            require(marker["sender_pid"] == row["pid"] and marker["hook_entry_ns"] == row["entry_ns"] and
                    all(marker[k] == bridge.get(k) for k in
                        ("target_pid", "request_key", "published_ns", "committed_ns")),
                    "phase hook/controller identity mismatch")
            times = [previous_ack, bridge.get("send_ns"), bridge.get("published_ns"),
                     bridge.get("committed_ns"), bridge.get("ack_ns"), row["write_ns"]]
            require(all(integer(t, 1) for t in times) and times == sorted(times), "invalid phase bridge ordering")
            previous_ack = bridge["ack_ns"]
            if action == "END":
                require(wid == closing_id, "phase closes a foreign active window")
                windows[wid]["close_hook"] = row
                active_window = None
            else:
                sequence += 1
                expected_key = hash_json([row["request_key"], tag, tool["tool_key"] if tool else None, sequence])
                require(bridge.get("request_key") == expected_key, "phase key does not bind logical state")
                windows[wid]["phase"] = tag
                windows[wid]["open_hook"] = row
                active_window = wid
            paired.add((wid, action))
        phase = desired
        expected_activity = {"model_active": int(model is not None), "tool_active": int(tool is not None),
                             "model_starts": starts["models"], "tool_starts": starts["tools"],
                             "max_models": int(starts["models"] > 0), "max_tools": int(starts["tools"] > 0),
                             "phase": phase}
        require(row.get("activity") == expected_activity, "recorded phase activity differs from reconstructed state")
    require(model is None and tool is None and phase is None and active_window is None and stop_count >= 1,
            "coding-agent lifecycle ended with outstanding state")
    require(starts["models"] >= 2 and any(post.get("status") == "completed" for _, post in requests),
            "coding task did not demonstrate multiple real model rounds")
    require(tool_names["Bash"] > 0 and tools_completed, "coding task did not exercise local shell tools")
    return {"model_requests": starts["models"], "completed_tools": len(tools_completed),
            "tool_names": dict(tool_names), "rejected_tool_attempts": dict(denials)}, requests


def analyze(windows, by_window, requests):
    phase_counts = {phase: {"windows": 0, "wake_running_pairs": 0, "duration_ns": 0,
                           "windows_without_wakes": 0,
                           "first_waker_context_matches_opening_helper": 0} for phase in PHASES}
    continuation_ends, lead_times, examples = Counter(), [], []
    phase_tids, window_observations = defaultdict(set), []
    for wid, window in sorted(windows.items()):
        phase, pairs = window["phase"], by_window.get(wid, [])
        counts = phase_counts[phase]
        counts["windows"] += 1
        counts["wake_running_pairs"] += len(pairs)
        duration = window["END"]["published_ns"] - window["BEGIN"]["published_ns"]
        counts["duration_ns"] += duration
        counts["windows_without_wakes"] += int(not pairs)
        tids = {(p["enqueue"]["pid"], p["enqueue"]["tid"]) for p in pairs}
        phase_tids[phase].update(tids)
        helper_match = pairs[0]["enqueue"]["waker_pid"] == window["open_hook"]["pid"] if pairs else None
        counts["first_waker_context_matches_opening_helper"] += int(helper_match is True)
        window_observations.append({"window_id": wid, "phase": phase,
            "target_pid": window["BEGIN"]["target_pid"], "wake_running_pairs": len(pairs),
            "unique_target_tids": len(tids), "duration_ns": duration,
            "first_waker_context_matches_opening_helper": helper_match,
            "first_target_tid": pairs[0]["enqueue"]["tid"] if pairs else None})
        if phase == "continuation":
            event = window["close_hook"]["event"]
            continuation_ends[event] += 1
            if event == "PreModelRequest":
                lead_times.append(window["close_hook"]["entry_ns"] - window["BEGIN"]["committed_ns"])
        if len(examples) < 16 and pairs:
            first = pairs[0]
            examples.append({"phase": phase, "window_id": wid, "target_pid": window["BEGIN"]["target_pid"],
                             "publication_ns": window["BEGIN"]["published_ns"],
                             "commit_ns": window["BEGIN"]["committed_ns"],
                             "opening_hook_pid": window["open_hook"]["pid"],
                             "first_enqueue": first["enqueue"], "first_running": first["running"]})
    request_observations = []
    all_pairs = [pair for pairs in by_window.values() for pair in pairs]
    for pid, attempts in requests.items():
        for pre, post in attempts:
            temporal_pairs = sorted((p for p in all_pairs if p["enqueue"]["pid"] == pid and
                            pre["entry_ns"] <= p["enqueue"]["waking_ns"] <= post["entry_ns"]),
                           key=lambda p: p["enqueue"]["waking_ns"])
            # A pre-hook can begin while the previous continuation window is
            # still being closed. Do not label that tail activity as model-phase
            # wake evidence merely because it lies between the hook entries.
            pairs = [p for p in temporal_pairs
                     if windows[p["enqueue"]["window_id"]]["phase"] in ("model", "overlap")]
            request_observations.append({"target_pid": pid, "pre_hook_entry_ns": pre["entry_ns"],
                "post_hook_entry_ns": post["entry_ns"], "outcome": post["status"],
                "pair_selection": "model/overlap windows whose waking timestamp lies between these hook entries",
                "model_phase_pairs_before_post_hook": len(pairs),
                "model_phase_running_before_post_hook": sum(p["running"]["ts_ns"] < post["entry_ns"] for p in pairs),
                "all_phase_pairs_between_hook_entries": len(temporal_pairs),
                "non_model_phase_pairs_between_hook_entries": len(temporal_pairs) - len(pairs),
                "first_waker_context_matches_pre_helper": bool(pairs and pairs[0]["enqueue"]["waker_pid"] == pre["pid"]),
                "first_target_tid": pairs[0]["enqueue"]["tid"] if pairs else None})
    for phase, counts in phase_counts.items():
        counts["unique_target_tids"] = len(phase_tids[phase])
    gaps, transition_gaps, previous_windows = [], [], {}
    for window in sorted(windows.values(), key=lambda w: w["BEGIN"]["published_ns"]):
        pid = window["BEGIN"]["target_pid"]
        previous = previous_windows.get(pid)
        if previous is not None:
            gap = window["BEGIN"]["published_ns"] - previous["END"]["committed_ns"]
            gaps.append(gap)
            if (previous["close_hook"]["pid"], previous["close_hook"]["entry_ns"]) == \
                    (window["open_hook"]["pid"], window["open_hook"]["entry_ns"]):
                transition_gaps.append(gap)
        previous_windows[pid] = window
    def gap_summary(values):
        return {"count": len(values), "total_ns": sum(values), "max_ns": max(values, default=0)}
    continuations = phase_counts["continuation"]["windows"]
    return {"phases": phase_counts, "continuation_end_events": dict(continuation_ends),
            "continuations_followed_by_model_fraction": continuation_ends["PreModelRequest"] / continuations
                if continuations else None,
            "continuation_to_model_lead_ns": lead_times, "model_attempt_observations": request_observations,
            "phase_window_observations": window_observations,
            "observation_gaps": {
                "measurement": "previous END commit to next BEGIN publication for the same target; lower bound on time without an active window",
                "scope": "between recorded windows only; excludes time before the first and after the last window",
                "all_consecutive_windows": gap_summary(gaps),
                "same_hook_phase_transitions": gap_summary(transition_gaps)},
            "concrete_phase_traces": examples}


def verify_process_samples(tasks, target, uid):
    snapshots = [r for r in tasks if r.get("type") == "process_tree_snapshot"]
    cleanups = [r for r in tasks if r.get("type") == "sampled_descendant_cleanup"]
    if not snapshots:
        require(not cleanups, "descendant cleanup has no sampled identities")
        return {"snapshots": 0, "coverage": "not sampled"}
    require(len(cleanups) == 1, "missing or duplicate sampled descendant cleanup")
    identities, programs, different_groups, policies = set(), Counter(), set(), Counter()
    errors, truncated, complete = 0, 0, 0
    for row in snapshots:
        require(set(row) <= {"type", "root_pid", "task_id", "ts_ns", "processes", "truncated", "errors", "complete"}
                and row.get("root_pid") == target["pid"] and row.get("task_id") == target["task_id"],
                "invalid process-tree sample identity or fields")
        require(isinstance(row.get("processes"), list) and isinstance(row.get("errors"), list) and
                type(row.get("truncated")) is bool and
                row.get("complete") is (not row["errors"] and not row["truncated"]),
                "invalid process-tree sampling completeness flag")
        errors += len(row["errors"])
        truncated += int(row["truncated"])
        complete += int(row["complete"])
        for process in row["processes"]:
            require(isinstance(process, dict) and set(process) ==
                    {"pid", "ppid", "pgrp", "session", "start_ticks", "uid", "euid", "policy", "exe"},
                    "process sample contains non-allowlisted metadata")
            require(process.get("uid") == process.get("euid") == uid and
                    all(integer(process.get(k), 1) for k in ("pid", "ppid", "pgrp", "session", "start_ticks")) and
                    integer(process.get("policy")) and isinstance(process.get("exe"), str),
                    "privileged or invalid sampled descendant identity")
            if process["pid"] == target["pid"]:
                require(process["start_ticks"] == target["start_ticks"], "sampled root lifetime mismatch")
            identity = (process["pid"], process["start_ticks"])
            if identity not in identities:
                programs[process["exe"]] += 1
                policies[str(process["policy"])] += 1
                identities.add(identity)
            if process["pgrp"] != target["pid"] or process["session"] != target["pid"]:
                different_groups.add(identity)
    cleanup = cleanups[0]
    require(cleanup.get("root_pid") == target["pid"] and cleanup.get("task_id") == target["task_id"] and
            cleanup.get("include_root") is False and cleanup.get("errors") == [] and cleanup.get("skipped") == [],
            "sampled descendant cleanup had errors or unsupported skips")
    for key in ("killed", "gone", "identity_mismatch"):
        require(isinstance(cleanup.get(key), list) and all((r.get("pid"), r.get("start_ticks")) in identities
                                                        for r in cleanup[key]),
                "cleanup acted on an unsampled lifetime")
    return {"snapshots": len(snapshots), "complete_sampling_points": complete,
            "sampling_errors": errors, "truncated_sampling_points": truncated,
            "unique_process_lifetimes": len(identities), "program_basenames": dict(programs),
            "scheduling_policies": dict(policies), "different_session_or_group_lifetimes": len(different_groups),
            "scheduling_policy_count_scope": "first observed policy per process lifetime; may precede SCHED_EXT enrollment",
            "cleanup_killed": len(cleanup["killed"]), "cleanup_already_gone": len(cleanup["gone"]),
            "cleanup_identity_changed": len(cleanup["identity_mismatch"]),
            "coverage": "point-in-time ancestry samples; short-lived or reparented descendants may be missed"}


def verify_configuration(run):
    require(isinstance(run, dict), "invalid restricted run metadata")
    hosted_settings = ()
    if "hosted_tool_scope" in run:
        require(run["hosted_tool_scope"] == "native-fixture-v1"
                and run.get("model_transport") == "local-responses-http"
                and isinstance(run.get("workloads"), list) and len(run["workloads"]) == 1
                and type(run.get("record_model")) is bool
                and run.get("sandbox") == "native named fixture profile; command network disabled",
                "unrecognized or inapplicable native tool permissions")
        hosted_settings = hosted_tool_settings("<codex-executable>", "<fixture>")
    require(run.get("config_arguments") == config_arguments(hosted_settings=hosted_settings),
            "run does not record the tested restriction configuration")


def verify_records(scheduler, workers, agents, run, result):
    require(isinstance(result, dict) and result.get("ok") is True and result.get("state_after") == "disabled",
            "restricted trial failed or did not clean up")
    verify_configuration(run)
    if run.get("model_transport") == "local-responses-http":
        workloads = run.get("workloads")
        require(isinstance(workloads, list) and len(workloads) == len(agents) in (1, 2),
                "local model trial needs evidence for each declared workload")
        results = result.get("tasks")
        require(isinstance(results, list) and len(results) == result.get("task_count") == len(agents),
                "local model trial task count differs from recorded results")
        for index, (agent, workload, completed) in enumerate(zip(agents, workloads, results), 1):
            require(only(agent["tasks"], "task_start").get("task_id") == index and
                    agent["fixture"].get("name") == workload and isinstance(completed, dict) and
                    completed.get("task_id") == index and completed.get("workload") == workload and
                    all(completed.get(key) is True for key in ("ok", "task_completed", "acceptance_ok")),
                    "local model trial workload differs from its completed task")
    else:
        require(agents and len(agents) >= 2, "restricted experiment requires concurrent independent agents")
    combined = workers + [row for agent in agents for row in agent["tasks"]]
    uid, cpu, targets, worker_cpu, worker_count = verify_tasks(combined)
    require(len(targets) == len(agents), "agent evidence population mismatch")
    manifests = [run, result, only(workers, "run_start"), only(workers, "run_result")]
    real_policy = run.get("real_policy")
    if any("real_policy" in record for record in manifests):
        require(real_policy in REAL_POLICIES and all(
                record.get("real_policy") == real_policy and record.get("observer_only") is (real_policy == "off")
                for record in manifests), "real preference mode differs across runner records")
        require(run.get("wake_paths") is True and run.get("classify_wakes") is True,
                "preference trial requires recorded wake-path classification")
    else:
        require(all(record.get("observer_only", True) is True for record in manifests),
                "historical trial does not record observer-only operation")
    stats = verify_kernel(scheduler, real_policy)
    attached = only(scheduler, "attached")
    queue_depths = attached.get("queue_depths", False)
    require(type(queue_depths) is bool and all(r.get("queue_depths", False) is queue_depths for r in manifests),
            "queue-depth measurement mode differs across loader and run records")
    queue_rows = [r for r in scheduler if r.get("type") == "queue_depths"]
    queue_cpu_rows = [r for r in scheduler if r.get("type") == "queue_depth_cpu"]
    require(len(queue_rows) == int(queue_depths), "missing or unexpected queue-depth measurement")
    queue_summary = {}
    if queue_depths:
        from queue_depths import summarize_queue_depths, verify_queue_cpus
        require(integer(run.get("cpu")) and run["cpu"] == cpu, "queue-depth target CPU differs from worker affinity")
        queue_summary["queue_depths"] = summarize_queue_depths(queue_rows, stats["dispatch"])
        queue_summary["queue_depth_cpus"] = verify_queue_cpus(queue_cpu_rows, queue_rows[0], cpu)
    else:
        require(not queue_cpu_rows, "unexpected per-CPU queue-depth measurements")
    for event in (r for r in scheduler if r.get("type") == "policy_event"):
        pid = event.get("pid")
        require(pid in targets and event.get("start_ticks") == targets[pid]["start_ticks"],
                "preference event for an unregistered or stale process lifetime")
    replay_model_leases = (run.get("model_transport") == "local-responses-http" and real_policy == "refined"
                           and type(run.get("record_model")) is bool)
    windows = verify_markers(scheduler, targets, uid, replay_model_leases=replay_model_leases)
    paired, requests, summaries = set(), {}, []
    task_intervals = []
    for agent in agents:
        target = only(agent["tasks"], "task_start")
        pid = target["pid"]
        require(pid in targets, "agent directory has unknown target")
        task_result = only(agent["tasks"], "task_result")
        task_intervals.append((task_result["started_ns"], task_result["finished_ns"]))
        events = [r for r in agent["tasks"] if r.get("type") == "codex_event"]
        require(sum(r.get("event_type") == "thread.started" for r in events) == 1,
                "missing or additional Codex thread lifecycle")
        for event in events:
            item = str(event.get("item_type", "")).lower()
            kind = str(event.get("event_type", "")).lower()
            require(not any(s in item or s in kind for s in ("collab", "subagent", "mcp", "web_search", "browser")),
                    "agent emitted disallowed external or subagent activity")
        accepted = verify_acceptance(agent, uid)
        process_samples = verify_process_samples(agent["tasks"], target, uid)
        summary, attempts = verify_hooks(agent["hooks"], target, uid, windows, paired, real_policy)
        requests[pid] = attempts
        summaries.append({"pid": pid, "task_id": target["task_id"], "process_sampling": process_samples,
                          **accepted, **summary})
    require(max(start for start, _ in task_intervals) < min(end for _, end in task_intervals),
            "agent tasks did not overlap in wall-clock execution")
    require(len(paired) == 2 * len(windows), "controller phase window lacks hook provenance")
    if replay_model_leases:
        for window in windows.values():
            if window["END"]["committed_ns"] > window["BEGIN"]["published_ns"] + LEASE_NS:
                require(window["phase"] == "model" and window["open_hook"]["event"] == "PreModelRequest" and
                        window["close_hook"]["event"] == "PostModelRequest",
                        "expired replay observation window is not a matched model request")
    by_window, races = verify_pairs(scheduler, windows, stats, real_policy, replay_model_leases=replay_model_leases)
    observed_targets = {pair["enqueue"]["pid"] for pairs in by_window.values() for pair in pairs}
    require(observed_targets == set(targets), "missing live wakes for one or more coding agents")
    analysis = analyze(windows, by_window, requests)
    coverage = lease_coverage(scheduler) if replay_model_leases else None
    complete = coverage is None or coverage["complete"]
    scope = ("complete retained wake/running pairs within published phase windows; not an uninterrupted agent or descendant trace"
             if complete else "model-window wake observations end at the BPF lease deadline; subsequent wakes are unobserved")
    return {"ok": True, "synthetic": False, "observation_complete": complete, "observation_scope": scope,
            **({"lease_coverage": coverage} if coverage is not None else {}),
            "real_response_wakeup_identified": False, "real_boosts_applied": stats.get("policy_admissions", 0) > 0,
            "speedup_claim": False, **({"real_policy": real_policy} if real_policy is not None else {}),
            "uid": uid, "cpu": cpu, "agent_count": len(agents), "agents": summaries,
            "phase_windows": len(windows), "wake_running_pairs": stats["runtime_wake"],
            "unique_target_tids": len({(p["enqueue"]["pid"], p["enqueue"]["tid"])
                                       for pairs in by_window.values() for p in pairs}),
            "ordinary_workers": worker_count, "ordinary_worker_cpu_ns": worker_cpu,
            "restriction_evidence": {"accepted_tools_serialized": True, "model_attempts_nonoverlapping": True,
                "native_subagent_activity_observed": False, "accepted_implementation_changes": True,
                "background_absence": "guarded obvious syntax plus prompt; not a complete proof",
                "descendant_sample_records": sum(row.get("type") == "process_tree_snapshot" for row in combined),
                "network_absence": "configured sandbox/tool restrictions; not a packet-level proof"},
            "stats": stats, "publication_boundary_observations": races, **analysis, **queue_summary}


def verify_trial(directory):
    directory = Path(directory)
    agents = []
    for path in sorted((directory / "agents").iterdir()):
        if path.is_dir():
            agents.append({"tasks": read_jsonl(path / "tasks.jsonl"), "hooks": read_jsonl(path / "hooks.jsonl"),
                           "acceptance": json.loads((path / "acceptance.json").read_text()),
                           "fixture": json.loads((path / "fixture.json").read_text())})
    return verify_records(read_jsonl(directory / "scheduler.jsonl"), read_jsonl(directory / "workers.jsonl"),
                          agents, json.loads((directory / "run.json").read_text()),
                          json.loads((directory / "result.json").read_text()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    try:
        result = verify_trial(args.directory)
    except (EvidenceError, OSError, ValueError, KeyError, TypeError) as exc:
        result = {"ok": False, "observation_complete": False, "real_response_wakeup_identified": False,
                  "error": str(exc) if isinstance(exc, EvidenceError) else type(exc).__name__,
                  **getattr(exc, "details", {})}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
