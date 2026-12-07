"""Reconcile the placement of operand-bound GNU diagnostics on explicitly witnessed shell calls."""
from hashlib import sha256
import json
import re

from benchmark_gnu_stream_order import project_gnu_order, restore_gnu_order
from benchmark_practical_match import practical_request
from benchmark_tool_result_evidence import SealedToolResult, _sealed_calls, _text
from replay_tape import EXEC_PREFIX, ITEM_METADATA
from restricted_hook import digest


# Model exchange numbers and input positions are zero-based, tied to full immutable tape hashes.
SCOPE = {
    "pytest-dev__pytest-5692": ("3e2afcff33de7c86e1ea4aa0cd16e3417e4c7b83a2bba4f014f712ecbd9bcd6c", {2: 10}),
    "pytest-dev__pytest-9359": ("1405d083be17adc586d39733164ead5b6c05e181a2da6bfde53f0ba03e2499cd", {8: 29}),
    "astropy__astropy-14995": ("7cba9467e26f053f5f0462d37b3ff3c9b806aaa827b694cbb7d52472966d6554", {5: 18}),
    "scikit-learn__scikit-learn-15535": ("729cc98ba55b5ec2ae3ad80fe3d01b84ec795094ca5761630cd23a1fff40dd50", {0: 6, 4: 14}),
    "astropy__astropy-6938": ("a2117d9eac211ef19c6d9e3774abfc547c151e605609a15fa30086d142edf1d8", {0: 6}),
    "matplotlib__matplotlib-23987": ("f0db3efb1982a5d70cd50ef9db1615c47615d958a9d60f778e148a234a77b25a", {4: 14, 5: 17}),
}
CALL_PINS = {
    ("pytest-dev__pytest-5692", 2): ("779edeead60410184c157d601192275511291132ef361912e80a8bb5f2b138e0",
                                    "bbdd58f8d9b6d7daff3015d8e56c909577f9a92ba284b1f49174270a879c6e8f"),
    ("astropy__astropy-6938", 0): ("73372ac0947885d5a0a736153d05b62ef08641d52c74ecbbb2e1fa83cd104532",
                                  "3678c7db1f039735d584632dee96c8c4f110e4f0c8063110f74d86429dc35d75"),
    ("scikit-learn__scikit-learn-15535", 0): ("9a9872312ab2c06824272c15b98030feded6531e25b19cbdc0f4b1ca0365a6fb",
                                              "c7781277a9400ef98dba352912397776659195ef3ac3f7fa2ab01de50cc009fb"),
    ("pytest-dev__pytest-9359", 8): ("f89a217a7e20cab163b680d617fd055b29c033a89f4b98ffc02b569ae79a3250",
                                     "e4b60b631859dd452c96545ad7fc27e2efa232d7651aa867018d6abf8eca0065"),
    ("astropy__astropy-14995", 5): ("00ce5a8f9405d48a718a22f809021ef1e3b37fa841d9b6b53b693faf3181e4f3",
                                   "3d089c65760a95180db5c3b0f321c420caa8778378f40a4b65a8f9c933c24b2e"),
    ("scikit-learn__scikit-learn-15535", 4): ("7b0292e47301fa1b3d82fec797773b3bc254e3adbb858128093b08fb5a04d838",
                                              "e281200f0dde7e9ce0f3f12d8801461d0d39ff6311cc658d8080ae62d54252a0"),
    ("matplotlib__matplotlib-23987", 4): ("eea91ff3e97b304f02f5990921e4eb232a1b42fddd4a5453be2ba83eba059445",
                                          "57e6b0fd6d58edbae31ff1aa53afd152ac059a0fee08680ffb21e87af8d2465d"),
    ("matplotlib__matplotlib-23987", 5): ("4354f0119eea1ff4527ab2cc6f66b80fd612e58e68813abaaadeb43ec3915221",
                                          "5ec6c913369a7fe1d2bf4c5cefe836e8a4e5b435dadbd418052865cbe4df61d1"),
}
ROOT_LISTING = ("matplotlib__matplotlib-23987", 4)
CLIPPED_PYTHON = ("pytest-dev__pytest-5692", 2)
MISSING_PROGRAM = {("astropy__astropy-6938", 0), ("scikit-learn__scikit-learn-15535", 0)}
DETAIL = {"call_id_sha256", "input_index", "model_index", "item_shape", "order", "recorded_raw_sha256",
          "current_raw_sha256", "intermediate_raw_sha256", "listing"}
RESULT_FIELDS = {"type", "id", "call_id", ITEM_METADATA}
CALL_FIELDS = ("type", "name", "namespace", "call_id", "arguments", "input")
HEADER = re.compile(r"\AProcess exited with code (-?[0-9]+)\n(?:Output:|Final output:)\n")


def _sha(body):
    return sha256(body.encode("utf-8", "surrogatepass")).hexdigest()


def _check(condition):
    if not condition:
        raise ValueError("invalid frozen GNU result evidence")


def _scope(instance, stamp):
    fixed, positions = SCOPE.get(instance, (None, {}))
    return positions if stamp == fixed else {}


