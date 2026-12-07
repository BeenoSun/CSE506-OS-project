"""Run the shared-two-core EEVDF qualification, calibration and frozen policy comparisons."""
import re
import time

from benchmark_e2e_admission import complement
from benchmark_e2e_design import compositions
from benchmark_e2e_shared_design import shared_decision, shared_settings, select_shared


def open_protocol(previous, fresh):
    if previous.get("freeze") or previous.get("trials"):
        raise ValueError("cannot change contention design after policy comparison begins")
    fresh["design"]["settings"] = shared_settings(fresh["host"]["workload_cpus"])
    fresh["shared_core"] = {"previous": previous, "qualification": [], "controls": []}
    return fresh


def pressure_observations(snapshot, method):
    native = method == "native_window"
    if not native and method != "load_control":
        raise ValueError("unknown pressure measurement")
    receipts = snapshot["characterization"] if native else snapshot["shared_core"]["controls"]
    observations = []
    for r in receipts:
        metric = r.get("calibration_window", {}) if native else r
        observations.append({"setting": r["setting"], "policy": r["policy"], "method": method,
                             "assigned_ids": r["assigned_ids"], "workload_cpus": r["workload_cpus"],
                             "workers": r["workers"], "worker_profile": r.get("worker_profile"),
                             "eligible": metric.get("eligible" if native else "ok") is True,
                             "pressure": metric.get("pressure")})
    return observations


def execute_shared(s, save, run_trial, freeze_witnesses, load_control):
    p, design = s["shared_core"], s["design"]
    settings = design["settings"]
    original = dict(design, compositions=compositions())
    if s["active"]:
        s["prior_attempts"].append(dict(s["active"], ok=False, reason="interrupted"))
        s["active"] = None
        save(s)
    if (s["state"] in ("measurement_failed", "measuring") and s["trials"]
            and s["trials"][-1].get("infrastructure_error")):
        s["prior_attempts"].append(s["trials"].pop())
        s["state"] = "resuming"
        save(s)

    def measure(desc, ids, setting, destination, *, control=False):
        name = desc["trial_id"]
        attempt = 1 + sum(r["trial_id"] == name for r in s["prior_attempts"])
        active = dict(desc, attempt=attempt, assigned_ids=list(ids), setting=setting["name"],
                      workload_cpus=setting["workload_cpus"], workers=setting["workers"],
                      worker_profile=setting.get("worker_profile"))
        s["active"] = active
        save(s)
        result = load_control(setting) if control else run_trial(active, ids, setting)
        if type(result.get("ok")) is not bool or any(k in result and result[k] != v for k,v in active.items()):
            raise ValueError("receipt differs from the assigned shared-core design")
        result = {**result, **active}
        destination.append(result)
        if destination is s["trials"] and result.get("infrastructure_error"):
            s["state"] = "measurement_failed"
        s["active"] = None
        save(s)
        return result

    def needs_repair(receipt):
        if not receipt.get("infrastructure_error"):
            return False
        from benchmark_e2e_shared_design import terminal_qualification_failure
        return not terminal_qualification_failure(receipt)

    def qualification(label, ids):
        tag = "qualify-patches-" + re.sub("[^A-Za-z0-9-]", "-", label)
        previous = next((r for r in p["qualification"] if r["trial_id"] == tag), None)
        if previous and needs_repair(previous):
            p["qualification"].remove(previous)
            s["prior_attempts"].append(previous)
            save(s)
        elif previous:
            return previous
        desc = {"trial_id": tag, "policy": "B1", "composition": label}
        return measure(desc, ids, settings[0], p["qualification"])

    if "decision" not in p:
        s["state"] = "qualifying"
        for label, ids in (("mixed", original["compositions"]["mixed"]), ("complement", complement(original))):
            if needs_repair(qualification(label, ids)):
                s["state"] = "qualification_failed"
                save(s)
                return
        decision = shared_decision(original, p["qualification"])
        for instance in decision["retry_ids"]:
            if needs_repair(qualification("single-" + instance, [instance])):
                s["state"] = "qualification_failed"
                save(s)
                return
        decision = shared_decision(original, p["qualification"])
        p["decision"] = decision
        if decision["ok"]:
            design["compositions"] = decision["compositions"]
        save(s)
    if not p["decision"]["ok"]:
        s["state"] = "insufficient_validated_workloads"
        save(s)
        return
    if "patch_witnesses" not in p:
        p["patch_witnesses"] = freeze_witnesses(p["qualification"])
        save(s)

    if not s["freeze"]:
        s["state"] = "characterizing"
        for method in ("native_window", "load_control"):
            observations = pressure_observations(s, method)
            chosen = select_shared(settings, observations)
            for setting in settings:
                if chosen:
                    break
                if any(r["setting"] == setting["name"] for r in observations):
                    continue
                native = method == "native_window"
                ids = design["compositions"]["mixed"] if native else []
                desc = {"trial_id": ("cal-shared-" if native else "shared-control-") + setting["name"],
                        "composition": "mixed" if native else "workers_only", "policy": "B1"}
                measure(desc, ids, setting, s["characterization"] if native else p["controls"], control=not native)
                observations = pressure_observations(s, method)
                chosen = select_shared(settings, observations)
            if chosen:
                p["pressure_method"] = method
                s["freeze"] = chosen
                s["freeze_monotonic_ns"] = time.monotonic_ns()
                s["freeze_unix_ns"] = time.time_ns()
                save(s)
                break
    if not s["freeze"]:
        s["state"] = "no_distinct_contention_levels"
        save(s)
        return

    s["state"] = "measuring"
    done = {r["trial_id"] for r in s["trials"]}
    for desc in design["order"]:
        if desc["trial_id"] in done:
            continue
        result = measure(desc, design["compositions"][desc["composition"]], s["freeze"][desc["contention"]],
                         s["trials"])
        if result.get("infrastructure_error"):
            s["state"] = "measurement_failed"
            save(s)
            return
    s["state"] = "completed" if all(r["ok"] for r in s["trials"]) else "completed_with_failures"
    save(s)
