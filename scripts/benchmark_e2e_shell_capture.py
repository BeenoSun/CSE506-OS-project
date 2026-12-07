"""Owner-private observations from the fixed offline reliability diagnostic."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat

from benchmark_e2e_grade import frozen_reference
from benchmark_practical_match import practical_request
from benchmark_result_match import canonical_tool_output, tool_result_evidence
from benchmark_tape import PRACTICAL_PROFILE, read_tape_with_digest
from benchmark_tool_result_evidence import _sealed_calls, _storable, _text
from replay_tape import EXEC_PREFIX
from restricted_hook import digest
from verify_real_demo import read_jsonl, require

TARGETS = {"matplotlib__matplotlib-23987": (5, 6), "pytest-dev__pytest-9359": (9,),
           "astropy__astropy-14995": (6,), "astropy__astropy-6938": (1,),
           "scikit-learn__scikit-learn-15535": (1, 5), "pytest-dev__pytest-5692": (3,)}
SHA = re.compile("[0-9a-f]{64}")
CAPTURE = "diagnostic_shell_results"


def string_sha(text):
    return sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def targets(paths):
    selected = TARGETS.get(paths.instance, ())
    if not selected:
        return {}
    actions = json.loads((paths.task / "record-client.json").read_bytes())["actions"]
    result = {}
    for ordinal in selected:
        row = actions[ordinal - 1]
        require(row["kind"] == "command_execution" and SHA.fullmatch(row["command_sha256"])
                and SHA.fullmatch(row["output_sha256"]), "unexpected diagnostic source action")
        result[row["command_sha256"]] = (ordinal, row)
    return result


def call_sha(call):
    if (call.get("type") != "function_call" or call.get("name") not in ("functions.exec_command", "exec_command")
            or call.get("namespace") not in (None, "functions")):
        return None
    try:
        command = json.loads(call["arguments"])["cmd"]
    except (KeyError, ValueError, TypeError):
        return None
    return string_sha(command) if isinstance(command, str) else None


class ShellCapture:
    def __init__(self, instance, exchanges, workspace, commands):
        require(instance in TARGETS and 0 < len(commands) <= len(TARGETS[instance])
                and all(SHA.fullmatch(s) for s in commands), "unexpected private diagnostic command set")
        self.workspace = workspace
        self.calls, self.first = {}, {}
        for index, ex in enumerate(exchanges):
            for receipt in ex["request_components"]["tool_results"]:
                self.first.setdefault(receipt["call_id_sha256"], index)
            for key, call in _sealed_calls(ex).items():
                if call_sha(call) in commands:
                    require(key not in self.calls, "reused diagnostic call identity")
                    self.calls[key] = call, index
        require(len(self.calls) <= 4, "private diagnostic scope exceeds fixed commands")

    def observe(self, request, ex, index):
        if not isinstance(request.get("input"), list):
            return []
        bound, rows = set(), []
        for pos, item in enumerate(request["input"]):
            if not isinstance(item, dict) or not isinstance(item.get("call_id"), str):
                continue
            key = digest(item["call_id"])
            if key not in self.calls or self.first.get(key) != index:
                continue
            call, issued = self.calls[key]
            if all(item.get(k) == v for k, v in call.items()) and item.get("type") == "function_call":
                bound.add(key)
                continue
            if key not in bound or item.get("type") != "function_call_output" or not _storable(item.get("output")):
                continue
            if pos >= len(ex["request"]["input"]):
                continue
            # The private witness contains neither instructions nor tool commands. Any other metadata must
            # be reconstructible from the safe item in order to attest the historic original.
            safe = {"type": "function_call_output", "call_id": call["call_id"], "output": item["output"]}
            if "id" in item:
                safe["id"] = "<client-result>"
            observed = practical_request({"input": [call, item]}, self.workspace)[0]["input"][-1]
            safe_hash = practical_request({"input": [call, safe]}, self.workspace)[0]["input"][-1]
            if observed != safe_hash:
                continue
            rows.append({"call_id_sha256": key, "command_sha256": call_sha(call), "model_index": issued,
                         "exchange_index": index, "input_index": pos, "has_result_id": "id" in safe,
                         "observed_item_sha256": observed, "output": item["output"]})
            bound.remove(key)
        return rows


def _native_data(path, uid):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600 and info.st_uid == uid
                and info.st_nlink == 1 and 0 < info.st_size <= 200000, "invalid native diagnostic file")
        return json.loads(stream.read(200001))


def summarize_capture(paths, name, uid, private, *, private_write):
    """Mirror only authentic, command-bound observations; return finite coverage and hash comparisons."""
    wanted = targets(paths)
    if not wanted:
        return []
    workspace = str(paths.workspace)
    exchanges, tape = read_tape_with_digest(paths.tape, paths.instance, workflow_profile=PRACTICAL_PROFILE)
    require(tape == frozen_reference(paths.instance)[0], "diagnostic recording changed")
    count, reports = 0, []
    for journal in read_jsonl(paths.task / (name + "-relay/journal.jsonl")):
        for data in journal.get(CAPTURE, []):
            count += 1
            require(count <= 4 and journal["type"] in ("exchange", "divergence"), "invalid diagnostic receipt")
            key, index, pos = data["call_id_sha256"], data["exchange_index"], data["input_index"]
            ex = exchanges[index]
            call = _sealed_calls(exchanges[data["model_index"]])[key]
            cmd = call_sha(call)
            ordinal, old = wanted[cmd]
            require(cmd == data["command_sha256"] and _storable(data["output"]), "invalid private result")
            source = {"type": "function_call_output", "call_id": call["call_id"], "output": data["output"]}
            if data["has_result_id"]:
                source["id"] = "<client-result>"
            current = practical_request({"input": [call, source]}, workspace)[0]["input"][-1]
            require(current == data["observed_item_sha256"], "diagnostic result item not bound")
            component = tool_result_evidence(canonical_tool_output(source, call, workspace), call)
            signed, = [r for r in ex["request_components"]["tool_results"] if r["call_id_sha256"] == key]
            match = current == ex["request"]["input"][pos] and component == signed
            rawpath = paths.work / (name + "-client") / ("diagnostic-shell-" + cmd + ".json")
            summary = {"action": ordinal, "wire_matches_original": match, "native_capture": False,
                       "native_matches_original": False, "original_verified": False}
            if rawpath.is_file():
                raw = _native_data(rawpath, uid)
                require(raw["command_sha256"] == cmd and _storable(raw["output"])
                        and string_sha(raw["output"]) == raw["output_sha256"], "invalid diagnostic CLI content")
                items = read_jsonl(rawpath.parent / "native-tools.jsonl")
                require(any(r.get("event") == "item.completed" and r.get("command_sha256") == cmd
                        and r.get("exit_code") == raw["exit_code"] and r.get("output_sha256") == raw["output_sha256"]
                        for r in items), "raw capture differs from native completion")
                same_native = raw["output_sha256"] == old["output_sha256"] and raw["exit_code"] == old["exit_code"]
                summary.update(native_capture=True, native_matches_original=same_native, original_verified=match and same_native)
                private_write(private / (paths.instance + "-action-" + str(ordinal) + "-private.json"),
                              {"recording_sha256": tape, "observation": data, "native": raw, "summary": summary})
            reports.append(summary)
    return reports