def _parts(value):
    text = _text(value)
    if not isinstance(text, str):
        return None
    header = EXEC_PREFIX.match(text) or HEADER.match(text)
    if not header:
        return None
    body = text[header.end():]
    # Untruncated aggregate data is required by both the relay and native digest check.
    if body.startswith("Warning: truncated output") or re.search(r"…[0-9]+ (?:tokens|chars) truncated…", body):
        return None
    return text[:header.end()], body


def _with_body(value, header, body):
    text = header + body
    return text if isinstance(value, str) else [{"type": "input_text", "text": text}]


def _item(call, shape, value, workspace):
    signed, parts = practical_request({"input": [call, {**shape, "output": value}]}, workspace)
    receipt, = parts["tool_results"]
    return signed["input"][-1], receipt


def _clipped_source(entry):
    from benchmark_directory_result_fidelity import _body, render_clipped
    recorded = entry.full_output
    limit = json.loads(entry.call["arguments"]).get("max_output_tokens")
    _, visible = _body(entry.output)
    _check(render_clipped(recorded, limit) == visible)
    header = _text(entry.output)[:-len(visible)]
    return recorded, header, limit


def _clipped_candidate(entry, actual_value, shape, workspace):
    from benchmark_directory_result_fidelity import render_clipped
    from benchmark_shell_python_order import python_order_candidates
    recorded, header, limit = _clipped_source(entry)
    cmd = json.loads(entry.call["arguments"])["cmd"]
    for current, order in python_order_candidates(cmd, recorded):
        value = _with_body(entry.output, header, render_clipped(current, limit))
        if _item(entry.call, shape, value, workspace) == _item(entry.call, shape, actual_value, workspace):
            return current, recorded, (recorded, order)
    return None


def source_for(instance, tape_sha, model_index, key, entries, exchanges, workspace, *, historical=None, witnessed=None):
    """Return the original value only after binding its sealed model call and first receiving request."""
    pos = _scope(instance, tape_sha).get(model_index)
    pinned_key, pinned_cmd = CALL_PINS.get((instance, model_index), (None, None))
    if pos is None or key != pinned_key or not 0 <= model_index < len(exchanges)-1:
        return None
    issued = _sealed_calls(exchanges[model_index])
    _check(set(issued) == {key})
    call = issued[key]
    _check(call.get("type") == "function_call" and call.get("namespace") in (None, "functions")
           and call.get("name") in ("exec_command", "functions.exec_command") and digest(call["call_id"]) == key
           and _sha(json.loads(call["arguments"])["cmd"]) == pinned_cmd)
    entry = (entries or {}).get(key)
    if (instance, model_index) == CLIPPED_PYTHON:
        entry = (witnessed or {}).get(key)
        if not isinstance(getattr(entry, "full_output", None), str):
            return None
    elif entry is None:
        entry = (witnessed or {}).get(key)
    if (instance, model_index) == ROOT_LISTING:
        from benchmark_matplotlib_stream_listing import HEADER as root_header
        witness = (historical or {}).get(call["call_id"])
        if witness is None or witness.index != model_index or _sha(witness.command) != pinned_cmd:
            return None
        original = root_header + witness.original
        first = model_index + 1
        entry = SealedToolResult(model_index, call, first, exchanges[first]["request"]["sha256"],
                                 digest(original), original)
    if entry is None:
        return None
    _check(entry.model_index == model_index and entry.exchange_index == model_index + 1
           and entry.raw_sha256 == digest(entry.output)
           and entry.request_sha256 == exchanges[entry.exchange_index]["request"]["sha256"])
    _check(call == entry.call)
    return entry


def restore_gnu_item(instance, tape_sha, entry, detail, workspace, *, historical=None, witnessed=None):
    """Independently reconstruct received and position-restored typed values and their complete native bodies."""
    _check(isinstance(detail, dict) and set(detail) == DETAIL and
           type(detail["model_index"]) is int and detail["model_index"] == entry.model_index and
           type(detail["input_index"]) is int and _scope(instance, tape_sha).get(entry.model_index) == detail["input_index"])
    shape, key = detail["item_shape"], detail["call_id_sha256"]
    _check(isinstance(shape, dict) and set(shape) <= RESULT_FIELDS and shape.get("type") == "function_call_output"
           and shape.get("call_id") == entry.call["call_id"] and digest(shape["call_id"]) == key)
    if (instance, entry.model_index) == CLIPPED_PYTHON:
        from benchmark_directory_result_fidelity import render_clipped
        from benchmark_shell_python_order import restore_python_order
        _check(detail["listing"] is None)
        recorded, header, limit = _clipped_source(entry)
        cmd = json.loads(entry.call["arguments"])["cmd"]
        actual = restore_python_order(cmd, recorded, detail["order"])
        _check(_sha(actual) == detail["current_raw_sha256"] and
               _sha(recorded) == detail["intermediate_raw_sha256"] == detail["recorded_raw_sha256"])
        value = _with_body(entry.output, header, render_clipped(actual, limit))
        return value, entry.output, actual, recorded, recorded
    parts = _parts(entry.output)
    _check(parts is not None)
    header, recorded = parts
    middle = recorded
    command = json.loads(entry.call["arguments"])["cmd"]
    listing = detail["listing"]
    if listing is not None:
        from benchmark_listing_fidelity import _observed_stdout
        _check((instance, entry.model_index) == ROOT_LISTING and isinstance(listing, dict) and
               set(listing) == {"observed_minutes", "observed_proc_link_count"})
        witness = (historical or {}).get(entry.call["call_id"])
        _check(witness is not None and witness.command == command and witness.original == recorded)
        middle, _ = _observed_stdout(witness, listing)
    if (instance, entry.model_index) in MISSING_PROGRAM:
        from benchmark_shell_missing_order import restore_missing_order
        actual = restore_missing_order(command, middle, detail["order"])
    else:
        actual = restore_gnu_order(command, middle, detail["order"])
    if listing is not None:
        from benchmark_matplotlib_stream_listing import checked_matplotlib_stream_listing
        _check(checked_matplotlib_stream_listing(command, recorded, actual, witness) == (middle, detail["order"]))
    _check(_sha(recorded) == detail["recorded_raw_sha256"] and _sha(middle) == detail["intermediate_raw_sha256"]
           and _sha(actual) == detail["current_raw_sha256"] and actual != middle)
    return (_with_body(entry.output, header, actual), _with_body(entry.output, header, middle),
            actual, middle, recorded)


