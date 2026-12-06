"""Render recording references from the cohort's public verification receipts."""
from decimal import Decimal

from benchmark_protocol import (LEGACY_PROFILE, NATIVE_PROFILE, STABLE_HOME_PROFILE, STABLE_NATIVE_HOME_LAYOUT,
                                workflow_profile)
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


def listing_verification_row(instance, receipt, shells):
    if not any(k.startswith("verified_listing_") for k in receipt):
        return None
    exact = receipt.get("matching_raw_output_digests")
    require(integer(exact) and exact <= shells, "invalid exact shell output count")
    values = [f"`{instance}`", str(exact)]
    expanded = any(k.startswith("verified_listing_proc_link_") for k in receipt)
    for category in ("timestamp", "proc_link"):
        prefix = f"verified_listing_{category}_"
        if category == "proc_link" and not expanded:
            continue
        actions, fields = receipt.get(prefix + "actions"), receipt.get(prefix + "fields")
        require(integer(actions) and integer(fields) and actions <= shells
                and (not fields or actions > 0 and exact + actions <= shells)
                and (not expanded or fields >= actions),
                "inconsistent verified listing counts")
        values.extend((str(actions), str(fields)))
    return values


def recording_inventory_lines(candidates, profile=None):
    """Render verified current recordings without opening any referenced files."""
    entries = []
    native_actions = []
    listing_rows = []
    directory_scope_rows = []
    clipped_rows = []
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
        wire = workflow_profile(profile) if profile is not None else None
        native = NATIVE_PROFILE in (wire, row.get("workflow_profile"), record.get("workflow_profile"))
        if profile == STABLE_HOME_PROFILE:
            require(all(receipt.get("native_home_layout") == STABLE_NATIVE_HOME_LAYOUT for receipt in (row, record)),
                    "recording has an inconsistent private home layout")
        shell_actions = tools
        if native:
            require(wire in (None, NATIVE_PROFILE) and row.get("workflow_profile", NATIVE_PROFILE) == NATIVE_PROFILE
                    and record.get("workflow_profile") == NATIVE_PROFILE, "inconsistent native recording profile")
            kinds = ("shell_actions", "patch_actions", "direct_patch_actions", "intercepted_patch_actions")
            require(all(integer(record.get(k)) for k in kinds), "incomplete native tool counters")
            shell_actions, patches, direct, intercepted = [record[k] for k in kinds]
            require(shell_actions + patches == tools and direct + intercepted == patches, "invalid native tool totals")
            native_actions.append(f"| `{instance}` | {shell_actions} | {direct} | {intercepted} |")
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
                                   "matching_exit_codes": shell_actions, "frames": frames, "independent_grades": 2,
                                   "replay_outbound_requests": 0}
                if native:
                    require(replay.get("workflow_profile") == NATIVE_PROFILE, "replay workflow profile differs")
                    if profile == STABLE_HOME_PROFILE:
                        require(replay.get("native_home_layout") == STABLE_NATIVE_HOME_LAYOUT,
                                "replay has an inconsistent private home layout")
                    expected_counts.update({"matching_" + k: record[k] for k in kinds})
                    expected_counts["matching_action_statuses"] = tools
                    listing_row = listing_verification_row(instance, replay, shell_actions)
                    if listing_row:
                        listing_rows.append(listing_row)
                    scope_keys = ("verified_directory_full_output_actions", "verified_directory_model_visible_only_actions")
                    if any(k in replay for k in scope_keys):
                        full, visible = [replay.get(k) for k in scope_keys]
                        require(listing_row and integer(full) and integer(visible)
                                and full + visible == replay["verified_listing_timestamp_actions"],
                                "inconsistent directory output coverage")
                        directory_scope_rows.append(f"| `{instance}` | {full} | {visible} |")
                    if "verified_equal_model_visible_clipped_actions" in replay:
                        clipped = replay["verified_equal_model_visible_clipped_actions"]
                        exact = replay.get("matching_raw_output_digests")
                        changed = replay.get("verified_listing_timestamp_actions", 0)
                        require(integer(clipped) and integer(exact) and exact + changed + clipped <= shell_actions,
                                "inconsistent clipped shell output coverage")
                        if clipped:
                            clipped_rows.append(f"| `{instance}` | {clipped} |")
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
        base = (f"`/var/lib/cse506-followup07/protocols/{profile}`"
                if profile and profile != LEGACY_PROFILE else "`/var/lib/cse506-followup07`")
        lines += ["The counts come from the independently graded recording. A passed replay matched the "
                  "model requests, executed actions, shell exit codes, streamed frames and final patch. "
                  f"The private references below are relative to {base}.", "",
                  "| Instance | Replay | Independent grades passed | Model requests | Tool calls | Frames | "
                  "Record / replay p95 frame lateness (ms) | Recording SHA-256 | Private reference |",
                  "| --- | --- | ---: | ---: | ---: | ---: | ---: | --- | --- |", *entries]
        if native_actions:
            lines += ["", "| Instance | Shell actions | Direct native patches | Intercepted native patches |",
                      "| --- | ---: | ---: | ---: |", *native_actions]
        if listing_rows:
            columns = ["Instance", "Exact shell output digests", "Listing actions verified", "Changed display-time fields"]
            if any(len(row) == 6 for row in listing_rows):
                columns += ["Actions with verified /proc links", "Changed /proc link-count fields"]
            lines += ["", "| " + " | ".join(columns) + " |", "| --- |" + " ---: |" * (len(columns) - 1)]
            for listing in listing_rows:
                lines.append("| " + " | ".join(listing + ["—"] * (len(columns) - len(listing))) + " |")
        if directory_scope_rows:
            lines += ["", "| Instance | Directory actions with full outputs matched outside time fields | "
                      "Directory actions checked on model-visible output only |", "| --- | ---: | ---: |", *directory_scope_rows]
        if clipped_rows:
            lines += ["", "| Instance | Clipped shell actions with equal model-visible output and different native hashes |",
                      "| --- | ---: |", *clipped_rows]
    else:
        lines.append("This snapshot contains no independently verified recording receipts.")
    if omitted:
        lines += ["", f"The snapshot omits recording verification receipts for {omitted} accepted "
                      f"{'instance' if omitted == 1 else 'instances'}."]
    return lines
