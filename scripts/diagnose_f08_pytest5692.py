"""Check one retained, clipped pytest-5692 result without running a shell command or replay."""
import json
import os
from pathlib import Path
import pwd
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from benchmark_directory_result_fidelity import render_clipped
from benchmark_e2e_grade import frozen_reference
from benchmark_e2e_shell_capture import call_sha, string_sha
from benchmark_gnu_stream_order import compare_gnu_order, reconstruct_gnu_order
from benchmark_listing_proof import _read
from benchmark_practical_match import practical_request
from benchmark_tape import PRACTICAL_PROFILE, read_tape_with_digest
from benchmark_tool_result_evidence import _sealed_calls, _text
from diagnose_f08_remaining import TASKS, checked, command_shape, rows
from replay_tape import EXEC_PREFIX


INSTANCE = "pytest-dev__pytest-5692"
COMMAND = "bbdd58f8d9b6d7daff3015d8e56c909577f9a92ba284b1f49174270a879c6e8f"
ARCHIVE = Path("/var/lib/cse506-followup08/reliability-diagnostics/private/v2-diagnose-mixed-high-a1") / (
    INSTANCE + "-action-3-private.json")
TRIAL = "e2e-r3-mixed-high-B1-a1"
MISSING = "/bin/bash: line 1: python: command not found\n"


