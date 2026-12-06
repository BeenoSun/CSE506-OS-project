"""Reproduce screened lower bounds for excluded native feasibility recordings."""

import argparse
import json
from pathlib import Path

from benchmark_metrics import ARCHIVE, KEY, _read, _validate_receipt
from benchmark_remediation_evidence import PILOTS, read_hooks
from benchmark_protocol import CURRENT_PROFILE, LEGACY_PROFILE, protocol_layout


def characterize(instance, run_dir, snapshot):
    wall = snapshot["execution_elapsed_ns"]
    hooks = read_hooks(run_dir / "hooks.jsonl")
    times = [hook["entry_ns"] for hook in hooks]
    if (snapshot["instance_id"] != instance or type(wall) is not int or wall <= 0
            or not times or any(type(t) is not int for t in times) or times != sorted(times)
            or times[-1] - times[0] > wall):
        raise ValueError("inconsistent source identity or native wall interval")
    sessions = {hook["session_id"] for hook in hooks}
    if (len(sessions) != 1 or not all(hook.get("valid_json") and hook.get("synthetic") is False
                                      and hook.get("type") == "codex_hook" for hook in hooks)):
        raise ValueError("expected original hook records from one native session")

    # A closed pair must be contiguous. A denial, missing endpoint, or other
    # intervening hook therefore cannot create a synthetic model/tool boundary.
    phases = {}
    seen = set()
    cpu_ns = 0
    for index, (start, end) in enumerate(zip(hooks, hooks[1:])):
        pair = (start["event"], end["event"])
        if pair == ("PreModelRequest", "PostModelRequest"):
            if (start.get("request_key") and start["request_key"] == end.get("request_key")
                    and end.get("status") == "completed"):
                phases[index] = "model"
        elif pair == ("PreToolUse", "PostToolUse"):
            key, command = start.get("tool_key"), start.get("command_sha256")
            if (start.get("guard", {}).get("decision") != "allow" or start["guard"]["violations"]
                    or end.get("guard", {}).get("violations") or start.get("tool_name") != "Bash"
                    or end.get("tool_name") != "Bash" or not end.get("tool_response_present")
                    or not isinstance(key, str) or not KEY.fullmatch(key) or key in seen
                    or end.get("tool_key") != key or not isinstance(command, str)
                    or not KEY.fullmatch(command) or end.get("command_sha256") != command):
                raise ValueError("unverified closed tool hook")
            receipt = _read(run_dir / ARCHIVE / (key + ".json"))
            _validate_receipt(receipt, key, command)
            if not start["entry_ns"] <= receipt["start_ns"] <= receipt["end_ns"] <= end["entry_ns"]:
                raise ValueError("receipt outside native action window")
            seen.add(key)
            cpu_ns += receipt["cpu_ns"]
            phases[index] = "tool"
    model_count = sum(phase == "model" for phase in phases.values())
    post_count = sum(hook["event"] == "PostToolUse" for hook in hooks)
    started_models = sum(hook["event"] == "PreModelRequest" for hook in hooks)
    if (set(p.stem for p in (run_dir / ARCHIVE).glob("*.json")) != seen
            or len(seen) != post_count or post_count != snapshot["tool_calls"]
            or started_models != snapshot["model_requests"]
            or model_count != snapshot["recorded_usage"]["settled_receipts"]):
        raise ValueError("retained hooks/receipts do not reconcile with published pilot counts")

    tool_starts = [hook for hook in hooks if hook["event"] == "PreToolUse"]
    denied = sum(hook["guard"]["decision"] == "deny" for hook in tool_starts)
    allowed = sum(hook["guard"]["decision"] == "allow" for hook in tool_starts)
    if allowed + denied != len(tool_starts) or allowed < len(seen):
        raise ValueError("unexpected tool permission lifecycle")
    transitions = [(phase, phases[i + 2]) for i, phase in phases.items() if i + 2 in phases]
    inbound = transitions.count(("model", "tool"))
    outbound = transitions.count(("tool", "model"))
    result = {"instance_id": instance, "whole_run_wall_ns": wall, "closed_model_requests": model_count,
            "closed_tools_with_cpu_receipts": len(seen), "denied_tool_starts": denied,
            "unclosed_allowed_tool_starts": allowed - len(seen), "observed_tool_cpu_ns": cpu_ns,
            "confirmed_model_to_tool": inbound, "confirmed_tool_to_model": outbound,
            "partial_cpu_fraction": cpu_ns / wall,
            "confirmed_transitions_per_min": (inbound + outbound) * 60_000_000_000 / wall,
            "coverage": "matched_completed_tools_only" if seen else "no_tool_hooks_observed",
            "eligible_for_ranking": False}
    if started_models != model_count:
        # The current pilot has six settled successful model calls and a final
        # request with no completion hook. Keep that interrupted tail visible.
        if (hooks[-1]["event"] != "PreModelRequest" or started_models - model_count != 1
                or snapshot["recorded_usage"]["complete_recording"] is not False
                or snapshot["recorded_usage"]["outbound_post_attempts"] != started_models):
            raise ValueError("could not corroborate the interrupted model request")
        result["model_requests_started"] = started_models
        result["model_requests_without_completion_hook"] = started_models - model_count
        result["settled_provider_exchanges"] = snapshot["recorded_usage"]["settled_receipts"]
        result["denied_intercepted_shell_patch"] = sum(
            row["guard"]["decision"] == "deny" and row["guard"]["reason"] == "unmeasured_native_patch"
            for row in tool_starts)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=(LEGACY_PROFILE, CURRENT_PROFILE), default=LEGACY_PROFILE)
    parser.add_argument("--tasks", type=Path, help="override profile-specific private tasks directory")
    parser.add_argument("--snapshot", type=Path, help="override matching public screening snapshot")
    args = parser.parse_args()
    original = args.profile == LEGACY_PROFILE
    filename = "followup07-initial-pilots.json" if original else "followup07-foreground-pilot.json"
    public = args.snapshot or Path(__file__).resolve().parents[1] / "docs/evidence" / filename
    jobs = args.tasks or protocol_layout(Path("/var/lib/cse506-followup07"), args.profile).jobs
    snapshot = json.loads(public.read_text())
    if snapshot.get("protocol_profile", LEGACY_PROFILE) != args.profile:
        raise ValueError("snapshot and requested protocol profiles differ")
    snapshots = {row["instance_id"]: row for row in snapshot["candidates"]}
    instances = PILOTS if original else ("matplotlib__matplotlib-23987",)
    print(json.dumps({
        "profile": "original feasibility recordings, host-stock Python" if original else CURRENT_PROFILE,
        "source_snapshot": public.name,
        "denominator": "Published monotonic native execution duration including hooks and meter, excluding setup and grading.",
        "cpu_numerator": "Summed wait4 CPU from matched, archived foreground tool receipts. Unclosed actions contribute no observed CPU.",
        "transition_numerator": "Changes between adjacent closed native phases with matched endpoints. Denied and incomplete actions contribute no confirmed transitions.",
        "interpretation": ("Partial lower bounds on these executions. A zero reports only the observed coverage. All three are excluded from ranking."
                           if original else "Bounds from completed measured actions. The recording ended during its final model exchange and is excluded from ranking."),
        "pilots": [characterize(i, jobs / i / "work/record-client", snapshots[i]) for i in instances]
    }, indent=2))


if __name__ == "__main__":
    main()
