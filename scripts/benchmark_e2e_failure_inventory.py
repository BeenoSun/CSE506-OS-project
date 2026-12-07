"""Project the original 54 comparison trials to a public, reproducible failure inventory.

Run from any directory with python3 scripts/benchmark_e2e_failure_inventory.py.
The only input is the tracked original snapshot; redirect stdout to regenerate
docs/evidence/followup08-reliability/original-failures.json.
"""

from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
SOURCE = "docs/evidence/followup08/snapshot.json"
ORIGINAL_SHA256 = "ca7891bcac698756fcd35f6444989b24f5e9a7365a783530aef3b669f941aa9f"


def fields(reported):
    """Preserve an absent residual summary; input positions refer to the model request."""
    if reported is None:
        return None
    indices, other = [], []
    for name, count in reported.items():
        match = re.fullmatch(r"input\[([0-9]+)\]", name)
        if count != 1 or not (match or name == "tool_results"):
            raise ValueError("unrecognized original signature field")
        if match:
            indices.append(int(match[1]))
        else:
            other.append(name)
    return {"input_indices": sorted(indices), "other_fields": sorted(other)}


def agent_counts(agent):
    relay = agent["relay"]
    valid = agent["ok"]
    accepted = agent["grade"] == "accepted"
    if (type(valid) is not bool or agent["grade"] not in ("accepted", "not_verified")
            or agent["grade_ok"] is not accepted or agent["grading_tests_rerun"]
            or agent["grade_method"] != "exact_patch_prior_official_grades"
            or relay["journal_status"] != "complete"):
        raise ValueError("inconsistent original grade or journal")
    return {"agent_runs": 1, "validated_agent_runs": int(valid), "failed_agent_runs": int(not valid),
            "grade_accepted": int(accepted), "failed_runs_with_accepted_grade": int(not valid and accepted),
            "complete_journals": 1, "served_exchanges": relay["exchange_count"],
            "divergences": relay["divergence_count"], "outbound_posts": relay["outbound_post_attempts"]}


def failed_agent(agent):
    relay = agent["relay"]
    diagnostics = relay["categories"]
    if (agent["reason"] != "offline_relay_failed" or relay["divergence_count"] != 1
            or diagnostics["reason"] != {"request_signature_mismatch": 1}):
        raise ValueError("unexpected original failure")
    return {"instance_id": agent["instance_id"], "grade": agent["grade"],
            "failure": "request_signature_mismatch", "served_exchanges": relay["exchange_count"],
            "native_requests": agent["model_requests"], "completed_native_actions": agent["tool_calls"],
            "signature_fields": fields(diagnostics["signature_mismatch_fields"]),
            "residual_fields": fields(diagnostics.get("residual_signature_mismatch_fields"))}


def inventory(raw):
    digest = hashlib.sha256(raw).hexdigest()
    if digest != ORIGINAL_SHA256:
        raise ValueError("input does not match the original tracked comparison snapshot")
    snapshot = json.loads(raw)
    totals = Counter()
    by_task, by_policy = defaultdict(Counter), defaultdict(Counter)
    failed_trials = []
    failed_journals = Counter()
    for trial in snapshot["trials"]:
        policy = trial["policy"]
        if (policy not in ("B1", "B2", "B3") or trial["attempt"] != 1
                or trial["ok"] != all(a["ok"] for a in trial["agents"])):
            raise ValueError("unexpected original comparison trial")
        trial_counts = {"trials": 1, "validated_trials": int(trial["ok"]),
                        "failed_trials": int(not trial["ok"])}
        totals.update(trial_counts)
        by_policy[policy].update(trial_counts)
        failures = []
        for agent in trial["agents"]:
            counts = agent_counts(agent)
            totals.update(counts)
            by_policy[policy].update(counts)
            by_task[agent["instance_id"]].update(counts)
            if not agent["ok"]:
                failures.append(failed_agent(agent))
                failed_journals.update({k: counts[k] for k in ("complete_journals", "served_exchanges",
                                                               "divergences", "outbound_posts")})
        if failures:
            failed_trials.append({"trial_id": trial["trial_id"], "policy": policy,
                                  "composition": trial["composition"], "contention": trial["contention"],
                                  "repetition": trial["repetition"], "failed_agents": failures})
    return {
        "source": {"path": SOURCE, "sha256": digest},
        "scope": "All scheduled original comparison trials. Calibration and prior attempts are excluded.",
        "definitions": {
            "grade": "Exact patch equality to previously accepted official benchmark grades. Tests were not rerun. not_verified means this equality was not established.",
            "input_indices": "Zero-based positions in the request input. A null residual_fields means the journal did not publish a separate residual summary.",
            "served_exchanges": "Local replay exchanges served before completion or divergence. Outbound posts are counted directly from complete relay journals.",
            "limits": "The snapshot gives mismatch fields and grade outcomes. It contains no native command or output digests from which to identify a mismatched action or prove a cause."
        },
        "totals": dict(totals),
        "failed_agent_journals": dict(failed_journals),
        "by_policy": {policy: dict(by_policy[policy]) for policy in sorted(by_policy)},
        "by_task": {task: dict(by_task[task]) for task in sorted(by_task)},
        "failed_trials": failed_trials,
    }


if __name__ == "__main__":
    print(json.dumps(inventory((ROOT / SOURCE).read_bytes()), indent=2))
