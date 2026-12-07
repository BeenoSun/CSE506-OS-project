"""Verify native-tools-v3 recordings, observed command/patch actions, and offline replays."""
from bisect import bisect_right
from hashlib import sha256
import json
import os
from pathlib import Path
import stat

from benchmark_protocol import NATIVE_PROFILE, STABLE_NATIVE_HOME_LAYOUT
from benchmark_tape import read_tape_with_digest
from benchmark_trial_fidelity import (SHA256, client_placement, observed_placement, verify_grade,
                                      verify_pair_context, verify_relay, verify_stream_pair)
from replay_tape import frame_bytes
from restricted_hook import digest
from verify_real_demo import integer, read_jsonl, require


NO_EXECUTION = {"pre_execution_denied", "invalid_arguments", "missing_executable"}


def _calls(items, workspace):
    from benchmark_patch_intent import patch_effects
    decisions = []
    for item in items:
        kind = item.get("type", "")
        if not kind.endswith("_call"):
            continue
        ident = item.get("call_id")
        require(isinstance(ident, str) and ident, "native tool call has no identifier")
        name = item.get("name")
        command = workdir = None
        family, canonical = "other", "other"
        if name in ("functions.exec_command", "exec_command") and kind == "function_call":
            try:
                args = json.loads(item["arguments"])
                command = args.get("cmd") if isinstance(args, dict) else None
                workdir = args.get("workdir") if isinstance(args, dict) else None
            except (TypeError, KeyError, ValueError):
                command = None
            family, canonical = "shell", "Bash"
        elif name in ("functions.apply_patch", "apply_patch") and kind == "custom_tool_call":
            family, canonical, command = "direct_patch", "apply_patch", item.get("input")
        effects = None
        if isinstance(command, str):
            try:
                effects = patch_effects(command, workspace, shell=family == "shell", workdir=workdir)
            except ValueError:
                # A malformed model proposal can legitimately produce a pre-execution rejection.
                effects = None
            if effects and family == "shell":
                family = "intercepted_patch"
        decisions.append({"call_id_sha256": digest(ident), "name": canonical, "kind": family,
                          "argument_sha256": sha256(command.encode("utf-8", "surrogatepass")).hexdigest()
                          if isinstance(command, str) else None, "effects": effects})
    return decisions


def model_tool_groups(exchanges, workspace=None):
    """Return screened model decisions in their native response round and order."""
    groups, seen = [], set()
    for exchange in exchanges:
        emitted, terminal = [], None
        wire = b"".join(data for _, data in frame_bytes(exchange)).replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        for block in wire.split(b"\n\n"):
            data = b"\n".join(line[5:].removeprefix(b" ") for line in block.splitlines() if line.startswith(b"data:"))
            if not data or data == b"[DONE]":
                continue
            event = json.loads(data)
            if event["type"] == "response.output_item.done":
                emitted.append(event["item"])
            elif event["type"] == "response.completed":
                require(terminal is None, "duplicate response completion")
                terminal = event["response"].get("output") or []
        require(terminal is not None, "missing response completion")
        streamed, final = _calls(emitted, workspace), _calls(terminal, workspace)
        require(not streamed or not final or streamed == final, "terminal and streamed tool decisions differ")
        group = final or streamed
        for call in group:
            key = call["call_id_sha256"]
            require(key not in seen, "reused tool call identity")
            seen.add(key)
        groups.append(group)
    return groups


