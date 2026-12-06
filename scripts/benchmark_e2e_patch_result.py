"""Verify a reordered three-path native patch success display against the frozen wire digest."""
from hashlib import sha256
from itertools import permutations
import json
from pathlib import PurePosixPath
import re

from benchmark_budget import encode_request
from benchmark_native_actions import changes_digest
from benchmark_patch_intent import patch_effects
from benchmark_practical_match import practical_request, validate_components
from benchmark_result_match import PATCH_NAMES, _patch_output, canonical_tool_output, tool_result_evidence
from benchmark_tool_result_evidence import _sealed_calls, _text
from replay_tape import ITEM_METADATA, _validate_signature, signature_differences
from restricted_hook import digest
from verify_real_demo import require


INSTANCE = "pytest-dev__pytest-5692"
TAPE = "3e2afcff33de7c86e1ea4aa0cd16e3417e4c7b83a2bba4f014f712ecbd9bcd6c"
POSITION = 21
HEADER = "Success. Updated the following files:\n"
TEXT_HEADER = re.compile(r"\AExit code: 0\nWall time: [0-9]{1,5}(?:\.[0-9]{1,9})? seconds\nOutput:\n")
LINE = re.compile(r"([AM]) ([A-Za-z0-9_./-]{1,512})\Z")
ORDER = (0, 1, 2)
PROOF = {"patch_display_order", "patch_observed_signature", "patch_observed_components", "patch_observed_sha256"}


def _direct(call):
    return (isinstance(call, dict) and call.get("type") == "custom_tool_call"
            and call.get("name") in PATCH_NAMES and call.get("namespace") in (None, "functions")
            and isinstance(call.get("call_id"), str) and bool(call["call_id"])
            and isinstance(call.get("input"), str))


def _inputs(request):
    items = request.get("input")
    if not isinstance(items, list) or len(items) <= POSITION or not isinstance(items[POSITION], dict):
        return None, None
    item = items[POSITION]
    calls = [v for v in items[:POSITION] if _direct(v) and v["call_id"] == item.get("call_id")]
    return (calls[0] if len(calls) == 1 else None), item


def _display(call, item, workspace):
    if (not _direct(call) or not isinstance(item, dict) or item.get("type") != "custom_tool_call_output"
            or item.get("call_id") != call["call_id"] or set(item) - {"type", "id", "call_id", "output", ITEM_METADATA}
            or "*** Move to: " in call["input"]):
        return None
    source = canonical_tool_output(item, call, workspace)
    text = _text(source.get("output"))
    if not text or len(text) > 8192:
        return None
    wrapper = _patch_output(text)
    if wrapper is not None and wrapper["metadata"]["exit_code"] == 0:
        body, prefix = wrapper["output"], ""
    elif wrapper is None and (match := TEXT_HEADER.match(text)):
        prefix, body = match.group(), text[match.end():]
    else:
        return None
    if not body.startswith(HEADER):
        return None
    suffix = "\n" if body.endswith("\n") else ""
    lines = body[len(HEADER):].removesuffix("\n").split("\n")
    if len(lines) != 3:
        return None
    pairs = []
    for line in lines:
        match = LINE.fullmatch(line)
        if not match:
            return None
        code, name = match.groups()
        path = PurePosixPath(name)
        if path.as_posix() != name or not path.parts or ".." in path.parts:
            return None
        if path.is_absolute():
            try:
                path = path.relative_to(workspace)
            except ValueError:
                return None
        pairs.append((path.as_posix(), {"A": "add", "M": "update"}[code]))
    if sorted(kind for _, kind in pairs) != ["add", "update", "update"]:
        return None
    try:
        effects = patch_effects(call["input"], workspace)
        if effects != {"change_count": 3, "changes_sha256": changes_digest(pairs)}:
            return None
    except ValueError:
        return None
    return source, wrapper, prefix, lines, suffix, effects


