"""Verify an unchanged, clipped model result before a later offline replay failure."""
from hashlib import sha256

from benchmark_budget import encode_request
from benchmark_directory_fidelity import OBSERVATIONS, OBSERVED
from benchmark_directory_result_fidelity import verify_equal_clipped_result
from benchmark_listing_proof import _read
from benchmark_ls_clocks import _corroborates, _hook_pairs
from benchmark_native_actions import _cli_pairs
from benchmark_native_metrics import _validate_samples, _window_cpu


def _check(value):
    if not value:
        raise ValueError("clipped shell prefix lacks matching native and model evidence")


def _measured_action(directory, uid, cpu, events, position):
    hooks, _ = _read(directory / "hooks.jsonl", uid, lines=True)
    start, end = _cli_pairs(events, events[0]["ts_ns"], events[-1]["ts_ns"])[position]
    matches = [(a, b) for a, b in _hook_pairs(hooks) if _corroborates(a, b, start, end)]
    _check(len(matches) == 1)
    before, after = matches[0]
    _check(end["kind"] == "command_execution" and before["tool_name"] == after["tool_name"] == "Bash")
    for row in (before, after):
        ancestor = row.get("nearest_codex_ancestor") or {}
        _check(row.get("synthetic") is False and row.get("valid_json") is True and
               row.get("uid") == row.get("euid") == ancestor.get("uid") == uid and ancestor.get("exe") == "codex"
               and row.get("policy") == 0 and isinstance(row.get("affinity"), list)
               and len(row["affinity"]) == 1 and type(row["affinity"][0]) is int
               and (cpu is None or row["affinity"] == [cpu]))
    _check(before["affinity"] == after["affinity"])
    samples = [before, start, end, after]
    quantum = _validate_samples(samples, before["entry_ns"], max(r["native_cpu"]["sample_ns"] for r in samples))
    _window_cpu(before, after, [before, after], quantum)
    lo, hi = hooks.index(before), hooks.index(after)
    model_index = sum(r.get("event") == "PostModelRequest" for r in hooks[:lo]) - 1
    _check(model_index >= 0 and lo < hi and
           not any(r.get("event") in ("PreModelRequest", "PostModelRequest") for r in hooks[lo:hi + 1])
           and any(r.get("event") == "PreModelRequest" for r in hooks[hi + 1:]))
    return {**end, "call_id_sha256": before["tool_use_id"], "model_index": model_index}


def _one_receipt(components, key):
    hits = [row for row in components["tool_results"] if row["call_id_sha256"] == key]
    _check(len(hits) == 1)
    return hits[0]


def verified_clipped_prefix(*, events, dirs, position, uid, cpu, sealed, matched, exchanges,
                            observed_failure, workspace):
    """Strict replay must already have delivered the exact sealed receiving request before the later failure."""
    record, replay = [_measured_action(directory, uid, cpu, rows, position)
                      for rows, directory in zip(events, dirs, strict=True)]
    key = record["call_id_sha256"]
    _check(key == replay["call_id_sha256"] and key in sealed)
    entry = sealed[key]
    i = entry.exchange_index
    _check(0 <= entry.model_index == record["model_index"] == replay["model_index"] and
           entry.model_index + 1 == i < len(matched))
    row, exchange = matched[i], exchanges[i]
    _check(row["type"] == "exchange" and row["index"] == i and not OBSERVED.intersection(row)
           and OBSERVATIONS not in row and not any(k.startswith("historical_listing_") for k in row)
           and entry.request_sha256 == exchange["request"]["sha256"]
           and row["request_sha256"] == sha256(encode_request(exchange["request"])).hexdigest()
           and row["request_components"] == exchange["request_components"])
    original = _one_receipt(exchange["request_components"], key)
    received = _one_receipt(row["request_components"], key)
    _check(_one_receipt(observed_failure, key) == received)
    _check(verify_equal_clipped_result(entry, str(workspace), original, received, record, replay))
    return {"call_id_sha256": key, "model_index": entry.model_index, "receiving_exchange": i,
            "model_receipt_sha256": received["output_sha256"], "record_native_sha256": record["output_sha256"],
            "replay_native_sha256": replay["output_sha256"]}