def diagnose(progress):
    task = TASKS / INSTANCE
    work = task / "work"
    progress["stage"] = "diagnostic_capture_read"
    archive, _ = _read(ARCHIVE, 0)
    progress["capture_available"] = True
    progress["stage"] = "tape_identity"
    ex, stamp = read_tape_with_digest(task / "record-relay/tape.json", INSTANCE, workflow_profile=PRACTICAL_PROFILE)
    checked(stamp == frozen_reference(INSTANCE)[0] == archive["recording_sha256"])
    data, native = archive["observation"], archive["native"]
    progress["stage"] = "diagnostic_action_indices"
    checked((data["model_index"], data["exchange_index"], data["input_index"]) == (2, 3, 10))
    progress["stage"] = "sealed_command_identity"
    key = data["call_id_sha256"]
    call = _sealed_calls(ex[2])[key]
    args = json.loads(call["arguments"])
    checked(call_sha(call) == COMMAND == data["command_sha256"] == native["command_sha256"])
    user, relay = pwd.getpwnam("sun").pw_uid, pwd.getpwnam("nobody").pw_uid
    def action(folder):
        actions = [r for r in rows(folder / "native-tools.jsonl", user) if r.get("event") == "item.completed"]
        row = actions[2]
        checked(row["kind"] == "command_execution" and row["command_sha256"] == COMMAND)
        return row
    progress["stage"] = "original_native_receipt"
    old = action(work / "record-client")
    progress["stage"] = "failed_native_receipt"
    failed = action(work / (TRIAL + "-client"))
    progress["stage"] = "diagnostic_native_receipt"
    diagnostic = action(work / "e2e-v2-diagnose-mixed-high-a1-client")
    original = native["output"]
    progress["stage"] = "full_native_identity"
    checked(old["output_sha256"] == diagnostic["output_sha256"] == native["output_sha256"] == string_sha(original)
            and old["exit_code"] == failed["exit_code"] == native["exit_code"] == diagnostic["exit_code"]
            and old["status"] == failed["status"] == diagnostic["status"] and old["output_sha256"] != failed["output_sha256"])
    progress["original_full_native_verified"] = True
    progress["stage"] = "original_signed_item"
    item = {"type": "function_call_output", "call_id": call["call_id"], "output": data["output"]}
    if data["has_result_id"]:
        item["id"] = "<client-result>"
    def signed(result):
        sig, parts = practical_request({"input": [call, result]}, work / "workspace")
        receipt, = parts["tool_results"]
        return sig["input"][-1], receipt
    old_input, old_receipt = signed(item)
    checked(old_input == data["observed_item_sha256"] == ex[3]["request"]["input"][10] and
            [r for r in ex[3]["request_components"]["tool_results"] if r["call_id_sha256"] == key] == [old_receipt])
    progress["original_wire_verified"] = True
    progress["stage"] = "failed_relay_receipt"
    journal = rows(task / (TRIAL + "-relay/journal.jsonl"), relay)
    divergence, = [r for r in journal if r["type"] == "divergence"]
    checked(divergence["reason"] == "request_signature_mismatch" and divergence["index"] == 3
            and journal[-1]["outbound_post_attempts"] == 0)
    observed, = [r for r in divergence["request_components"]["tool_results"] if r["call_id_sha256"] == key]
    checked(observed["status"] == old_receipt["status"] and observed["output_sha256"] != old_receipt["output_sha256"])
    progress["stage"] = "model_result_wrapper"
    text = _text(item["output"])
    header = EXEC_PREFIX.match(text) if isinstance(text, str) else None
    if not header:
        from benchmark_directory_result_fidelity import CANONICAL_HEADER
        header = CANONICAL_HEADER.match(text)
    checked(header is not None)
    visible = text[header.end():]
    report = {"status": "checked", "original_full_native_verified": True, "original_wire_verified": True,
              "visible_clipped": visible.startswith("Warning: truncated output"),
              "failed_native_order_verified": False, "failed_model_receipt_verified": False}
    try:
        report["original_clipping_reproduced"] = render_clipped(original, args.get("max_output_tokens")) == visible
    except ValueError:
        report["original_clipping_reproduced"] = False
    progress["stage"] = "full_reconstruction"
    candidate = reconstruct_gnu_order(args["cmd"], original, failed["output_sha256"])
    if candidate is not None and compare_gnu_order(args["cmd"], original, candidate):
        report["family"] = "gnu_missing_operand"
    else:
        candidate = None
        lines = original.splitlines(keepends=True)
        report.update(full_lines=len(lines), linefeeds=original.count("\n"), full_bytes=len(original.encode()),
                      missing_python_lines=lines.count(MISSING), python_invocations=[
                          part["recognized_option_tokens"] for part in command_shape(args["cmd"])
                          if part["program"] == "python"])
        if (old["exit_code"] == 0 and 1 <= len(lines) <= 1024 and lines.count(MISSING) == 1
                and report["python_invocations"] and len(original) <= 32768):
            src = lines.index(MISSING)
            same = lines[:src] + lines[src+1:]
            for dst in range(len(lines)):
                trial = "".join([*same[:dst], MISSING, *same[dst:]])
                if dst != src and string_sha(trial) == failed["output_sha256"]:
                    report.update(family="bash_missing_python", original_position=src, failed_position=dst)
                    candidate = trial
                    break
    if candidate is None:
        return report
    report["failed_native_order_verified"] = string_sha(candidate) == failed["output_sha256"]
    if report["original_clipping_reproduced"]:
        progress["stage"] = "failed_clipped_model_result"
        revised = text[:header.end()] + render_clipped(candidate, args.get("max_output_tokens"))
        value = revised if isinstance(item["output"], str) else [{"type": "input_text", "text": revised}]
        _, receipt = signed({**item, "output": value})
        report["failed_model_receipt_verified"] = receipt == observed
    if report["failed_model_receipt_verified"] and report["failed_native_order_verified"]:
        from hashlib import sha256
        from benchmark_e2e_gnu_result import project_gnu_results, restore_gnu_item
        from benchmark_e2e_shell_witness import load_shell_witness
        encoded = ARCHIVE.read_bytes()
        checked(json.loads(encoded) == archive)
        report.update(call_id_sha256=key, command_sha256=COMMAND, recording_sha256=stamp,
                      archive_sha256=sha256(encoded).hexdigest(), input_index=data["input_index"],
                      original_item_sha256=old_input)
        # The failed journal stores normalized components. Check the concrete rejected item
        # through the production adapter in its true slot, without claiming to recover other input bytes.
        with ARCHIVE.open("rb") as stream:
            witnesses = load_shell_witness(stream.fileno(), instance=INSTANCE, tape_sha256=stamp,
                                           exchanges=ex, workspace=work / "workspace")
        pos = data["input_index"]
        request = {"input": [{} for _ in range(pos - 1)] + [call, {**item, "output": value}]}
        projected = project_gnu_results(request, work / "workspace", {}, ex, 3, INSTANCE, stamp, witnessed=witnesses)
        report["archived_item_adapter_confirmed"] = False
        if projected:
            corrected, (detail,) = projected
            received, restored, full_received, full_restored, full_original = restore_gnu_item(
                INSTANCE, stamp, witnesses[key], detail, work / "workspace")
            report["archived_item_adapter_confirmed"] = (
                signed(corrected["input"][pos]) == (old_input, old_receipt)
                and signed({**item, "output": received})[1] == observed
                and signed({**item, "output": restored}) == (old_input, old_receipt)
                and full_received == candidate and full_restored == full_original == original)
    return report


if __name__ == "__main__":
    if len(sys.argv) != 1:
        raise SystemExit(2)
    progress = {"capture_available": False, "original_full_native_verified": False, "original_wire_verified": False}
    try:
        result = diagnose(progress)
    except (OSError, ValueError, TypeError, KeyError, IndexError, RuntimeError) as exc:
        category = ("missing" if isinstance(exc, FileNotFoundError) else "permission" if isinstance(exc, PermissionError)
                    else "schema" if isinstance(exc, (KeyError, IndexError, TypeError)) else "inconsistent")
        result = {"status": "evidence_unavailable_or_inconsistent", "failure_kind": category, **progress}
    print(json.dumps({"instance_id": INSTANCE, "original_trial": "r3-mixed-high-B1", "action": 3, **result}, sort_keys=True))
    raise SystemExit(0 if result["status"] == "checked" else 1)
