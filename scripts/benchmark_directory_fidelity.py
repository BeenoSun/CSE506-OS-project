"""Independently bind retained directory-listing comparisons to the wire and both native clients."""
from hashlib import sha256
from pathlib import Path
import re

from benchmark_budget import encode_request
from benchmark_directory_result_fidelity import _body, verify_equal_clipped_result, verify_result_pair
from benchmark_practical_match import practical_request, validate_components
from benchmark_tool_result_evidence import recorded_tool_results
from replay_tape import _validate_signature, signature_differences
from restricted_hook import digest
from verify_real_demo import read_jsonl, require


OBSERVED = {"observed_request_signature", "observed_request_sha256", "observed_request_components"}
MINUTE = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
OBSERVATIONS = "sealed_directory_observations"
DETAIL_FIELDS = {"call_id_sha256", "input_index", "item_shape", "minute_spans", "observed_minutes",
                 "original_visible_sha256", "current_visible_sha256", "model_visible_only",
                 "changed_fields", "directory_role"}


def _hash(text):
    return sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _restore(value, detail):
    """Reconstruct the current comparison value using only the privately observed displayed minutes."""
    _, body = _body(value)
    intervals, minutes = detail["minute_spans"], detail["observed_minutes"]
    require(isinstance(intervals, list) and isinstance(minutes, list) and intervals and
            len(intervals) == len(minutes) == detail["changed_fields"] and type(detail["changed_fields"]) is int,
            "invalid directory clock counts")
    start = 0
    parts = []
    for pair, minute in zip(intervals, minutes, strict=True):
        require(isinstance(pair, list) and len(pair) == 2 and all(type(v) is int for v in pair),
                "invalid directory clock span")
        a, b = pair
        require(start <= a < b <= len(body) and b - a == 5 and isinstance(minute, str) and
                MINUTE.fullmatch(minute) and MINUTE.fullmatch(body[a:b]) and body[a:b] != minute,
                "invalid directory clock value or position")
        parts.extend([body[start:a], minute])
        start = b
    current = "".join([*parts, body[start:]])
    text = value if isinstance(value, str) else value[0]["text"]
    replacement = text[:len(text) - len(body)] + current
    result = replacement if isinstance(value, str) else [{**value[0], "text": replacement}]
    require(_hash(body) == detail["original_visible_sha256"] and _hash(current) == detail["current_visible_sha256"],
            "visible directory result hashes disagree")
    return result


def _result_input(call, shape, value, workspace):
    require(isinstance(shape, dict) and "output" not in shape and shape.get("type") == "function_call_output" and
            shape.get("call_id") == call["call_id"], "directory result item has wrong identity")
    sig, _ = practical_request({"input": [call, {**shape, "output": value}]}, workspace)
    return sig["input"][1]


def _prove(entry, detail, workspace, record, replay, old_receipt, new_receipt):
    from benchmark_sealed_ls import compare_listing
    current = _restore(entry.output, detail)
    compared = compare_listing(entry.call, entry.output, current, workspace)
    require(compared is not None, "directory columns are not from an eligible listing")
    _check_comparison(compared, detail, entry.output)
    proof = verify_result_pair(entry.call, workspace, record_output=entry.output, replay_output=current,
                               record_receipt=old_receipt, replay_receipt=new_receipt,
                               record_action=record, replay_action=replay, allow_model_visible_only=True)
    require(type(detail["model_visible_only"]) is bool and detail["model_visible_only"] is proof["model_visible_only"]
            and record["output_sha256"] != replay["output_sha256"], "directory evidence coverage differs")
    if proof["full_raw_verified"]:
        require(detail["original_raw_sha256"] == record["output_sha256"] and
                detail["current_raw_sha256"] == replay["output_sha256"], "directory native stdout hash differs")
    else:
        require(not {"original_raw_sha256", "current_raw_sha256"}.intersection(detail),
                "a clipped model-visible result claims complete stdout")
    return current


def _check_comparison(compared, detail, original_value):
    require(compared.projected_output == original_value and
            [list(pair) for pair in compared.minute_spans] == detail["minute_spans"] and
            list(compared.observed_minutes) == detail["observed_minutes"],
            "directory projection did not recover the archived output")
    for key in ("directory_role", "changed_fields", "model_visible_only"):
        require(getattr(compared, key) == detail[key], "directory column provenance differs")


