#!/usr/bin/python3
"""Screen signed shell mismatches from the heavy campaign without re-executing commands."""
from collections import Counter
from functools import lru_cache
from hashlib import sha256
from itertools import product
import json
import os
from pathlib import Path
import pwd
import re
import stat
import sys
import time

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
from benchmark_directory_result_fidelity import _body, render_clipped
from benchmark_e2e_design import compositions
from benchmark_e2e_grade import frozen_reference
from benchmark_e2e_patch_fidelity import _item
from benchmark_tape import PRACTICAL_PROFILE, read_tape_with_digest
from benchmark_listing_fidelity import _load_witnesses
from benchmark_tool_result_evidence import _sealed_calls, _text, _tool_receipt, recorded_tool_results
from diagnose_f08_remaining import TASKS, checked, command_shape, digest, rows

STATUS = Path("/var/lib/cse506-followup08/heavy/status.json")
PREFIX_SNAPSHOT_SHA256 = "f0113f1bd7877f9890ee506636f6970daace7dff5aaae81464876d25a026f686"
PREFIX_DIAGNOSTICS_SHA256 = "6aedc6cb0bc10efc9b31f1bde62ab52d45600a53d957247cf1b881b7aecc4e47"
SESSION = re.compile(r"v2-heavy-(?:cal-heavy-continuous-(?:4|6)|r[1-3]-(?:tool-only|transition-only|mixed)-high-B[1-3])-a[1-9][0-9]?")
SHA = re.compile(r"[0-9a-f]{64}")
ERRORS = (OSError, ValueError, TypeError, KeyError, IndexError, RuntimeError)
LIST_CLOCK = re.compile(r"^([dl-][rwxStTs-]{9}[.+@]? +\d+ +\S+ +\S+ +\d+ +)"
                        r"([A-Z][a-z]{2} +\d{1,2} +\d{2}:\d{2})( +)([^\n]+)$", re.M)
DURATION = re.compile(r"\b(?:[0-9]{1,2})\.([0-9]{1,3})s\b")


@lru_cache(maxsize=10)
def original(instance):
    task = TASKS / instance
    tape = task / "record-relay/tape.json"
    exchanges, stamp = read_tape_with_digest(tape, instance, workflow_profile=PRACTICAL_PROFILE)
    checked(stamp == frozen_reference(instance)[0])
    retained = {}
    if tape.with_name("tool-results.json").exists():
        retained = recorded_tool_results(tape, instance, task / "work/workspace")
    historical = {}
    if instance == "matplotlib__matplotlib-23987":
        historical = _load_witnesses(tape, stamp, exchanges)
    return exchanges, retained, historical


def reconstruction(body, target, completed_ns):
    matches = list(LIST_CLOCK.finditer(body))
    if 1 <= len(matches) <= 8:
        options = sorted({time.strftime("%b %e %H:%M", zone(completed_ns / 1e9 + delta * 60))
                          for zone in (time.gmtime, time.localtime) for delta in range(-5, 3)})
        fields = [m[2] for m in matches]
        def candidates():
            # Try shared mount and checkout clocks, then allow unchanged persistent rows.
            for mount, checkout in product([None, *options], repeat=2):
                yield tuple((checkout if m[4] == "workspace" else mount) or m[2] for m in matches)
            for minute in options:
                yield from product(*[(field, minute) for field in fields])
            # Equal recorded clocks can reflect one preparation event across two listings.
            distinct = sorted(set(fields))
            if len(distinct) <= 3:
                for values in product(*[[field, *options] for field in distinct]):
                    by_recorded = dict(zip(distinct, values))
                    yield tuple(by_recorded[field] for field in fields)
            if len(matches) <= 3:
                yield from product(*[[field, *options] for field in fields])
        seen = set()
        for replacements in candidates():
            if replacements in seen:
                continue
            seen.add(replacements)
            it = iter(replacements)
            candidate = LIST_CLOCK.sub(lambda m: m[1] + next(it) + m[3] + m[4], body)
            if digest(candidate) == target:
                kinds = {"d": "directory", "-": "regular_file", "l": "symlink"}
                changed = [m for m, replacement in zip(matches, replacements) if m[2] != replacement]
                return candidate, {"field": "ls_directory_display_timestamp",
                                   "changed_rows": len(changed),
                                   "changed_entry_types": dict(Counter(kinds[m[1][0]] for m in changed)),
                                   "changed_calendar_day": any(old[:-5] != new[:-5] for old, new in zip(fields, replacements))}
    for m in DURATION.finditer(body):
        precision = len(m[1])
        for i in range(10 * 10**precision):
            candidate = body[:m.start()] + f"{i / 10**precision:.{precision}f}s" + body[m.end():]
            if digest(candidate) == target:
                return candidate, {"field": "printed_elapsed_seconds", "changed_fields": 1}
    return None, None


