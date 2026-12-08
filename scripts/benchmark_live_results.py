"""Grouped Follow-up 10 evidence. Native process records and provider material stay in the private spool."""
from collections import Counter
from statistics import mean, median


def quantile(values, p):
    if not values:
        return None
    xs = sorted(values)
    pos = p * (len(xs) - 1)
    left = int(pos)
    return xs[left] + (pos - left) * (xs[min(left + 1, len(xs) - 1)] - xs[left])


def distribution(ns):
    seconds = [x / 1e9 for x in ns]
    return {"n": len(ns), "mean_s": mean(seconds) if seconds else None,
            "median_s": quantile(seconds, .5), "p90_s": quantile(seconds, .9)}


def high_pressure(result, policy):
    pressure = result.get("pressure", {})
    workers = result.get("background", [])
    start, end = pressure.get("start_ns"), pressure.get("end_ns")
    def metrics(row):
        delay = row.get("mean_runqueue_delay_ns")
        return dict(elapsed_s=row.get("elapsed_ns", 0) / 1e9, busy_fraction=row.get("busy_fraction"),
                    waiting_per_cpu=row.get("mean_waiting_per_cpu"), runqueue_delay_ms=None if delay is None else delay / 1e6,
                    runnable_per_cpu=row.get("sampled_runnable_per_cpu"), sample_coverage=row.get("runnable_sample_coverage"))
    verified = sum(w.get("load_mode") == "continuous" and w.get("target_duty_fraction") == 1
                   and w.get("policy") == (0 if policy == "B1" else 7) and w.get("affinity") == [2, 4]
                   and w.get("enrollment", {}).get("ok") is True and w.get("stopped_by_driver") is True
                   and w.get("cpu_ns", 0) > 0 and w.get("iterations", 0) > 0 and
                   type(start) is int and type(end) is int and w.get("started_ns", end) <= start
                   and w.get("finished_ns", start) >= end for w in workers)
    return dict(full=metrics(pressure), per_cpu_busy={k: v["busy_fraction"] for k, v in pressure.get("per_cpu", {}).items()},
                windows=[metrics(w) for w in pressure.get("windows", [])],
                workers=len(workers), continuous_workers_verified=verified)


def trial_summary(item, result):
    agents = result["agents"]
    timed = [a for a in agents if type(a.get("started_ns")) is int and type(a.get("finished_ns")) is int
             and 0 < a["started_ns"] <= a["finished_ns"]]
    elapsed = [a["finished_ns"] - a["started_ns"] for a in timed]
    requests = [r for a in agents for r in a.get("requests", [])]
    returned = [r for r in requests if "usage" in r]
    policy = result.get("policy_evidence", {})
    signals = policy.get("wake_classifier_summary", {})
    stats = policy.get("final_stats", {})
    durations = [r["terminal_ns"] - r["start_ns"] for r in requests if "terminal_ns" in r]
    tools = [a["tool_calls"] for a in agents if type(a.get("tool_calls")) is int]
    cpu = [a["tool_cpu_ns"] for a in agents if type(a.get("tool_cpu_ns")) is int]
    waits = [r["start_ns"] - r["received_ns"] for r in requests if "start_ns" in r]
    summary = dict(**item, measured=len(timed), completed=sum(a.get("execution_completed") is True for a in agents),
                verified_workflows=sum(a.get("ok") is True for a in agents),
                timeouts=sum(a.get("timed_out") is True for a in agents),
                timing=distribution(elapsed),
                completed_timing=distribution([a["finished_ns"] - a["started_ns"] for a in timed
                                               if a.get("execution_completed")]),
                makespan_s=((max(a["finished_ns"] for a in timed) - min(a["started_ns"] for a in timed)) / 1e9
                            if len(timed) == item["agents"] else None),
                grades=dict(Counter(a.get("grade", "unavailable") for a in agents)),
                client_failures=dict(Counter(a["reason"] for a in agents if a.get("reason"))),
                relay_failures=dict(Counter(reason for a in agents for reason in a.get("relay_errors", []))),
                provider_statuses=dict(Counter(str(r["http_status"]) for r in requests if r.get("http_status"))),
                provider_errors=dict(Counter(r["provider_error"] for r in requests if r.get("provider_error"))),
                returned_models=sorted({r["amounts"]["model"] for r in returned}),
                exact_settings_receipts=sum(r.get("reasoning_echo") == {"effort": "medium", "mode": "standard"}
                                            and r.get("returned_tier") == "default" for r in returned),
                posts=sum(r.get("posted") is True for r in requests), settled=len(returned),
                input_tokens=sum(r["usage"]["input_tokens"] for r in returned),
                output_tokens=sum(r["usage"]["output_tokens"] for r in returned),
                remote=distribution(durations), remote_total_s=sum(durations) / 1e9,
                reservation_delay_s=sum(waits) / 1e9, tool_calls=sum(tools), tool_counts_available=len(tools),
                tool_cpu_s=sum(cpu) / 1e9, tool_cpu_available=len(cpu),
                enrollment_verified=result.get("observer", {}).get("ok") is True,
                detached=policy.get("cleanup_ok"), design_hooks=policy.get("design_hooks_enabled"),
                tcp_candidates=signals.get("tcp_candidates"), exit_candidates=signals.get("exit_pipe_candidates"),
                admissions=stats.get("policy_admissions"),
                pressure_busy_fraction=result.get("pressure", {}).get("busy_fraction"),
                issue=result.get("reason"), infrastructure_site=result.get("infrastructure_site"))
    if item["load"] == "high":
        ledger_fields = ("reserved_attempts", "settled_attempts", "unsettled_attempts", "lower_cost_nanousd", "upper_cost_nanousd")
        summary["pressure"] = high_pressure(result, item["policy"])
        summary["budget_checkpoints"] = {phase: {k: snapshot[k] for k in ledger_fields} for phase in ("before", "after")
                                         if (snapshot := result.get("budget_" + phase)) is not None}
        summary["hold_wait"] = {"measured": sum("hold_wait_ns" in r for r in requests),
                                "affected": sum(r.get("hold_denials", 0) > 0 for r in requests),
                                "total_s": sum(r.get("hold_wait_ns", 0) for r in requests) / 1e9,
                                "ended_without_dispatch": sum(r.get("hold_denials", 0) > 0 and not r.get("posted") for r in requests)}
    return summary
