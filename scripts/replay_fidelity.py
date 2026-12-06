"""Verify SSE bytes and server-side flush timing against each request's own tape clock."""
from collections import Counter
from hashlib import sha256
import json
from statistics import median

from replay_http_treatment import treatment_digest, validate_treatment
from replay_tape import (HEX_DIGEST, ITEM_METADATA, OPAQUE_REASONING_FIELDS, REASONING_MARKER, frame_bytes,
                         load_tape, public_model_headers)
from verify_real_demo import integer, read_jsonl, require


def timing_stats(values):
    values = sorted(values)
    if not values:
        return {"n": 0, "p50": None, "p95": None, "max": None}
    return {"n": len(values), "p50": median(values),
            "p95": values[(95 * len(values) + 99) // 100 - 1], "max": values[-1]}


def permitted_projection(data):
    """A public digest can differ from the live wire only on an eligible SSE event."""
    payload = b"\n".join(line[5:].lstrip(b" ") for line in data.splitlines() if line.startswith(b"data:"))
    try:
        event = json.loads(payload)
    except (UnicodeError, ValueError):
        return False
    if not isinstance(event, dict):
        return False
    if event.get("type") in ("response.metadata", "response.headers"):
        return True  # Account and routing control fields are omitted from these envelopes.
    if isinstance(event.get("headers"), dict) and event["headers"] == public_model_headers(event["headers"]):
        return True
    if event.get("type") in ("response.created", "response.in_progress", "response.completed"):
        if isinstance(event.get("response"), dict):
            return True  # The public envelope omits echoed private request fields.
    pending = [event]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            if item.get(ITEM_METADATA) == {}:
                return True
            companions = item.get("encrypted_function_args")
            if isinstance(companions, list) and companions and all(isinstance(v, str)
                    and v.startswith(REASONING_MARKER) and HEX_DIGEST.fullmatch(v[len(REASONING_MARKER):])
                    for v in companions):
                return True
            for field in OPAQUE_REASONING_FIELDS:
                marker = item.get(field)
                if isinstance(marker, str) and marker.startswith(REASONING_MARKER) and HEX_DIGEST.fullmatch(marker[len(REASONING_MARKER):]):
                    return True
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
    return False


LOCAL_RESULTS = frozenset(("cwd_missing", "permissions", "approval", "invalid_arguments", "command_succeeded",
                           "command_failed", "outstanding", "no_result", "other"))
SCHEMA_HASHES = ("native_exec_sha256", "effective_exec_sha256", "native_request_sha256", "effective_request_sha256")


def journal_exchanges(tape, rows, mode, workspace):
    """Bind optional anonymous local-provider diagnostics to the request that emitted each row."""
    from replay_tool_diagnostics import completed_tools

    local = mode == "record" and rows[0].get("source") == "local_responses"
    indexed = []
    previous = []
    results_seen = False
    outcomes, profiles = Counter(), Counter()
    for row in rows[1:-1]:
        index = len(indexed)
        require(integer(row.get("index")) and row["index"] == index and row.get("mode") == mode
                and index < len(tape["exchanges"]), "stream request order mismatch")
        if row.get("type") == "local_tool_results":
            results = row.get("results")
            require(local and previous and not results_seen and set(row) == {"type", "mode", "index", "results"}
                    and isinstance(results, list) and len(results) == len(previous)
                    and all(isinstance(x, str) and x in LOCAL_RESULTS for x in results),
                    "invalid local tool results or association")
            outcomes.update(results)
            results_seen = True
            continue
        require(row.get("type") == "exchange" and results_seen == bool(previous),
                "missing exchange or local tool results")
        local_fields = {key for key in row if key.startswith("local_")}
        require(not local_fields or local and local_fields <= {"local_tools", "local_schema"},
                "unexpected local diagnostics on model exchange")
        previous = []
        results_seen = False
        if "local_tools" in row:
            # Reconstruct the fixed field vocabulary, argument types and safe command digest from
            # the portable response. JSON equality also distinguishes boolean values from integers.
            expected, _ = completed_tools(frame_bytes(tape["exchanges"][index]), workspace)
            require(json.dumps(row["local_tools"], sort_keys=True) == json.dumps(expected, sort_keys=True),
                    "local tool diagnostics differ from recorded model calls")
            previous = expected
        if "local_schema" in row:
            schema = row["local_schema"]
            require(isinstance(schema, dict) and set(schema) == {"profile", *SCHEMA_HASHES} and
                    schema["profile"] in ("qwen_exec_cmd_only_v1", "qwen35_exec_cmd_only_leading_instructions_v1") and
                    all(isinstance(schema[k], str) and HEX_DIGEST.fullmatch(schema[k]) for k in SCHEMA_HASHES),
                    "invalid local schema diagnostic")
            profiles[schema["profile"]] += 1
        indexed.append(row)
    require(not results_seen and len(indexed) == len(tape["exchanges"]), "incomplete stream session")
    return indexed, dict(outcomes), dict(profiles)


def stream_report(tape_path, journal_path, *, mode="replay", workload_cpu=None, workspace=None, private_controls=False):
    """Return payload-free metrics for one verified recording, scripted baseline or replay journal."""
    return verify_stream(load_tape(tape_path, private_controls=private_controls), read_jsonl(journal_path),
                         mode, workload_cpu, workspace, private_controls=private_controls)


def verify_stream(tape, rows, mode, workload_cpu=None, workspace=None, *, private_controls=False):
    require(mode in ("record", "scripted", "replay") and rows, "missing or invalid stream capture")
    startup = rows[0]
    require(startup.get("type") == "server_start" and startup.get("mode") == mode,
            "missing server startup record")
    summary = rows[-1]
    exchanges = tape["exchanges"]
    count = len(exchanges)
    require(summary.get("type") == "summary" and summary.get("ok") is True and
            summary.get("mode") == mode and summary.get("errors") == 0 and count > 0 and
            summary.get("requests") == summary.get("expected") == count,
            "incomplete or divergent stream session")
    require(all(integer(startup.get(key), minimum) and summary.get(key) == startup[key]
                for key, minimum in (("pid", 1), ("start_ticks", 1), ("uid", 1), ("scheduler_policy", 0))),
            "missing or changed unprivileged server identity")
    wall_start, wall_end = startup.get("monotonic_ns"), summary.get("monotonic_ns")
    cpu_start, cpu_end = startup.get("process_cpu_ns"), summary.get("process_cpu_ns")
    require(integer(wall_start, 1) and integer(wall_end, wall_start + 1) and
            integer(cpu_start) and integer(cpu_end, cpu_start), "invalid server resource counters")
    affinity = summary.get("cpu_affinity")
    require(isinstance(affinity, list) and affinity and all(integer(cpu) for cpu in affinity) and
            len(set(affinity)) == len(affinity) and affinity == startup.get("cpu_affinity") and
            workload_cpu not in affinity,
            "server affinity is missing or includes workload CPU")

    if workspace is None and mode == "record" and startup.get("source") == "local_responses":
        from run_restricted_demo import replay_project_path
        workspace = replay_project_path(startup["uid"], tape["workload"])
    indexed, outcomes, profiles = journal_exchanges(tape, rows, mode, workspace)
    private_treatment = (private_controls is True and tape.get("version") == 2 and
                         tape.get("visibility") == "private_provider_controls")
    requests = []
    errors = {k: [] for k in ("frame", "gap", "first", "last", "header")}
    for index, (exchange, row) in enumerate(zip(exchanges, indexed, strict=True)):
        require(row.get("serving_tid") == startup["pid"] and row.get("cpu_affinity") == affinity,
                "response served from unexpected process or CPU affinity")
        packed = json.dumps(exchange["request"], sort_keys=True, separators=(",", ":")).encode()
        digest = sha256(packed).hexdigest()
        require(row.get("request_sha256") == digest, "stream request differs from recorded request")
        treatment = {}
        if "http_safety_treatment" in exchange:
            value = exchange["http_safety_treatment"]
            require(validate_treatment(value, private_controls=private_treatment), "invalid recorded HTTP safety treatment")
            stamp = treatment_digest(value)
            require(row.get("http_safety_treatment_sha256") == stamp,
                    "HTTP safety treatment differs from the corresponding recorded exchange")
            treatment["http_safety_treatment_sha256"] = stamp
        else:
            require("http_safety_treatment_sha256" not in row, "unexpected HTTP safety treatment digest")
        start, end, header = (row.get(k) for k in ("request_ns", "complete_ns", "headers_ns"))
        require(integer(start, wall_start) and integer(end, start) and end <= wall_end and integer(header) and
                (not requests or start > requests[-1]["request_ns"]),
                "invalid request or header timestamps")
        require(header >= exchange["headers_ns"], "headers were sent before the tape deadline")
        errors["header"].append(header - exchange["headers_ns"])
        observed = row.get("frames")
        expected = list(frame_bytes(exchange))
        require(isinstance(observed, list) and expected and len(observed) == len(expected),
                "incomplete or extra stream frames")
        sent, targets = [], []
        size = wire_size = projected = 0
        for (target, data), frame in zip(expected, observed):
            require(isinstance(frame, dict) and integer(frame.get("target_ns")) and
                    frame["target_ns"] == target and frame.get("sha256") == sha256(data).hexdigest(),
                    "stream frame bytes, order, or recorded deadline differ")
            fields = set(frame)
            digest_fields = {"target_ns", "actual_ns", "sha256"}
            if fields == digest_fields:
                wire_size += len(data)
            else:
                control_fields = set()
                if tape.get("version") == 2:
                    from replay_private_controls import moderation_frame_digest
                    moderation = moderation_frame_digest(data)
                    if moderation is not None:
                        require(frame.get("private_moderation_sha256") == moderation,
                                "projected carrier changed the recorded moderation value")
                        control_fields.add("private_moderation_sha256")
                if private_treatment and startup.get("source") == "openai_responses_api":
                    from replay_private_controls import item_metadata_frame_digest
                    annotation = item_metadata_frame_digest(data)
                    if annotation is not None:
                        require(frame.get("private_message_metadata_sha256") == annotation,
                                "projected carrier changed the recorded item annotation or its binding")
                        control_fields.add("private_message_metadata_sha256")
                require(mode == "record" and fields == digest_fields | {"wire_sha256", "wire_bytes"} | control_fields
                        and isinstance(frame["wire_sha256"], str) and HEX_DIGEST.fullmatch(frame["wire_sha256"])
                        and frame["wire_sha256"] != frame["sha256"] and integer(frame["wire_bytes"], 1)
                        and permitted_projection(data),
                        "invalid disclosure of a projected live response frame")
                projected += 1
                wire_size += frame["wire_bytes"]
            actual = frame.get("actual_ns")
            require(integer(actual) and actual >= target and
                    actual >= (sent[-1] if sent else header) and start + actual <= end,
                    "stream frame sent early, out of order, or after request completion")
            if sent:
                errors["gap"].append(abs((actual - sent[-1]) - (target - targets[-1])))
            errors["frame"].append(actual - target)
            sent.append(actual)
            targets.append(target)
            size += len(data)
        errors["first"].append(sent[0] - targets[0])
        errors["last"].append(sent[-1] - targets[-1])
        requests.append({"index": index, "request_sha256": digest, "response_sha256": exchange["response_sha256"],
                         **treatment,
                         "request_ns": start,
                         "first_frame_ns": start + sent[0], "last_frame_ns": start + sent[-1],
                         "first_offset_ns": sent[0], "last_offset_ns": sent[-1], "complete_ns": end,
                         "planned_first_offset_ns": targets[0], "planned_last_offset_ns": targets[-1],
                         "frames": len(sent), "bytes": size, "wire_bytes": wire_size,
                         "projected_frames": projected})

    return {"mode": mode, "workload": tape["workload"], "cpu_affinity": affinity,
            "server_pid": startup["pid"], "server_start_ticks": startup["start_ticks"],
            "server_uid": startup["uid"], "server_cpu_ns": cpu_end - cpu_start, "server_wall_ns": wall_end - wall_start,
            "request_count": count, "requests": requests,
            "frame_count": sum(r["frames"] for r in requests), "byte_count": sum(r["bytes"] for r in requests),
            "wire_byte_count": sum(r["wire_bytes"] for r in requests),
            "projected_frame_count": sum(r["projected_frames"] for r in requests),
            **({"local_tool_results": outcomes} if outcomes else {}),
            **({"local_schema_profiles": profiles} if profiles else {}),
            **{f"{kind}_abs_error_ns": timing_stats(values) for kind, values in errors.items()}}


def compare_stream_clocks(baseline, replay):
    """Remove the independent run start clocks and separate submission shift from flush error."""
    require(baseline["workload"] == replay["workload"] and baseline["mode"] in ("record", "scripted") and
            replay["mode"] == "replay" and len(baseline["requests"]) == len(replay["requests"]) > 0,
            "cannot compare unmatched stream sessions")
    base = replay["requests"][0]["request_ns"] - baseline["requests"][0]["request_ns"]
    shifts = []
    for old, new in zip(baseline["requests"], replay["requests"]):
        require(old["index"] == new["index"] and old["request_sha256"] == new["request_sha256"] and
                old["response_sha256"] == new["response_sha256"] and
                old.get("http_safety_treatment_sha256") == new.get("http_safety_treatment_sha256") and
                old["frames"] == new["frames"] and old["bytes"] == new["bytes"],
                "cannot compare different requests or responses")
        submission = new["request_ns"] - old["request_ns"] - base
        first = new["first_frame_ns"] - old["first_frame_ns"] - base
        last = new["last_frame_ns"] - old["last_frame_ns"] - base
        shifts.append({"index": old["index"], "submission_shift_ns": submission,
                       "first_frame_shift_ns": first, "last_frame_shift_ns": last,
                       "first_delay_change_ns": first - submission, "last_delay_change_ns": last - submission})
    return shifts