def bind_native_actions(groups, observed, hooks, errors, workspace=None):
    """Associate each real native completion once, accounting separately for pre-execution failures."""
    counts = dict(tool_calls=0, shell_actions=0, patch_actions=0, direct_patch_actions=0,
                  intercepted_patch_actions=0, nonexecuted_decisions=0)
    sequence = []
    for turn, (calls, actions, starts, responses) in enumerate(zip(groups, observed, hooks, errors, strict=True)):
        hook_map = {row["call_id_sha256"]: row for row in starts}
        require(len(starts) == len(hook_map) and hook_map.keys() <= {c["call_id_sha256"] for c in calls},
                "duplicate or unbound native tool hook")
        pos = 0
        for decision in calls:
            key, argument = decision["call_id_sha256"], decision["argument_sha256"]
            hook = hook_map.get(key)
            if hook is not None:
                require(hook["decision"] in ("allow", "deny") and
                        hook.get("decision_sha256") in (None, argument), "native hook contradicts requested tool")
            status = responses.get(key)
            if status in NO_EXECUTION:
                counts["nonexecuted_decisions"] += 1
                continue
            require(hook is None or hook["decision"] == "allow", "denied tool lacks a verified failure response")
            require(pos < len(actions), "missing observed command or patch")
            action = actions[pos]
            pos += 1
            require(action.get("status") in ("completed", "failed")
                    and action.get("decision_sha256") in (None, argument), "native action outcome differs from intent")
            if action["kind"] == "command_execution":
                require(decision["name"] == "Bash" and argument and action["command_sha256"] == argument
                        and type(action["exit_code"]) is int and SHA256.fullmatch(action["output_sha256"]),
                        "native command differs from model decision")
                counts["shell_actions"] += 1
                succeeded = action["exit_code"] == 0
            else:
                require(action["kind"] == "file_change" and decision["kind"] in ("direct_patch", "intercepted_patch")
                        and integer(action["change_count"], int(action["status"] == "completed"))
                        and SHA256.fullmatch(action["changes_sha256"]), "native patch has no matching model decision")
                effects = decision["effects"]
                if effects and action["status"] == "completed":
                    require(all(action[k] == effects[k] for k in ("changes_sha256", "change_count")),
                            "native patch path or operation differs from requested change")
                else:
                    # Some failed patches have no affected paths. Require an independently hashed intent.
                    require(argument and ((hook and hook.get("decision_sha256") == argument)
                                          or action.get("decision_sha256") == argument),
                            "native patch lacks an attributable intent or path set")
                counts[decision["kind"] + "_actions"] += 1
                counts["patch_actions"] += 1
                succeeded = action["status"] == "completed"
            if status in ("executed_success", "executed_failure"):
                require(succeeded == (status == "executed_success"),
                        "actual tool status differs from returned native result")
            counts["tool_calls"] += 1
            sequence.append({**decision, **action, "model_index": turn, "actual_kind": action["kind"],
                             "kind": decision["kind"]})
        require(pos == len(actions), "extra native execution without a matching model decision")
    return counts, sequence