def visible_versions(body, args):
    yield body
    try:
        yield render_clipped(body, args.get("max_output_tokens"))
    except ValueError:
        pass  # The pinned clipping rule applies only to over-budget ASCII output.


def checked_action(action):
    checked(action["kind"] == "command_execution" and SHA.fullmatch(action["command_sha256"])
            and SHA.fullmatch(action["output_sha256"]) and type(action["exit_code"]) is int
            and -255 <= action["exit_code"] <= 255)


def inspect(session, instance, count, workload_uid, relay_uid):
    task = TASKS / instance
    work = task / "work"
    name = "e2e-" + session
    journal = rows(task / (name + "-relay/journal.jsonl"), relay_uid)
    divergence, = [r for r in journal if r.get("type") == "divergence"]
    checked(divergence["index"] == count and divergence["reason"] == "request_signature_mismatch" and
            journal[-1]["outbound_post_attempts"] == 0 and count > 0)
    exchanges, retained, historical = original(instance)
    changed = []
    expected = exchanges[count]["request_components"]["tool_results"]
    observed = divergence["request_components"]["tool_results"]
    checked([e["call_id_sha256"] for e in expected] == [e["call_id_sha256"] for e in observed])
    for e, o in zip(expected, observed):
        if e != o:
            changed.append(e["call_id_sha256"])
    native = []
    offset = None
    for path in [work / "record-client", work / (name + "-client")]:
        file = path / "native-tools.jsonl"
        data = rows(file, workload_uid)
        native.append([a for a in data if a["event"] == "item.completed"])
        offset = file.stat().st_mtime_ns - data[-1]["ts_ns"]
    old, new = native
    actions = []
    for key, call in _sealed_calls(exchanges[count - 1]).items():
        if call.get("type") != "function_call" or call.get("name") not in ("exec_command", "functions.exec_command") or key not in changed:
            continue
        args = json.loads(call["arguments"])
        cmd = args["cmd"]
        h = digest(cmd)
        matches = [[a for a in group if a.get("kind") == "command_execution" and a["command_sha256"] == h] for group in native]
        recorded, = matches[0]
        current, = matches[1]
        for action in (recorded, current):
            checked_action(action)
        details = {"recognized_programs": sorted({part["program"] for part in command_shape(cmd)}), "command_sha256": h,
                   "recorded_exit": recorded["exit_code"], "observed_exit": current["exit_code"],
                   "same_status": recorded["status"] == current["status"],
                   "recorded_native_sha256": recorded["output_sha256"], "observed_native_sha256": current["output_sha256"],
                   "same_native_output": recorded["output_sha256"] == current["output_sha256"]}
        value = full = None
        old_signed, = [r for r in expected if r["call_id_sha256"] == key]
        new_signed, = [r for r in observed if r["call_id_sha256"] == key]
        checked(SHA.fullmatch(old_signed["output_sha256"]) and SHA.fullmatch(new_signed["output_sha256"]))
        details.update(call_id_sha256=key, recorded_signed_output_sha256=old_signed["output_sha256"],
                       observed_signed_output_sha256=new_signed["output_sha256"])
        if key in retained:
            entry = retained[key]
            checked(entry.call == call and entry.model_index == count - 1)
            value = entry.output
            full = _body(value)[1]
        elif call["call_id"] in historical:
            item = historical[call["call_id"]]
            checked(item.index == count - 1 and item.command == cmd)
            full = item.original
            for visible in visible_versions(full, args):
                for header in ("Output:", "Final output:"):
                    text = f"Process exited with code 0\n{header}\n" + visible
                    for version in (text, [{"type": "input_text", "text": text}]):
                        if _tool_receipt(version, call, work / "workspace") == old_signed:
                            value = version
        details["original_full_body_verified"] = full is not None and digest(full) == recorded["output_sha256"]
        if details["original_full_body_verified"] and not details["same_native_output"]:
            candidate, change = reconstruction(full, current["output_sha256"], current["ts_ns"] + offset)
            if candidate is not None:
                old_verified = (value is not None and _body(value)[0] == recorded["exit_code"] and
                                _tool_receipt(value, call, work / "workspace") == old_signed)
                verified = False
                if old_verified:
                    header_text = _text(value)[:len(_text(value)) - len(_body(value)[1])]
                    for visible in visible_versions(candidate, args):
                        text = header_text + visible
                        projected = text if isinstance(value, str) else [{**value[0], "text": text}]
                        if _tool_receipt(projected, call, work / "workspace") == new_signed:
                            verified = True
                change.update(original_receipt_verified=old_verified, failed_receipt_verified=verified)
                if old_verified:
                    shape = {"type": call["type"] + "_output", "call_id": call["call_id"]}
                    hashes = {_item(call, {**shape, **ids}, value, work / "workspace")[0]
                              for ids in ({}, {"id": "<client-result>"})}
                    position = [i for i, v in enumerate(exchanges[count]["request"]["input"]) if v in hashes]
                    fields = divergence.get("residual_fields", divergence["fields"])
                    change["remaining_input_difference_verified"] = (
                        len(position) == 1 and f"input[{position[0]}]" in fields)
                details["verified_native_reconstruction"] = change
        actions.append(details)
    return {"signed_result_differences": len(changed), "signed_last_shell_actions": actions,
            "earlier_native_digest_changes": sum(a.get("output_sha256") != b.get("output_sha256")
                                                for a, b in zip(old[:len(new) - 1], new[:-1]))}