def project_gnu_results(request, workspace, entries, exchanges, exchange_index, instance, tape_sha256,
                        *, historical=None, witnessed=None):
    """Project only byte-proven changes of stream position. The caller must still match both full request signatures."""
    positions = _scope(instance, tape_sha256)
    items = request.get("input")
    if not positions or not isinstance(items, list) or not 0 <= exchange_index < len(exchanges):
        return None
    exchange = exchanges[exchange_index]
    projected, proofs = list(items), []
    for model, pos in sorted(positions.items(), key=lambda x: x[1]):
        if exchange_index <= model or pos >= min(len(items), len(exchange["request"]["input"])):
            continue
        item = items[pos]
        if not isinstance(item, dict) or item.get("type") != "function_call_output" or not isinstance(item.get("call_id"), str):
            continue
        shape = {k: v for k, v in item.items() if k != "output"}
        if not set(shape) <= RESULT_FIELDS:
            continue
        key = digest(item["call_id"])
        entry = source_for(instance, tape_sha256, model, key, entries, exchanges, workspace,
                           historical=historical, witnessed=witnessed)
        if not entry:
            continue
        selected = [v for v in items[:pos] if v.get("type") == "function_call" and v.get("call_id") == item["call_id"]]
        if len(selected) != 1 or {k: selected[0][k] for k in CALL_FIELDS if k in selected[0]} != entry.call:
            continue
        cmd = json.loads(entry.call["arguments"])["cmd"]
        if (instance, model) == CLIPPED_PYTHON:
            candidate = _clipped_candidate(entry, item.get("output"), shape, workspace)
            if candidate is None:
                continue
            actual, recorded, result = candidate
        else:
            original_parts, current_parts = _parts(entry.output), _parts(item.get("output"))
            if not original_parts or not current_parts:
                continue
            actual, recorded = current_parts[1], original_parts[1]
            if actual == recorded:
                continue
            if (instance, model) in MISSING_PROGRAM:
                from benchmark_shell_missing_order import project_missing_order
                result = project_missing_order(cmd, recorded, actual)
            else:
                result = project_gnu_order(cmd, recorded, actual)
        if result is None:
            continue
        middle, order = result
        listing = None
        if middle != recorded:
            if (instance, model) != ROOT_LISTING:
                continue
            from benchmark_listing_match import _observe
            from benchmark_matplotlib_stream_listing import HEADER as root_header, checked_matplotlib_stream_listing
            witness = (historical or {}).get(entry.call["call_id"])
            if checked_matplotlib_stream_listing(cmd, recorded, actual, witness) != result:
                continue
            _, _, _, minutes, links = _observe(root_header + middle, recorded, witness.spans, witness.proc_link_span)
            listing = {"observed_minutes": minutes, "observed_proc_link_count": links}
        detail = {"input_index": pos, "model_index": model, "call_id_sha256": key, "item_shape": shape,
                  "order": order, "recorded_raw_sha256": _sha(recorded), "current_raw_sha256": _sha(actual),
                  "intermediate_raw_sha256": _sha(middle), "listing": listing}
        current, replacement, _, _, _ = restore_gnu_item(instance, tape_sha256, entry, detail, workspace,
                                                          historical=historical, witnessed=witnessed)
        # Both dynamic transport headers and string/array representation go through the same
        # existing signed normalization. Changed exits or opaque wrapper metadata cannot match.
        if _item(entry.call, shape, current, workspace) != _item(entry.call, shape, item["output"], workspace):
            continue
        signed_item, receipt = _item(entry.call, shape, entry.output, workspace)
        if signed_item != exchange["request"]["input"][pos] or receipt not in exchange["request_components"]["tool_results"]:
            continue
        projected[pos] = {**shape, "output": replacement}
        proofs.append(detail)
    return ({**request, "input": projected}, proofs) if proofs else None
