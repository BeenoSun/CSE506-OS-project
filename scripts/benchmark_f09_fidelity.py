"""Authenticate a corrected Follow-up 09 shell result on the native and model-facing paths."""
from hashlib import sha256
import json

from benchmark_directory_result_fidelity import _body, render_clipped
from benchmark_e2e_gnu_fidelity import PROOF as GNU_PROOF, _next_state
from benchmark_e2e_grade import frozen_reference
from benchmark_e2e_patch_fidelity import _item, _observed, _stamp
from benchmark_e2e_patch_timing import ITEM_FIELDS
from benchmark_practical_match import validate_components
from benchmark_tool_result_evidence import _sealed_calls
from replay_tape import _validate_signature, signature_differences
from restricted_hook import digest
from verify_real_demo import require


PREFIX = "followup09_observed_"
PROOF = frozenset({PREFIX + k for k in ("signature", "components", "sha256")} | {"followup09_observations"})
DETAIL = {"input_index", "model_index", "call_id_sha256", "item_shape", "changes",
          "current_raw_sha256", "recorded_raw_sha256"}


def _sha(text):
    return sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _after(row, original, components):
    if GNU_PROOF.intersection(row):
        require(GNU_PROOF <= row.keys() and row.get("gnu_order_observations"),
                "incomplete downstream GNU proof after Follow-up 09 comparison")
        return _observed(row, "gnu_order_observed_")
    return _next_state(row, original, components)


def _states(instance, stamp, exchanges, i, detail, workspace, entries, actions, historical, witnessed):
    from benchmark_f09_result import restore_result

    require(isinstance(detail, dict) and detail.keys() == DETAIL, "invalid Follow-up 09 observation")
    model, key, shape = detail["model_index"], detail["call_id_sha256"], detail["item_shape"]
    require(type(model) is int and 0 <= model < i and isinstance(shape, dict)
            and shape.keys() <= ITEM_FIELDS - {"output"} and shape.get("type") == "function_call_output"
            and isinstance(shape.get("call_id"), str) and digest(shape["call_id"]) == key,
            "invalid Follow-up 09 shell result identity")
    call, actual, old, full, original = restore_result(
        instance, stamp, exchanges, i, detail, workspace, entries, historical=historical, witnessed=witnessed)
    require(_sealed_calls(exchanges[model]).get(key) == call and call.get("call_id") == shape["call_id"]
            and call.get("type") == "function_call" and call.get("namespace") in (None, "functions")
            and call.get("name") in ("exec_command", "functions.exec_command"),
            "Follow-up 09 result does not belong to the original issued shell call")
    args = json.loads(call["arguments"])
    command = _sha(args["cmd"])
    native = [stage.get(key, {}) for stage in actions]
    require(native[0].get("status") in ("completed", "failed") and native[0]["status"] == native[1].get("status")
            and isinstance(original, str) and isinstance(full, str) and original != full,
            "Follow-up 09 requires two different native outputs from equivalent shell executions")
    states = []
    for value, raw, action, field in ((old, original, native[0], "recorded_raw_sha256"),
                                      (actual, full, native[1], "current_raw_sha256")):
        exit_code, visible = _body(value)
        require(action.get("actual_kind") == "command_execution" and action.get("model_index") == model
                and action.get("command_sha256") == command and type(action.get("exit_code")) is int
                and action["exit_code"] == exit_code
                and action.get("output_sha256") == detail[field] == _sha(raw)
                and (visible == raw or visible == render_clipped(raw, args.get("max_output_tokens"))),
                "Follow-up 09 output differs from native shell receipts or configured clipping")
        item, receipt = _item(call, shape, value, workspace)
        require(receipt["call_id_sha256"] == key and receipt["status"] ==
                ("executed_success" if exit_code == 0 else "executed_failure"),
                "Follow-up 09 model tool result has an inconsistent exit status")
        states.append((item, receipt))
    require(native[0]["exit_code"] == native[1]["exit_code"] and states[0] != states[1],
            "Follow-up 09 changed the exit code or left the signed result unchanged")
    return key, states