def validate_directory_rows(rows, exchanges, sealed, workspace, original, repeated):
    """Validate all appearances of each corrected result, counting a real local execution only once."""
    by_stage = [{r["call_id_sha256"]: r for r in stage} for stage in (original, repeated)]
    for row in rows:
        if OBSERVATIONS in row:
            details = row[OBSERVATIONS]
            require(isinstance(details, list) and bool(details), "empty directory evidence")
            for d in details:
                require(isinstance(d, dict) and DETAIL_FIELDS <= d.keys() and type(d["model_visible_only"]) is bool and
                        d.keys() == (DETAIL_FIELDS if d["model_visible_only"] else
                                     DETAIL_FIELDS | {"original_raw_sha256", "current_raw_sha256"}),
                        "incomplete directory result evidence")
    changed_ids = {d["call_id_sha256"] for row in rows for d in row.get(OBSERVATIONS, [])}
    require(len(rows) == len(exchanges) and changed_ids and changed_ids <= sealed.keys() and
            all(changed_ids <= stage.keys() for stage in by_stage), "unbound directory action evidence")
    verified = {}
    for index, (row, exchange) in enumerate(zip(rows, exchanges, strict=True)):
        require(row.get("type") == "exchange" and row.get("index") == index, "unordered directory replay exchanges")
        expected = exchange["request_components"]
        old_results = expected["tool_results"]
        expected_ids = [r["call_id_sha256"] for r in old_results if r["call_id_sha256"] in changed_ids]
        details = row.get(OBSERVATIONS, [])
        require(isinstance(details, list) and [d["call_id_sha256"] for d in details] == expected_ids,
                "a changed directory result is missing or duplicated in a request")
        if not details:
            require(not OBSERVED.intersection(row) and OBSERVATIONS not in row, "empty directory projection")
            continue
        require(OBSERVED <= row.keys() and not any(k.startswith("historical_listing_") for k in row),
                "overlapping or incomplete directory projection evidence")
        old_sig, new_sig = exchange["request"], row["observed_request_signature"]
        new_components = row["observed_request_components"]
        _validate_signature(new_sig)
        validate_components(new_components, new_sig)
        positions = [detail["input_index"] for detail in details]
        require(all(type(p) is int and 0 <= p < len(old_sig["input"]) for p in positions) and
                positions == sorted(set(positions)) and old_sig["normalization"] == new_sig["normalization"] and
                signature_differences(new_sig, old_sig) == [f"input[{p}]" for p in positions],
                "directory projection changed another request item or control")
        require(sha256(encode_request(old_sig)).hexdigest() == row["request_sha256"] and
                sha256(encode_request(new_sig)).hexdigest() == row["observed_request_sha256"] and
                row["request_components"] == expected and expected["environment"] == new_components["environment"],
                "directory projection diverges from the signed request")
        changed = {old["call_id_sha256"]: (old, new) for old, new in
                   zip(old_results, new_components["tool_results"], strict=True) if old != new}
        require(list(changed) == expected_ids, "directory projection changed unrelated tool results")
        for d in details:
            key = d["call_id_sha256"]
            entry = sealed[key]
            record, replay = (stage[key] for stage in by_stage)
            require(digest(entry.call["call_id"]) == key and digest(entry.output) == entry.raw_sha256 and
                    entry.model_index == record["model_index"] == replay["model_index"] < entry.exchange_index <= index and
                    entry.request_sha256 == exchanges[entry.exchange_index]["request"]["sha256"],
                    "sidecar result belongs to another command or receiving request")
            old, new = changed[key]
            current = _prove(entry, d, workspace, record, replay, old, new)
            p = d["input_index"]
            require(_result_input(entry.call, d["item_shape"], entry.output, workspace) == old_sig["input"][p] and
                    _result_input(entry.call, d["item_shape"], current, workspace) == new_sig["input"][p],
                    "directory result input differs from the original or observed signature")
            facts = (tuple(tuple(span) for span in d["minute_spans"]), tuple(d["observed_minutes"]),
                     d["current_visible_sha256"], d["model_visible_only"])
            require(verified.setdefault(key, facts) == facts, "directory result changed across model requests")
    require(verified.keys() == changed_ids, "incomplete directory evidence")
    visible = sum(v[3] for v in verified.values())
    return {"verified_listing_timestamp_actions": len(verified),
            "verified_listing_timestamp_fields": sum(len(v[0]) for v in verified.values()),
            "verified_listing_proc_link_actions": 0, "verified_listing_proc_link_fields": 0,
            "verified_directory_full_output_actions": len(verified) - visible,
            "verified_directory_model_visible_only_actions": visible}


