"""Measure the independent competing load under EEVDF, with zero native agents."""

import math
import time

from benchmark_e2e_observe import TrialObserver, pressure_summary, scheduler_matches, scheduler_state
from benchmark_e2e_policy import BackgroundWorkers, validate_worker_profile


def load_control(cpus, service_cpu, account, workers, worker_profile, duration=12):
    """Run one member of a matched stressor-only pair; native trial pressure is measured separately."""
    cpus = sorted(set(cpus))
    profile = validate_worker_profile(worker_profile)
    if (not cpus or any(type(cpu) is not int or cpu < 0 for cpu in cpus)
            or type(service_cpu) is not int or service_cpu < 0 or service_cpu in cpus
            or type(workers) is not int or not 0 <= workers <= 64
            or type(duration) not in (int, float) or not math.isfinite(duration)
            or not 1 <= duration <= 300):
        raise ValueError("invalid stressor-only control configuration")

    receipt = {"scope": "stressor_only", "policy": "B1", "agent_count": 0,
               "workload_cpus": cpus, "service_cpu": service_cpu, "workers": workers,
               "worker_profile": profile, "requested_duration_seconds": duration,
               "ok": False, "pressure": {}, "cleanup": {}}
    before = scheduler_state()
    if not scheduler_matches(before, before, "B1") or before["ops"] is not None:
        raise RuntimeError("stressor-only control requires disabled sched_ext")
    background = BackgroundWorkers("B1", cpus, workers, account.pw_uid, account.pw_gid,
                                   math.ceil(duration) + 5 * workers + 10, worker_profile=profile)
    observer = TrialObserver(cpus, "B1", monitor_cpu=service_cpu)
    try:
        with background:
            for index, pid in enumerate(background.pids):
                observer.add_worker(index, pid)
            with observer:
                time.sleep(duration)
        observed = observer.report
        pressure = observed["pressure"]
        if not workers:
            # No registered competitors exist at any time. Ambient host tasks
            # remain present in the CPU-level /proc counters of both controls.
            pressure = pressure_summary(observer.begin, observer.end,
                                        [(ns, 0) for ns, _ in observer.samples], observer.interval)
        groups = observed["enrollment"]["groups"]
        enrolled = (len(groups) == workers and all(
            g["kind"] == "worker" and g["roles"].get("worker", {}).get("checks", 0) > 0
            and g["roles"]["worker"]["invalid_checks"] == 0 for g in groups))
        receipt.update(pressure=pressure, worker_enrollment={"ok": enrolled, "groups": groups},
                       monitor_enrollment=observed["monitor_enrollment"],
                       observer_errors=observed["observer_errors"], scheduler=observed["scheduler"])
        receipt["ok"] = bool(enrolled and observed["monitor_enrollment"]
                             and observed["monitor_enrollment"]["ok"] and not observed["observer_errors"]
                             and observed["scheduler"]["ok"] and pressure["busy_fraction"] is not None
                             and (pressure["counters_available"] or pressure["runnable_fallback_available"]))
    except (OSError, RuntimeError, ValueError) as exc:
        receipt["error_type"] = type(exc).__name__
    finally:
        after = scheduler_state()
        reaped = all(proc.poll() is not None for proc in background.processes)
        unchanged = scheduler_matches(before, after, "B1")
        receipt["background"] = background.evidence
        receipt["cleanup"] = {"workers_reaped": reaped, "scheduler_unchanged": unchanged,
                              "scheduler_before": before, "scheduler_after": after}
        receipt["ok"] = receipt["ok"] and reaped and unchanged
    return receipt