def tally(rows):
    counts = {"failed_agent_sessions": len(rows), "native_and_signed": {}, "native_only": {}, "unresolved": 0}
    for row in rows:
        matches = [a["verified_native_reconstruction"] for a in row.get("signed_last_shell_actions", [])
                   if a.get("verified_native_reconstruction")]
        # These sequential trajectories issue one final shell call per selected failed session.
        checked(len(matches) <= 1)
        if not matches:
            counts["unresolved"] += 1
            continue
        match = matches[0]
        tier = "native_and_signed" if match["original_receipt_verified"] and match["failed_receipt_verified"] else "native_only"
        counts[tier][match["field"]] = counts[tier].get(match["field"], 0) + 1
    return counts


def summary(rows, trials):
    calibration = [r for r in rows if r["stage"] == "calibration"]
    measured = [r for r in rows if r["stage"] == "measured"]
    cells = []
    for composition, policy in sorted({(r["composition"], r["policy"]) for r in trials}):
        cell = [r for r in measured if (r["composition"], r["policy"]) == (composition, policy)]
        cells.append({"composition": composition, "policy": policy, **tally(cell)})
    checked(len({(r["session_id"], r["instance_id"]) for r in rows}) == len(rows))
    return {"calibration": tally(calibration), "measured": tally(measured), "measured_cells": cells}


def failed_sessions(state):
    allowed = {instance for group in compositions().values() for instance in group}
    for row in state["characterization"] + state["trials"]:
        session = row["session_id"]
        checked(SESSION.fullmatch(session) and set(row["assigned_ids"]) <= allowed)
        for agent in row["agents"]:
            if agent["ok"]:
                continue
            instance = agent["instance_id"]
            checked(instance in row["assigned_ids"])
            yield {"session_id": session, "instance_id": instance, "delivered": agent["relay"]["exchange_count"],
                   "composition": row["composition"], "policy": row["policy"],
                   "stage": "calibration" if session.startswith("v2-heavy-cal-") else "measured"}


def checked_prefix(state, checkpoint, diagnostics, checksum):
    """Authenticate the historical snapshot and its receipts as an exact prefix of the final source."""
    checked(diagnostics["snapshot_sha256"] == checksum)
    for key in ("schema", "host", "design", "heavy", "freeze", "freeze_monotonic_ns", "freeze_unix_ns"):
        checked(checkpoint[key] == state[key])
    for key in ("characterization", "trials", "prior_attempts"):
        checked(checkpoint[key] == state[key][:len(checkpoint[key])])
    if (intent := checkpoint.get("active")) is not None:
        later = [r for key in ("characterization", "trials", "prior_attempts")
                 for r in state[key][len(checkpoint[key]):]]
        if state.get("active"):
            later.append(state["active"])
        checked(any(r.get("session_id") == intent["session_id"] and
                    all(r.get(k) == value for k, value in intent.items()) for r in later))
    expected = list(failed_sessions(checkpoint))
    indexed = {(r["session_id"], r["instance_id"]): r for r in diagnostics["rows"]}
    checked(len(expected) == len(indexed) == len(diagnostics["rows"]))
    for row in expected:
        checked(indexed[row["session_id"], row["instance_id"]].items() >= row.items())
    return indexed