def equal_clipped_count(rows, exchanges, sealed, workspace, original, repeated, normalized_ids):
    """Count explicit clipped returns whose native envelopes differ but every signed visible receipt agrees."""
    replay = {r["call_id_sha256"]: r for r in repeated}
    candidates = {}
    for old in original:
        key = old["call_id_sha256"]
        entry = sealed.get(key)
        if (old["actual_kind"] != "command_execution" or key in normalized_ids or entry is None or
                old["output_sha256"] == replay[key]["output_sha256"]):
            continue
        value = entry.output if isinstance(entry.output, str) else entry.output[0]["text"]
        marker = "Warning: truncated output (original token count:"
        if marker in value and _body(entry.output)[1].startswith(marker):
            candidates[key] = (entry, old, replay[key])
    if not candidates:
        return 0
    earliest = {}
    for index, (row, exchange) in enumerate(zip(rows, exchanges, strict=True)):
        sig, expected = exchange["request"], exchange["request_components"]
        require(row.get("type") == "exchange" and row.get("index") == index and
                row.get("request_sha256") == sha256(encode_request(sig)).hexdigest() and
                row.get("request_components") == expected, "clipped result lacks the signed receiving request")
        observed_sig = row.get("observed_request_signature", sig)
        observed = row.get("observed_request_components", expected)
        details = row.get(OBSERVATIONS, [])
        if OBSERVED & row.keys() or details:
            require(bool(details) and OBSERVED <= row.keys() and
                    row["observed_request_sha256"] == sha256(encode_request(observed_sig)).hexdigest(),
                    "clipped result has partial observed request evidence")
            _validate_signature(observed_sig)
            validate_components(observed, observed_sig)
            require(observed_sig["normalization"] == sig["normalization"] and
                    signature_differences(observed_sig, sig) == [f"input[{d['input_index']}]" for d in details] and
                    expected["environment"] == observed["environment"] and
                    all(d["call_id_sha256"] in normalized_ids for d in details),
                    "clipped receiving request changed outside verified directory corrections")
        for old, new in zip(expected["tool_results"], observed["tool_results"], strict=True):
            key = old["call_id_sha256"]
            require(key == new["call_id_sha256"] and (new == old or key in normalized_ids),
                    "clipped receiving request changed an unverified tool result")
            if key in candidates:
                entry, record_action, replay_action = candidates[key]
                require(key == digest(entry.call["call_id"]) and entry.model_index < entry.exchange_index <= index and
                        entry.request_sha256 == exchanges[entry.exchange_index]["request"]["sha256"],
                        "clipped result is attached to another receiving request")
                verify_equal_clipped_result(entry, workspace, old, new, record_action, replay_action)
                earliest.setdefault(key, index)
    require(earliest == {key: facts[0].exchange_index for key, facts in candidates.items()},
            "clipped result is missing from its originally sealed receiving request")
    return len(earliest)


def directory_or_historical_receipt(instance, tape_path, stamp, exchanges, replay_journal, original, repeated, workspace,
                                    *, intermediate_hashes=None):
    from benchmark_listing_fidelity import listing_receipt
    workspace = str(workspace)
    # These complete intermediate bytes have already been independently reconstructed from genuine
    # whole-CLI outputs. The earlier listing proof begins after that verified stream-order change.
    intermediate_hashes = intermediate_hashes or {}
    intermediate = [dict(row, output_sha256=intermediate_hashes[row["call_id_sha256"]])
                    if row["call_id_sha256"] in intermediate_hashes else row for row in repeated]
    rows = read_jsonl(replay_journal)
    observed = sum(OBSERVATIONS in r for r in rows)
    if ("sealed_directory_comparison" in rows[0] or "sealed_directory_projected_exchanges" in rows[-1] or observed):
        require(rows[0].get("sealed_directory_comparison") is True and
                type(rows[-1].get("sealed_directory_projected_exchanges")) is int and
                rows[-1]["sealed_directory_projected_exchanges"] == observed, "directory projection count differs")
        require(all(r.get("type") == "exchange" or OBSERVATIONS not in r for r in rows) and
                not any(any(k.startswith("historical_listing_") for k in r) for r in rows) and
                not (Path(tape_path).parent.parent / "listing-proof.json").exists(),
                "ambiguous directory comparison protocol")
        sealed = recorded_tool_results(tape_path, instance, workspace)
        exchange_rows = [r for r in rows if r.get("type") == "exchange"]
        if not observed:
            require(not any(OBSERVED.intersection(row) for row in rows), "missing directory projection details")
            counts = {"verified_listing_timestamp_actions": 0, "verified_listing_timestamp_fields": 0,
                    "verified_listing_proc_link_actions": 0, "verified_listing_proc_link_fields": 0,
                    "verified_directory_full_output_actions": 0, "verified_directory_model_visible_only_actions": 0}
        else:
            counts = validate_directory_rows(exchange_rows, exchanges, sealed, workspace, original, intermediate)
        ids = {d["call_id_sha256"] for row in exchange_rows for d in row.get(OBSERVATIONS, [])}
        counts["verified_equal_model_visible_clipped_actions"] = equal_clipped_count(
            exchange_rows, exchanges, sealed, workspace, original, repeated, ids | intermediate_hashes.keys())
        return counts
    counts = listing_receipt(tape_path, stamp, exchanges, replay_journal, original, intermediate)
    if not (Path(tape_path).parent.parent / "listing-proof.json").exists() and Path(tape_path).with_name("tool-results.json").is_file():
        sealed = recorded_tool_results(tape_path, instance, workspace)
        counts["verified_equal_model_visible_clipped_actions"] = equal_clipped_count(
            [r for r in rows if r.get("type") == "exchange"], exchanges, sealed, workspace,
            original, repeated, set(intermediate_hashes))
    return counts
