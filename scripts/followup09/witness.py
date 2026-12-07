"""Inspect the sealed exceptional shell sources on the measurement host."""
import json

from benchmark_directory_result_fidelity import CLIPPED_HEADER, _body
from benchmark_e2e_grade import frozen_reference
from benchmark_f09_witness import RECORDINGS, TARGETS, _recover_body, _sha, recover, recovered_entry
from benchmark_tape import PRACTICAL_PROFILE, read_tape_with_digest
from benchmark_tool_result_evidence import _sealed_calls, recorded_tool_results
from diagnose_f08_remaining import TASKS, command_shape


def source_inventory():
    """Return checks on the fixed host tapes and their optional, authenticated private sidecars."""
    results = []
    for instance, (issued, command_hash, native_hash) in TARGETS.items():
        task = TASKS / instance
        tape = task / "record-relay/tape.json"
        ex, tape_hash = read_tape_with_digest(tape, instance, workflow_profile=PRACTICAL_PROFILE)
        if tape_hash != frozen_reference(instance)[0]:
            raise ValueError("exceptional source recording hash changed")
        options = []
        for key, call in _sealed_calls(ex[issued]).items():
            if call.get("type") == "function_call" and call.get("name") in ("exec_command", "functions.exec_command"):
                args = json.loads(call["arguments"])
                if _sha(args["cmd"]) == command_hash:
                    options.append((key, call, args))
        if len(options) != 1:
            raise ValueError("exceptional source command is absent or ambiguous")
        key, call, args = options[0]
        signed, = [r for r in ex[issued + 1]["request_components"]["tool_results"] if r["call_id_sha256"] == key]
        row = {"instance_id": instance, "recording_sha256": tape_hash, "model_index": issued,
               "call_id_sha256": key, "command_sha256": command_hash, "recorded_native_sha256": native_hash,
               "recorded_signed_output_sha256": signed["output_sha256"],
               "command_shape": command_shape(args["cmd"]), "max_output_tokens": args.get("max_output_tokens"),
               "sidecar_present": tape.with_name("tool-results.json").is_file(), "retained_call": False}
        if row["sidecar_present"]:
            entries = recorded_tool_results(tape, instance, task / "work/workspace")
            if key in entries:
                entry = entries[key]
                if entry.call != call or entry.model_index != issued:
                    raise ValueError("exceptional source sidecar disagrees with call")
                exit_code, body = _body(entry.output)
                row.update(retained_call=True, clipped=CLIPPED_HEADER.match(body) is not None,
                           original_full_native_verified=_sha(body) == native_hash, original_exit=exit_code,
                           model_visible_bytes=len(body.encode("utf-8", "surrogatepass")))
        results.append(row)
    return {"schema": 1, "calls": results}
