"""Compare concrete native patch success displays to a frozen, independently authenticated result."""
from dataclasses import dataclass
from pathlib import PurePosixPath
import re

from benchmark_native_actions import changes_digest
from benchmark_patch_intent import patch_effects
from benchmark_practical_match import practical_request
from benchmark_result_match import PATCH_NAMES, canonical_tool_output, tool_result_evidence
from benchmark_tool_result_evidence import _text
from replay_tape import ITEM_METADATA
from restricted_hook import digest


# format_exec_output_for_model in pinned Codex 0.169.0 rounds to tenths and uses Rust's Display.
SECONDS = re.compile(r"(?:0|[1-9][0-9]{0,4})(?:\.[1-9])?")
HEADER = re.compile(r"\AExit code: 0\nWall time: (" + SECONDS.pattern
                    + r") seconds\nOutput:\nSuccess\. Updated the following files:\n")
KINDS = {"A": "add", "M": "update", "D": "delete"}
CALL_FIELDS = ("type", "name", "namespace", "call_id", "arguments", "input")
ITEM_FIELDS = frozenset({"type", "id", "call_id", "output", ITEM_METADATA})


@dataclass(frozen=True)
class PatchDisplay:
    seconds: str
    lines: tuple
    ending: str
    effects: dict


def _direct(call):
    return (isinstance(call, dict) and call.get("type") == "custom_tool_call"
            and isinstance(call.get("name"), str) and call["name"] in PATCH_NAMES
            and call.get("namespace") in (None, "functions")
            and isinstance(call.get("call_id"), str) and bool(call["call_id"])
            and isinstance(call.get("input"), str))


def _path(name, workspace):
    if not name or len(name) > 4096 or any(ord(c) < 32 or ord(c) == 127 or 0xd800 <= ord(c) <= 0xdfff for c in name):
        raise ValueError("invalid displayed patch path")
    path = PurePosixPath(name)
    if path.as_posix() != name or ".." in path.parts:
        raise ValueError("ambiguous displayed patch path")
    if path.is_absolute():
        path = path.relative_to(workspace)
    if not path.parts:
        raise ValueError("empty displayed patch path")
    return path.as_posix()


def parse_patch_display(call, value, workspace):
    """Accept only complete ordinary native success summaries bound to the selected patch operations."""
    text = _text(value)
    if (not _direct(call) or "*** Move to: " in call["input"] or not isinstance(text, str)
            or len(text) > 65536 or not (m := HEADER.match(text))):
        return None
    ending = "\n" if text.endswith("\n") else ""
    lines = tuple(text[m.end():].removesuffix("\n").split("\n"))
    if not 1 <= len(lines) <= 128:
        return None
    pairs = []
    try:
        for line in lines:
            if len(line) < 3 or line[0] not in KINDS or line[1] != " ":
                return None
            pairs.append((_path(line[2:], workspace), KINDS[line[0]]))
        # The pinned formatter prints added, modified, and deleted groups in this order.
        group = {op: i for i, op in enumerate(KINDS)}
        order = [group[line[0]] for line in lines]
        if order != sorted(order):
            return None
        effects = {"change_count": len(lines), "changes_sha256": changes_digest(pairs)}
        if patch_effects(call["input"], workspace) != effects:
            return None
    except (TypeError, ValueError):
        return None
    return PatchDisplay(m[1], lines, ending, effects)


def restore_patch_display(call, original_value, workspace, observed_seconds, observed_order):
    """Rebuild the observed result from the concrete original plus privately witnessed display fields."""
    before = parse_patch_display(call, original_value, workspace)
    if (not before or not isinstance(observed_seconds, str) or not SECONDS.fullmatch(observed_seconds)
            or not isinstance(observed_order, list) or not all(type(i) is int for i in observed_order)
            or sorted(observed_order) != list(range(len(before.lines)))):
        raise ValueError("invalid patch display witness")
    ordered = [before.lines[i] for i in observed_order]
    if [line[0] for line in ordered] != [line[0] for line in before.lines]:
        raise ValueError("patch status groups changed")
    raw = _text(original_value)
    head = HEADER.match(raw)
    text = (raw[:head.start(1)] + observed_seconds + raw[head.end(1):head.end()]
            + "\n".join(ordered) + before.ending)
    return text if isinstance(original_value, str) else [{**original_value[0], "text": text}]


def _count(diagnostic, key):
    if diagnostic is not None:
        diagnostic[key] = diagnostic.get(key, 0) + 1


def project_patch_displays(request, workspace, entries, exchange, exchange_index, *, diagnostic=None):
    """Return patch-only intermediate request. The caller must subsequently verify the full frozen request.

    Entries are trusted only after the private artifact loader binds its bytes, tape and first receipt.
    This check also binds the concrete original to the signed result and exact input position in *this* exchange.
    """
    items = request.get("input")
    if not isinstance(items, list):
        return None
    expected = {r["call_id_sha256"]: r for r in exchange["request_components"]["tool_results"]}
    signed_inputs = exchange["request"]["input"]
    calls, projected, details = {}, list(items), []
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            return None
        if _direct(item):
            key = item["call_id"]
            if key in calls:
                return None
            calls[key] = item
            continue
        if item.get("type") != "custom_tool_call_output" or not isinstance(item.get("call_id"), str):
            continue
        call = calls.get(item["call_id"])
        if not call:
            continue
        _count(diagnostic, "direct_patch_results")
        key = digest(call["call_id"])
        receipt = expected.get(key)
        # The only eligible representation is textual, including its single input_text array variant.
        if not receipt or tool_result_evidence(canonical_tool_output(item, call, workspace), call) == receipt:
            continue
        _count(diagnostic, "signed_result_mismatches")
        after = parse_patch_display(call, item.get("output"), workspace)
        if not after or set(item) - ITEM_FIELDS:
            _count(diagnostic, "unrecognized_current")
            continue
        entry = (entries or {}).get(key)
        if entry is None:
            _count(diagnostic, "missing_originals")
            continue
        if (entry.call != {name: call[name] for name in CALL_FIELDS if name in call}
                or entry.raw_sha256 != digest(entry.output)
                or not 0 <= entry.model_index < entry.exchange_index <= exchange_index
                or (entry.exchange_index == exchange_index and entry.request_sha256 != exchange["request"]["sha256"])):
            raise ValueError("retained patch result does not belong to this call")
        before = parse_patch_display(call, entry.output, workspace)
        if not before:
            _count(diagnostic, "unrecognized_original")
            continue
        historical = {**item, "output": entry.output}
        isolated, _ = practical_request({"input": [call, historical]}, workspace)
        if (tool_result_evidence(historical, call) != receipt or i >= len(signed_inputs)
                or isolated["input"][-1] != signed_inputs[i]):
            _count(diagnostic, "unrelated_differences")
            continue
        positions = {line: j for j, line in enumerate(before.lines)}
        if not (before.effects == after.effects and positions.keys() == set(after.lines)):
            _count(diagnostic, "unrelated_differences")
            continue
        order = [positions[line] for line in after.lines]
        if restore_patch_display(call, entry.output, workspace, after.seconds, order) != item["output"]:
            _count(diagnostic, "unrelated_differences")
            continue
        if before.seconds != after.seconds:
            _count(diagnostic, "proved_durations")
        if order != list(range(len(order))):
            _count(diagnostic, "proved_orders")
        _count(diagnostic, "projected_results")
        projected[i] = historical
        details.append({"input_index": i, "item_shape": {k: v for k, v in item.items() if k != "output"},
                        "observed_seconds": after.seconds, "observed_order": order})
    return ({**request, "input": projected}, details) if details else None
