"""Reconstruct signed F09 shell results from authenticated full native output and typed display edits."""
from dataclasses import dataclass
import json

from benchmark_directory_result_fidelity import _body, _policy, render_clipped
from benchmark_e2e_gnu_result import CALL_FIELDS, CALL_PINS, RESULT_FIELDS, _item, _with_body
from benchmark_f09_fields import apply_fields, display_slots, infer_fields, infer_split, restore_split, sha
from benchmark_gnu_stream_order import project_gnu_order, restore_gnu_order
from benchmark_tool_result_evidence import _sealed_calls, _text
from restricted_hook import digest


TAPES = {
    "matplotlib__matplotlib-23987": "f0db3efb1982a5d70cd50ef9db1615c47615d958a9d60f778e148a234a77b25a",
    "pytest-dev__pytest-5495": "5cf380d6261e34106a5997d530d46bcf54062183d250dc82a1aab7a2b057542f",
    "astropy__astropy-6938": "a2117d9eac211ef19c6d9e3774abfc547c151e605609a15fa30086d142edf1d8",
    "astropy__astropy-14995": "7cba9467e26f053f5f0462d37b3ff3c9b806aaa827b694cbb7d52472966d6554",
    "sympy__sympy-18189": "122d6729804af9499849697743d73d4c76739f6a2d61dfc0e46494599b25540b",
    "scikit-learn__scikit-learn-13779": "38caafe118314e52a67109e8add73bbe3f96c0a266d74df1e9ce93fc06f8e619",
    "pytest-dev__pytest-5692": "3e2afcff33de7c86e1ea4aa0cd16e3417e4c7b83a2bba4f014f712ecbd9bcd6c",
    "sphinx-doc__sphinx-8713": "1ea5105e39537d3328d70bc6bb024c925c2ab43f580773a86728eb5a8ce64e31",
    "pytest-dev__pytest-9359": "1405d083be17adc586d39733164ead5b6c05e181a2da6bfde53f0ba03e2499cd",
    "scikit-learn__scikit-learn-15535": "729cc98ba55b5ec2ae3ad80fe3d01b84ec795094ca5761630cd23a1fff40dd50",
}
DETAIL = {"input_index", "model_index", "call_id_sha256", "item_shape", "changes",
          "recorded_raw_sha256", "current_raw_sha256"}


def require(ok):
    if not ok:
        raise ValueError("invalid corrected shell display witness")


@dataclass
class Source:
    call: dict
    original: object
    full: str
    shape: dict
    cmd: str
    limit: int | None
    header: str
    visible: str
    clipped: bool

    def render(self, body):
        return _with_body(self.original, self.header, render_clipped(body, self.limit) if self.clipped else body)


def _signed(ex, call, shape, value, pos, workspace):
    signed, receipt = _item(call, shape, value, workspace)
    return (ex["request"]["input"][pos] == signed and
            [r for r in ex["request_components"]["tool_results"] if r["call_id_sha256"] == digest(call["call_id"])]
            == [receipt])


