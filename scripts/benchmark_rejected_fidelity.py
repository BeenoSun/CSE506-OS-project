"""Offline verification of a successfully graded trajectory with incomplete local tool hooks.

The result reports which decisions, processes, tool completions and frames are observed.
It cannot serve as an eligibility receipt or supply C/F for workload selection.
"""
from pathlib import Path

from benchmark_budget import MODEL
from benchmark_metrics import ARCHIVE, _read, _validate_receipt
from benchmark_tape import read_tape_with_digest
from benchmark_trial_fidelity import (SHA256, verify_grade, verify_pair_context, verify_profile,
                                      verify_relay, verify_stream_pair)
from replay_local_checks import _response_calls
from verify_real_demo import integer, read_jsonl, require


def native_identity(client):
    require(client.get("ok") is False and client.get("reason") == "invalid_native_workflow"
            and client.get("returncode") == 0 and client.get("timed_out") is False
            and integer(client.get("pid"), 2) and integer(client.get("uid"), 1)
            and integer(client.get("cpu")) and client.get("policy") == 0
            and integer(client.get("started_ns"), 1) and integer(client.get("finished_ns"), client["started_ns"] + 1),
            "expected a completed native turn with a rejected local workflow")
    for key, value in (("model", MODEL), ("effort", "medium"), ("mode", "standard")):
        require(key not in client or client[key] == value, "reported native configuration differs")
    require("codex_sha256" not in client or SHA256.fullmatch(client["codex_sha256"]), "invalid binary digest")


def _decision(row):
    guard = row["guard"]
    require(guard.get("decision") in ("observe", "allow", "deny") and isinstance(guard.get("reason"), str)
            and isinstance(guard.get("violations"), list) and all(isinstance(x, str) for x in guard["violations"])
            and all(type(guard.get(k)) is bool for k in ("model_overlap", "tool_overlap", "phase_overlap")),
            "invalid guard observation")
    return (guard["decision"], guard["reason"], tuple(guard["violations"]),
            guard["model_overlap"], guard["tool_overlap"], guard["phase_overlap"])


def _meter_receipts(hooks, closed):
    directory = Path(hooks).parent / ARCHIVE
    if not directory.exists():
        return None
    require(not directory.is_symlink() and directory.is_dir(), "invalid completed-tool receipt directory")
    expected = {key + ".json" for key in closed}
    require({p.name for p in directory.iterdir()} == expected, "CPU receipts differ from closed tool identities")
    for key, (began, ended, command) in closed.items():
        row = _read(directory / (key + ".json"))
        _validate_receipt(row, key, command)
        require(began <= row["start_ns"] <= row["end_ns"] <= ended, "receipt outside observed tool phase")
    return len(closed)


def verify_rejected_hooks(client, hooks, exchanges):
    native_identity(client)
    rows = read_jsonl(hooks)
    calls = [(index, call) for index, exchange in enumerate(exchanges, 1) for call in _response_calls(exchange)]
    calls_seen = models = denied = 0
    model_key = active_tool = previous = witness = None
    attempted, closed, trace = set(), {}, []
    for row in rows:
        ancestor, stamp = row.get("nearest_codex_ancestor") or {}, row.get("entry_ns")
        require(row.get("valid_json") is True and row.get("synthetic") is False
                and row.get("uid") == row.get("euid") == ancestor.get("uid") == client["uid"]
                and ancestor.get("pid") == client["pid"] and ancestor.get("exe") == "codex"
                and integer(ancestor.get("start_ticks"), 1) and row.get("policy") == 0
                and row.get("affinity") == [client["cpu"]]
                and integer(stamp, client["started_ns"] if previous is None else previous)
                and stamp <= client["finished_ns"], "unexpected native hook identity or timestamp")
        require(witness is None or witness == ancestor["start_ticks"], "native process lifetime changed")
        witness, previous = ancestor["start_ticks"], stamp
        event, decision = row["event"], _decision(row)
        require(not trace or trace[-1][0] != "Stop", "native event followed stop")
        item = (event, decision)
        if event == "PreModelRequest":
            require(not model_key and decision[0] == "observe" and isinstance(row.get("request_key"), str)
                    and row["request_key"], "overlapping or unidentified model request")
            model_key = row["request_key"]
        elif event == "PostModelRequest":
            require(model_key and model_key == row.get("request_key") and row.get("status") == "completed"
                    and row.get("error_present") is False and decision[0] == "observe", "invalid model completion")
            model_key = None
            models += 1
        elif event == "PreToolUse":
            require(not model_key and calls_seen < len(calls), "extra tool or overlapping model request")
            index, call = calls[calls_seen]
            name, ident, command = row.get("tool_name"), row.get("tool_use_id"), row.get("command_sha256")
            key = row.get("tool_key")
            require(models == index and name == call["name"] and ident == call["call_id_sha256"]
                    and command == call.get("command_sha256") and isinstance(key, str) and SHA256.fullmatch(key)
                    and key not in attempted and decision[0] in ("allow", "deny"),
                    "native tool decision differs from recorded model call")
            require(decision[4] == (active_tool is not None), "guard tool overlap disagrees with hook state")
            if decision[0] == "allow":
                require(not active_tool and name == "Bash" and decision[1] == "ok" and not decision[2],
                        "invalid opened shell")
                active_tool = (key, ident, name, command, stamp)
            else:
                require(decision[1] != "ok" and (not active_tool or decision[1] == "overlapping_tools"),
                        "invalid guard denial")
                denied += 1
            attempted.add(key)
            calls_seen += 1
            item += (index, ident, name, command)
        elif event == "PostToolUse":
            require(active_tool is not None and active_tool[:4] ==
                    (row.get("tool_key"), row.get("tool_use_id"), row.get("tool_name"), row.get("command_sha256"))
                    and row.get("tool_response_present") is True and decision[0] == "observe",
                    "closed tool has no matching allowed opening and result")
            key, ident, name, command, began = active_tool
            closed[key] = (began, stamp, command)
            item += (ident, name, command)
            active_tool = None
        else:
            require(event == "Stop" and model_key is None and decision[0] == "observe"
                    and (("stop_with_active_work" in decision[2]) == bool(active_tool)), "invalid stop observation")
        trace.append(item)
    require(trace[-1][0] == "Stop" and model_key is None and models == len(exchanges) == client["model_requests"]
            and calls_seen == len(calls) and len(closed) == client["tool_calls"] and (denied or active_tool),
            "incomplete rejected-workflow evidence")
    return trace, {"allowed_tool_starts": calls_seen - denied, "denied_tool_starts": denied,
                   "matched_tool_completions": len(closed), "unclosed_allowed_tools": int(bool(active_tool)),
                   "matched_cpu_receipts": _meter_receipts(hooks, closed)}


