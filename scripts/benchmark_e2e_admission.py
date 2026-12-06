"""Select balanced replay rosters from the two complementary B1 admission sessions."""


CATEGORIES = (("tool_only", "tool_intensive"), ("transition_only", "transition_intensive"))


def complement(design):
    """Return the five frozen trajectories omitted from the original mixed roster."""
    groups = design["compositions"]
    tools, transitions = groups["tool_only"], groups["transition_only"]
    if (len(tools) != 5 or len(transitions) != 5 or len(set(tools + transitions)) != 10 or
            groups["mixed"] != [tools[0], transitions[1], tools[2], transitions[3], tools[4]]):
        raise ValueError("admission requires the original ten-trajectory design")
    return [transitions[0], tools[1], transitions[2], tools[3], transitions[4]]


def _baseline_agents(receipt, roster, setting, composition):
    arm, observer = receipt["policy_evidence"], receipt["observer"]
    if (receipt.get("policy") != "B1" or receipt.get("composition") != composition or
            receipt.get("setting") != "natural_two" or receipt.get("workers") != 0 or
            receipt.get("workload_cpus") != setting["workload_cpus"] or
            receipt.get("infrastructure_error") or arm.get("policy") != "B1" or
            arm.get("design_hooks_enabled") is not False or arm.get("cleanup_ok") is not True or
            observer.get("ok") is not True or observer.get("policy") != "B1" or
            observer.get("enrollment", {}).get("ok") is not True or
            observer.get("scheduler", {}).get("ok") is not True):
        raise ValueError("admission requires clean B1 execution and verified enrollment")
    states = [arm.get(stage, {}) for stage in ("before", "active", "after")]
    if (any(s.get("state") != "disabled" for s in states) or states[0].get("enable_seq") is None
            or any(s.get("enable_seq") != states[0]["enable_seq"] for s in states)):
        raise ValueError("scheduler changed during admission")
    clean = receipt.get("cleanup", {})
    if set(clean) != set(roster) or not all(value is True for value in clean.values()):
        raise ValueError("admission workspace cleanup incomplete")
    rows = {a["instance_id"]: a for a in receipt["agents"]}
    if len(receipt["agents"]) != len(roster) or set(rows) != set(roster):
        raise ValueError("admission receipt differs from its assigned trajectories")
    if type(receipt.get("ok")) is not bool or receipt["ok"] != all(a.get("ok") is True for a in rows.values()):
        raise ValueError("inconsistent admission session outcome")
    return rows


def reduced_rosters(design, mixed_receipt, complement_receipt):
    """Return per-trajectory eligibility and the largest balanced rank prefixes.

    The coordinator supplies the latest mixed calibration and the complementary
    admission replay. No latency, CPU time or scheduler comparison enters selection.
    """
    groups = design["compositions"]
    missing = complement(design)
    setting = design["settings"][0]
    if setting["name"] != "natural_two" or setting["workers"] != 0:
        raise ValueError("admission baseline differs from the design")
    mixed = _baseline_agents(mixed_receipt, groups["mixed"], setting, "mixed")
    rest = _baseline_agents(complement_receipt, missing, setting, "complement")
    qualified = {}
    candidates = []
    for group, category in CATEGORIES:
        frozen = design["pool"][category]
        if [r["instance_id"] for r in frozen] != groups[group]:
            raise ValueError("category order differs from the frozen trajectory inventory")
        qualified[group] = []
        for rank, recording in enumerate(frozen, 1):
            instance = recording["instance_id"]
            agent = mixed[instance] if instance in mixed else rest[instance]
            outbound = agent.get("relay", {}).get("outbound_post_attempts")
            if outbound is not None and (type(outbound) is not int or outbound != 0):
                raise ValueError("unexpected external request during offline admission")
            start, end = agent.get("started_ns"), agent.get("finished_ns")
            checks = {"replay_ok": agent.get("replay_ok") is True,
                      "grade_ok": agent.get("grade_ok") is True and agent.get("grade") == "accepted",
                      "interval_ok": type(start) is int and type(end) is int and 0 < start < end,
                      "agent_ok": agent.get("ok") is True,
                      "offline_ok": type(agent.get("replay_outbound_requests")) is int and
                                    agent["replay_outbound_requests"] == outbound == 0,
                      "tape_ok": agent.get("recording_sha256") == recording["recording_sha256"]}
            failed = next((key for key, value in checks.items() if not value), None)
            if failed is None:
                qualified[group].append(instance)
            candidates.append({"instance_id": instance, "category": category, "rank": rank,
                               "source": "mixed" if instance in mixed else "complement",
                               **checks, "qualified": failed is None, "selected": False,
                               "reason": failed.removesuffix("_ok") + "_unverified" if failed else None})
    n = min(len(values) for values in qualified.values())
    success = n >= 2
    rosters = None
    if success:
        rosters = {key: ranked[:n] for key, ranked in qualified.items()}
        rosters["mixed"] = [rosters["tool_only" if rank % 2 == 0 else "transition_only"][rank]
                            for rank in range(n)]
    for row in candidates:
        if row["qualified"]:
            group = "tool_only" if row["category"] == "tool_intensive" else "transition_only"
            row["selected"] = success and row["instance_id"] in rosters[group]
            row["reason"] = ("selected" if row["selected"] else
                             "outside_balanced_prefix" if success else "insufficient_per_category")
    result = {"ok": success, "concurrency": n, "candidates": candidates, "compositions": rosters}
    if not success:
        result["reason"] = "insufficient_qualified_per_category"
    return result