def _variant(display, order):
    source, wrapper, prefix, lines, suffix, _ = display
    body = HEADER + "\n".join(lines[i] for i in order) + suffix
    if wrapper is None:
        text = prefix + body
    else:
        text = json.dumps({**wrapper, "output": body}, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    value = source["output"]
    return {**source, "output": text if isinstance(value, str) else [{**value[0], "text": text}]}


def patch_display_diagnostic(request, workspace, exchange, retained=None):
    """Only finite labels, positions and counts escape a failed strict match."""
    call, item = _inputs(request)
    kind = (item or {}).get("type")
    if kind not in {"custom_tool_call_output", "function_call_output", "custom_tool_call", "function_call", "message"}:
        kind = "other"
    display = _display(call, item, workspace)
    info = {"input_index": POSITION, "item_kind": kind, "direct_patch_call": call is not None,
            "verified_success_paths": len(display[3]) if display else 0,
            "wrapper_kind": ("json" if display[1] else "timed_text") if display else "unrecognized"}
    if not call or not item:
        return info
    key = digest(call["call_id"])
    expected = [r for r in exchange.get("request_components", {}).get("tool_results", []) if r["call_id_sha256"] == key]
    if len(expected) != 1:
        return info
    canonical = canonical_tool_output(item, call, workspace)
    info["historical_result_equal"] = tool_result_evidence(canonical, call) == expected[0]
    if not display:
        return info
    info["matching_display_orders"] = sum(tool_result_evidence(_variant(display, order), call) == expected[0]
                                          for order in permutations(ORDER))
    value = _retained_value(call, item, workspace, retained)
    if value is not None and (old := _display(call, {**item, "output": value}, workspace)):
        info["retained_order_equal"] = old[3] == display[3]
        if sorted(old[3]) == sorted(display[3]):
            aligned = _variant(display, [display[3].index(line) for line in old[3]])
            info["retained_nonpath_bytes_equal"] = aligned["output"] == old[0]["output"]
    return info


def _retained_value(call, current, workspace, retained):
    if not retained:
        return None
    entry = retained.get(digest(call["call_id"]))
    if entry is None:
        return None
    if (entry.call != {k: call[k] for k in ("type", "name", "namespace", "call_id", "arguments", "input") if k in call}
            or entry.raw_sha256 != digest(entry.output)):
        raise ValueError("retained patch result differs from its sealed call")
    return canonical_tool_output({**current, "output": entry.output}, call, workspace)["output"]


def patch_display_request(request, workspace, exchange, instance, tape_sha, retained=None):
    """Return a projection only if the complete recorded request and every component match."""
    if (instance, tape_sha) != (INSTANCE, TAPE):
        return None
    call, item = _inputs(request)
    display = _display(call, item, workspace)
    if not display:
        return None
    expected = exchange["request_components"]["tool_results"]
    key = digest(call["call_id"])
    receipts = [r for r in expected if r["call_id_sha256"] == key]
    if len(receipts) != 1 or tool_result_evidence(display[0], call) == receipts[0]:
        return None
    historical = _retained_value(call, item, workspace, retained)
    for order in permutations(ORDER):
        if order == ORDER:
            continue
        candidate = _variant(display, order)
        if ((historical is not None and candidate["output"] != historical)
                or tool_result_evidence(candidate, call) != receipts[0]):
            continue
        items = list(request["input"])
        items[POSITION] = candidate
        sig, parts = practical_request({**request, "input": items}, workspace)
        if sig != exchange["request"] or parts != exchange["request_components"]:
            return None
        # Only the private journal retains the recognized native summary. No patch source is copied.
        return sig, parts, {"input_index": POSITION, "current_item": display[0], "order": list(order)}
    return None


def verify_patch_display(instance, tape_sha, exchanges, journal_rows, original, repeated, workspace, evaluation,
                         *, retained=None):
    """Independently reconstruct both wire items and bind them to both completed native patch receipts."""
    proofs = [row for row in journal_rows if PROOF.intersection(row)]
    if not proofs:
        return {}
    require(evaluation is not None and (instance, tape_sha) == (INSTANCE, TAPE), "unexpected patch display proof")
    actions = []
    for stage in (original, repeated):
        patches = [row for row in stage if row.get("kind") == "direct_patch"]
        require(len(patches) == 1, "unexpected number of native patch actions")
        actions.append(patches[0])
    old, new = actions
    key = old["call_id_sha256"]
    model_index = old["model_index"]
    call = _sealed_calls(exchanges[model_index]).get(key)
    require(_direct(call), "missing sealed direct patch")
    first_order = None
    expected_indexes = {i for i, ex in enumerate(exchanges) if any(r["call_id_sha256"] == key
                        for r in ex["request_components"]["tool_results"])}
    require(len(proofs) == len(expected_indexes) and {r.get("index") for r in proofs} == expected_indexes,
            "missing or repeated patch display proof")
    for row in proofs:
        index = row["index"]
        require(row.get("type") == "exchange" and model_index < index and PROOF <= row.keys(),
                "incomplete or misordered patch display proof")
        detail = row["patch_display_order"]
        require(isinstance(detail, dict) and set(detail) == {"input_index", "current_item", "order"}
                and type(detail["input_index"]) is int and detail["input_index"] == POSITION,
                "invalid patch display proof fields")
        order = detail["order"]
        require(isinstance(order, list) and all(type(i) is int for i in order) and sorted(order) == list(ORDER)
                and order != list(ORDER), "invalid patch display permutation")
        current = detail["current_item"]
        display = _display(call, current, workspace)
        require(display is not None and current == display[0], "unrecognized canonical patch display")
        recorded = _variant(display, order)
        historical = _retained_value(call, current, workspace, retained)
        require(historical is None or recorded["output"] == historical, "patch display differs from retained result")
        for action in (old, new):
            require(action["model_index"] == model_index and action["call_id_sha256"] == key
                    and action["actual_kind"] == "file_change" and action["status"] == "completed"
                    and all(action[k] == v for k, v in display[-1].items()),
                    "patch display differs from native operations")
        ex = exchanges[index]
        signed, seen = ex["request"], row["patch_observed_signature"]
        expected, observed = ex["request_components"], row["patch_observed_components"]
        _validate_signature(seen)
        validate_components(observed, seen)
        require(seen.get("normalization") == signed.get("normalization") and
                signature_differences(seen, signed) == [f"input[{POSITION}]"] and
                row["request_sha256"] == sha256(encode_request(signed)).hexdigest() and
                row["patch_observed_sha256"] == sha256(encode_request(seen)).hexdigest() and
                row["request_components"] == expected, "patch display changed an unrelated request field")
        for item, sig in ((recorded, signed), (current, seen)):
            isolated, _ = practical_request({"input": [call, item]}, workspace)
            require(isolated["input"][-1] == sig["input"][POSITION], "patch display differs from signed item")
        before = tool_result_evidence(recorded, call)
        after = tool_result_evidence(current, call)
        require(before in expected["tool_results"] and before != after and
                {**expected, "tool_results": [after if r == before else r for r in expected["tool_results"]]} == observed,
                "patch display changed unrelated native results")
        fact = (before["output_sha256"], after["output_sha256"], tuple(order))
        require(first_order is None or first_order == fact, "patch display changed across receiving requests")
        first_order = fact
    return {"verified_patch_display_order_actions": 1, "verified_patch_display_order_exchanges": len(proofs)}