def _source(instance, stamp, exchanges, index, pos, model, key, shape, workspace, entries, historical, witnessed):
    require(stamp == TAPES.get(instance) and stamp is not None and type(index) is int
            and type(model) is int and 0 <= model < index < len(exchanges)
            and type(pos) is int and 0 <= pos < len(exchanges[index]["request"]["input"]))
    require(isinstance(shape, dict) and set(shape) <= RESULT_FIELDS and shape.get("type") == "function_call_output"
            and isinstance(shape.get("call_id"), str) and digest(shape["call_id"]) == key)
    call = _sealed_calls(exchanges[model]).get(key)
    require(call and call.get("type") == "function_call" and call.get("name") in ("exec_command", "functions.exec_command")
            and call.get("namespace") in (None, "functions") and call["call_id"] == shape["call_id"])
    args = json.loads(call["arguments"])
    cmd, limit = args["cmd"], args.get("max_output_tokens")
    entry = (witnessed or {}).get(key) or (entries or {}).get(key)
    witness = (historical or {}).get(call["call_id"])
    first = exchanges[model+1]
    require(pos < len(first["request"]["input"]))
    if witness is not None:
        require(instance == "matplotlib__matplotlib-23987" and witness.index == model and witness.command == cmd)
        raw = witness.original
        versions = [raw]
        try:
            versions.append(render_clipped(raw, limit))
        except ValueError:
            pass
        values = (_with_body(shape_type, f"Process exited with code 0\n{header}\n", v)
                  for v in versions for header in ("Output:", "Final output:") for shape_type in ("", []))
        value = next((v for v in values if _signed(first, call, shape, v, pos, workspace)), None)
        require(value is not None)
    elif entry is not None:
        require(entry.call == call and entry.model_index == model and entry.exchange_index == model+1
                and entry.request_sha256 == first["request"]["sha256"] and entry.raw_sha256 == digest(entry.output))
        value = entry.output
        raw = getattr(entry, "full_output", None)
        if raw is None:
            raw = _body(value)[1]
            if raw.startswith("Warning: truncated output") or " truncated…" in raw:
                return None
    else:
        return None
    require(_signed(first, call, shape, value, pos, workspace) and
            _signed(exchanges[index], call, shape, value, pos, workspace))
    _, visible = _body(value)
    clipped = raw != visible
    require(isinstance(raw, str) and 0 < len(raw) <= 256 * 1024 and
            (not clipped or render_clipped(raw, limit) == visible))
    return Source(call, value, raw, shape, cmd, limit, _text(value)[:len(_text(value))-len(visible)], visible, clipped)


def _restore(source, changes, workspace, instance, model, key):
    require(isinstance(changes, dict) and changes.keys() == {"fields", "order", "split"})
    body = apply_fields(source.full, display_slots(source.full, source.call, source.cmd, workspace), changes["fields"])
    if changes["order"] is not None:
        require(CALL_PINS.get((instance, model)) == (key, sha(source.cmd)) and changes["split"] is None)
        body = restore_gnu_order(source.cmd, body, changes["order"])
    elif changes["split"] is not None:
        body = restore_split(source.cmd, body, changes["split"])
    require(body != source.full)
    return body


def _recovered(instance, stamp, exchanges, index, pos, model, key, shape, workspace, observed):
    from benchmark_f09_witness import RECORDINGS, TARGETS, recovered_entry
    require(instance in TARGETS and RECORDINGS[instance] == stamp and type(model) is int
            and model == TARGETS[instance][0] and model < index < len(exchanges)
            and type(pos) is int and 0 <= pos < len(exchanges[index]["request"]["input"])
            and isinstance(shape, dict) and set(shape) <= RESULT_FIELDS and shape.get("type") == "function_call_output"
            and isinstance(shape.get("call_id"), str) and digest(shape["call_id"]) == key)
    call = _sealed_calls(exchanges[model]).get(key)
    require(call and call["call_id"] == shape["call_id"])
    entry = recovered_entry(instance, stamp, model, call, observed, exchanges, workspace, shape=shape)
    require(entry and _signed(exchanges[index], call, shape, entry.output, pos, workspace)
            and _signed(exchanges[model+1], call, shape, entry.output, pos, workspace))
    _, current = _body(observed)
    require(current != entry.full_output and _body(observed)[0] == _body(entry.output)[0])
    return call, observed, entry.output, current, entry.full_output


def restore_result(instance, tape_sha256, exchanges, index, detail, workspace, entries, *, historical=None, witnessed=None):
    require(isinstance(detail, dict) and detail.keys() == DETAIL)
    pos, model, key, shape = [detail[k] for k in ("input_index", "model_index", "call_id_sha256", "item_shape")]
    if isinstance(detail["changes"], dict) and detail["changes"].keys() == {"private_recovered_output"}:
        values = _recovered(instance, tape_sha256, exchanges, index, pos, model, key, shape, workspace,
                            detail["changes"]["private_recovered_output"])
        require(sha(values[3]) == detail["current_raw_sha256"] and sha(values[4]) == detail["recorded_raw_sha256"])
        return values
    source = _source(instance, tape_sha256, exchanges, index, pos, model, key, shape, workspace,
                     entries, historical, witnessed)
    require(source is not None)
    body = _restore(source, detail["changes"], workspace, instance, model, key)
    require(sha(source.full) == detail["recorded_raw_sha256"] and sha(body) == detail["current_raw_sha256"])
    return source.call, source.render(body), source.original, body, source.full


