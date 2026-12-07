"""Screen the first rejected exchange of a prospectively assigned native replay."""
import json
import pwd
import re

from benchmark_e2e_design import compositions
from benchmark_e2e_shell_witness import SOURCES
from benchmark_tool_result_evidence import _sealed_calls
from diagnose_f08_heavy import original
from diagnose_f08_remaining import TASKS, command_shape, digest, rows
from followup09.witness import TARGETS


SESSION = re.compile(r"v2-f09-[a-zA-Z0-9-]{1,89}")
HASH = re.compile(r"[0-9a-f]{64}")
INPUT = re.compile(r"input\[([0-9]{1,5})\]")
ERRORS = (OSError, ValueError, TypeError, KeyError, IndexError, RuntimeError)


def indices(fields):
    return sorted({int(match[1]) for field in fields if isinstance(field, str)
                   and (match := INPUT.fullmatch(field))})


def safe_hash(value):
    return value if isinstance(value, str) and HASH.fullmatch(value) else None


def native_action(native, command_hash):
    matching = [(index, r) for index, r in enumerate(native, 1)
                if r.get("kind") == "command_execution" and r.get("command_sha256") == command_hash]
    if len(matching) != 1:
        return {"matched_actions": len(matching)}
    ordinal, action = matching[0]
    code = action.get("exit_code")
    return {"matched_actions": 1, "ordinal": ordinal, "output_sha256": safe_hash(action.get("output_sha256")),
            "exit": code if type(code) is int and -255 <= code <= 255 else None}


def compare_result(key, expected, observed, calls, native, retained, historical, instance):
    model, call = calls.get(key, (None, {}))
    result = {"call_id_sha256": key, "issued_exchange": model, "in_recording": expected is not None,
              "in_observation": observed is not None, "retained_result": key in retained,
              "archived_listing": call.get("call_id") in historical,
              "original_signed_output_sha256": safe_hash((expected or {}).get("output_sha256")),
              "observed_signed_output_sha256": safe_hash((observed or {}).get("output_sha256"))}
    if call.get("type") != "function_call" or call.get("name") not in ("functions.exec_command", "exec_command"):
        result["tool_kind"] = "other"
        return result
    cmd = json.loads(call["arguments"])["cmd"]
    cmd_hash = digest(cmd)
    old, new = [native_action(actions, cmd_hash) for actions in native]
    result.update(tool_kind="shell", command_sha256=cmd_hash, command_shape=command_shape(cmd),
                  recorded_native=old, observed_native=new,
                  pinned_shell_witness=instance in SOURCES and old.get("ordinal") == SOURCES[instance][2],
                  pinned_reverse_candidate=TARGETS.get(instance, (None, None))[1] == cmd_hash)
    if all(r.get("output_sha256") is not None and r.get("exit") is not None for r in (old, new)):
        result.update(same_native_output=old["output_sha256"] == new["output_sha256"],
                      same_native_exit=old["exit"] == new["exit"])
    return result


def first_rejection(instance, session, relay_uid):
    task = TASKS / instance
    work = task / "work"
    name = "e2e-" + session
    journal = rows(task / (name + "-relay/journal.jsonl"), relay_uid)
    rejected = [r for r in journal if r.get("type") == "divergence"]
    report = {"instance_id": instance, "divergences": len(rejected), "read_complete": True}
    if not rejected:
        return report
    row = rejected[0]
    report["signature_mismatch"] = row.get("reason") == "request_signature_mismatch"
    if not report["signature_mismatch"]:
        return report
    exchanges, retained, historical = original(instance)
    index = row["index"]
    if type(index) is not int or not 0 <= index < len(exchanges):
        raise ValueError("unbound rejected exchange")
    report.update(exchange_index=index, input_indices=indices(row.get("fields", [])),
                  residual_input_indices=indices(row.get("residual_fields", [])))
    components = [exchanges[index]["request_components"], row.get("request_components")]
    if components[1] is None:
        report["tool_components_available"] = False
        return report
    def index_tools(component):
        facts = component["tool_results"]
        result = {r["call_id_sha256"]: r for r in facts}
        if len(result) != len(facts) or not all(safe_hash(key) for key in result):
            raise ValueError("ambiguous signed tool history")
        return result
    expected, observed = map(index_tools, components)
    report.update(tool_components_available=True, same_call_order=list(expected) == list(observed))
    calls = {}
    for model, exchange in enumerate(exchanges[:index]):
        for key, call in _sealed_calls(exchange).items():
            if key in calls:
                raise ValueError("duplicate issued call")
            calls[key] = model, call
    uid = work.stat().st_uid
    if uid == 0:
        raise ValueError("ordinary workload owner expected")
    native = [[r for r in rows(work / path / "native-tools.jsonl", uid) if r.get("event") == "item.completed"]
              for path in ("record-client", name + "-client")]
    report["tool_differences"] = [compare_result(key, expected.get(key), observed.get(key), calls, native,
                                                 retained, historical, instance)
                                  for key in sorted(expected.keys() | observed.keys())
                                  if expected.get(key) != observed.get(key)]
    return report


def failure_receipt(row):
    session = row["session_id"]
    if (not SESSION.fullmatch(session) or row["assigned_ids"] != compositions()[row["composition"]]
            or not all(a["instance_id"] in row["assigned_ids"] for a in row["agents"])):
        raise ValueError("unrecognized follow-up 09 trial")
    records = []
    for a in row["agents"]:
        if a.get("ok") is True:
            continue
        try:
            info = first_rejection(a["instance_id"], session, pwd.getpwnam("nobody").pw_uid)
        except ERRORS as exc:
            info = {"instance_id": a["instance_id"], "read_complete": False, "error_type": type(exc).__name__}
        records.append(info)
    return {"schema": 1, "agents": records}
