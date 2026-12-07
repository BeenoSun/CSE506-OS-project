"""Independently verify sealed native patch display differences in evaluated replays."""
from hashlib import sha256

from benchmark_budget import encode_request
from benchmark_directory_fidelity import OBSERVED
from benchmark_e2e_grade import frozen_reference
from benchmark_e2e_patch_timing import ITEM_FIELDS, parse_patch_display, restore_patch_display
from benchmark_practical_match import practical_request, validate_components
from benchmark_tool_result_evidence import _sealed_calls
from replay_tape import _validate_signature, signature_differences
from restricted_hook import digest
from verify_real_demo import require


PROOF = frozenset({"patch_timing_observed_signature", "patch_timing_observed_components",
                   "patch_timing_observed_sha256", "patch_timing_observations"})
DETAIL = {"input_index", "item_shape", "observed_seconds", "observed_order"}


def _stamp(signature):
    return sha256(encode_request(signature)).hexdigest()


def _observed(row, prefix):
    signature = row[prefix + "signature"]
    components = row[prefix + "components"]
    _validate_signature(signature)
    validate_components(components, signature)
    require(row[prefix + "sha256"] == _stamp(signature), "wrong patch comparison request digest")
    return signature, components


def _item(call, shape, value, workspace):
    signature, parts = practical_request({"input": [call, {**shape, "output": value}]}, workspace)
    receipt, = parts["tool_results"]
    return signature["input"][-1], receipt


def _bind_action(entry, key, exchanges, actions, display, index, source_calls):
    model = entry.model_index
    require(type(model) is int and type(entry.exchange_index) is int and
            0 <= model < entry.exchange_index <= index and
            exchanges[entry.exchange_index]["request"]["sha256"] == entry.request_sha256 and
            entry.raw_sha256 == digest(entry.output), "patch result has invalid original provenance")
    if model not in source_calls:
        source_calls[model] = _sealed_calls(exchanges[model])
    require(source_calls[model].get(key) == entry.call, "patch result belongs to a different sealed call")
    argument = sha256(entry.call["input"].encode("utf-8", "surrogatepass")).hexdigest()
    for stage in actions:
        action = stage.get(key, {})
        require(action.get("kind") == "direct_patch" and action.get("actual_kind") == "file_change" and
                action.get("status") == "completed" and action.get("model_index") == model and
                action.get("argument_sha256") == argument and
                all(action.get(k) == v for k, v in display.effects.items()),
                "patch display differs from executed native operation")


def verify_patch_timing(instance, tape_sha, exchanges, journal, original, repeated, workspace, evaluation,
                        *, retained):
    """Check raw wire → restored patch result. Existing listing verification checks the remaining step."""
    rows = [row for row in journal if PROOF.intersection(row)]
    if not rows:
        return {}
    require(evaluation is not None and retained and tape_sha == frozen_reference(instance)[0],
            "sealed patch evidence from a selected evaluation recording required")
    actions = [{act["call_id_sha256"]: act for act in stage} for stage in (original, repeated)]
    require(all(len(lookup) == len(stage) for lookup, stage in zip(actions, (original, repeated), strict=True)),
            "ambiguous native patch decision")
    facts, receiving, previous, source_calls = {}, {}, -1, {}
    for row in rows:
        index = row.get("index")
        require(row.get("type") == "exchange" and type(index) is int and previous < index < len(exchanges)
                and PROOF <= row.keys() and "patch_display_order" not in row,
                "incomplete, ambiguous or misordered patch comparison")
        previous = index
        signed, expected = exchanges[index]["request"], exchanges[index]["request_components"]
        require(row.get("request_sha256") == _stamp(signed) and row.get("request_components") == expected,
                "patch comparison differs from frozen receiving request")
        raw, raw_parts = _observed(row, "patch_timing_observed_")
        if OBSERVED.intersection(row):
            require(OBSERVED <= row.keys() and
                    bool(row.get("historical_listing_observations") or row.get("sealed_directory_observations")),
                    "patch comparison has an unsupported intermediate request")
            mid, mid_parts = _observed(row, "observed_request_")
        else:
            mid, mid_parts = signed, expected
        details = row["patch_timing_observations"]
        require(isinstance(details, list) and 0 < len(details) <= len(raw["input"]),
                "missing or excessive patch observations")
        positions, pairs = [], {}
        for detail in details:
            require(isinstance(detail, dict) and detail.keys() == DETAIL, "invalid patch observation fields")
            pos, shape = detail["input_index"], detail["item_shape"]
            require(type(pos) is int and 0 <= pos < min(len(raw["input"]), len(mid["input"]), len(signed["input"]))
                    and (not positions or positions[-1] < pos) and isinstance(shape, dict)
                    and shape.keys() <= ITEM_FIELDS - {"output"} and shape.get("type") == "custom_tool_call_output"
                    and isinstance(shape.get("call_id"), str), "invalid patch observation position or item")
            positions.append(pos)
            key = digest(shape["call_id"])
            entry = retained.get(key)
            require(key not in pairs and entry is not None and entry.call["call_id"] == shape["call_id"],
                    "missing or ambiguous sealed native patch result")
            before = parse_patch_display(entry.call, entry.output, workspace)
            require(before is not None, "unrecognized original native patch display")
            now = restore_patch_display(entry.call, entry.output, workspace, detail["observed_seconds"],
                                        detail["observed_order"])
            after = parse_patch_display(entry.call, now, workspace)
            require(after is not None and after.effects == before.effects and now != entry.output,
                    "native patch observations require a genuine display-only difference")
            _bind_action(entry, key, exchanges, actions, before, index, source_calls)
            old_hash, old_receipt = _item(entry.call, shape, entry.output, workspace)
            new_hash, new_receipt = _item(entry.call, shape, now, workspace)
            require(mid["input"][pos] == signed["input"][pos] == old_hash and raw["input"][pos] == new_hash
                    and old_receipt in expected["tool_results"] and old_receipt in mid_parts["tool_results"]
                    and old_receipt != new_receipt and
                    old_receipt["status"] == new_receipt["status"] in {"executed_success", "unknown"},
                    "patch observations do not reconstruct the signed result items")
            pairs[key] = new_receipt
            fact = (digest(now), before.seconds != after.seconds, before.lines != after.lines)
            require(key not in facts or facts[key] == fact, "patch display changed within replay history")
            facts[key] = fact
            receiving.setdefault(key, []).append(index)
        reconstructed = [pairs.get(r["call_id_sha256"], r) for r in mid_parts["tool_results"]]
        require(raw_parts == {**mid_parts, "tool_results": reconstructed} and
                raw.get("normalization") == mid.get("normalization") and
                signature_differences(raw, mid) == [f"input[{p}]" for p in positions],
                "patch projection altered unrelated results, inputs or settings")
    for key, indices in receiving.items():
        required = [i for i, ex in enumerate(exchanges)
                    if any(r["call_id_sha256"] == key for r in ex["request_components"]["tool_results"])]
        require(indices == required and indices[0] == retained[key].exchange_index,
                "missing patch observation for a signed receiving request")
    return {"verified_patch_timing_actions": len(facts), "verified_patch_timing_exchanges": len(rows),
            "verified_patch_duration_changes": sum(timed for _, timed, _ in facts.values()),
            "verified_patch_path_order_changes": sum(ordered for _, _, ordered in facts.values())}