def _infer(source, actual, workspace, instance, model, key):
    code, visible = _body(actual)
    if code != _body(source.original)[0] or source.visible == visible:
        return None
    slots = display_slots(source.full, source.call, source.cmd, workspace)
    half = _policy(source.limit)[0] // 2 if source.clipped else None
    replacements = infer_fields(source.full, source.visible, visible, slots, clipping_half=half)
    current = apply_fields(source.full, slots, replacements)
    changes = {"fields": replacements, "order": None, "split": None}
    if _body(source.render(current))[1] != visible:
        if source.clipped:
            return None
        if CALL_PINS.get((instance, model)) == (key, sha(source.cmd)):
            order = project_gnu_order(source.cmd, current, visible)
            if order and order[0] == current and replacements:
                changes["order"] = order[1]
            else:
                changes["split"] = infer_split(source.cmd, current, visible)
        if changes["split"] is None and changes["order"] is None:
            return None
    if not replacements and changes["split"] is None:
        return None  # Historical whole-line cases use the original F08 verifier.
    body = _restore(source, changes, workspace, instance, model, key)
    return (changes, body) if _item(source.call, source.shape, source.render(body), workspace) == _item(
        source.call, source.shape, actual, workspace) else None


def project_results(request, workspace, entries, exchanges, exchange_index, instance, tape_sha256,
                    *, historical=None, witnessed=None):
    items = request.get("input")
    if (TAPES.get(instance) != tape_sha256 or tape_sha256 is None or not isinstance(items, list)
            or not 0 < exchange_index < len(exchanges)):
        return None
    expected = exchanges[exchange_index]
    signed = expected["request"]["input"]
    if len(signed) != len(items):
        return None
    known = {}
    for model, exchange in enumerate(exchanges[:exchange_index]):
        for key, call in _sealed_calls(exchange).items():
            if key in known:
                return None
            known[key] = model, call
    seen, projected, details = {}, list(items), []
    for pos, item in enumerate(items):
        if not isinstance(item, dict) or not isinstance(item.get("call_id"), str):
            continue
        key = digest(item["call_id"])
        if item.get("type") == "function_call":
            if key in seen:
                return None
            seen[key] = {k: item[k] for k in CALL_FIELDS if k in item}
        if item.get("type") != "function_call_output" or key not in known:
            continue
        model, call = known[key]
        if seen.get(key) != call or call.get("name") not in ("exec_command", "functions.exec_command"):
            continue
        shape = {k: v for k, v in item.items() if k != "output"}
        if set(shape) - RESULT_FIELDS or _signed(expected, call, shape, item.get("output"), pos, workspace):
            continue
        try:
            source = _source(instance, tape_sha256, exchanges, exchange_index, pos, model, key,
                             shape, workspace, entries, historical, witnessed)
            actual = item.get("output")
            found = _infer(source, actual, workspace, instance, model, key) if source else None
            if found:
                changes, body = found
                old_value, full = source.original, source.full
            else:
                # Only two fixed shell calls are recoverable from their private observed
                # result. The helper requires its published native digest, sealed command
                # and both signed result hashes; public evidence contains counts only.
                _, _, old_value, body, full = _recovered(instance, tape_sha256, exchanges, exchange_index, pos,
                                                        model, key, shape, workspace, actual)
                changes = {"private_recovered_output": actual}
        except (ValueError, KeyError, TypeError):
            continue
        projected[pos] = {**shape, "output": old_value}
        details.append({"input_index": pos, "model_index": model, "call_id_sha256": key, "item_shape": shape,
                        "changes": changes, "recorded_raw_sha256": sha(full), "current_raw_sha256": sha(body)})
    return (dict(request, input=projected), details) if details else None