def _exit_codes(client):
    outcomes = client.get("outcomes")
    if not outcomes:
        return None
    require(isinstance(outcomes, list) and all(type(o.get("exit_code")) is int
            and SHA256.fullmatch(o["output_sha256"]) for o in outcomes), "invalid retained CLI outcome")
    return [o["exit_code"] for o in outcomes]


def verify_rejected_pair(instance, tape_path, *, record_journal, replay_journal, record_client, replay_client,
                         record_hooks, replay_hooks, record_grade, replay_grade):
    exchanges, recording_sha256 = read_tape_with_digest(tape_path, instance)
    stages = []
    for mode, journal, client, hooks, grade in (("record", record_journal, record_client, record_hooks, record_grade),
                                                ("replay", replay_journal, replay_client, replay_hooks, replay_grade)):
        verify_grade(instance, grade)
        verify_profile(instance, client)
        trace, counts = verify_rejected_hooks(client, hooks, exchanges)
        stream, usage = verify_relay(instance, exchanges, mode, journal, client)
        stages.append((trace, counts, stream, usage))
    (old_trace, original, recorded, usage), (new_trace, replay, replayed, _) = stages
    require(old_trace == new_trace and record_client["uid"] == replay_client["uid"]
            and record_client["cpu"] == replay_client["cpu"], "native decisions, process owner or affinity changed")
    verify_pair_context(record_client, replay_client, recorded, replayed, record_grade, replay_grade)
    binary = [client.get("codex_sha256") for client in (record_client, replay_client)]
    require(not all(binary) or binary[0] == binary[1], "measured Codex binaries differ")
    old_codes, new_codes = _exit_codes(record_client), _exit_codes(replay_client)
    require(old_codes is None or new_codes is None or old_codes == new_codes, "retained command exit codes differ")
    compared_outputs = None
    if old_codes is not None and new_codes is not None:
        compared_outputs = sum(a["output_sha256"] == b["output_sha256"] for a, b in
                               zip(record_client["outcomes"], replay_client["outcomes"], strict=True))
    return {"ok": True, "ranking_eligible": False, "instance_id": instance, "recording_sha256": recording_sha256,
            "matching_model_requests": len(exchanges), "matching_hook_events": len(old_trace),
            "matching_tool_decisions": original["allowed_tool_starts"] + original["denied_tool_starts"],
            "matching_shell_command_digests": sum(event[0] == "PreToolUse" and event[-1] is not None
                                                 for event in old_trace),
            "record_local_evidence": original, "replay_local_evidence": replay,
            "record_binary_digest_available": bool(binary[0]), "replay_binary_digest_available": bool(binary[1]),
            "matching_binary_sha256": True if all(binary) else None,
            "record_cli_outcomes": len(old_codes) if old_codes is not None else None,
            "replay_cli_outcomes": len(new_codes) if new_codes is not None else None,
            "matching_exit_codes": len(old_codes) if old_codes is not None and new_codes is not None else None,
            "matching_raw_output_digests": compared_outputs,
            "matching_graded_base": True, "matching_patch": True, "independent_grades": 2,
            "replay_outbound_requests": 0, "usage": usage, **verify_stream_pair(recorded, replayed)}
