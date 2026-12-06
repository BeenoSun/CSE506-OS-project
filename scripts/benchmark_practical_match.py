"""Create private comparison signatures for fresh native-tools benchmark recordings."""
import re
from pathlib import Path

from benchmark_context import canonical_environment, environment_components
from benchmark_result_match import canonical_tool_output, tool_result_evidence
from replay_tape import HEX_DIGEST, TapeError, request_signature
from restricted_hook import digest


ENVIRONMENT_FIELDS = frozenset(("cwd", "shell", "date", "timezone", "workspace_roots", "permissions", "other"))
TOOL_STATUSES = frozenset(("pre_execution_denied", "invalid_arguments", "missing_executable",
                           "executed_success", "executed_failure", "unknown"))
COMPONENT_LABELS = frozenset({"environment." + field for field in ENVIRONMENT_FIELDS}
                             | {"environment.count", "tool_results"})
CALLS = {"function_call", "custom_tool_call"}
RESULTS = {"function_call_output": "function_call", "custom_tool_call_output": "custom_tool_call"}
DIRECTORY_MATCHER_VERSION = 2


def _bootstrap_paths(item, workspace):
    if item.get("role") not in ("developer", "system") or not isinstance(item.get("content"), list):
        return item
    client = Path(workspace).parent / "active-client"
    paths = {str(client / "tool-usage"): "meter", str(client / "home/.codex/skills"): "skills",
             str(workspace): "workspace"}
    pattern = re.compile(r"(?<![\w./-])(?:" + "|".join(re.escape(path) for path in sorted(paths, key=len, reverse=True))
                         + r")(?=$|[/\s\"'`<>:,;)\]])")
    parts = []
    for part in item["content"]:
        text = part.get("text") if isinstance(part, dict) else None
        if (isinstance(text, str) and part.get("type") in ("input_text", "text") and
                any(text.startswith("<" + name + ">") and text.rstrip().endswith("</" + name + ">")
                    for name in ("permissions instructions", "permissions_instructions", "skills_instructions"))):
            chunks, pos = [], 0
            for match in pattern.finditer(text):
                chunks.extend([text[pos:match.start()], {"benchmark_path": paths[match.group()]}])
                pos = match.end()
            if chunks:
                part = {**part, "text": {"benchmark_bootstrap": [*chunks, text[pos:]]}}
        parts.append(part)
    return {**item, "content": parts}


def practical_request(request, workspace):
    """Hash a projection only. The recorder sends the untouched native semantics upstream."""
    components = {"version": 1, "environment": [], "tool_results": []}
    raw = request.get("input")
    if not isinstance(raw, list):
        return request_signature(request, workspace, public_api=True), components
    projected, calls, returned = [], {}, set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise TapeError("invalid Responses input item")
        if (item.get("type", "message") in ("message", "agent_message") and
                not isinstance(item.get("content"), (str, list))):
            raise TapeError("invalid native message content")
        for name in ("content", "output"):
            parts = item.get(name)
            if isinstance(parts, list) and any(isinstance(part, dict) and
                    part.get("type") in ("text", "input_text", "output_text") and
                    not isinstance(part.get("text"), str) for part in parts):
                raise TapeError("invalid native text input")
        kind, key = item.get("type"), item.get("call_id")
        if kind in CALLS and isinstance(key, str):
            if key in calls:
                raise TapeError("ambiguous native tool identity")
            calls[key] = item
        elif kind in RESULTS and isinstance(key, str) and key in calls:
            call = calls[key]
            if key in returned or call["type"] != RESULTS[kind]:
                raise TapeError("ambiguous native tool result")
            returned.add(key)
            item = canonical_tool_output(item, call, workspace)
            receipt = tool_result_evidence(item, call)
            if receipt is not None:
                components["tool_results"].append(receipt)
        else:
            item = canonical_environment(_bootstrap_paths(item, workspace), workspace)
            fields = environment_components(item)
            if fields:
                components["environment"].append({"index": index, "fields": fields})
        projected.append(item)
    signature = request_signature({**request, "input": projected}, workspace, public_api=True)
    validate_components(components, signature)
    return signature, components