def verify_rows(instance, stamp, exchanges, rows, original, repeated, workspace, entries,
                *, historical=None, witnessed=None):
    """Verify every changed receiving request, including repeated appearances in later history."""
    annotated = []
    for row in rows:
        fields = {k for k in row if k.startswith("followup09_")}
        if fields:
            require(fields == PROOF and row.get("type") == "exchange", "unexpected Follow-up 09 proof fields")
            annotated.append(row)
    if not annotated:
        return {}, {}
    delivered = [r for r in rows if r.get("type") == "exchange"]
    require(stamp == frozen_reference(instance)[0] and len(delivered) == len(exchanges) and
            all(type(r.get("index")) is int and r["index"] == i for i, r in enumerate(delivered))
            and not any(r.get("type") == "divergence" for r in rows),
            "Follow-up 09 verification requires the frozen and fully delivered recording")
    actions = [{a["call_id_sha256"]: a for a in stage} for stage in (original, repeated)]
    require(all(len(stage) == len(table) for stage, table in zip((original, repeated), actions, strict=True)),
            "ambiguous Follow-up 09 native tool identities")
    facts, receiving = {}, {}
    for row in annotated:
        i = row["index"]
        signed, expected = exchanges[i]["request"], exchanges[i]["request_components"]
        _validate_signature(signed)
        validate_components(expected, signed)
        require(row.get("request_sha256") == _stamp(signed) and row.get("request_components") == expected,
                "Follow-up 09 row differs from the frozen exchange")
        before, raw_parts = _observed(row, PREFIX)
        after, projected_parts = _after(row, signed, expected)
        details = row["followup09_observations"]
        require(isinstance(details, list) and 0 < len(details) <= len(before["input"]),
                "Follow-up 09 comparison lacks changed result observations")
        positions, pairs = [], {}
        for detail in details:
            key, (recorded, observed) = _states(instance, stamp, exchanges, i, detail, workspace,
                                                entries, actions, historical, witnessed)
            pos = detail["input_index"]
            require(type(pos) is int and 0 <= pos < min(len(s["input"]) for s in (before, after, signed))
                    and (not positions or positions[-1] < pos) and key not in pairs,
                    "duplicate or invalid Follow-up 09 input position")
            for state, sig, components in ((observed, before, raw_parts), (recorded, after, projected_parts),
                                          (recorded, signed, expected)):
                item, receipt = state
                require(sig["input"][pos] == item and [r for r in components["tool_results"]
                        if r["call_id_sha256"] == key] == [receipt],
                        "native shell result differs from its signed item or receipt")
            positions.append(pos)
            pairs[key] = observed[1]
            fact = detail["recorded_raw_sha256"], detail["current_raw_sha256"]
            require(facts.setdefault(key, fact) == fact, "Follow-up 09 shell result changed across receiving exchanges")
            receiving.setdefault(key, []).append(i)
        receipts = [pairs.get(r["call_id_sha256"], r) for r in projected_parts["tool_results"]]
        require(before.get("normalization") == after.get("normalization")
                and signature_differences(before, after) == [f"input[{pos}]" for pos in positions]
                and raw_parts == {**projected_parts, "tool_results": receipts},
                "Follow-up 09 projection changed unrelated inputs, settings or tool decisions")
    for key, seen in receiving.items():
        required = [i for i, ex in enumerate(exchanges)
                    if any(r["call_id_sha256"] == key for r in ex["request_components"]["tool_results"])]
        require(seen == required, "missing Follow-up 09 proof on a receiving exchange")
    return ({"verified_followup09_actions": len(facts), "verified_followup09_exchanges": len(annotated)},
            {key: pair[0] for key, pair in facts.items()})
