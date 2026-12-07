"""Inspect original patch-result coverage of the ten frozen recordings without replaying them."""
from collections import Counter
from pathlib import Path

from benchmark_e2e_design import compositions
from benchmark_e2e_grade import frozen_reference
from benchmark_e2e_patch_result import HEADER, TEXT_HEADER
from benchmark_native_fidelity import executed_tool_groups
from benchmark_result_match import EXIT_HEADER, _patch_output
from benchmark_tape import PRACTICAL_PROFILE, read_tape_with_digest
from benchmark_tool_result_evidence import FILENAME, _text, recorded_tool_results
from replay_tape import EXEC_PREFIX
from run_benchmark_cohort import Paths, read


def result_shape(entry):
    """Classify original bytes only. Wrapper recognition alone establishes neither tool success nor replay parity."""
    text = _text(entry.output)
    if text is None:
        raise ValueError("unexpected retained output container")
    if _patch_output(text) is not None:
        grammar = "patch_json_with_duration"
    elif (header := TEXT_HEADER.match(text)) and text.startswith(HEADER, header.end()):
        grammar = "patch_text_with_wall_time"
    elif EXEC_PREFIX.match(text):
        grammar = "shell_text_with_wall_time"
    elif EXIT_HEADER.match(text):
        grammar = "shell_exit_header"
    else:
        grammar = "unrecognized"
    return ("string" if isinstance(entry.output, str) else "input_text_list"), grammar


def coverage(groups, exchanges, original):
    """Count each actual native file-change decision once, independently of its recurring history."""
    kinds, containers, grammar, statuses = Counter(), Counter(), Counter(), Counter()
    originals = 0
    for index, group in enumerate(groups):
        for action in group:
            kind = action["kind"]
            if action["actual_kind"] != "file_change":
                continue
            if kind not in ("direct_patch", "intercepted_patch"):
                raise ValueError("unrecognized model provenance for file change")
            key = action["call_id_sha256"]
            kinds[kind] += 1
            status = {receipt["status"] for exchange in exchanges[index + 1:]
                      for receipt in exchange["request_components"]["tool_results"] if receipt["call_id_sha256"] == key}
            label = next(iter(status)) if len(status) == 1 else ("no_receiving_request" if not status else "multiple")
            statuses[label if label in ("executed_success", "executed_failure", "unknown", "no_receiving_request",
                                         "multiple") else "other"] += 1
            entry = original.get(key)
            if entry is not None:
                if entry.model_index != index:
                    raise ValueError("recorded patch decision index differs from sealed result")
                container, wrapper = result_shape(entry)
                containers[container] += 1
                grammar[wrapper] += 1
                originals += 1
    actions = sum(kinds.values())
    timed = sum(grammar[k] for k in ("patch_json_with_duration", "patch_text_with_wall_time", "shell_text_with_wall_time"))
    return {"patch_actions": actions, "direct_patch_actions": kinds["direct_patch"],
            "intercepted_patch_actions": kinds["intercepted_patch"], "sealed_patch_results": originals,
            "patch_actions_without_sealed_result": actions - originals, "recognized_timed_wrappers": timed,
            "containers": dict(containers), "wrapper_grammar": dict(grammar), "signed_result_statuses": dict(statuses)}


def inspect_recording(paths):
    instance = paths.instance
    expected, _ = frozen_reference(instance)
    exchanges, stamp = read_tape_with_digest(paths.tape, instance, workflow_profile=PRACTICAL_PROFILE)
    if stamp != expected:
        raise ValueError("tape differs from frozen recording")
    groups = executed_tool_groups(exchanges, paths.work / "record-client/hooks.jsonl",
                                  read(paths.task / "record-client.json"))
    try:
        (Path(paths.tape).parent / FILENAME).lstat()
    except FileNotFoundError:
        original, state = {}, "absent"
    else:
        # Validates private file ownership/mode, record-journal seal, complete tape identity, every
        # entry's original bytes, issuing model call and the canonical result in the receiving request.
        original = recorded_tool_results(paths.tape, instance, paths.workspace)
        state = "verified"
    return {"instance_id": instance, "sidecar": state, **coverage(groups, exchanges, original)}


def inspect_inventory(runner):
    """Fixed, read-only local source inventory for the campaign controller; no hosted or live operations."""
    design = compositions()
    instances = design["tool_only"] + design["transition_only"]
    if len(instances) != 10 or len(set(instances)) != 10:
        raise ValueError("expected the ten frozen recordings")
    rows = []
    for instance in instances:
        try:
            task = runner.jobs / instance
            work = task / "work"
            # The inventory never materializes a missing task or opens its grader state.
            paths = Paths(instance, task, work / "state", work, work / "workspace")
            rows.append(inspect_recording(paths))
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            # Missing or invalid recordings are unknown, never zero-filled as missing original results.
            rows.append({"instance_id": instance, "sidecar": "unverified"})
    counted = [r for r in rows if r["sidecar"] != "unverified"]
    totals = {key: sum(r[key] for r in counted) for key in
              ("patch_actions", "direct_patch_actions", "intercepted_patch_actions", "sealed_patch_results",
               "patch_actions_without_sealed_result", "recognized_timed_wrappers")}
    totals["sidecars"] = dict(Counter(r["sidecar"] for r in rows))
    totals["wrapper_grammar"] = dict(sum((Counter(r["wrapper_grammar"]) for r in counted), Counter()))
    return {"schema": 1, "ok": len(counted) == 10, "instances": rows, "totals": totals}
