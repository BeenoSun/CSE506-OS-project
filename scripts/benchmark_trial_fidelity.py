"""Verify a SWE-bench recording and fresh offline replay against independent evidence."""
import re

from benchmark_budget import MAX_OUTPUT_TOKENS, MODEL, _usage_bounds
from benchmark_grader import candidate_row, grading_pins
from benchmark_tape import REASONING, read_tape_with_digest
from replay_fidelity import compare_stream_clocks, timing_stats, verify_stream
from replay_local_checks import _hook_sequence, bind_exchange_tools
from verify_api_usage import completed_response
from verify_real_demo import integer, read_jsonl, require


SHA256 = re.compile(r"[a-f0-9]{64}")
# Both limits refer to per-request complete SSE events, relative to the request's own clock.
FLUSH_P95_NS = 10_000_000
BOUNDARY_FLOOR_NS = 100_000_000


def verify_grade(instance, grade):
    inventory, candidate = candidate_row(instance)
    image, grader = grading_pins(inventory, candidate)
    expected = {"instance_id": instance, "status": "accepted", "base_commit": candidate["base_commit"],
                "dataset_revision": inventory["revision"], "grader_commit": grader["commit"],
                "image_manifest": image["platform_manifest_digest"]}
    require(all(grade.get(k) == v for k, v in expected.items()), "grade differs from benchmark pins")
    require(integer(grade.get("patch_bytes"), 1) and SHA256.fullmatch(grade["patch_sha256"])
            and re.fullmatch(r"pilot-[0-9a-f]{32}", grade["official_run_id"]), "missing official grade identity")
    for group in ("FAIL_TO_PASS", "PASS_TO_PASS"):
        counts = grade["tests"][group]
        require(integer(counts.get("expected"), int(group == "FAIL_TO_PASS"))
                and counts["passed"] == counts["expected"] and counts["failed"] == 0,
                "independent benchmark tests did not pass")


def verify_client(client, hooks, exchanges):
    uid, pid, cpu = (client[k] for k in ("uid", "pid", "cpu"))
    require(client.get("ok") is True and client["returncode"] == 0 and client["timed_out"] is False
            and integer(uid, 1) and integer(pid, 1) and integer(cpu) and client["policy"] == 0
            and (client["model"], client["effort"], client["mode"]) == (MODEL, "medium", "standard")
            and SHA256.fullmatch(client["codex_sha256"]), "invalid native execution identity or status")
    rows = read_jsonl(hooks)
    require(all(row.get("uid") == row.get("euid") == uid
                and (row.get("nearest_codex_ancestor") or {}).get("pid") == pid
                and row.get("affinity") == [cpu] and row.get("policy") == 0 for row in rows),
            "hook identity differs from native execution")
    events, tools, models, _ = _hook_sequence(rows, client["started_ns"], client["finished_ns"])
    require(client["events"] == events and client["model_requests"] == len(models)
            and client["tool_calls"] == len(tools) == len(client["outcomes"])
            and client["command_sha256"] == [tool["command_sha256"] for tool in tools]
            and all(type(row.get("exit_code")) is int and SHA256.fullmatch(row["output_sha256"])
                    for row in client["outcomes"]), "native command outcomes differ from hooks")
    bind_exchange_tools(exchanges, {"model_requests": len(models), "hook_sequence": events, "tool_calls": tools})


def verify_usage(exchanges, rows):
    totals = dict(input_tokens=0, output_tokens=0, lower_cost_nanousd=0, upper_cost_nanousd=0)
    models = set()
    for exchange, row in zip(exchanges, rows, strict=True):
        req, usage = row["api_request"], row["api_usage"]
        receipt = completed_response(exchange)
        model = receipt["model"]
        require(req["model"] == MODEL and req["reasoning"] == REASONING and req["store"] is False
                and req["service_tier"] == "default" and integer(req["max_output_tokens"], 1)
                and req["max_output_tokens"] <= MAX_OUTPUT_TOKENS, "unexpected upstream settings")
        amounts = _usage_bounds(receipt, req["max_output_tokens"])
        require(receipt.get("status", "completed") == "completed"
                and all(usage.get(k) == value for k, value in amounts.items()),
                "usage or cost differs from terminal provider receipt")
        models.add(model)
        for field in totals:
            totals[field] += usage[field]
    return dict(totals, response_models=sorted(models))


def stage(instance, exchanges, mode, journal, client, hooks, grade):
    verify_grade(instance, grade)
    verify_client(client, hooks, exchanges)
    verify_profile(instance, client)
    return verify_relay(instance, exchanges, mode, journal, client)


def verify_profile(instance, client):
    if "runtime_image" in client:
        from benchmark_python import pin
        require(client["runtime_image"] == pin(instance), "unexpected benchmark runtime image")
    if "workflow_profile" in client:
        require(client["workflow_profile"] == "foreground-shell-v2", "unknown benchmark workflow profile")