def _native_evidence(exchanges, hooks_path, client, *, evaluation=None):
    from benchmark_native_metrics import summarize_rows
    from benchmark_native_actions import execution_spans, validate_actions
    from benchmark_native_catalog import CATALOG_SHA256
    policy, affinity = client_placement(client, evaluation)
    require(client.get("ok") is True and client["returncode"] == 0 and client["timed_out"] is False
            and client["policy"] == policy and integer(client["uid"], 1) and integer(client["pid"], 2)
            and integer(client["cpu"]) and client.get("workflow_profile") == NATIVE_PROFILE
            and SHA256.fullmatch(client["codex_sha256"])
            and (client["model"], client["effort"], client["mode"]) == ("gpt-6.2-sol", "medium", "standard"),
            "unexpected native client identity or settings")
    require("native_home_layout" not in client or client["native_home_layout"] == STABLE_NATIVE_HOME_LAYOUT,
            "unknown native home layout")
    catalog = Path(hooks_path).parent / "native-catalog.json"
    with os.fdopen(os.open(catalog, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as source:
        require(stat.S_ISREG(os.fstat(source.fileno()).st_mode), "invalid retained native catalog")
        data = source.read(256 * 1024 + 1)
    # The first v3 worker retained the catalog itself before its summary exposed this digest.
    require(len(data) <= 256 * 1024 and sha256(data).hexdigest() == CATALOG_SHA256
            and ("catalog_sha256" not in client or client["catalog_sha256"] == CATALOG_SHA256),
            "native tool catalog differs from pinned configuration")
    hooks = read_jsonl(hooks_path)
    for row in hooks:
        ancestor = row.get("nearest_codex_ancestor") or {}
        require(row.get("valid_json") is True and row.get("synthetic") is False
                and row.get("uid") == row.get("euid") == ancestor.get("uid") == client["uid"]
                and ancestor.get("pid") == client["pid"] and ancestor.get("exe") == "codex"
                and integer(ancestor.get("start_ticks"), 1)
                and ancestor["start_ticks"] == row["native_cpu"]["root_start_ticks"]
                and observed_placement(row, policy, affinity),
                "untrusted native hook identity or CPU")
    require(client["events"] == [row["event"] for row in hooks], "reported event sequence differs from native hooks")
    items = read_jsonl(Path(hooks_path).parent / "native-tools.jsonl")
    samples = [row["native_cpu"] for row in hooks + items]
    require(all(sample["root_pid"] == client["pid"] for sample in samples),
            "tool CPU samples belong to another client")
    metrics = summarize_rows(hooks, items, client["started_ns"], client["finished_ns"],
                             evaluation_cpus=evaluation["cpus"] if evaluation is not None else None)
    checked = ("tool_cpu_ns", "wall_ns", "llm_to_tool", "tool_to_llm", "tool_calls", "shell_actions",
               "patch_actions", "measured_actions", "shell_cpu_ns", "patch_cpu_ns", "cpu_resolution_ns",
               "method", "accounting", "C", "F")
    require(all(client[k] == metrics[k] for k in checked), "reported CPU service or transitions differ from evidence")
    if evaluation is not None:
        require(client.get("unavailable_cli_cpu_samples", 0) == metrics["unavailable_cli_cpu_samples"],
                "unavailable CLI CPU count differs from evidence")
    windows = [row["entry_ns"] for row in hooks if row["event"] == "PreModelRequest"]
    require(len(windows) == len(exchanges) == client["model_requests"], "model window count differs from captured stream")
    workspace = Path(hooks_path).parent.parent / "workspace"
    groups = model_tool_groups(exchanges, workspace=workspace)
    observed, starts = [[] for _ in groups], [[] for _ in groups]
    spans = execution_spans(items, hooks, client["started_ns"], client["finished_ns"])
    actions = validate_actions(items, hooks, client["started_ns"], client["finished_ns"])
    require(actions == client["actions"] and len(actions) == len(spans),
            "reported action differs from private CLI completion")
    finished_models = {id(row): index for index, row in enumerate(h for h in hooks if h["event"] == "PostModelRequest")}
    for span, action in zip(spans, actions, strict=True):
        position = finished_models[id(span["after_model"])]
        observed[position].append(action)
    for row in hooks:
        if row["event"] == "PreToolUse":
            position = bisect_right(windows, row["entry_ns"]) - 1
            require(position >= 0, "tool hook before first model request")
            starts[position].append({"call_id_sha256": row["tool_use_id"], "decision": row["guard"]["decision"],
                                     "decision_sha256": row.get("decision_sha256", row.get("command_sha256"))})
    errors = []
    for i in range(len(groups)):
        rows = exchanges[i + 1]["request_components"]["tool_results"] if i + 1 < len(groups) else []
        errors.append({r["call_id_sha256"]:r["status"] for r in rows})
    counts, sequence = bind_native_actions(groups, observed, starts, errors)
    require(all(counts[k] == client[k] for k in ("tool_calls", "shell_actions", "patch_actions"))
            and counts["tool_calls"] == client["measured_actions"] > 0, "incomplete native tool CPU coverage")
    return counts, sequence


def executed_tool_groups(exchanges, record_hooks, record_client):
    """Return only observed native actions, grouped by source exchange for the kernel proof."""
    _, sequence = _native_evidence(exchanges, record_hooks, record_client)
    result = [[] for _ in exchanges]
    for row in sequence:
        result[row["model_index"]].append({k:row[k] for k in ("call_id_sha256", "name", "kind", "actual_kind")})
    return result


def fixed_recording_outcomes(instance, tape_path, record_hooks, record_client, expected_stamp):
    """Prepare the isolated relay's content-free outcomes from the attested recording."""
    from benchmark_fixed_trajectory import recorded_outcomes
    exchanges, stamp = read_tape_with_digest(tape_path, instance, workflow_profile=NATIVE_PROFILE)
    require(stamp == expected_stamp, "fixed trajectory recording changed")
    _, sequence = _native_evidence(exchanges, record_hooks, record_client)
    return recorded_outcomes(exchanges, sequence)


def _stage(instance, exchanges, mode, journal, client, hooks, grade, *, evaluation=None):
    verify_grade(instance, grade, evaluation=evaluation)
    if "runtime_image" in client:
        from benchmark_python import pin
        require(client["runtime_image"] == pin(instance), "unexpected instance runtime image")
    counts, sequence = _native_evidence(exchanges, hooks, client, evaluation=evaluation)
    rows = read_jsonl(journal)
    require(rows[0].get("workflow_profile") == NATIVE_PROFILE, "wrong relay matching profile")
    for row, exchange in zip(rows[1:-1], exchanges, strict=True):
        require(row.get("request_components") == exchange["request_components"],
                "native request comparison components differ from tape")
    stream, usage = verify_relay(instance, exchanges, mode, journal, client, evaluation=evaluation)
    return counts, sequence, stream, usage


def verify_record(instance, tape_path, *, record_journal, record_client, record_hooks, record_grade):
    exchanges, stamp = read_tape_with_digest(tape_path, instance, workflow_profile=NATIVE_PROFILE)
    counts, _, stream, usage = _stage(instance, exchanges, "record", record_journal, record_client,
                                      record_hooks, record_grade)
    return {"ok": True, "instance_id": instance, "recording_sha256": stamp, "workflow_profile": NATIVE_PROFILE,
            **({"native_home_layout": record_client["native_home_layout"]} if "native_home_layout" in record_client else {}),
            "model_requests": len(exchanges), **counts, "frames": stream["frame_count"], "usage": usage}


def verify_pair(instance, tape_path, *, record_journal, replay_journal, record_client, replay_client,
                record_hooks, replay_hooks, record_grade, replay_grade, evaluation=None,
                evaluation_patch_witnesses=None, reliability_v2=False, shell_witness_fd=None, followup09=False,
                fixed_trajectory=False):
    from benchmark_directory_fidelity import directory_or_historical_receipt
    from benchmark_e2e_git_metadata import verified_git_exchanges
    require(type(reliability_v2) is bool and (not reliability_v2 or evaluation is not None),
            "revised reliability verification requires an evaluated replay")
    require(type(followup09) is bool and (not followup09 or reliability_v2),
            "Follow-up 09 verification requires the corrected evaluated replay")
    require(type(fixed_trajectory) is bool and (not fixed_trajectory or followup09),
            "fixed trajectories require evaluated native replay")
    from benchmark_e2e_shell_witness import SOURCES as HISTORICAL_SHELLS
    require(shell_witness_fd is None or reliability_v2 and instance in HISTORICAL_SHELLS,
            "unexpected historic shell witness")
    exchanges, stamp = read_tape_with_digest(tape_path, instance, workflow_profile=NATIVE_PROFILE)
    counts, original, recorded, usage = _stage(instance, exchanges, "record", record_journal, record_client,
                                               record_hooks, record_grade)
    again, repeated, replayed, _ = _stage(instance, exchanges, "replay", replay_journal, replay_client,
                                          replay_hooks, replay_grade, evaluation=evaluation)
    require(counts == again and all(record_client[k] == replay_client[k] for k in ("uid", "codex_sha256")),
            "native binary, CPU, action counts or model settings differ")
    require(record_client.get("native_home_layout") == replay_client.get("native_home_layout"),
            "native home layout changed between recording and replay")
    placement = verify_pair_context(record_client, replay_client, recorded, replayed, record_grade, replay_grade,
                                    evaluation=evaluation, tape_sha256=stamp)
    workspace = Path(record_hooks).parent.parent / "workspace"
    evaluation_checks = {}
    intermediate_hashes, diagnostic_witnesses = {}, {}
    require(evaluation is not None or evaluation_patch_witnesses is None,
            "patch result witnesses are restricted to evaluated replays")
    if fixed_trajectory:
        from benchmark_fixed_trajectory import FixedTrajectory, recorded_outcomes
        journal = read_jsonl(replay_journal)
        require(all(journal[0].get(k) is True for k in ("reliability_v2", "followup09", "fixed_trajectory"))
                and not any("fixed_trajectory" in r for r in journal[1:])
                and all("fixed_trajectory_match" not in r for r in (journal[0], journal[-1])),
                "fixed trajectory journal mode differs")
        verifier = FixedTrajectory(exchanges, recorded_outcomes(exchanges, original))
        varied, varied_requests = set(), 0
        for i, (ex, row) in enumerate(zip(exchanges, journal[1:-1], strict=True)):
            if "fixed_trajectory_match" in row:
                varied.update(verifier.verify(i, ex, row["fixed_trajectory_match"]))
                varied_requests += 1
        evaluation_checks.update(fixed_trajectory=True, fixed_varied_results=len(varied),
                                 fixed_varied_requests=varied_requests,
                                 fixed_record_tool_cpu_ns=record_client["tool_cpu_ns"],
                                 fixed_replay_tool_cpu_ns=replay_client["tool_cpu_ns"],
                                 verified_initial_git_enrichments=verified_git_exchanges(
                                     exchanges, journal, workspace, record_grade.get("base_commit"), evaluation))
    if evaluation is not None and not fixed_trajectory:
        from benchmark_e2e_patch_fidelity import PROOF, verify_patch_timing
        from benchmark_e2e_patch_result import verify_patch_display
        from benchmark_tool_result_evidence import FILENAME, recorded_tool_results
        journal = read_jsonl(replay_journal)
        require(not any("fixed_trajectory" in row or "fixed_trajectory_match" in row for row in journal),
                "workload-only comparison appeared in a strict-output replay")
        require((journal[0].get("reliability_v2") is True if reliability_v2 else "reliability_v2" not in journal[0]),
                "relay protocol differs from trusted evaluation")
        if followup09:
            require(journal[0].get("followup09") is True and all("followup09" not in r for r in journal[1:]),
                    "Follow-up 09 must be identified by its own replay session")
            evaluation_checks["followup09"] = True
        else:
            require(not any(k.startswith("followup09") for row in journal for k in row),
                    "Follow-up 09 comparison evidence in an earlier replay protocol")
        if reliability_v2:
            evaluation_checks["reliability_v2"] = True
        else:
            require(not any(any(k.startswith("gnu_order_") for k in row) for row in journal),
                    "revised stream proof appeared in an original-protocol replay")
        evaluation_checks["verified_initial_git_enrichments"] = verified_git_exchanges(
            exchanges, journal, workspace, record_grade.get("base_commit"), evaluation)
        retained = {}
        patch_proofs = any("patch_display_order" in row or PROOF.intersection(row) for row in journal)
        order_proofs = reliability_v2 and any("gnu_order_observations" in row for row in journal)
        new_proofs = followup09 and any("followup09_observations" in row for row in journal)
        if (patch_proofs or order_proofs or new_proofs) and Path(tape_path).with_name(FILENAME).is_file():
            retained = recorded_tool_results(tape_path, instance, workspace)
        if evaluation_patch_witnesses is not None:
            from benchmark_e2e_witness import load_witness_fd
            witnesses = load_witness_fd(evaluation_patch_witnesses, instance=instance, tape_sha256=stamp,
                                        exchanges=exchanges, workspace=workspace)
            require(all(retained[key] == witnesses[key] for key in retained.keys() & witnesses.keys()),
                    "independent original patch evidence differs")
            retained = {**retained, **witnesses}
        if reliability_v2:
            from benchmark_e2e_gnu_fidelity import verify_gnu_rows
            from benchmark_listing_fidelity import _load_witnesses
            historical = {}
            if (order_proofs or new_proofs) and (Path(tape_path).parent.parent / "listing-proof.json").is_file():
                historical = _load_witnesses(tape_path, stamp, exchanges)
            if shell_witness_fd is not None:
                from benchmark_e2e_shell_witness import load_shell_witness
                diagnostic_witnesses = load_shell_witness(shell_witness_fd, instance=instance, tape_sha256=stamp,
                    exchanges=exchanges, workspace=workspace, original=original)
            counted, intermediate_hashes = verify_gnu_rows(instance, stamp, exchanges, journal, original,
                repeated, workspace, retained, historical=historical, witnessed=diagnostic_witnesses)
            evaluation_checks.update(counted)
            if followup09:
                from benchmark_f09_fidelity import verify_rows
                counts09, restored = verify_rows(instance, stamp, exchanges, journal, original, repeated, workspace,
                                                  retained, historical=historical, witnessed=diagnostic_witnesses)
                require(restored.keys().isdisjoint(intermediate_hashes),
                        "one native output was claimed by both Follow-up 09 and GNU comparison stages")
                intermediate_hashes.update(restored)
                evaluation_checks.update(counts09)
        evaluation_checks.update(verify_patch_display(instance, stamp, exchanges, journal, original, repeated,
                                                      workspace, evaluation, retained=retained))
        evaluation_checks.update(verify_patch_timing(instance, stamp, exchanges, journal, original, repeated,
                                                     workspace, evaluation, retained=retained))
    same_outputs = 0
    for old, new in zip(original, repeated, strict=True):
        require(all(old[k] == new[k] for k in ("call_id_sha256", "actual_kind", "model_index", "status")),
                "executed tool decision or action status changed")
        if old["actual_kind"] == "command_execution":
            require(old["command_sha256"] == new["command_sha256"] and old["exit_code"] == new["exit_code"],
                    "native shell command or exit status changed")
            same_outputs += old["output_sha256"] == new["output_sha256"]
        else:
            require(old["changes_sha256"] == new["changes_sha256"] and old["change_count"] == new["change_count"],
                    "native patch affected different files or operations")
    return {"ok": True, "instance_id": instance, "recording_sha256": stamp, "workflow_profile": NATIVE_PROFILE,
            **({"native_home_layout": record_client["native_home_layout"]} if "native_home_layout" in record_client else {}),
            "matching_model_requests": len(exchanges), "matching_tool_calls": counts["tool_calls"],
            "matching_action_statuses": counts["tool_calls"], "matching_exit_codes": counts["shell_actions"],
            "matching_shell_actions": counts["shell_actions"], "matching_patch_actions": counts["patch_actions"],
            "matching_direct_patch_actions": counts["direct_patch_actions"],
            "matching_intercepted_patch_actions": counts["intercepted_patch_actions"],
            "matching_nonexecuted_decisions": counts["nonexecuted_decisions"],
            "matching_raw_output_digests": same_outputs, "matching_patch": True, "independent_grades": 2,
            "replay_outbound_requests": 0, "usage": usage, **placement, **evaluation_checks,
            **verify_stream_pair(recorded, replayed),
            **({} if fixed_trajectory else directory_or_historical_receipt(instance, tape_path, stamp, exchanges, replay_journal, original, repeated,
                                              Path(record_hooks).parent.parent / "workspace",
                                              intermediate_hashes=intermediate_hashes))}
