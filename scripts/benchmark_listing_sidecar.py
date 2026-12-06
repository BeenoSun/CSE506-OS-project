"""Screen a prior failed replay for a zero-upstream retry against sealed listing evidence."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys

if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from benchmark_budget import encode_request
from benchmark_directory_fidelity import OBSERVATIONS, OBSERVED, validate_directory_rows
from benchmark_listing_proof import _read
from benchmark_practical_match import practical_request, validate_components
from benchmark_protocol import NATIVE_PROFILE, STABLE_NATIVE_HOME_LAYOUT
from benchmark_result_match import EXIT_HEADER, canonical_tool_output
from benchmark_sealed_ls import listing_candidate, listing_capability, listing_original_sha256
from benchmark_tape import read_tape_with_digest
from benchmark_tool_result_evidence import recorded_tool_results
from restricted_hook import digest


class _Ineligible(ValueError):
    pass


def _require(condition, category):
    if not condition:
        raise _Ineligible(category)


def _mismatch(paths, exchanges, task):
    reason = "replay_not_isolated_tool_result"
    rows, _ = _read(task / "replay-relay/journal.jsonl", paths.tape.stat().st_uid, lines=True)
    _require(len(rows) >= 4 and all(r.get("mode") == "replay" for r in rows), reason)
    start, error, summary = rows[0], rows[-2], rows[-1]
    matched = rows[1:-2]
    i = len(matched)
    _require(0 < i < len(exchanges) and start.get("type") == "server_start" and start.get("source") == "tape"
             and start.get("instance") == paths.instance and start.get("workflow_profile") == NATIVE_PROFILE, reason)
    _require(summary.get("type") == "summary" and summary.get("ok") is False and
             all(type(summary.get(k)) is int and summary[k] == v for k, v in (
                 ("requests", i), ("expected", len(exchanges)), ("errors", 1), ("outbound_post_attempts", 0))), reason)
    for j, row in enumerate(matched):
        sig = exchanges[j]["request"]
        _require(row.get("type") == "exchange" and type(row.get("index")) is int and row["index"] == j
                 and row.get("request_components") == exchanges[j]["request_components"]
                 and row.get("request_sha256") == sha256(encode_request(sig)).hexdigest(), reason)
    _require(error.get("type") == "divergence" and error.get("reason") == "request_signature_mismatch"
             and type(error.get("index")) is int and error["index"] == i, reason)
    fields = error.get("fields")
    residual = error.get("residual_fields", fields)
    _require(isinstance(fields, list) and isinstance(residual, list) and len(residual) == 2
             and residual[-1] == "tool_results" and isinstance(residual[0], str), reason)
    label = re.fullmatch(r"input\[(0|[1-9][0-9]{0,3})\]", residual[0])
    reference = exchanges[i]
    _require(label and int(label[1]) < len(reference["request"]["input"]), reason)
    expected, observed = reference["request_components"], error["request_components"]
    validate_components(observed, reference["request"])
    old, new = expected["tool_results"], observed["tool_results"]
    _require(expected["version"] == observed["version"] and expected["environment"] == observed["environment"]
             and old and len(old) == len(new)
             and old[-1]["call_id_sha256"] == new[-1]["call_id_sha256"]
             and old[-1]["status"] == new[-1]["status"] and old[-1]["status"] in {"executed_success", "executed_failure"}
             and old[-1]["output_sha256"] != new[-1]["output_sha256"], reason)
    # Joining a prior projected request never authorizes a different result or field in this failure.
    prior = {}
    projected = [r for r in matched if OBSERVATIONS in r]
    if projected:
        _require(start.get("sealed_directory_comparison") is True and
                 type(summary.get("sealed_directory_projected_exchanges")) is int
                 and summary["sealed_directory_projected_exchanges"] == len(projected), reason)
    for row in projected:
        inputs = {d["call_id_sha256"]: d["input_index"] for d in row[OBSERVATIONS]}
        for result in row["observed_request_components"]["tool_results"]:
            key = result["call_id_sha256"]
            if key in inputs:
                prior[key] = (result, inputs[key])
    slots = []
    for before, after in zip(old[:-1], new[:-1], strict=True):
        if before != after:
            key = before["call_id_sha256"]
            _require(key in prior and prior[key][0] == after, reason)
            slots.append(prior[key][1])
    position = int(label[1])
    _require(slots == sorted(set(slots)) and all(slot < position for slot in slots) and
             fields == [f"input[{slot}]" for slot in [*slots, position]] + ["tool_results"], reason)
    if "residual_fields" in error:
        _require(bool(slots), reason)
    return i, position, old[-1], new[-1], matched, observed


def _native_actions(paths, work, command, original_sha256, exit_code, matched, exchanges, sealed, observed, cpu):
    reason = "native_action_unverified"
    uid = paths.workspace.stat().st_uid
    dirs = [paths.work / "record-client", work / "replay-client"]
    events = [_read(directory / "native-tools.jsonl", uid, lines=True)[0] for directory in dirs]
    record, replay = [[e for e in rows if e["event"] == "item.completed"] for rows in events]
    _require(0 < len(replay) <= len(record), reason)
    selected = {d["call_id_sha256"] for r in matched for d in r.get(OBSERVATIONS, [])}
    bound = {}
    for key in selected:
        entry = sealed[key]
        command_sha = sha256(json.loads(entry.call["arguments"])["cmd"].encode("utf-8")).hexdigest()
        positions = [i for i, a in enumerate(record[:len(replay) - 1])
                     if a["kind"] == "command_execution" and a["command_sha256"] == command_sha]
        _require(len(positions) == 1 and positions[0] not in bound, reason)
        bound[positions[0]] = {"call_id_sha256": key, "model_index": entry.model_index}
    if bound:
        def actions(stage):
            return [{**stage[pos], **identity} for pos, identity in bound.items()]
        validate_directory_rows(matched, exchanges[:len(matched)], sealed, str(paths.workspace),
                                actions(record), actions(replay))
    else:
        _require(not any(OBSERVED.intersection(r) or OBSERVATIONS in r for r in matched), reason)
    prior_clipped = []
    for i, (a, b) in enumerate(zip(record, replay)):
        kind = a["kind"]
        _require(kind == b["kind"] and kind in {"command_execution", "file_change"}
                 and a["status"] == b["status"], reason)
        if i < len(replay) - 1:
            keys = ("command_sha256", "exit_code") if kind == "command_execution" else (
                "changes_sha256", "change_count")
            _require(all(a[k] == b[k] for k in keys), reason)
            if kind == "command_execution" and a["output_sha256"] != b["output_sha256"] and i not in bound:
                from benchmark_clipped_prefix import verified_clipped_prefix
                try:
                    proof = verified_clipped_prefix(events=events, dirs=dirs, position=i, uid=uid, cpu=cpu,
                                                    sealed=sealed, matched=matched, exchanges=exchanges,
                                                    observed_failure=observed, workspace=paths.workspace)
                except _INVALID:
                    raise _Ineligible(reason) from None
                prior_clipped.append(proof)
    a, b = record[len(replay) - 1], replay[-1]
    _require(a["kind"] == "command_execution" and a["status"] == ("completed" if exit_code == 0 else "failed") and
             all(type(r["exit_code"]) is int and r["exit_code"] == exit_code for r in (a, b)), reason)
    _require(a["command_sha256"] == b["command_sha256"] == sha256(command.encode("utf-8")).hexdigest()
             and isinstance(a["output_sha256"], str) and re.fullmatch(r"[0-9a-f]{64}", a["output_sha256"])
             and (original_sha256 is None or a["output_sha256"] == original_sha256)
             and isinstance(b["output_sha256"], str) and re.fullmatch(r"[0-9a-f]{64}", b["output_sha256"])
             and a["output_sha256"] != b["output_sha256"], reason)
    return prior_clipped


def _screen(paths, *, archive=None, capabilities="current", receipt=False):
    task, uid = paths.task, os.geteuid()
    _require(task.name == paths.instance and task.resolve(strict=True) == task and task.stat().st_uid == uid
             and not task.stat().st_mode & 0o022 and paths.work == task / "work"
             and paths.workspace == paths.work / "workspace" and paths.tape == task / "record-relay/tape.json",
             "invalid_task")
    replay_task, work = task, paths.work
    _require(capabilities in {"current", "v1"} and (archive is not None or capabilities == "current"), "invalid_task")
    if archive is not None:
        replay_task = Path(archive)
        _require(replay_task.parent == task and re.fullmatch(r"prior-[0-9]{1,20}", replay_task.name)
                 and replay_task.resolve(strict=True) == replay_task and replay_task.is_dir()
                 and replay_task.stat().st_uid == uid and not replay_task.stat().st_mode & 0o077, "invalid_task")
        work = paths.work / replay_task.name
    status, _ = _read(replay_task / "status.json", uid)
    _require(status.get("instance_id") == paths.instance and status.get("stage") == "done"
             and status.get("screening") == status.get("independent_grade") == "accepted"
             and status.get("replay") == "failed" and status.get("replay_reason") == "replay_relay_failed",
             "record_unverified")
    verified, _ = _read(task / "record-verification.json", uid)
    exchanges, stamp = read_tape_with_digest(paths.tape, paths.instance, workflow_profile=NATIVE_PROFILE)
    _require(verified.get("ok") is True and verified.get("instance_id") == paths.instance and
             verified.get("workflow_profile") == NATIVE_PROFILE and verified.get("recording_sha256") == stamp and
             type(verified.get("model_requests")) is int and verified["model_requests"] == len(exchanges) and
             verified.get("native_home_layout") == STABLE_NATIVE_HOME_LAYOUT, "record_unverified")
    i, position, original, observed, matched, observed_failure = _mismatch(paths, exchanges, replay_task)
    key = original["call_id_sha256"]
    try:
        values = recorded_tool_results(paths.tape, paths.instance, paths.workspace)
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        raise _Ineligible("sidecar_unavailable") from None
    value = values.get(key)
    _require(value is not None, "sidecar_result_missing")
    _require(value.model_index == i - 1 and value.exchange_index == i and
             value.request_sha256 == exchanges[i]["request"]["sha256"] and
             value.call["type"] == "function_call" and digest(value.call["call_id"]) == key, "sidecar_call_unverified")
    original_sha256 = listing_original_sha256(value.call, value.output, paths.workspace)
    _require(original_sha256 is not None or listing_candidate(value.call, value.output, paths.workspace),
             "unsupported_listing")
    args = json.loads(value.call["arguments"])
    # Codex can attach its own local output item ID. The existing request matcher normalizes it.
    output = {"type": "function_call_output", "call_id": value.call["call_id"], "output": value.output}
    canonical = canonical_tool_output(output, value.call, paths.workspace)["output"]
    text = canonical if isinstance(canonical, str) else canonical[0]["text"]
    header = EXIT_HEADER.match(text)
    _require(header is not None, "unsupported_listing")
    expected_item = exchanges[i]["request"]["input"][position]
    for candidate in (output, {**output, "id": "fco_00000000-0000-4000-8000-000000000000"}):
        projection, _ = practical_request({"input": [value.call, candidate]}, paths.workspace)
        if projection["input"][-1] == expected_item:
            break
    else:
        raise _Ineligible("sidecar_call_unverified")
    prior_clipped = _native_actions(paths, work, args["cmd"], original_sha256, int(header[1]), matched,
                                    exchanges, values, observed_failure, status.get("client_cpu"))
    if receipt:
        capability = listing_capability(value.call, value.output, paths.workspace)
        _require(capability in CAPABILITIES, "unsupported_listing")
        identity = {"matcher_policy": capabilities, "recording_sha256": stamp, "failed_exchange": i,
                    "call_id_sha256": key, "original_result_sha256": original["output_sha256"],
                    "observed_result_sha256": observed["output_sha256"], "capability": capability}
        if prior_clipped:
            identity.update(strict_clipped_prefix_actions=len(prior_clipped), strict_clipped_prefix_sha256=digest(prior_clipped))
        return {**identity, "evidence_sha256": digest(identity)}


CAPABILITIES = {"single_directory_exit_zero", "matched_nonzero_exit", "multiple_listings",
                "multiple_listings_nonzero_exit"}
_DIGESTS = {"recording_sha256", "call_id_sha256", "original_result_sha256", "observed_result_sha256"}
_INVALID = (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError, RecursionError)


def retry_witness(paths, *, archive=None, capabilities="current"):
    """Private, reproducible admission identity for one authenticated and independently observed failure."""
    try:
        return _screen(paths, archive=archive, capabilities=capabilities, receipt=True)
    except _INVALID:
        return None


def _valid_witness(row):
    required = _DIGESTS | {"matcher_policy", "failed_exchange", "capability", "evidence_sha256"}
    clip_keys = {"strict_clipped_prefix_actions", "strict_clipped_prefix_sha256"}
    if not isinstance(row, dict) or row.keys() not in (required, required | clip_keys):
        return False
    if clip_keys <= row.keys():
        if (type(row["strict_clipped_prefix_actions"]) is not int or not 0 < row["strict_clipped_prefix_actions"] <= 128
                or not isinstance(row["strict_clipped_prefix_sha256"], str)
                or not re.fullmatch(r"[a-f0-9]{64}", row["strict_clipped_prefix_sha256"])):
            return False
    return (row["matcher_policy"] in ("v1", "current") and type(row["failed_exchange"]) is int
            and 0 < row["failed_exchange"] < 128 and row["capability"] in tuple(CAPABILITIES)
            and all(isinstance(row[k], str) and re.fullmatch(r"[a-f0-9]{64}", row[k]) for k in _DIGESTS)
            and row["observed_result_sha256"] != row["original_result_sha256"]
            and row["evidence_sha256"] == digest({k: v for k, v in row.items() if k != "evidence_sha256"}))


def supersedes_retry(previous, current):
    """Require an untouched later decision or a matching observed failure newly covered by a concrete rule."""
    if not (_valid_witness(previous) and _valid_witness(current) and current["matcher_policy"] == "current"
            and current["recording_sha256"] == previous["recording_sha256"]):
        return False
    if current["failed_exchange"] > previous["failed_exchange"]:
        return current["call_id_sha256"] != previous["call_id_sha256"]
    return (previous["matcher_policy"] == "v1" and current["capability"] != "single_directory_exit_zero" and
            all(previous[k] == current[k] for k in ("failed_exchange", "call_id_sha256", "original_result_sha256",
                                                    "observed_result_sha256", "capability")))


def retry_eligibility(paths):
    """Return a screened reason. A candidate still requires fresh offline replay and independent verification."""
    try:
        _screen(paths)
        return "eligible"
    except _Ineligible as error:
        return str(error)
    except _INVALID:
        return "invalid_private_evidence"


def eligible_retry(paths):
    return retry_eligibility(paths) == "eligible"


def eligibility_report():
    """Screen the fixed private spool without staging, creating, archiving or running any workload."""
    from benchmark_listing_revalidation import plan_admission
    from benchmark_protocol import STABLE_HOME_PROFILE, protocol_layout
    from benchmark_tape import INSTANCE
    from run_benchmark_cohort import Paths, SPOOL, read

    if os.geteuid() != 0:
        raise ValueError("private recording owner access required")
    rows = []
    for task in sorted(protocol_layout(SPOOL, STABLE_HOME_PROFILE).jobs.iterdir()):
        if not INSTANCE.fullmatch(task.name) or task.is_symlink() or task.stat().st_uid != 0 or not task.is_dir():
            continue
        try:
            status, _ = _read(task / "status.json", 0)
            if (status.get("stage"), status.get("screening"), status.get("replay")) != ("done", "accepted", "failed"):
                continue
            work = task / "work"
            paths = Paths(task.name, task, work / "state", work, work / "workspace")
            decision = plan_admission(paths, status, read)
            if decision is None or decision["original_attempt"] != status.get("attempt", 1):
                category = retry_eligibility(paths)
                if category == "eligible":
                    category = "no_new_witness"
            else:
                category = "eligible"
            result = {"instance_id": task.name, "category": category}
            if category == "eligible" and decision.get("witness", {}).get("capability") in CAPABILITIES:
                result["capability"] = decision["witness"]["capability"]
        except _INVALID:
            result = {"instance_id": task.name, "category": "invalid_private_evidence"}
        rows.append(result)
    return {"failed_recordings": len(rows), "eligible": sum(r["category"] == "eligible" for r in rows),
            "candidates": rows}


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Read-only retry eligibility for the fixed Follow-up 07 spool.")
    parser.add_argument("--eligible-only", required=True, action="store_true")
    parser.parse_args()
    try:
        print(json.dumps(eligibility_report(), sort_keys=True))
    except _INVALID:
        print(json.dumps({"ok": False, "reason": "private_evidence_unavailable"}))
        raise SystemExit(1)
