"""Measure HTTP-to-tool transitions from the frozen stream and actual native CLI observations."""
from bisect import bisect_left, bisect_right
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from benchmark_budget import encode_request
from benchmark_native_actions import _cli_pairs
from benchmark_native_fidelity import bind_native_actions, model_tool_groups
from replay_tape import frame_bytes


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def timestamp(value):
    return type(value) is int and value >= 0


def request_matches(exchange, row):
    return (row.get("request_sha256") == sha256(encode_request(exchange["request"])).hexdigest()
            and row.get("request_components") == exchange["request_components"])


def frame_times(exchange, row):
    """Timestamp the flush that completed each selected SSE event, including fragmented events."""
    start, complete = row["request_ns"], row["complete_ns"]
    frames = list(frame_bytes(exchange))
    require(len(frames) == len(row["frames"]) and frames, "frame_count")
    require(request_matches(exchange, row), "request_identity")
    header = row["headers_ns"]
    require(all(timestamp(t) for t in (start, complete, header)) and
            exchange["headers_ns"] <= header <= complete - start, "http_lifecycle")
    wire, ends, sent = bytearray(), [], []
    previous = header
    for (target, data), observation in zip(frames, row["frames"], strict=True):
        actual = observation["actual_ns"]
        require(timestamp(actual) and max(previous, target) <= actual <= complete - start and
                observation["target_ns"] == target and observation["sha256"] == sha256(data).hexdigest(),
                "frame_identity_or_time")
        previous = actual
        wire.extend(data)
        ends.append(len(wire))
        sent.append(start + actual)

    pos = 0
    fields = []
    first = terminal = None
    for line in bytes(wire).splitlines(keepends=True):
        pos += len(line)
        value = line.rstrip(b"\r\n")
        if value.startswith(b"data:"):
            fields.append(value[5:].removeprefix(b" "))
        if value or not fields:
            continue
        payload = b"\n".join(fields)
        fields.clear()
        if payload == b"[DONE]":
            continue
        kind = json.loads(payload)["type"]
        if kind.startswith("response."):
            when = sent[bisect_left(ends, pos)]
            if first is None:
                first = when
            if kind == "response.completed":
                require(terminal is None, "duplicate_completed_event")
                terminal = when
    require(first is not None and terminal is not None and first <= terminal, "response_boundaries")
    return first, terminal


def admitted_exchanges(journal, agent, expected):
    require(len(journal) >= 2 and journal[0]["type"] == "server_start" and journal[-1]["type"] == "summary"
            and all(row.get("mode") == "replay" for row in journal), "offline_journal")
    start, end = journal[0], journal[-1]
    require(start["source"] == "tape" and start["instance"] == agent["instance_id"]
            and end["outbound_post_attempts"] == 0 and end["expected"] == expected
            and start["monotonic_ns"] <= agent["started_ns"] < agent["finished_ns"] <= end["monotonic_ns"]
            and end["pid"] == start["pid"] and end["start_ticks"] == start["start_ticks"]
            and start["cpu_affinity"] == end["cpu_affinity"] and start["cpu_affinity"]
            and not set(start["cpu_affinity"]).intersection(agent["affinity"]), "relay_placement_or_lifetime")
    rows, rejected = [], 0
    previous = agent["started_ns"]
    for row in journal[1:-1]:
        require(row["index"] == len(rows) and row.get("outbound_post_attempts", 0) == 0, "journal_order")
        if row["type"] == "divergence":
            require(previous <= row["rejected_ns"] <= end["monotonic_ns"], "rejection_time")
            rejected += 1
        else:
            require(row["type"] == "exchange" and len(rows) < expected and not rejected
                    and row["serving_tid"] == start["pid"] and row["cpu_affinity"] == start["cpu_affinity"]
                    and previous <= row["request_ns"] <= row["complete_ns"] <= agent["finished_ns"],
                    "exchange_order_or_placement")
            previous = row["complete_ns"]
            rows.append(row)
    require(end["requests"] == len(rows) == agent["relay"]["exchange_count"]
            and end["errors"] == rejected == agent["relay"]["divergence_count"], "journal_count")
    return rows


def group_native(rows, starts, agent, hooks):
    """Keep the CLI start/end pair together; request receipt partitions each agent's clock."""
    samples = [row["native_cpu"] for row in rows + hooks]
    identities = {sample["root_start_ticks"] for sample in samples}
    require(len(identities) == 1 and all(timestamp(ticks) and ticks > 0 for ticks in identities)
            and all(sample["root_pid"] == agent["pid"] for sample in samples), "native_identity")
    require(all(row["nearest_codex_ancestor"]["pid"] == agent["pid"] and
                row["nearest_codex_ancestor"]["exe"] == "codex" and
                row["native_cpu"]["root_start_ticks"] == row["nearest_codex_ancestor"]["start_ticks"] and
                row["valid_json"] and not row.get("synthetic") and
                agent["started_ns"] <= row["entry_ns"] <= agent["finished_ns"] for row in hooks), "hook_identity")
    begins = [h for h in hooks if h["event"] == "PreModelRequest"]
    require(len(begins) >= len(starts) and all(begins[i]["entry_ns"] <= when and
            (i + 1 == len(begins) or when < begins[i+1]["entry_ns"]) for i, when in enumerate(starts)),
            "model_request_hook_order")
    groups, intents = [[] for _ in starts], [[] for _ in starts]
    items = list(rows)
    if items and items[-1]["event"] == "item.started":
        items.pop()
    pairs = _cli_pairs(items, agent["started_ns"], agent["finished_ns"]) if items else []
    for begin, end in pairs:
        i = bisect_right(starts, begin["ts_ns"]) - 1
        if i >= 0:
            groups[i].append((begin, end))
    for hook in hooks:
        if hook["event"] != "PreToolUse":
            continue
        i = bisect_right(starts, hook["entry_ns"]) - 1
        if i >= 0:
            intents[i].append({"call_id_sha256": hook["tool_use_id"], "decision": hook["guard"]["decision"],
                               "decision_sha256": hook.get("decision_sha256", hook.get("command_sha256"))})
    return groups, intents


