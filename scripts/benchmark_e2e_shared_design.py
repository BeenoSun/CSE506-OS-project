"""Prospective two-core qualification, fixed worker loads and baseline selection."""
from benchmark_e2e_admission import CATEGORIES, _balance, _baseline_agents, complement
from benchmark_e2e_design import PRESSURE_THRESHOLD, _interval, _separation


def shared_settings(cpus):
    cpus = list(cpus)
    if len(cpus) != 2 or any(type(cpu) is not int or cpu < 0 for cpu in cpus) or cpus[0] == cpus[1]:
        raise ValueError("two distinct workload CPUs required")
    return [{"name": "shared_natural", "workload_cpus": cpus.copy(), "workers": 0}] + [
        {"name": f"shared_{busy}", "workload_cpus": cpus.copy(), "workers": 4,
         "worker_profile": {"period_ms": 40, "busy_ms": busy}} for busy in (10, 15, 20)]


def _qualification(agent, recording, cpus, source):
    relay = agent.get("relay", {})
    posts = relay.get("outbound_post_attempts")
    if posts is not None and (type(posts) is not int or posts != 0):
        raise ValueError("qualification used an external endpoint")
    checks = {"agent_ok": agent.get("ok") is True, "replay_ok": agent.get("replay_ok") is True,
              "grade_ok": agent.get("grade_ok") is True and agent.get("grade") == "accepted",
              "tape_ok": agent.get("recording_sha256") == recording["recording_sha256"],
              "interval_ok": _interval(agent), "enrollment_ok": type(agent.get("policy")) is int
                  and agent["policy"] == 0 and agent.get("affinity") == sorted(cpus),
              "offline_ok": relay.get("journal_status") == "complete" and posts == 0
                  and type(agent.get("replay_outbound_requests")) is int and agent["replay_outbound_requests"] == 0}
    failed = next((field for field, valid in checks.items() if not valid), None)
    return {**checks, "source": source, "qualified": failed is None,
            "reason": None if failed is None else failed.removesuffix("_ok") + "_unverified"}