def sealed_directory_request(request, workspace, entries, exchange_index):
    """Project verified GNU listing clock cells for complete subsequent request comparisons."""
    from benchmark_sealed_ls import compare_listing
    from replay_tape import ITEM_METADATA

    items = request.get("input")
    if not isinstance(items, list):
        return None
    projected, calls, receipts = [], {}, []
    for position, item in enumerate(items):
        call_id = item.get("call_id")
        if isinstance(call_id, str):
            key = digest(call_id)
            entry = entries.get(key)
            if entry and entry.model_index < exchange_index and entry.exchange_index <= exchange_index:
                if item.get("type") == "function_call" and all(
                        item.get(k) == entry.call.get(k) for k in ("type", "name", "namespace", "call_id", "arguments")):
                    calls[key] = entry
                elif (key in calls and item.get("type") == "function_call_output" and
                      set(item) <= {"type", "call_id", "id", "output", ITEM_METADATA}):
                    result = compare_listing(entry.call, entry.output, item.get("output"), workspace)
                    if result is not None:
                        receipt = {"call_id_sha256": key, "input_index": position,
                                   "item_shape": {k: v for k, v in item.items() if k != "output"},
                                   "minute_spans": [list(span) for span in result.minute_spans],
                                   "observed_minutes": list(result.observed_minutes),
                                   "original_visible_sha256": result.original_stdout_sha256,
                                   "current_visible_sha256": result.actual_stdout_sha256,
                                   "model_visible_only": result.model_visible_only,
                                   "changed_fields": result.changed_fields, "directory_role": result.directory_role}
                        if not result.model_visible_only:
                            receipt.update(original_raw_sha256=result.original_stdout_sha256,
                                           current_raw_sha256=result.actual_stdout_sha256)
                        receipts.append(receipt)
                        item = {**item, "output": result.projected_output}
        projected.append(item)
    if not receipts:
        return None
    signature, components = practical_request({**request, "input": projected}, workspace)
    return signature, components, receipts


def _sha(value):
    return isinstance(value, str) and HEX_DIGEST.fullmatch(value) is not None


def validate_components(components, signature):
    if (not isinstance(components, dict) or set(components) != {"version", "environment", "tool_results"}
            or type(components["version"]) is not int or components["version"] != 1):
        raise TapeError("invalid benchmark semantic components")
    envs, results = components["environment"], components["tool_results"]
    size = len(signature["input"])
    if not isinstance(envs, list) or not isinstance(results, list) or len(envs) + len(results) > size:
        raise TapeError("invalid benchmark semantic item counts")
    last = -1
    for env in envs:
        if (not isinstance(env, dict) or set(env) != {"index", "fields"} or type(env["index"]) is not int
                or not last < env["index"] < size or not isinstance(env["fields"], dict)
                or not env["fields"] or set(env["fields"]) - ENVIRONMENT_FIELDS
                or not all(_sha(value) for value in env["fields"].values())):
            raise TapeError("invalid benchmark environment components")
        last = env["index"]
    keys = set()
    for row in results:
        if (not isinstance(row, dict) or set(row) != {"call_id_sha256", "output_sha256", "status"}
                or not _sha(row["call_id_sha256"]) or row["call_id_sha256"] in keys
                or not _sha(row["output_sha256"]) or not isinstance(row["status"], str)
                or row["status"] not in TOOL_STATUSES):
            raise TapeError("invalid benchmark native result evidence")
        keys.add(row["call_id_sha256"])


def component_differences(actual, expected):
    changed = []
    a = {row["index"]: row["fields"] for row in actual["environment"]}
    b = {row["index"]: row["fields"] for row in expected["environment"]}
    if a.keys() != b.keys():
        changed.append("environment.count")
    fields = {name for i in a.keys() & b.keys() for name in ENVIRONMENT_FIELDS if a[i].get(name) != b[i].get(name)}
    changed.extend("environment." + field for field in sorted(fields))
    if actual["tool_results"] != expected["tool_results"]:
        changed.append("tool_results")
    return changed