def public_comparison(row, old_cases):
    """Use only the ordinary workload owner's native logs; never assume a new signed receipt matches."""
    instance = row["instance_id"]
    paths = TASKS / instance / "work"
    calls = []
    for dirname in ["record-client", "e2e-" + row["session_id"] + "-client"]:
        calls.append([a for a in rows(paths / dirname / "native-tools.jsonl", os.getuid())
                      if a.get("event") == "item.completed"])
    old, new = calls
    checked(new and len(old) >= len(new))
    original, current = old[len(new) - 1], new[-1]
    for action in (original, current):
        checked_action(action)
    checked(original["command_sha256"] == current["command_sha256"])
    action = {"command_sha256": original["command_sha256"], "recorded_native_sha256": original["output_sha256"],
              "observed_native_sha256": current["output_sha256"], "recorded_exit": original["exit_code"],
              "observed_exit": current["exit_code"], "same_status": current["status"] == original["status"],
              "same_native_output": original["output_sha256"] == current["output_sha256"]}
    known_fields = set()
    for previous in old_cases:
        if previous["instance_id"] != instance or previous["delivered"] != row["delivered"]:
            continue
        for candidate in previous.get("signed_last_shell_actions", []):
            proof = candidate.get("verified_native_reconstruction")
            if (proof and all(candidate[k] == action[k] for k in
                              ("command_sha256", "recorded_native_sha256", "recorded_exit", "observed_exit"))):
                known_fields.add(proof["field"])
            if proof and candidate.items() >= action.items():
                # This session has the identical full captured command and output pair. Its signed
                # item cannot be inspected by the ordinary user, even when both native hashes agree.
                action["verified_native_reconstruction"] = {
                    **proof, "original_receipt_verified": False, "failed_receipt_verified": False,
                    "remaining_input_difference_verified": False, "matching_checkpoint_session": previous["session_id"]}
                return {"signed_last_shell_actions": [action]}
    # Executing the same command cannot establish which bytes changed in this later session.
    action["fields_previously_verified_at_same_command"] = sorted(known_fields)
    return {"signed_last_shell_actions": [action]}


def main():
    os.sched_setaffinity(0, {0, 6})
    checked(STATUS.resolve(strict=True) == STATUS)
    with STATUS.open("rb") as stream:
        info = os.fstat(stream.fileno())
        checked(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022
                and info.st_size < 128 * 1024**2)
        data = stream.read()
    state = json.loads(data)
    result = []
    evidence = {"snapshot_sha256": sha256(data).hexdigest()}
    if len(sys.argv) == 4 and sys.argv[1] == "--verified-prefix" and os.getuid() == os.geteuid() != 0:
        raw = Path(sys.argv[2]).read_bytes()
        report_raw = Path(sys.argv[3]).read_bytes()
        checksum = sha256(raw).hexdigest()
        checked(checksum == PREFIX_SNAPSHOT_SHA256 and sha256(report_raw).hexdigest() == PREFIX_DIAGNOSTICS_SHA256)
        checkpoint = json.loads(raw)
        original_diagnostics = checked_prefix(state, checkpoint, json.loads(report_raw), checksum)
        evidence["verified_prefix"] = {"snapshot_sha256": checksum, "diagnostics_sha256": sha256(report_raw).hexdigest(),
                                       "completed_trials": len(checkpoint["trials"])}
        for row in failed_sessions(state):
            key = (row["session_id"], row["instance_id"])
            if key in original_diagnostics:
                result.append(original_diagnostics[key])
                continue
            row["evidence_scope"] = "workload_owner_native_journals"
            try:
                row.update(public_comparison(row, original_diagnostics.values()))
            except ERRORS as exc:
                row.update(diagnostic_error=type(exc).__name__)
            result.append(row)
    else:
        checked(os.geteuid() == 0 and not sys.argv[1:])
        workload_uid, relay_uid = pwd.getpwnam("sun").pw_uid, pwd.getpwnam("nobody").pw_uid
        for row in failed_sessions(state):
            try:
                row.update(inspect(row["session_id"], row["instance_id"], row["delivered"], workload_uid, relay_uid))
            except ERRORS as exc:
                row.update(diagnostic_error=type(exc).__name__)
            result.append(row)
    evidence.update(summary=summary(result, state["trials"]), rows=result)
    print(json.dumps(evidence, indent=2))


if __name__ == "__main__":
    main()