def terminal_qualification_failure(receipt):
    """Recognize an offline singleton that ended before an external tool could be sampled.

    This is evidence of an unsuccessful attempt. It can never qualify a trajectory.
    """
    if not isinstance(receipt, dict):
        return False
    try:
        instance, = receipt["assigned_ids"]
        agent, = receipt["agents"]
        cpus = shared_settings(receipt["workload_cpus"])[0]["workload_cpus"]
        if (receipt["ok"] is not False or receipt.get("infrastructure_error") is not True or
                receipt.get("reason") != "enrollment_or_pressure_unverified" or receipt["policy"] != "B1" or
                receipt["setting"] != "shared_natural" or receipt["workers"] != 0 or
                receipt.get("worker_profile") is not None or set(receipt["cleanup"]) != {instance} or
                receipt["cleanup"][instance] is not True or agent["instance_id"] != instance or
                agent["ok"] is not False or agent["replay_ok"] is not False or not _interval(agent) or
                type(agent.get("returncode")) is not int):
            return False
        arm, observer = receipt["policy_evidence"], receipt["observer"]
        states = [arm[key] for key in ("before", "active", "after")]
        enrollment = observer["enrollment"]
        if (arm["policy"] != "B1" or arm["cleanup_ok"] is not True or arm["design_hooks_enabled"] is not False or
                states[0].get("enable_seq") is None or any(state["state"] != "disabled" or
                state.get("enable_seq") != states[0]["enable_seq"] for state in states) or
                observer["policy"] != "B1" or observer["scheduler"]["ok"] is not True or observer["observer_errors"] or
                observer["monitor_enrollment"]["ok"] is not True or enrollment["external_tool_observed"] is not False or
                observer["ok"] is not False or enrollment["ok"] is not False or type(agent.get("policy")) is not int or
                agent["policy"] != 0 or agent["affinity"] != sorted(cpus)):
            return False
        groups = enrollment["groups"]
        if (not any(group["kind"] == "agent" for group in groups) or
                any(role["invalid_checks"] != 0 for group in groups for role in group["roles"].values())):
            return False
        relay = agent["relay"]
        if (relay["journal_status"] != "complete" or type(relay.get("outbound_post_attempts")) is not int or
                relay["outbound_post_attempts"] != 0):
            return False
        if agent.get("reason") == "offline_relay_failed":
            reasons = set(relay["categories"]["reason"])
            return (type(relay.get("divergence_count")) is int and relay["divergence_count"] > 0
                    and bool(reasons) and reasons <= {"request_signature_mismatch", "unexpected_extra_request"})
        return (agent.get("reason") == "native_workflow_failed" and agent["returncode"] != 0
                and agent.get("native_reason") in {"native_model_request_failed", "native_no_tool_progress",
                                                   "native_exit", "timeout"})
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def shared_decision(design, qualification):
    """Evaluate two five-agent B1 sessions, optionally followed by individual second chances."""
    groups = design.get("original_compositions", design["compositions"])
    first, second = groups["mixed"], complement(dict(design, compositions=groups))
    if len(qualification) < 2:
        raise ValueError("both five-agent B1 qualification sessions are required")
    setting = shared_settings(design["settings"][0]["workload_cpus"])[0]
    pool, attempts = {}, {}
    for group, category in CATEGORIES:
        members = design["pool"][category]
        if [r["instance_id"] for r in members] != groups[group]:
            raise ValueError("qualification requires the ten original ranked recordings")
        pool.update({r["instance_id"]: r for r in members})
    for index, receipt in enumerate(qualification):
        slots = receipt.get("assigned_ids")
        if index < 2:
            expected, source = (first, "mixed") if index == 0 else (second, "complement")
            if slots != expected:
                raise ValueError("qualification group does not match its prospective assignment")
        else:
            if not isinstance(slots, list) or len(slots) != 1 or slots[0] not in attempts:
                raise ValueError("expected an individual second chance within the frozen ten")
            past = attempts[slots[0]]
            if len(past) != 1 or past[0]["qualified"]:
                raise ValueError("only one second chance is allowed for an unqualified trajectory")
            source = "single"
        if receipt.get("worker_profile") is not None:
            raise ValueError("qualification must have no background load")
        unobserved = index >= 2 and terminal_qualification_failure(receipt)
        if unobserved:
            if receipt["workload_cpus"] != setting["workload_cpus"]:
                raise ValueError("singleton failure observed on different workload CPUs")
            agents = {slots[0]: receipt["agents"][0]}
        else:
            agents = _baseline_agents(receipt, slots, setting, receipt["composition"])
        for instance in slots:
            measured = _qualification(agents[instance], pool[instance], setting["workload_cpus"], source)
            if unobserved:
                measured.update(enrollment_ok=False, qualified=False, reason="terminal_failure_before_tool")
            attempts.setdefault(instance, []).append(measured)
    rows = []
    for group, category in CATEGORIES:
        for rank, instance in enumerate(groups[group], 1):
            past = attempts[instance]
            rows.append({"instance_id": instance, "category": category, "rank": rank,
                         **past[-1], "selected": False, "attempts": past})
    decision = _balance(rows)
    decision["missing_ids"] = [r["instance_id"] for r in rows if not r["qualified"]]
    decision["retry_ids"] = [r["instance_id"] for r in rows if not r["qualified"] and len(r["attempts"]) == 1]
    return decision


def select_shared(settings, observations):
    """Prefer matched native EEVDF windows, then matched EEVDF worker-only controls."""
    if not settings or settings != shared_settings(settings[0]["workload_cpus"]):
        raise ValueError("shared settings differ from the prospective two-core design")
    by_name = {s["name"]: s for s in settings}
    methods = {"native_window": {}, "load_control": {}}
    for row in observations:
        method, name, slots = row["method"], row["setting"], row["assigned_ids"]
        if (method not in methods or name not in by_name or name in methods[method] or row.get("policy") != "B1"
                or type(row.get("eligible")) is not bool or not isinstance(slots, list)
                or any(not isinstance(i, str) or not i for i in slots) or len(set(slots)) != len(slots)
                or (method == "native_window") != bool(slots)):
            raise ValueError("invalid or duplicated two-core calibration observation")
        setting = by_name[name]
        if any(row.get(k) != setting.get(k) for k in ("workload_cpus", "workers", "worker_profile")):
            raise ValueError("calibration workload placement or worker profile differs")
        methods[method][name] = row
    for method, rows in methods.items():
        low = rows.get(settings[0]["name"])
        if not low or not low["eligible"]:
            continue
        for setting in settings[1:]:
            high = rows.get(setting["name"])
            if not high or not high["eligible"] or low["assigned_ids"] != high["assigned_ids"]:
                continue
            comparison = _separation(low["pressure"], high["pressure"])
            if comparison["distinguishable"]:
                return {"method": method, "low": dict(settings[0]), "high": dict(setting),
                        "comparison": comparison, "criteria": dict(PRESSURE_THRESHOLD)}
    return None