def extract_agent(exchanges, journal, hooks, native, agent, *, workspace=None):
    """Return one screened batch per tool-issuing exchange, independent of policy and admissions."""
    events, exclusions = [], Counter()
    coverage = {"expected_exchanges": len(exchanges), "delivered_exchanges": 0,
                "native_started_actions": sum(row.get("event") == "item.started" for row in native),
                "tool_issuing_exchanges": 0, "matched_batches": 0, "matched_tool_actions": 0,
                "no_tool_exchanges": 0, "early_m2": 0, "missing_next_request": 0,
                "negative_m3": 0, "unverified_next_request": 0, "unmatched_native_actions": 0}
    if workspace is None:
        workspace = (Path("/var/lib/cse506-followup07/protocols/native-tools-v3-stable-home/tasks")
                     / agent["instance_id"] / "work/workspace")
    # Exceptions from the identity checks have finite reason codes. No tape bytes or exception
    # messages from private library parsers are copied to the public result.
    try:
        rows = admitted_exchanges(journal, agent, len(exchanges))
        coverage["delivered_exchanges"] = len(rows)
        starts = [row["request_ns"] for row in rows]
        groups, intents = group_native(native, starts, agent, hooks)
        decisions = model_tool_groups(exchanges, workspace)
    except (ValueError, KeyError, TypeError, IndexError, RuntimeError) as error:
        known = {"native_identity", "hook_identity", "model_request_hook_order", "relay_placement_or_lifetime",
                 "offline_journal", "journal_order", "journal_count", "exchange_order_or_placement", "rejection_time"}
        reason = str(error) if str(error) in known else "unverified_native_or_tape_lifecycle"
        coverage["unmatched_native_actions"] = coverage["native_started_actions"]
        return {"status": "excluded", "coverage": coverage, "exclusions": {reason: 1}, "events": []}
    for i, row in enumerate(rows):
        calls, pairs = decisions[i], groups[i]
        coverage["tool_issuing_exchanges" if calls else "no_tool_exchanges"] += 1
        try:
            first, terminal = frame_times(exchanges[i], row)
        except (ValueError, KeyError, TypeError):
            exclusions["unverified_response_events"] += 1
            continue
        if not calls and not pairs:
            continue
        # The next recorded request authenticates decisions that never executed locally. For
        # a truncated replay the prospective batch still needs a matching observed CLI action.
        results = exchanges[i+1]["request_components"]["tool_results"] if i+1 < len(exchanges) else []
        outcomes = {r["call_id_sha256"]: r["status"] for r in results}
        try:
            _, sequence = bind_native_actions([calls], [[p[1] for p in pairs]], [intents[i]], [outcomes])
        except (ValueError, KeyError, IndexError, TypeError):
            exclusions["unmatched_model_native_batch"] += 1
            continue
        if not sequence:
            exclusions["no_executed_tool_in_batch"] += 1
            continue
        tool_start, tool_end = pairs[0][0]["ts_ns"], pairs[-1][1]["ts_ns"]
        if tool_start < first:
            exclusions["native_start_before_first_response"] += 1
            continue
        next_request = None
        if i+1 == len(starts):
            coverage["missing_next_request"] += 1
        elif request_matches(exchanges[i+1], rows[i+1]):
            next_request = starts[i+1]
        else:
            coverage["unverified_next_request"] += 1
        m3 = None if next_request is None else next_request - tool_end
        if m3 is not None and m3 < 0:
            coverage["negative_m3"] += 1
            m3 = None
        events.append({"exchange_index": i, "first_call_id_sha256": sequence[0]["call_id_sha256"],
                       "last_call_id_sha256": sequence[-1]["call_id_sha256"], "tool_count": len(sequence),
                       "call_ids_sha256": [a["call_id_sha256"] for a in sequence],
                       "request_ns": starts[i], "first_event_ns": first, "completed_event_ns": terminal,
                       "first_tool_start_ns": tool_start, "last_tool_end_ns": tool_end,
                       "next_request_ns": next_request, "m1_ns": tool_start - first,
                       "m2_signed_ns": tool_start - terminal, "m3_ns": m3})
        coverage["matched_tool_actions"] += len(sequence)
        coverage["early_m2"] += int(tool_start < terminal)
    coverage["matched_batches"] = len(events)
    coverage["unmatched_native_actions"] = coverage["native_started_actions"] - coverage["matched_tool_actions"]
    status = "partial" if exclusions or len(rows) < len(exchanges) or coverage["unmatched_native_actions"] else "ok"
    return {"status": status, "coverage": coverage, "exclusions": dict(exclusions), "events": events}
