"""Prospective heavy-load selection from full native EEVDF trials and fixed active windows."""
from math import isfinite

from benchmark_e2e_design import compositions
from benchmark_e2e_window import CLOCK_TOLERANCE_NS, DURATION_NS


THRESHOLDS = {"busy_fraction": 0.90, "mean_waiting_per_cpu": 1.0, "mean_runqueue_delay_ns": 1_000_000}


def candidate_settings(cpus):
    cpus = list(cpus)
    if (len(cpus) != 2 or any(type(cpu) is not int or cpu < 0 for cpu in cpus)
            or cpus != sorted(set(cpus))):
        raise ValueError("heavy contention requires two distinct workload CPUs in ascending order")
    return [{"name": f"heavy_continuous_{count}", "workload_cpus": list(cpus), "workers": count}
            for count in (4, 6)]


def _metrics(pressure, cpus):
    if (pressure["workload_cpus"] != cpus or pressure["counters_available"] is not True
            or pressure["host_wait_counter_advanced"] is not True or pressure["sample_count"] < 1
            or pressure["elapsed_ns"] != pressure["end_ns"] - pressure["start_ns"] or pressure["elapsed_ns"] <= 0):
        return None
    measures = {key: pressure[key] for key in THRESHOLDS}
    if (any(type(value) not in (float, int) or not isfinite(value) or value < 0 for value in measures.values())
            or measures["busy_fraction"] > 1):
        raise ValueError("invalid EEVDF pressure measurements")
    measures["sampled_runnable_per_cpu"] = pressure["sampled_runnable_per_cpu"]
    return measures


def _observe(row, setting, roster):
    cpus, count = setting["workload_cpus"], setting["workers"]
    if (row["setting"] != setting["name"] or row["workers"] != count or row["workload_cpus"] != cpus
            or row.get("worker_profile") is not None or row["policy"] != "B1" or row["composition"] != "mixed"
            or row["assigned_ids"] != roster or row.get("reliability_v2") is not True):
        raise ValueError("calibration differs from the prospective mixed EEVDF assignment")
    window = row.get("calibration_window", {})
    if row.get("infrastructure_error") or window.get("eligible") is not True:
        return None
    observer, arm = row["observer"], row["policy_evidence"]
    full, active = observer["pressure"], window["pressure"]
    if (row["pressure"] != full or arm["policy"] != "B1" or arm["design_hooks_enabled"] is not False
            or arm["cleanup_ok"] is not True or arm["before"] != arm["active"] or arm["active"] != arm["after"]
            or arm["before"]["state"] != "disabled" or arm["before"].get("enable_seq") is None
            or observer["policy"] != "B1" or observer["ok"] is not True or observer["observer_errors"]
            or any(observer[key]["ok"] is not True for key in ("scheduler", "enrollment", "monitor_enrollment"))
            or row["cleanup"] != dict.fromkeys(roster, True)):
        raise ValueError("EEVDF calibration enrollment, counters or teardown disagree")
    if (window["reason"] != "verified_calibration_window" or window["duration_ns"] != DURATION_NS
            or not DURATION_NS <= window["elapsed_ns"] <= DURATION_NS + CLOCK_TOLERANCE_NS
            or window["elapsed_ns"] != active["elapsed_ns"]
            or not full["start_ns"] <= window["start_ns"] == active["start_ns"]
            < window["end_ns"] == active["end_ns"] <= full["end_ns"]):
        raise ValueError("active calibration window disagrees with full-run timing")
    if ([a["instance_id"] for a in window["agents"]] != roster or [a["instance_id"] for a in row["agents"]] != roster
            or any(a["admitted_before_end"] < 1 or any(a[key] is not True for key in
                   ("native_covered_window", "zero_outbound", "verified_initial_exchange")) for a in window["agents"])
            or any(a["policy"] != 0 or a["affinity"] != cpus or a["relay"]["journal_status"] != "complete"
                   or a["relay"]["outbound_post_attempts"] != 0
                   or not full["start_ns"] <= a["started_ns"] <= active["start_ns"]
                   < active["end_ns"] <= a["finished_ns"] <= full["end_ns"] for a in row["agents"])):
        raise ValueError("calibration lacks five simultaneous enrolled offline trajectories")
    workers = row["background"]
    if (len(workers) != count or any(worker["worker_index"] != index or worker["worker_count"] != count
            or worker["load_mode"] != "continuous" or worker["target_duty_fraction"] != 1.0
            or worker["affinity"] != cpus or worker["policy"] != 0 or worker["enrollment"]["ok"] is not True
            or worker["stopped_by_driver"] is not True or worker["cpu_ns"] <= 0 or worker["iterations"] <= 0
            or not worker["started_ns"] <= full["start_ns"] < full["end_ns"] <= worker["finished_ns"]
            for index, worker in enumerate(workers))):
        raise ValueError("continuous ordinary CPU workers did not cover the calibration")
    measured = {"full": _metrics(full, cpus), "active": _metrics(active, cpus)}
    return measured if all(measured.values()) else None


def select_high(settings, rows):
    """Choose the first setting meeting every threshold in both observation intervals."""
    if (not settings or settings != candidate_settings(settings[0]["workload_cpus"])
            or len(rows) > len(settings)):
        raise ValueError("invalid prospective heavy calibration candidate sequence")
    roster = compositions()["mixed"]
    for index, row in enumerate(rows):
        setting = settings[index]
        observed = _observe(row, setting, roster)
        if observed and all(metrics[key] >= lower for metrics in observed.values() for key, lower in THRESHOLDS.items()):
            if index != len(rows) - 1:
                raise ValueError("additional calibration occurred after the setting met its thresholds")
            return {"method": "native_window", "high": dict(setting), "criteria": dict(THRESHOLDS),
                    "observed": observed}
    return None
