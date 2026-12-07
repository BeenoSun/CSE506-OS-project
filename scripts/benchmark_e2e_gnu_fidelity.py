"""Bind a GNU stdout/stderr order correction to both native executions and signed requests."""
from hashlib import sha256
import json

from benchmark_directory_result_fidelity import _body, render_clipped
from benchmark_e2e_grade import frozen_reference
from benchmark_e2e_patch_fidelity import _item, _observed, _stamp
from benchmark_e2e_patch_timing import ITEM_FIELDS
from benchmark_practical_match import validate_components
from benchmark_tool_result_evidence import _sealed_calls
from replay_tape import _validate_signature, signature_differences
from restricted_hook import digest
from verify_real_demo import require


PREFIX = "gnu_order_observed_"
PROOF = frozenset({PREFIX + k for k in ("signature", "components", "sha256")} | {"gnu_order_observations"})
DETAIL = {"call_id_sha256", "model_index", "input_index", "item_shape", "order", "listing",
          "current_raw_sha256", "intermediate_raw_sha256", "recorded_raw_sha256"}


def _sha(text):
    return sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _next_state(row, signed, expected):
    """Pick the signed input to the next comparison stage in relay execution order."""
    for prefix, markers in (
            ("patch_timing_observed_", ("patch_timing_observations",)),
            ("observed_request_", ("historical_listing_raw", "sealed_directory_observations")),
            ("patch_observed_", ("patch_display_order",))):
        keys = {prefix + field for field in ("signature", "components", "sha256")}
        present = {marker for marker in markers if marker in row}
        if keys.intersection(row) or present:
            require(keys <= row.keys() and len(present) == 1 and row[next(iter(present))],
                    "incomplete downstream GNU comparison")
            return _observed(row, prefix)
    return signed, expected


def _verify_item(instance, tape_sha, exchanges, row, detail, workspace, actions, entries, historical, witnessed):
    from benchmark_e2e_gnu_result import restore_gnu_item, source_for

    require(isinstance(detail, dict) and detail.keys() == DETAIL, "invalid GNU observation fields")
    index = row["index"]
    key, model, shape = detail["call_id_sha256"], detail["model_index"], detail["item_shape"]
    require(type(model) is int and 0 <= model < index and isinstance(shape, dict) and
            shape.keys() <= ITEM_FIELDS - {"output"} and shape.get("type") == "function_call_output" and
            isinstance(shape.get("call_id"), str) and digest(shape["call_id"]) == key,
            "invalid GNU result identity")
    entry = source_for(instance, tape_sha, model, key, entries, exchanges, workspace,
                       historical=historical, witnessed=witnessed)
    require(entry is not None and entry.model_index == model and type(entry.exchange_index) is int and
            model < entry.exchange_index <= index and entry.request_sha256 == exchanges[entry.exchange_index]["request"]["sha256"]
            and entry.raw_sha256 == digest(entry.output) and entry.call["call_id"] == shape["call_id"]
            and _sealed_calls(exchanges[model]).get(key) == entry.call, "invalid frozen GNU result provenance")
    actual, middle, actual_full, middle_full, recorded_full = restore_gnu_item(
        instance, tape_sha, entry, detail, workspace, historical=historical, witnessed=witnessed)
    args = json.loads(entry.call["arguments"]) if isinstance(entry.call["arguments"], str) else entry.call["arguments"]
    argument_sha = _sha(args["cmd"])
    values = ((entry.output, recorded_full, "recorded_raw_sha256"),
              (actual, actual_full, "current_raw_sha256"),
              (middle, middle_full, "intermediate_raw_sha256"))
    exit_code, _ = _body(entry.output)
    for value, full, field in values:
        code, visible = _body(value)
        require(type(full) is str and code == exit_code and _sha(full) == detail[field] and
                (visible == full or visible == render_clipped(full, args.get("max_output_tokens"))),
                "GNU output differs from the full native result or signed output limit")
    require(actual_full != middle_full, "GNU observation has no stream-order change")
    native = [stage.get(key, {}) for stage in actions]
    for action, field in zip(native, ("recorded_raw_sha256", "current_raw_sha256"), strict=True):
        require(action.get("actual_kind") == "command_execution" and action.get("model_index") == model and
                action.get("status") in ("completed", "failed") and action.get("command_sha256") == argument_sha
                and type(action.get("exit_code")) is int and action["exit_code"] == exit_code and
                action.get("output_sha256") == detail[field], "GNU evidence differs from the actual shell execution")
    require(native[0]["status"] == native[1]["status"], "GNU shell completion status changed")
    states = [_item(entry.call, shape, value, workspace) for value in (actual, middle, entry.output)]
    status = "executed_success" if exit_code == 0 else "executed_failure"
    require(all(receipt["call_id_sha256"] == key and receipt["status"] == status for _, receipt in states),
            "GNU result has inconsistent shell status")
    if instance == "matplotlib__matplotlib-23987" and model == 4 and middle_full != recorded_full:
        from benchmark_matplotlib_stream_listing import verify_matplotlib_stream_listing
        listing_rows = [observation for observation in row.get("historical_listing_raw", [])
                        if observation.get("call_id_sha256") == key]
        require(len(listing_rows) == 1 and historical and entry.call["call_id"] in historical,
                "the composed GNU result requires its frozen directory witness and receiving observation")
        verified_sha = verify_matplotlib_stream_listing(
            args["cmd"], entry.call["call_id"], historical[entry.call["call_id"]], detail["order"], listing_rows[0],
            original_native_sha=native[0]["output_sha256"], observed_native_sha=native[1]["output_sha256"],
            original_result_sha=states[2][1]["output_sha256"], observed_result_sha=states[0][1]["output_sha256"],
            intermediate_result_sha=states[1][1]["output_sha256"])
        require(verified_sha == detail["intermediate_raw_sha256"], "GNU and directory intermediate hashes differ")
    return key, states, entry.exchange_index


