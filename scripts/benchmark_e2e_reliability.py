"""A prospective offline replay protocol with the workload, load and order of the original matrix."""
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import re


SCRIPTS = Path(__file__).resolve().parent
ORIGINAL = SCRIPTS.parent / "docs/evidence/followup08/snapshot.json"
SOURCE_SHA256 = "ca7891bcac698756fcd35f6444989b24f5e9a7365a783530aef3b669f941aa9f"
PRIORITIES = ("pytest-dev__pytest-9359", "matplotlib__matplotlib-23987")
VALIDATION = {"trial_id": "validate-mixed-high", "policy": "B1", "composition": "mixed", "contention": "high"}
MAX_VALIDATION = 2
HASH = re.compile(r"[0-9a-f]{64}")
FIXED = ("schema", "host", "design", "characterization", "freeze", "shared_core", "freeze_monotonic_ns", "freeze_unix_ns")


def load_original(path=ORIGINAL):
    raw = Path(path).read_bytes()
    if sha256(raw).hexdigest() != SOURCE_SHA256:
        raise ValueError("original Follow-up 08 evidence digest differs")
    return json.loads(raw)


def protocol_digest():
    """Fingerprint runtime sources independently of offline reports, diagnostics and plots."""
    digest = sha256()
    for path in sorted(SCRIPTS.glob("*.py")):
        if (not path.name.startswith(("report_", "plot_", "diagnose_", "analyze_"))
                and path.name != "benchmark_e2e_failure_inventory.py"):
            digest.update(path.name.encode() + b"\0" + sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def new_campaign(original, *, protocol_sha256):
    saved = (json.dumps(original, indent=2, allow_nan=False) + "\n").encode()
    if sha256(saved).hexdigest() != SOURCE_SHA256 or not HASH.fullmatch(protocol_sha256):
        raise ValueError("invalid original campaign or corrected protocol digest")
    state = {k: deepcopy(original[k]) for k in FIXED}
    return dict(state, state="planned", active=None, prior_attempts=[], trials=[],
                reliability={"version": 2, "source_sha256": SOURCE_SHA256,
                             "protocol_sha256": protocol_sha256, "validation": []})


def session_name(trial_id, attempt):
    if type(attempt) is not int or attempt < 1:
        raise ValueError("invalid corrected session attempt")
    return "v2-" + re.sub(r"[^a-zA-Z0-9-]", "-", trial_id) + f"-a{attempt}"


def assignment(state, descriptor, attempt):
    setting = state["freeze"][descriptor["contention"]]
    return {**descriptor, "attempt": attempt, "assigned_ids": list(state["design"]["compositions"][descriptor["composition"]]),
            "setting": setting["name"], "workload_cpus": setting["workload_cpus"], "workers": setting["workers"],
            "worker_profile": setting.get("worker_profile"), "protocol_sha256": state["reliability"]["protocol_sha256"],
            "session_id": session_name(descriptor["trial_id"], attempt)}


def priority_validated(state, row):
    """Require genuine simultaneous local runs and accepted, completely replayed priority workloads."""
    if row.get("infrastructure_error"):
        return False
    assigned = state["design"]["compositions"]["mixed"]
    cpus = state["freeze"]["high"]["workload_cpus"]
    stamps = {r["instance_id"]: r["recording_sha256"] for group in state["design"]["pool"].values() for r in group}
    agents = row.get("agents", [])
    by_id = {a["instance_id"]: a for a in agents}
    arm, monitor = row.get("policy_evidence", {}), row.get("observer", {})
    disabled = [arm.get(stage, {}) for stage in ("before", "active", "after")]
    if (len(agents) != len(assigned) or set(by_id) != set(assigned) or set(PRIORITIES) - set(assigned)
            or row.get("ok") is not all(a.get("ok") is True for a in agents)
            or arm.get("policy") != "B1" or arm.get("cleanup_ok") is not True
            or arm.get("design_hooks_enabled") is not False or disabled[0].get("enable_seq") is None
            or any(s.get("state") != "disabled" or s.get("enable_seq") != disabled[0]["enable_seq"] for s in disabled)
            or row.get("cleanup") != dict.fromkeys(assigned, True)
            or monitor.get("policy") != "B1" or monitor.get("ok") is not True or monitor.get("observer_errors") != []
            or any(monitor.get(field, {}).get("ok") is not True for field in ("scheduler", "enrollment", "monitor_enrollment"))):
        return False
    for a in agents:
        relay = a.get("relay", {})
        if (type(a.get("started_ns")) is not int or type(a.get("finished_ns")) is not int
                or not 0 < a["started_ns"] < a["finished_ns"] or a.get("affinity") != cpus
                or type(a.get("policy")) is not int or a["policy"] != 0
                or relay.get("journal_status") != "complete" or type(relay.get("outbound_post_attempts")) is not int
                or relay["outbound_post_attempts"] != 0):
            return False
    if max(a["started_ns"] for a in agents) >= min(a["finished_ns"] for a in agents):
        return False
    for instance in PRIORITIES:
        a = by_id[instance]
        references = [agent for receipt in state["shared_core"]["qualification"] for agent in receipt["agents"]
                      if agent["instance_id"] == instance and agent.get("ok") is True]
        if (any(a.get(k) is not True for k in ("ok", "replay_ok", "grade_ok", "matching_patch"))
                or a.get("grade") != "accepted" or type(a.get("returncode")) is not int or a["returncode"] != 0
                or type(a.get("replay_outbound_requests")) is not int or a["replay_outbound_requests"] != 0
                or a.get("recording_sha256") != stamps[instance] or type(a.get("tool_calls")) is not int
                or a["tool_calls"] < 1 or a["relay"].get("divergence_count") != 0 or not references
                or any(a.get(k) != ref[k] for ref in references for k in
                       ("patch_sha256", "prior_official_run_ids", "model_requests", "tool_calls"))):
            return False
    return True


def validate_snapshot(state, original, protocol_sha256):
    """Check immutable placement, protocol identity and the contiguous matrix prefix for archival readers."""
    rel = state["reliability"]
    if (any(state.get(k) != original[k] for k in FIXED) or type(rel.get("version")) is not int or rel["version"] != 2
            or rel.get("source_sha256") != SOURCE_SHA256 or not HASH.fullmatch(protocol_sha256)
            or rel.get("protocol_sha256") != protocol_sha256):
        raise ValueError("corrected campaign differs from its original design or protocol")
    order = state["design"]["order"]
    descriptors = {r["trial_id"]: r for r in [VALIDATION, *order]}
    counts = Counter()
    def check(row):
        key = row.get("trial_id")
        if key not in descriptors:
            raise ValueError("unrecognized corrected session")
        counts[key] += 1
        expected = assignment(state, descriptors[key], counts[key])
        if any(k not in row or row[k] != v for k, v in expected.items()):
            raise ValueError("corrected receipt differs from its scheduled attempt")
    # A validation can fail, be interrupted or hit an infrastructure error before a later clean pass.
    validation, trials, previous = rel["validation"], state["trials"], state["prior_attempts"]
    if (len(validation) > MAX_VALIDATION or [r["trial_id"] for r in trials] != [r["trial_id"] for r in order[:len(trials)]]
            or any(row.get("ok") is not False or not (row.get("infrastructure_error") is True or
                   row.get("reason") == "interrupted") for row in previous)):
        raise ValueError("corrected validation or measurement history is inconsistent")
    native = [*validation, *trials, *(r for r in previous if r.get("infrastructure_error"))]
    if any(r.get("reliability_v2") is not True or type(r.get("ok")) is not bool for r in native):
        raise ValueError("corrected native replay protocol receipt missing")
    occurrences = [*previous, *validation, *trials]
    if state["active"] is not None:
        occurrences.append(state["active"])
    for row in sorted(occurrences, key=lambda r: (r["trial_id"], r["attempt"])):
        check(row)
    for i, row in enumerate(validation):
        if (row["trial_id"] != VALIDATION["trial_id"] or row.get("infrastructure_error")
                or row.get("priority_validated") is not priority_validated(state, row)
                or i > 0 and (validation[i-1]["priority_validated"] or row["attempt"] <= validation[i-1]["attempt"])):
            raise ValueError("concurrent validation differs from the native receipts")
    admitted = bool(validation and validation[-1]["priority_validated"])
    if (trials or any(r["trial_id"] != VALIDATION["trial_id"] for r in previous)) and not admitted:
        raise ValueError("corrected comparison lacks concurrent validation of the priority workloads")
    if any(row.get("infrastructure_error") for row in trials):
        raise ValueError("infrastructure failure mislabeled as a finished comparison")
    if state["active"] is not None:
        next_id = (order[len(trials)]["trial_id"] if admitted and len(trials) < len(order)
                   else VALIDATION["trial_id"] if not admitted and len(validation) < MAX_VALIDATION else None)
        if state["active"]["trial_id"] != next_id:
            raise ValueError("active corrected session differs from next scheduled trial")
    if state["state"] in ("completed", "completed_with_failures"):
        expected = "completed" if all(r["ok"] for r in trials) else "completed_with_failures"
        if not admitted or len(trials) != len(order) or state["active"] is not None or state["state"] != expected:
            raise ValueError("incomplete corrected campaign marked completed")


def execute_reliability(state, save, run_trial):
    """Checkpoint each attempt and retain genuine workload failures in their original matrix cells."""
    validation = state["reliability"]["validation"]
    if state["active"] is not None:
        state["prior_attempts"].append(dict(state["active"], ok=False, reason="interrupted"))
        state["active"] = None
        save(state)

    def measure(desc, destination):
        name = desc["trial_id"]
        history = [*state["prior_attempts"], *destination]
        intent = assignment(state, desc, 1 + sum(r["trial_id"] == name for r in history))
        state["active"] = intent
        save(state)
        result = run_trial(intent, intent["assigned_ids"], state["freeze"][desc["contention"]])
        if (result.get("reliability_v2") is not True or type(result.get("ok")) is not bool
                or any(k in result and result[k] != v for k, v in intent.items())
                or result.get("infrastructure_error") and result["ok"]):
            raise ValueError("native receipt contradicts its corrected assignment")
        row = {**result, **intent}
        state["active"] = None
        if row.get("infrastructure_error"):
            state["prior_attempts"].append(row)
            state["state"] = "validation_infrastructure_failed" if destination is validation else "measurement_failed"
        else:
            if destination is validation:
                row["priority_validated"] = priority_validated(state, row)
            destination.append(row)
        save(state)
        return row

    while not validation or not validation[-1]["priority_validated"]:
        if len(validation) == MAX_VALIDATION:
            state["state"] = "validation_failed"
            save(state)
            return
        state["state"] = "validating"
        if measure(VALIDATION, validation).get("infrastructure_error"):
            return
    state["state"] = "measuring"
    trials = state["trials"]
    for desc in state["design"]["order"][len(trials):]:
        if measure(desc, trials).get("infrastructure_error"):
            return
    state["state"] = "completed" if all(r["ok"] for r in trials) else "completed_with_failures"
    save(state)


def new_diagnostic(original):
    """Separate bounded observation of the original matcher, with no policy comparison state."""
    if sha256((json.dumps(original, indent=2, allow_nan=False) + "\n").encode()).hexdigest() != SOURCE_SHA256:
        raise ValueError("original diagnostic source differs")
    return {"schema": 1, "scope": "original_matcher_diagnostic", "source_sha256": SOURCE_SHA256,
            "setting": deepcopy(original["freeze"]["high"]), "assigned_ids": list(original["design"]["compositions"]["mixed"]),
            "state": "planned", "active": None, "attempts": []}


def _diagnostic_intent(state, number):
    return {"trial_id": "diagnose-mixed-high", "attempt": number, "session_id": session_name("diagnose-mixed-high", number),
            "composition": "mixed", "contention": "high", "policy": "B1", "assigned_ids": list(state["assigned_ids"]),
            "setting": state["setting"]["name"], "workload_cpus": state["setting"]["workload_cpus"],
            "workers": state["setting"]["workers"], "worker_profile": state["setting"]["worker_profile"]}


def validate_diagnostic(state, original):
    expected = new_diagnostic(original)
    if any(state.get(k) != expected[k] for k in ("schema", "scope", "source_sha256", "setting", "assigned_ids")):
        raise ValueError("diagnostic differs from the pinned original workload or placement")
    attempts = state["attempts"]
    if len(attempts) > 2:
        raise ValueError("diagnostic attempts differ from the bounded design")
    witnessed = False
    for n, row in enumerate(attempts, 1):
        intent = _diagnostic_intent(state, n)
        stopped = row.get("interrupted") is True
        fields = {"ok", "matplotlib_exchange6_original_verified", "interrupted" if stopped else "infrastructure_error"}
        if (witnessed or set(row) != intent.keys() | fields or any(row[k] != v for k, v in intent.items())
                or any(type(row[k]) is not bool for k in fields)
                or stopped and (row["ok"] or row["matplotlib_exchange6_original_verified"])):
            raise ValueError("invalid archived diagnostic receipt")
        witnessed = row["matplotlib_exchange6_original_verified"]
    if state["active"] is not None and (witnessed or len(attempts) >= 2 or
            state["active"] != _diagnostic_intent(state, len(attempts) + 1)):
        raise ValueError("invalid diagnostic intent")
    if ((state["state"] == "original_verified" and not witnessed) or
            (state["state"] == "attempt_limit_reached" and (witnessed or len(attempts) != 2))):
        raise ValueError("diagnostic terminal state differs from its evidence")


def execute_diagnostic(state, save, run_trial):
    """Spend at most two native starts, counting an interrupted start against the limit."""
    validate_diagnostic(state, load_original())
    attempts = state["attempts"]
    if state["active"] is not None:
        attempts.append(dict(state["active"], ok=False, interrupted=True, matplotlib_exchange6_original_verified=False))
        state["active"] = None
        save(state)
    while len(attempts) < 2 and not any(r["matplotlib_exchange6_original_verified"] for r in attempts):
        intent = _diagnostic_intent(state, len(attempts) + 1)
        state["state"], state["active"] = "diagnosing", intent
        save(state)
        result = run_trial(intent, list(intent["assigned_ids"]), state["setting"])
        if (result.get("diagnose_reliability") is not True or result.get("reliability_v2")
                or type(result.get("matplotlib_exchange6_original_verified")) is not bool
                or type(result.get("ok")) is not bool):
            raise ValueError("native diagnostic verification receipt absent")
        summary = dict(intent, ok=result["ok"], infrastructure_error=result.get("infrastructure_error") is True,
                       matplotlib_exchange6_original_verified=result["matplotlib_exchange6_original_verified"])
        attempts.append(summary)
        state["active"] = None
        if summary["matplotlib_exchange6_original_verified"]:
            state["state"] = "original_verified"
        elif len(attempts) == 2:
            state["state"] = "attempt_limit_reached"
        elif summary["infrastructure_error"]:
            state["state"] = "diagnostic_infrastructure_failed"
        save(state)
        if state["state"] == "diagnostic_infrastructure_failed":
            return
    state["state"] = "original_verified" if any(r["matplotlib_exchange6_original_verified"] for r in attempts) else "attempt_limit_reached"
    save(state)
