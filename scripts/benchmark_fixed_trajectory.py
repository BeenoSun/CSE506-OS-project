"""Match an offline native workload by its recorded calls, execution outcomes and request sequence."""
import re

from benchmark_directory_result_fidelity import _body
from benchmark_practical_match import validate_components
from benchmark_result_match import SHELL_NAMES, _patch_output
from benchmark_tool_result_evidence import _sealed_calls, _text
from replay_tape import ITEM_METADATA, UUID, _validate_signature
from restricted_hook import digest


def check(condition):
    if not condition:
        raise ValueError("fixed trajectory differs")


def outcome(action):
    if action["actual_kind"] == "command_execution":
        return action["exit_code"]
    check(action["actual_kind"] == "file_change" and action["status"] in ("completed", "failed"))
    return "patch_" + action["status"]


def recorded_outcomes(exchanges, sequence):
    """Only small exit codes and patch dispositions cross from the supervisor to the offline relay."""
    by_call = {a["call_id_sha256"]: outcome(a) for a in sequence}
    keys = [key for exchange in exchanges for key in _sealed_calls(exchange)]
    check(len(by_call) == len(sequence) and len(set(keys)) == len(keys) and by_call.keys() <= set(keys))
    return [by_call.get(key) for key in keys]


def ordinary_outcome(item, call, expected):
    """Accept the pinned client's completed text envelope. Refusals and control envelopes stay exact."""
    check(item.get("type") == call["type"] + "_output" and item.get("call_id") == call["call_id"]
          and set(item) <= {"type", "call_id", "output", "id", ITEM_METADATA})
    if "id" in item:
        prefix = "ctco_" if call["type"] == "custom_tool_call" else "fco_"
        check(isinstance(item["id"], str) and re.fullmatch(prefix + UUID, item["id"]))
    if ITEM_METADATA in item:
        meta = item[ITEM_METADATA]
        check(isinstance(meta, dict) and set(meta) <= {"turn_id", "create_time", "content_token_count"})
    value = item.get("output")
    text = _text(value)
    check(isinstance(text, str))
    if type(expected) is int:
        check(call["type"] == "function_call" and call["name"] in SHELL_NAMES)
        code, _ = _body(value)
        check(code == expected)
    else:
        check(expected in ("patch_completed", "patch_failed"))
        wrapper = _patch_output(text)
        if wrapper is not None:
            code = wrapper["metadata"]["exit_code"]
        else:
            header = re.match(r"\AExit code: (-?[0-9]{1,10})\nWall time: [0-9]+(?:\.[0-9]+)? seconds\nOutput:\n", text)
            if header:
                code = int(header[1])
            else:
                check(call["type"] == "function_call" and call["name"] in SHELL_NAMES)
                code, _ = _body(value)
        check((code == 0) == (expected == "patch_completed"))
    return expected


class FixedTrajectory:
    """Use only calls already issued by the sealed stream. Never supply a tool's output to the client."""

    def __init__(self, exchanges, outcomes):
        calls = [(turn, key, call) for turn, exchange in enumerate(exchanges)
                 for key, call in _sealed_calls(exchange).items()]
        check(isinstance(outcomes, list) and len(outcomes) == len(calls))
        self.calls = {}
        for (turn, key, call), result in zip(calls, outcomes, strict=True):
            check(key not in self.calls and (result is None or type(result) is int or
                                               result in ("patch_completed", "patch_failed")))
            self.calls[key] = (turn, call, result)

    def match(self, index, exchange, request, signature, components):
        """Identify only genuine native result slots in the incoming request, including repeated history."""
        try:
            actual_input = request["input"]
            sealed_input = exchange["request"]["input"]
            check(isinstance(actual_input, list) and len(actual_input) == len(sealed_input))
            seen = {}
            changed = []
            for pos, item in enumerate(actual_input):
                kind = item.get("type")
                if kind in ("function_call", "custom_tool_call"):
                    key = digest(item["call_id"])
                    seen[key] = (pos, item)
                if signature["input"][pos] == sealed_input[pos]:
                    continue
                check(kind in ("function_call_output", "custom_tool_call_output"))
                key = digest(item["call_id"])
                turn, call, expected = self.calls[key]
                call_pos, actual_call = seen[key]
                check(turn < index and all(actual_call.get(k) == v for k, v in call.items()))
                result = ordinary_outcome(item, call, expected)
                changed.append(dict(input_index=pos, call_index=call_pos, call_id_sha256=key, outcome=result))
            proof = dict(signature=signature, components=components, changed=changed)
            self.verify(index, exchange, proof)
            return proof
        except (KeyError, TypeError, IndexError, ValueError):
            return None

    def verify(self, index, exchange, proof):
        """Recheck every non-output digest and changed result against the independently bound native outcome."""
        check(isinstance(proof, dict) and set(proof) == {"signature", "components", "changed"})
        sig, comps, changed = proof["signature"], proof["components"], proof["changed"]
        sealed, original = exchange["request"], exchange["request_components"]
        _validate_signature(sig)
        validate_components(comps, sig)
        check({k: v for k, v in sig.items() if k not in ("sha256", "input")} ==
              {k: v for k, v in sealed.items() if k not in ("sha256", "input")}
              and len(sig["input"]) == len(sealed["input"]) and sig["input_type"] == "items"
              and comps["version"] == original["version"] and comps["environment"] == original["environment"])
        actual, recorded = comps["tool_results"], original["tool_results"]
        check([(r["call_id_sha256"], r["status"]) for r in actual] ==
              [(r["call_id_sha256"], r["status"]) for r in recorded])
        positions = [i for i, (a, b) in enumerate(zip(sig["input"], sealed["input"], strict=True)) if a != b]
        changes = [r for r, old in zip(actual, recorded, strict=True) if r["output_sha256"] != old["output_sha256"]]
        check(isinstance(changed, list) and changed and [r["input_index"] for r in changed] == positions
              and [r["call_id_sha256"] for r in changed] == [r["call_id_sha256"] for r in changes])
        for entry, result in zip(changed, changes, strict=True):
            check(set(entry) == {"input_index", "call_index", "call_id_sha256", "outcome"})
            pos, call_pos = entry["input_index"], entry["call_index"]
            turn, _, expected = self.calls[entry["call_id_sha256"]]
            check(type(pos) is int and type(call_pos) is int and 0 <= call_pos < pos and turn < index
                  and sig["input"][call_pos] == sealed["input"][call_pos] and expected is not None
                  and type(entry["outcome"]) is type(expected) and entry["outcome"] == expected)
            if type(expected) is int:
                check(result["status"] == ("executed_success" if expected == 0 else "executed_failure"))
            else:
                # The pinned CLI's plain native patch display has no shell exit wrapper in the old v1 receipts.
                check(result["status"] in ("unknown", "executed_success" if expected == "patch_completed" else "executed_failure"))
        return [r["call_id_sha256"] for r in changed]