def verify_gnu_rows(instance, tape_sha, exchanges, rows, original, repeated, workspace, entries, *,
                    historical=None, witnessed=None, complete=True):
    """Verify observed wire → restored stream order; keep the actual native hash intact.

    Accepted replays require every signed receiving exchange. Diagnostic callers may
    pass complete=False for the contiguous delivered prefix before a divergence.
    """
    annotated = [row for row in rows if PROOF.intersection(row)]
    if not annotated:
        return {}, {}
    require(tape_sha == frozen_reference(instance)[0], "GNU proof requires the frozen evaluation tape")
    delivered = [row for row in rows if row.get("type") == "exchange"]
    require(all(type(row.get("index")) is int and row["index"] == i for i, row in enumerate(delivered)) and
            len(delivered) <= len(exchanges) and (not complete or len(delivered) == len(exchanges)),
            "missing or misordered GNU receiving exchange")
    if complete:
        require(not any(row.get("type") == "divergence" or
                        (row.get("type") == "summary" and row.get("ok") is not True) for row in rows),
                "a failed GNU replay can only provide prefix diagnostics")
    actions = [{r["call_id_sha256"]: r for r in stage} for stage in (original, repeated)]
    require(all(len(table) == len(stage) for table, stage in zip(actions, (original, repeated), strict=True)),
            "ambiguous native GNU actions")
    facts, receiving, first, intermediate_sha = {}, {}, {}, {}
    for row in annotated:
        i = row.get("index")
        require(row.get("type") == "exchange" and type(i) is int and 0 <= i < len(delivered)
                and PROOF <= row.keys(), "incomplete GNU proof")
        signed, expected = exchanges[i]["request"], exchanges[i]["request_components"]
        _validate_signature(signed)
        validate_components(expected, signed)
        require(row.get("request_sha256") == _stamp(signed) and row.get("request_components") == expected,
                "GNU projection is detached from the frozen receiving request")
        raw, parts = _observed(row, PREFIX)
        middle, mid_parts = _next_state(row, signed, expected)
        details = row["gnu_order_observations"]
        require(isinstance(details, list) and 0 < len(details) <= len(raw["input"]), "missing GNU observations")
        positions, replacements = [], {}
        for detail in details:
            key, states, first_exchange = _verify_item(
                instance, tape_sha, exchanges, row, detail, workspace, actions, entries, historical, witnessed)
            pos = detail["input_index"]
            require(type(pos) is int and 0 <= pos < min(len(s["input"]) for s in (raw, middle, signed))
                    and (not positions or pos > positions[-1]) and key not in replacements,
                    "duplicate or invalid GNU input position")
            positions.append(pos)
            for (item, receipt), sig, components in zip(states, (raw, middle, signed),
                                                       (parts, mid_parts, expected), strict=True):
                require(item == sig["input"][pos] and receipt in components["tool_results"],
                        "reconstructed GNU item or component disagrees with signed evidence")
            require(states[0] != states[1], "GNU projection left the signed tool result unchanged")
            replacements[key] = states[0][1]
            fact = (detail["current_raw_sha256"], detail["intermediate_raw_sha256"], detail["recorded_raw_sha256"])
            require(facts.setdefault(key, fact) == fact, "GNU stdout changed across receiving requests")
            first[key] = first_exchange
            receiving.setdefault(key, []).append(i)
            intermediate_sha[key] = detail["intermediate_raw_sha256"]
        restored = [replacements.get(r["call_id_sha256"], r) for r in mid_parts["tool_results"]]
        require(parts == {**mid_parts, "tool_results": restored} and
                raw.get("normalization") == middle.get("normalization") and
                signature_differences(raw, middle) == [f"input[{p}]" for p in positions],
                "GNU correction changed unrelated inputs, settings or tool results")
    for key, seen in receiving.items():
        required = [i for i, ex in enumerate(exchanges[:len(delivered)])
                    if any(r["call_id_sha256"] == key for r in ex["request_components"]["tool_results"])]
        require(seen == required and seen[0] == first[key], "missing GNU proof for a receiving request")
    return ({"verified_gnu_order_actions": len(receiving), "verified_gnu_order_exchanges": len(annotated)},
            intermediate_sha)
