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
            receipt.get("setting") != setting["name"] or receipt.get("workers") != setting["workers"] or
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
    candidates = []
    for group, category in CATEGORIES:
        frozen = design["pool"][category]
        if [r["instance_id"] for r in frozen] != groups[group]:
            raise ValueError("category order differs from the frozen trajectory inventory")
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
            candidates.append({"instance_id": instance, "category": category, "rank": rank,
                               "source": "mixed" if instance in mixed else "complement",
                               **checks, "qualified": failed is None, "selected": False,
                               "reason": failed.removesuffix("_ok") + "_unverified" if failed else None})
    return _balance(candidates)


def _balance(candidates):
    qualified = {group: [row["instance_id"] for row in candidates
                         if row["category"] == category and row["qualified"]]
                 for group, category in CATEGORIES}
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


def revise_rosters(design, previous_decision, failed_receipt):
    """Reapply the frozen category ranks after a verified, offline calibration failure."""
    if previous_decision.get("ok") is not True or failed_receipt.get("ok") is not False:
        raise ValueError("revision requires a previously admitted roster and a failed calibration")
    setting = next((s for s in design["settings"][1:] if s["name"] == failed_receipt.get("setting")), None)
    if setting is None or failed_receipt.get("trial_id") != "cal-" + setting["name"]:
        raise ValueError("expected a subsequent scheduled contention calibration")
    prior = previous_decision["candidates"]
    candidates = [dict(row) for row in prior]
    rank_order = [(r["instance_id"], category, rank) for _, category in CATEGORIES
                  for rank, r in enumerate(design["pool"][category], 1)]
    if ([(r["instance_id"], r["category"], r["rank"]) for r in prior] != rank_order or
            _balance(candidates)["compositions"] != previous_decision["compositions"]):
        raise ValueError("prior admission disagrees with the frozen ranks or qualified prefixes")
    rows = _baseline_agents(failed_receipt, previous_decision["compositions"]["mixed"], setting, "mixed")
    tapes = {r["instance_id"]: r["recording_sha256"] for group in design["pool"].values() for r in group}
    excluded = []
    for row in candidates:
        instance = row["instance_id"]
        if instance not in rows:
            continue
        agent = rows[instance]
        relay = agent.get("relay", {})
        start, end = agent.get("started_ns"), agent.get("finished_ns")
        if (relay.get("journal_status") != "complete" or type(relay.get("outbound_post_attempts")) is not int or
                relay["outbound_post_attempts"] != 0 or type(start) is not int or type(end) is not int
                or not 0 < start < end):
            raise ValueError("incomplete calibration interval or offline transport evidence")
        if agent["ok"] is True:
            if (agent.get("replay_ok") is not True or agent.get("grade_ok") is not True or
                    agent.get("grade") != "accepted" or agent.get("recording_sha256") != tapes[instance] or
                    agent.get("replay_outbound_requests") != 0):
                raise ValueError("inconsistent successful calibration agent")
            continue
        failure = agent.get("reason")
        reasons = relay.get("categories", {}).get("reason", {})
        if (failure == "offline_relay_failed" and agent.get("replay_ok") is False and
                type(relay.get("divergence_count")) is int and relay["divergence_count"] > 0 and
                bool(reasons) and set(reasons) <= {"request_signature_mismatch", "unexpected_extra_request"}):
            reason = "calibration_replay_diverged"
        elif failure == "replay_patch_mismatch" and agent.get("grade") == "not_verified" and agent.get("grade_ok") is False:
            reason = "calibration_patch_mismatch"
        else:
            raise ValueError("failed calibration does not establish a trajectory divergence")
        excluded.append(instance)
        row.update(admission_qualified=True, qualified=False, selected=False, reason=reason,
                   calibration_setting=setting["name"], calibration_replay_ok=agent.get("replay_ok") is True,
                   calibration_grade_ok=agent.get("grade_ok") is True)
    if not excluded:
        raise ValueError("failed calibration identifies no divergent trajectory")
    result = _balance(candidates)
    return dict(result, excluded_now=excluded, revision_setting=setting["name"])


def verified_decision(snapshot):
    """Reconstruct the original qualification and every revision from saved B1 receipts."""
    current = snapshot["design"]
    design = dict(current, compositions=current.get("original_compositions", current["compositions"]))
    admission, attempts = snapshot["admission"], snapshot["prior_attempts"]
    original_ids = set(design["compositions"]["mixed"])
    originals = [(index, row) for index, row in enumerate(attempts)
                 if row.get("trial_id") == "cal-natural_two" and row.get("ok") is False
                 and not row.get("infrastructure_error") and any(a.get("ok") is False for a in row.get("agents", []))
                 and {a.get("instance_id") for a in row.get("agents", [])} == original_ids]
    ordinals = [row.get("attempt") for _, row in originals]
    if (len(ordinals) < 2 or any(type(k) is not int or k < 1 for k in ordinals)
            or ordinals != sorted(set(ordinals))):
        raise ValueError("admission requires two ordered, failed original calibration attempts")
    index, failed = originals[-1]
    decision = reduced_rosters(design, failed, admission["complement"])
    if decision != admission["decision"]:
        raise ValueError("initial decision differs from baseline qualification receipts")
    for revision in admission.get("revisions", []):
        matches = [(i, row) for i, row in enumerate(attempts)
                   if row.get("trial_id") == revision["trial_id"] and row.get("attempt") == revision["attempt"]]
        if (type(revision.get("attempt")) is not int or revision["attempt"] < 1 or len(matches) != 1
                or matches[0][0] <= index):
            raise ValueError("missing, duplicated or unordered calibration revision reference")
        index, failed = matches[0]
        decision = revise_rosters(design, decision, failed)
        if decision != revision["decision"]:
            raise ValueError("revised decision differs from the archived calibration receipt")
    if decision["ok"]:
        if current["compositions"] != decision["compositions"]:
            raise ValueError("active workload roster differs from baseline qualification")
    elif snapshot.get("freeze") or snapshot.get("trials"):
        raise ValueError("policy comparison requires a successful roster admission")
    return decision
