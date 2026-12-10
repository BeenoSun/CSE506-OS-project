"""Join private hook, taskstats, control-socket and BPF evidence after the native exits."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import sha256
import json
import struct

from followup09.archive import open_source, read_rows


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


@dataclass(frozen=True)
class Gate:
    pid: int
    ppid: int
    guard_pid: int
    guard_reaped_ns: int
    before_exec_ns: int
    cpu_ns: int
    start_ticks: int


GATE = struct.Struct("<8Q")


def decode_gate(raw, guard, target_pid, uid, cpus):
    require(len(raw) == GATE.size, "incomplete isolated gate record")
    version, *values = GATE.unpack(raw)
    gate = Gate(*values)
    parent = guard["ancestors"][1]
    target = guard["nearest_codex_ancestor"]
    require(version == 1 and min(values) > 0 and len({gate.pid, gate.guard_pid, target_pid}) == 3,
            "invalid gate lifetime")
    require(guard["pid"] == gate.guard_pid and guard["ppid"] == gate.pid and
            (parent["pid"], parent["ppid"], parent["start_ticks"]) == (gate.pid, gate.ppid, gate.start_ticks)
            and target["pid"] == target_pid and target["exe"] == "codex" and target["start_ticks"] > 0
            and target in guard["ancestors"][2:], "gate and live process ancestry differ")
    require(guard["uid"] == guard["euid"] == parent["uid"] == target["uid"] == uid and
            guard["policy"] == 7 and sorted(guard["affinity"]) == sorted(cpus),
            "unexpected hook placement or process owner")
    require(0 < guard["entry_ns"] <= guard["write_ns"] <= gate.guard_reaped_ns <= gate.before_exec_ns,
            "scheduler gate advanced before guard receipt and exit")
    require(guard["valid_json"] is True and not guard["guard"]["violations"] and
            guard["guard"]["decision"] != "deny" and
            not any(guard["guard"][k] for k in ("tool_overlap", "model_overlap", "phase_overlap")) and
            "policy_bridge" not in guard and not guard.get("bridges"),
            "invalid independent guard or duplicate scheduler publisher")
    return gate


def supporting_descendants(listener, helpers):
    """Classify exited subprocesses under either helper, including login-shell utilities."""
    parent_to_children = defaultdict(set)
    for leader, threads in listener.records.items():
        for tid, ppid, _, _ in threads:
            if tid == leader:
                parent_to_children[ppid].add(leader)
    scheduler, guards = set(), set()
    for sequence in helpers.values():
        for gate, _ in sequence:
            scheduler.add(gate.pid)
            guards.add(gate.guard_pid)
    seen = scheduler | guards
    counts = Counter()
    for family, leaders in (("scheduler", scheduler), ("guard", guards)):
        pending = list(leaders)
        while pending:
            parent = pending.pop()
            for child in parent_to_children.get(parent, ()):
                # The original guard is separately joined by both PID and parent.
                if parent in scheduler and child in guards:
                    continue
                require(child not in seen, "overlapping or recycled helper descendant")
                seen.add(child)
                user_us, system_us = listener.usage(child, parent)
                counts[family + "_descendants"] += 1
                counts[family + "_descendants_user_us"] += user_us
                counts[family + "_descendants_system_us"] += system_us
                pending.append(child)
    return {field: counts[field] for family in ("scheduler", "guard")
            for field in (family + "_descendants", family + "_descendants_user_us",
                          family + "_descendants_system_us")}


def collect_helpers(owner, slots):
    require(owner.listener is not None and not owner.error and not owner.listener.error,
            "complete kernel taskstats exits are required for both helper families")
    lifetime_pids = set()
    helpers = {}
    parent_user = parent_sys = guard_user = guard_sys = gate_ns = 0
    for slot in slots:
        target = slot.child.proc.pid
        guards = read_rows(slot.active / "hooks.jsonl", owner.uid)
        expected = {f"isolated-gate-{row['ppid']}.bin" for row in guards}
        observed = {p.name for p in slot.active.glob("isolated-gate-*.bin")}
        require(guards and expected == observed and len(expected) == len(guards),
                "guard and gate files are not one-to-one")
        sequence = []
        for row in guards:
            path = slot.active / f"isolated-gate-{row['ppid']}.bin"
            with open_source(path, owner.uid, GATE.size) as stream:
                gate = decode_gate(stream.read(), row, target, owner.uid, owner.cpus)
            require(gate.guard_pid not in lifetime_pids and gate.pid not in lifetime_pids,
                    "duplicate scheduler or guard lifetime")
            lifetime_pids.update((gate.pid, gate.guard_pid))
            pu, ps = owner.listener.usage(gate.pid, gate.ppid)
            gu, gs = owner.listener.usage(gate.guard_pid, gate.pid)
            require((pu + ps) * 1000 > gate.cpu_ns > 0 and gu + gs > 0,
                    "helper lifetime CPU disagrees with gate interval")
            parent_user += pu
            parent_sys += ps
            guard_user += gu
            guard_sys += gs
            gate_ns += gate.cpu_ns
            sequence.append((gate, row))
        helpers[target] = sequence
    n = sum(map(len, helpers.values()))
    parent_ns = (parent_user + parent_sys) * 1000
    extra = supporting_descendants(owner.listener, helpers)
    for family in ("scheduler", "guard"):
        extra[family + "_descendants_cpu_ns"] = (
            extra[family + "_descendants_user_us"] + extra[family + "_descendants_system_us"]) * 1000
    guard_user += extra["guard_descendants_user_us"]
    guard_sys += extra["guard_descendants_system_us"]
    return (dict(n=n, method="taskstats_exit", scheduler_user_us=parent_user, scheduler_system_us=parent_sys,
                 guard_user_us=guard_user, guard_system_us=guard_sys, gate_cpu_ns=gate_ns,
                 full_parent_cpu_ns=parent_ns, guard_cpu_ns=(guard_user + guard_sys) * 1000,
                 scheduler_cpu_ns=parent_ns - gate_ns + extra["scheduler_descendants_cpu_ns"], **extra), helpers)


BOUNDARIES = {"PreModelRequest": "pre_model", "PostModelRequest": "model_ok",
              "PreToolUse": "pre_tool", "PostToolUse": "tool_ok", "Stop": "stop"}
PHASE = {"model": 1, "tool": 2, "continuation": 3}


def identity_key(row):
    return row["tool_key"] if row["event"] in ("PreToolUse", "PostToolUse") else row["request_key"]


def window_digest(request_key, phase, tool_key, sequence):
    raw = json.dumps([request_key, phase, tool_key, sequence], separators=(",", ":"), ensure_ascii=True).encode()
    return sha256(raw).hexdigest()


def validate_activation(witness, opening, cutoff_ns, stack):
    candidate = witness["candidate"]
    require(candidate in (1, 2) and opening["phase"] == (1 if candidate == 1 else 3) and
            opening["window_id"] == opening["preference_epoch"] == witness["window_id"] and
            opening["target_pid"] == witness["target_pid"] and
            opening["start_ticks"] == witness["target_start_ticks"], "activation outside target phase")
    waking, activated = witness["waking_ns"], witness["activation_ns"]
    require(opening["published_ns"] <= waking <= activated and waking < cutoff_ns,
            "activation outside the published and unrevoked epoch")
    require(stack["class_id"] == candidate and stack["stack_id"] == witness["stack_id"] and
            0 < stack["begin_ns"] <= stack["end_ns"] and stack["begin_ns"] <= activated,
            "activation lacks an earlier functional class publication")
    if candidate == 2:
        require(witness["waker_pid"] == opening["opener_pid"] and
                witness["waker_start_ticks"] == opening["opener_start_ticks"] > 0 and
                opening["committed_ns"] <= waking, "request wake is not the authenticated opener's exit")


def verify_target(sequence, control, uid, counts, openings, cutoffs):
    """Reconstruct all policy boundaries and windows from the independent guard stream."""
    require(control and control[0]["action"] == "WATCH" and control[0]["result"] == "OK" and
            control[0]["sender_uid"] == 0, "native target lacks its privileged watch")
    target_pid, target_ticks = control[0]["target_pid"], control[0]["start_ticks"]
    by_helper = defaultdict(list)
    for row in control[1:]:
        require(row["result"] == "OK" and row["sender_uid"] == uid and row["target_pid"] == target_pid and
                row["start_ticks"] == target_ticks, "control socket rejected event or changed target")
        by_helper[row["sender_pid"]].append(row)
    require(set(by_helper) == {gate.pid for gate, _ in sequence}, "missing or extra authenticated senders")
    phase = window_key = intent = model = pending = None
    generation = win_id = window_seq = prior_entry = 0
    require(sequence[0][1]["event"] == "PreModelRequest" and sequence[-1][1]["event"] == "Stop",
            "incomplete native lifecycle")
    for ordinal, (gate, row) in enumerate(sequence, 1):
        require(row["nearest_codex_ancestor"]["start_ticks"] == target_ticks, "native target birth differs")
        messages = by_helper[gate.pid]
        marker, *runtime = messages
        event = row["event"]
        key = identity_key(row)
        boundary = BOUNDARIES[event]
        if event == "PostModelRequest" and (pending != ("pre_model", key) or
                                           row["status"] != "completed" or row["error_present"]):
            boundary = "abandon"
        if event == "PostToolUse" and (pending != ("pre_tool", key) or not row["tool_response_present"]):
            boundary = "abandon"
        pending = (boundary, key) if boundary in ("pre_model", "pre_tool") else None
        require(marker["type"] == "policy_marker" and marker["action"] == "POLICY" and
                marker["sender_start_ticks"] == gate.start_ticks and marker["sequence"] == ordinal and
                marker["boundary"] == boundary and marker["request_key"] == key and
                marker["prior_generation"] == generation, "authenticated lifecycle disagrees with native guard")
        entry = marker["hook_entry_ns"]
        require(prior_entry < entry and gate.before_exec_ns <= entry <= marker["published_ns"] <= marker["committed_ns"],
                "guard or scheduler marker order differs")
        prior_entry = entry
        counts["guard_reaped_before_policy"] += 1
        counts["authenticated_policy_markers"] += 1
        counts[boundary + "_boundaries"] += 1
        if boundary != "model_ok" and generation:
            cutoffs[generation] = marker["committed_ns"]
            metric = "response_revocations" if openings[generation]["phase"] == 1 else "request_revocations"
            counts[metric] += 1
            generation = 0
        require(marker["generation"] == generation, "required policy revocation or retention missing")
        if event == "PreModelRequest":
            require(model is None, "overlapping model interval")
            model, intent, desired = row["request_key"], None, "model"
        elif event == "PostModelRequest":
            require(model == row["request_key"], "wrong model outcome")
            model, desired = None, None
        elif event == "PreToolUse":
            intent, desired = key, "tool"
        elif event == "PostToolUse":
            if intent == key:
                intent = None
            desired = "tool" if intent is not None else "continuation"
        else:
            model = intent = desired = None
        expected = []
        if desired != phase:
            if phase is not None:
                expected.append("END")
            if desired is not None:
                expected.append("BEGIN")
        require([r["action"] for r in runtime] == expected, "phase windows differ from independent native lifecycle")
        committed = marker["committed_ns"]
        for message in runtime:
            require(message["type"] == "runtime_marker" and message["hook_entry_ns"] == entry and
                    committed <= message["published_ns"] <= message["committed_ns"],
                    "window marker precedes authenticated policy boundary")
            committed = message["committed_ns"]
            counts["authenticated_window_markers"] += 1
            if message["action"] == "END":
                require(message["window_id"] == win_id and message["request_key"] == window_key,
                        "closed the wrong observation window")
                win_id, window_key = 0, None
                continue
            window_seq += 1
            win_id = message["window_id"]
            window_key = window_digest(row["request_key"], desired, intent, window_seq)
            require(win_id > 0 and message["request_key"] == window_key and message["phase"] == PHASE[desired]
                    and (message["opener_pid"], message["opener_start_ticks"]) == (gate.pid, gate.start_ticks),
                    "window opener, phase or logical identity differs")
            eligible = (boundary, desired) in (("pre_model", "model"), ("tool_ok", "continuation"))
            require(message["preference_epoch"] == (win_id if eligible else 0),
                    "ineligible epoch or missing eligible epoch")
            if eligible:
                require(win_id not in openings, "reused preference epoch")
                openings[win_id] = message
                generation = win_id
        phase = desired
    require(generation == win_id == 0 and phase is None, "final native stop left a window or generation")


def validate_events(helpers, loader, uid, first, last):
    controls = defaultdict(list)
    stacks = {}
    witnesses = []
    for row in loader:
        kind = row["type"]
        if kind in ("policy_marker", "runtime_marker"):
            controls[row["target_pid"]].append(row)
        elif kind == "isolated_activation":
            witnesses.append(row)
        elif kind == "isolated_stack":
            require(row["stack_id"] >= 0 and row["class_id"] in (1, 2) and row["stack_id"] not in stacks
                    and 0 < row["begin_ns"] <= row["end_ns"], "invalid or duplicate cold publication")
            stacks[row["stack_id"]] = row
    require(set(controls) == set(helpers) and len(controls) == 5, "unwatched or missing native target")
    counts = Counter(n_targets=len(controls))
    openings, cutoffs = {}, {}
    for target, sequence in helpers.items():
        verify_target(sequence, controls[target], uid, counts, openings, cutoffs)
    require(openings.keys() == cutoffs.keys(), "preference epoch lacks a later revocation")
    activated_windows = set()
    for row in witnesses:
        epoch = row["window_id"]
        require(epoch in openings and epoch not in activated_windows and row["stack_id"] in stacks,
                "lost epoch or cold stack identity")
        require(first["monotonic_ns"] <= row["waking_ns"] <= row["activation_ns"] <= last["monotonic_ns"],
                "activation falls outside the native measurement interval")
        stack = stacks[row["stack_id"]]
        validate_activation(row, openings[epoch], cutoffs[epoch], stack)
        activated_windows.add(epoch)
        name = "response" if row["candidate"] == 1 else "request"
        counts[name + "_activations"] += 1
        if row["candidate"] == 2:
            counts["request_opener_exit_matches"] += 1
        if stack["end_ns"] <= row["waking_ns"]:
            counts[name + "_after_observed_publication"] += 1
    counts["tcp_stacks"] = sum(r["class_id"] == 1 for r in stacks.values())
    counts["exit_pipe_stacks"] = sum(r["class_id"] == 2 for r in stacks.values())
    for phase in ("response", "request"):
        field = phase + "_admits"
        counts[field] = last[field] - first[field]
        require(min(counts[field], counts[phase + "_after_observed_publication"],
                    counts[phase + "_revocations"]) > 0, "phase lacks observed learning, activation, revocation or admission")
    return dict(counts)


def measure_helpers(owner, slots, arm, first, last):
    hooks, helpers = collect_helpers(owner, slots)
    # The last native process has exited and the attested loader flushed snapshot 2.
    # Later terminal totals are checked at export after the loader gracefully detaches.
    rows = read_rows(arm.log, 0)
    validation = validate_events(helpers, rows, owner.uid, first, last)
    return hooks, validation


def validate_terminal(measurement, arm):
    validation = measurement["validation"]
    hooks = measurement["hooks"]
    first, last = measurement["snapshots"]
    counts = arm["final_stats"]
    classes = arm["wake_classifier_summary"]
    require(arm["policy_accounting"]["complete"] is True and
            validation["authenticated_policy_markers"] == validation["guard_reaped_before_policy"] == hooks["n"] and
            validation["request_opener_exit_matches"] == validation["request_activations"] and
            validation["request_activations"] + validation["response_activations"] == counts["policy_activations"]
            and validation["request_admits"] + validation["response_admits"] == counts["policy_admissions"],
            "isolated policy validation does not reconcile with independent counters")
    require(validation["tcp_stacks"] == classes["tcp_stacks"] and
            validation["exit_pipe_stacks"] == classes["exit_pipe_stacks"] and classes["update_failures"] == 0,
            "cold stack publications do not reconcile with terminal classification")
    delta = {k: last[k] - first[k] for k in
             ("loader_ns", "state_ns", "learn_ns", "diagnostic_state_ns", "diagnostic_other_ns")}
    require(min(delta.values()) >= 0 and delta["diagnostic_state_ns"] <= delta["state_ns"]
            and delta["diagnostic_other_ns"] + delta["state_ns"] + delta["learn_ns"] <= delta["loader_ns"],
            "loader diagnostic and functional accounting overlap")