def verify_relay(instance, exchanges, mode, journal, client):
    """Verify tape and transport independently of local tool accounting completeness."""
    rows = read_jsonl(journal)
    start, end = rows[0], rows[-1]
    expected_source = "tape" if mode == "replay" else "openai_responses_api"
    require(start.get("source") == expected_source and start.get("instance") == instance
            and start.get("model") == MODEL and start.get("effort") == "medium"
            and start.get("reasoning_mode") == "standard" and start.get("scheduler_policy") == 0
            and start.get("uid") != client["uid"], "unexpected relay identity or configuration")
    attempts = end.get("outbound_post_attempts")
    require(type(attempts) is int and attempts == (len(exchanges) if mode == "record" else 0),
            "outbound request count differs from session mode")
    # The F07 file carries its own instance/configuration identity. Its exchange fields use the
    # F06 private representation, including the per-frame projection and HTTP control digests.
    tape = {"workload": instance, "exchanges": exchanges, "version": 2, "visibility": "private_provider_controls"}
    stream = verify_stream(tape, rows, mode, workload_cpu=client["cpu"], private_controls=True)
    requests = stream["requests"]
    require(client["started_ns"] <= requests[0]["request_ns"]
            and requests[-1]["complete_ns"] <= client["finished_ns"], "relay exchanges outside native task")
    if mode == "record":
        usage = verify_usage(exchanges, rows[1:-1])
    else:
        require("api_budget" not in end and all("api_request" not in row and "api_usage" not in row
                                                for row in rows[1:-1]), "offline replay contains billing records")
        usage = {}
    return stream, usage


def verify_record(instance, tape_path, *, record_journal, record_client, record_hooks, record_grade):
    exchanges, recording_sha256 = read_tape_with_digest(tape_path, instance)
    stream, usage = stage(instance, exchanges, "record", record_journal, record_client, record_hooks, record_grade)
    return {"ok": True, "instance_id": instance, "recording_sha256": recording_sha256, "model_requests": len(exchanges),
            "tool_calls": record_client["tool_calls"], "frames": stream["frame_count"], "usage": usage}


def verify_pair(instance, tape_path, *, record_journal, replay_journal, record_client, replay_client,
                record_hooks, replay_hooks, record_grade, replay_grade):
    exchanges, recording_sha256 = read_tape_with_digest(tape_path, instance)
    recorded, usage = stage(instance, exchanges, "record", record_journal, record_client, record_hooks, record_grade)
    replayed, _ = stage(instance, exchanges, "replay", replay_journal, replay_client, replay_hooks, replay_grade)
    require(all(record_client[k] == replay_client[k] for k in ("codex_sha256", "uid", "cpu", "command_sha256",
                                                               "events")), "native binary, CPU or decisions changed")
    verify_pair_context(record_client, replay_client, recorded, replayed, record_grade, replay_grade)
    outcomes = list(zip(record_client["outcomes"], replay_client["outcomes"], strict=True))
    require(all(a["exit_code"] == b["exit_code"] for a, b in outcomes), "actual command exit codes changed")
    return {"ok": True, "instance_id": instance, "recording_sha256": recording_sha256,
            "matching_model_requests": len(exchanges),
            "matching_tool_calls": len(outcomes), "matching_exit_codes": len(outcomes),
            "matching_raw_output_digests": sum(a["output_sha256"] == b["output_sha256"] for a, b in outcomes),
            "matching_patch": True, "independent_grades": 2, "replay_outbound_requests": 0, "usage": usage,
            **verify_stream_pair(recorded, replayed)}


def verify_pair_context(record_client, replay_client, recorded, replayed, record_grade, replay_grade):
    require(all(record_client.get(k) == replay_client.get(k) for k in ("runtime_image", "workflow_profile")),
            "native dependency environment or workflow profile changed")
    require((record_client["pid"], record_client["started_ns"]) != (replay_client["pid"], replay_client["started_ns"])
            and (recorded["server_pid"], recorded["server_start_ticks"]) !=
                (replayed["server_pid"], replayed["server_start_ticks"])
            and recorded["cpu_affinity"] == replayed["cpu_affinity"], "distinct equivalent sessions required")
    require(record_grade["official_run_id"] != replay_grade["official_run_id"]
            and all(record_grade[k] == replay_grade[k] for k in ("patch_sha256", "patch_bytes", "tests")),
            "independent replay grade or final patch differs")


def verify_stream_pair(recorded, replayed):
    clocks = compare_stream_clocks(recorded, replayed)
    require(replayed["frame_abs_error_ns"]["p95"] <= max(FLUSH_P95_NS, 5 * recorded["frame_abs_error_ns"]["p95"]),
            "replay p95 event lateness exceeds tolerance")
    for request, delta in zip(recorded["requests"], clocks, strict=True):
        tolerance = max(BOUNDARY_FLOOR_NS, request["last_offset_ns"] // 100)
        require(abs(delta["first_delay_change_ns"]) <= tolerance and abs(delta["last_delay_change_ns"]) <= tolerance,
                "stream boundary timing differs materially from recording")
    return {"frames": replayed["frame_count"], "bytes": replayed["byte_count"],
            "record_frame_lateness_ns": recorded["frame_abs_error_ns"],
            "replay_frame_lateness_ns": replayed["frame_abs_error_ns"],
            "replay_gap_abs_error_ns": replayed["gap_abs_error_ns"],
            "first_frame_abs_delay_change_ns": timing_stats([abs(d["first_delay_change_ns"]) for d in clocks]),
            "last_frame_abs_delay_change_ns": timing_stats([abs(d["last_delay_change_ns"]) for d in clocks])}
