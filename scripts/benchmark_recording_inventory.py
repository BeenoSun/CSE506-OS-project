"""Render recording references from the cohort's public verification receipts."""
from decimal import Decimal

from benchmark_tape import INSTANCE
from benchmark_trial_fidelity import SHA256
from verify_real_demo import integer, require


def receipt_identity(instance, receipt):
    require(isinstance(receipt, dict) and receipt.get("ok") is True
            and receipt.get("instance_id") == instance, "verification receipt identity mismatch")
    digest = receipt.get("recording_sha256")
    require(isinstance(digest, str) and SHA256.fullmatch(digest), "invalid recording digest")
    return digest


def replay_p95(receipt, field):
    timing = receipt.get(field)
    require(isinstance(timing, dict) and integer(timing.get("p95")), "invalid frame timing receipt")
    return f"{Decimal(timing['p95']) / 1_000_000:.3f}"


def recording_inventory_lines(candidates):
    """Render verified current recordings without opening any referenced files."""
    entries = []
    omitted = 0
    for row in candidates:
        if row.get("screening") != "accepted":
            continue
        record = row.get("record_verification")
        if record is None:
            omitted += 1
            continue
        instance = row.get("instance_id")
        require(isinstance(instance, str) and INSTANCE.fullmatch(instance), "invalid benchmark identity")
        digest = receipt_identity(instance, record)
        requests, tools, frames = (record.get(key) for key in ("model_requests", "tool_calls", "frames"))
        require(integer(requests, 1) and integer(tools) and integer(frames, requests),
                "invalid recording verification counts")
        for key, expected in (("model_requests", requests), ("tool_calls", tools)):
            if key in row:
                require(integer(row[key]) and row[key] == expected, "recording and candidate counts differ")

        replay_status = row.get("replay", "pending")
        require(replay_status in ("passed", "pending", "failed"), "invalid replay status")
        grades, latency, reference = 1, "—", "—"
        if replay_status == "passed":
            replay = row.get("replay_verification")
            if replay is None or row.get("private_recording") is None:
                replay_status = "verification incomplete"
            else:
                require(digest == receipt_identity(instance, replay), "replay recording digest differs")
                expected_counts = {"matching_model_requests": requests, "matching_tool_calls": tools,
                                   "matching_exit_codes": tools, "frames": frames, "independent_grades": 2,
                                   "replay_outbound_requests": 0}
                require(replay.get("matching_patch") is True and all(
                    integer(replay.get(k)) and replay[k] == expected for k, expected in expected_counts.items()),
                    "inconsistent replay verification counts")
                path = f"tasks/{instance}/record-relay/tape.json"
                require(row["private_recording"] == path, "recording reference differs from cohort path")
                latency = (replay_p95(replay, "record_frame_lateness_ns") + " / " +
                           replay_p95(replay, "replay_frame_lateness_ns"))
                grades, reference = 2, f"`{path}`"
        entries.append(f"| `{instance}` | {replay_status} | {grades} | {requests} | {tools} | {frames} | "
                       f"{latency} | `{digest}` | {reference} |")

    lines = ["", "### Recording inventory", ""]
    if entries:
        lines += ["The counts come from the independently graded recording. A passed replay matched the "
                  "model requests, executed tool calls, exit codes, streamed frames and final patch. "
                  "Its reference is relative to the host's private cohort directory.", "",
                  "| Instance | Replay | Independent grades passed | Model requests | Tool calls | Frames | "
                  "Record / replay p95 frame lateness (ms) | Recording SHA-256 | Private reference |",
                  "| --- | --- | ---: | ---: | ---: | ---: | ---: | --- | --- |", *entries]
    else:
        lines.append("This snapshot contains no independently verified recording receipts.")
    if omitted:
        lines += ["", f"The snapshot omits recording verification receipts for {omitted} accepted "
                      f"{'instance' if omitted == 1 else 'instances'}."]
    return lines
