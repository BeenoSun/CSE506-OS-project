"""Prospective Follow-up 08 design and analysis of screened offline trial receipts."""
from collections import defaultdict
from fractions import Fraction
import json
import math
from pathlib import Path
from statistics import geometric_mean, median


SNAPSHOT = Path(__file__).resolve().parents[1] / "docs/evidence/followup07-stable-home-results.json"
COMPOSITIONS = ("tool_only", "transition_only", "mixed")
CONTENTION = ("low", "high")
POLICIES = ("B1", "B2", "B3")
PRESSURE_THRESHOLD = {"waiting_per_cpu_increase": 0.20, "busy_fraction_increase": 0.12,
                      "delay_fraction_increase": 0.25, "delay_ns_increase": 100_000}


def compositions(selection=None):
    if selection is None:
        selection = json.loads(SNAPSHOT.read_bytes())["selection"]
    tools, transitions = selection["tool_intensive"], selection["transition_intensive"]
    validated = {r["instance_id"] for r in selection["candidates"]
                 if r["screening"] == "accepted" and r["replay"] == "passed"}
    all_ids = set(tools + transitions)
    if (selection["status"] != "frozen" or len(tools) != 5 or len(transitions) != 5
            or len(all_ids) != 10 or not all_ids <= validated):
        raise ValueError("expected ten distinct frozen Follow-up 07 recordings")
    return {"tool_only": list(tools), "transition_only": list(transitions),
            "mixed": [tools[0], transitions[1], tools[2], transitions[3], tools[4]]}


def trial_order():
    """Alternate compositions/load, rotating settings and Latin-square policy order across repetitions."""
    cells = [(COMPOSITIONS[i % 3], CONTENTION[i % 2]) for i in range(6)]
    rows = []
    for rep in range(3):
        for slot in range(6):
            cell = (slot + 2 * rep) % 6
            composition, contention = cells[cell]
            order = POLICIES if cell % 2 == 0 else POLICIES[::-1]
            start = (cell // 2 + rep) % 3
            for policy in order[start:] + order[:start]:
                rows.append({"order": len(rows) + 1, "trial_id": f"r{rep + 1}-{composition}-{contention}-{policy}",
                             "composition": composition, "contention": contention, "policy": policy,
                             "repetition": rep + 1})
    return rows


def characterization_settings(workload_cpus):
    """Use the first two physical cores supplied by the controller for the natural baseline."""
    cpus = list(workload_cpus)
    if len(set(cpus)) < 2 or any(type(cpu) is not int or cpu < 0 for cpu in cpus) or cpus[0] == cpus[1]:
        raise ValueError("two distinct workload CPUs required")
    return [{"name": name, "workload_cpus": cpus[:n], "workers": workers}
            for name, n, workers in (("natural_two", 2, 0), ("natural_one", 1, 0),
                                     ("one_worker", 1, 1), ("two_workers", 1, 2))]


def _number(value):
    return type(value) in (float, int) and math.isfinite(value) and value >= 0


def _separation(low, high):
    if not all(_number(p.get("busy_fraction")) and p["busy_fraction"] <= 1
               and type(p.get("sample_count")) is int and p["sample_count"] > 0
               and _number(p.get("elapsed_ns")) and p["elapsed_ns"] > 0 for p in (low, high)):
        raise ValueError("missing valid baseline pressure measurements")
    method = "mean_waiting_per_cpu"
    if not all(_number(p.get(method)) and p.get("counters_available") is not False for p in (low, high)):
        method = "sampled_excess_runnable_per_cpu"
        if not all(_number(p.get(method)) for p in (low, high)):
            raise ValueError("no comparable runnable pressure measurements")
    waiting = high[method] - low[method]
    busy = high["busy_fraction"] - low["busy_fraction"]
    delay_low, delay_high = (p.get("mean_runqueue_delay_ns") for p in (low, high))
    delays = method == "mean_waiting_per_cpu" and _number(delay_low) and _number(delay_high)
    delay = delay_high - delay_low if delays else None
    threshold = PRESSURE_THRESHOLD
    separated = (waiting >= threshold["waiting_per_cpu_increase"] and
                 (busy >= threshold["busy_fraction_increase"] or
                  (delays and delay >= threshold["delay_ns_increase"]
                   and delay >= threshold["delay_fraction_increase"] * delay_low)))
    return {"pressure_metric": method, "waiting_increase": waiting, "busy_fraction_increase": busy,
            "delay_ns_increase": delay, "distinguishable": separated}


def freeze_contention(settings, observations):
    """Return None while another baseline setting is needed, or raise once all settings fail to separate."""
    if not settings or settings != characterization_settings(settings[0]["workload_cpus"]):
        raise ValueError("unknown prospective characterization settings")
    if len(observations) > len(settings):
        raise ValueError("too many characterization observations")
    for setting, receipt in zip(settings, observations):
        if (receipt.get("setting") != setting["name"] or receipt.get("policy") != "B1"
                or receipt.get("composition") != "mixed" or receipt.get("ok") is not True
                or any(key in receipt and receipt[key] != setting[key] for key in ("workload_cpus", "workers"))):
            raise ValueError("expected a successful EEVDF mixed trial in prospective order")
    for index in range(1, len(observations)):
        check = _separation(observations[0]["pressure"], observations[index]["pressure"])
        if check["distinguishable"]:
            return {"low": dict(settings[0]), "high": dict(settings[index]), "comparison": check,
                    "criteria": dict(PRESSURE_THRESHOLD)}
    if len(observations) == len(settings):
        raise ValueError("planned EEVDF settings did not meet the contention separation thresholds")
    return None


def _interval(agent):
    start, finish = agent.get("started_ns"), agent.get("finished_ns")
    return type(start) is int and type(finish) is int and 0 < start < finish


def _reference(values):
    # Even sample medians can be half a nanosecond. Keep integers exact through normalization.
    return median([Fraction(ns) for ns in values]) if values else None


def _json_ns(value):
    return int(value) if value.denominator == 1 else float(value)


def analyze(trials, selection=None, *, groups=None):
    """Normalize only validated whole trials. Keep failed attempts and missing cells visible."""
    frozen = compositions(selection)
    if groups is None:
        groups = frozen
    else:
        if (not isinstance(groups, dict) or set(groups) != set(COMPOSITIONS)
                or any(not isinstance(ids, list) or not all(isinstance(i, str) for i in ids)
                       or len(set(ids)) != len(ids) for ids in groups.values())):
            raise ValueError("invalid workload roster")
        tools, transitions, mixed = (set(groups[name]) for name in COMPOSITIONS)
        all_tools, all_transitions = set(frozen["tool_only"]), set(frozen["transition_only"])
        if (not 2 <= len(tools) <= 5 or len(tools) != len(transitions) or len(tools) != len(mixed)
                or not tools <= all_tools or not transitions <= all_transitions
                or not mixed <= tools | transitions or not mixed & tools or not mixed & transitions):
            raise ValueError("rosters require equal concurrency and members of the frozen workload categories")
    plan = trial_order()
    incoming = {r["trial_id"]: r for r in trials}
    if len(incoming) != len(trials) or set(incoming) - {r["trial_id"] for r in plan}:
        raise ValueError("unknown or duplicate measured trial")
    individuals, spans, attempts = [], [], []
    baseline, baseline_span = defaultdict(list), defaultdict(list)
    for design in plan:
        receipt = incoming.get(design["trial_id"])
        attempt = dict(design, status="not_run", agents=[])
        attempts.append(attempt)
        if receipt is None:
            continue
        if any(k in receipt and receipt[k] != v for k, v in design.items()) or type(receipt.get("ok")) is not bool:
            raise ValueError("trial receipt differs from the prospective schedule")
        ok = receipt["ok"]
        attempt["status"] = "passed" if ok else "failed"
        if "reason" in receipt:
            attempt["reason"] = receipt["reason"]
        label, level = design["composition"], design["contention"]
        expected = groups[label]
        agents = receipt.get("agents", [])
        ids = [a["instance_id"] for a in agents]
        if len(set(ids)) != len(ids) or set(ids) - set(expected) or (ok and set(ids) != set(expected)):
            raise ValueError("trial agent identities differ from the design")
        for agent in agents:
            instance = agent["instance_id"]
            fields = {k: agent[k] for k in ("instance_id", "started_ns", "finished_ns", "ok", "reason",
                                            "replay_ok", "grade_ok", "grade", "correctness") if k in agent}
            fields["workload_type"] = "tool_intensive" if instance in frozen["tool_only"] else "transition_intensive"
            fields["elapsed_ns"] = agent["finished_ns"] - agent["started_ns"] if _interval(agent) else None
            attempt["agents"].append(fields)
            if ok:
                if (agent.get("ok") is not True or fields["elapsed_ns"] is None or
                        any(agent[k] is not True for k in ("replay_ok", "grade_ok") if k in agent) or
                        ("grade" in agent and agent["grade"] != "accepted")):
                    raise ValueError("invalid timing or verification in a successful trial")
                individuals.append({**design, **fields})
                if design["policy"] == "B1":
                    baseline[label, level, instance].append(fields["elapsed_ns"])
        if set(ids) == set(expected) and all(_interval(agent) for agent in agents):
            makespan = max(a["finished_ns"] for a in agents) - min(a["started_ns"] for a in agents)
            attempt["makespan_ns"] = makespan
        if ok:
            makespan = attempt["makespan_ns"]
            spans.append(dict(design, elapsed_ns=makespan))
            if design["policy"] == "B1":
                baseline_span[label, level].append(makespan)

    references, span_references = [], []
    for samples, source, dest in ((individuals, baseline, references), (spans, baseline_span, span_references)):
        medians = {key: _reference(values) for key, values in source.items()}
        for (label, level, *identity), ns in sorted(medians.items()):
            key = (label, level, *identity)
            row = {"composition": label, "contention": level, "b1_reference_ns": _json_ns(ns),
                   "n": len(source[key])}
            if identity:
                row["instance_id"] = identity[0]
            dest.append(row)
        for row in samples:
            key = (row["composition"], row["contention"])
            if "instance_id" in row:
                key += (row["instance_id"],)
            ref = medians.get(key)
            row["b1_reference_ns"] = _json_ns(ref) if ref is not None else None
            row["normalized"] = float(Fraction(row["elapsed_ns"]) / ref) if ref is not None else None
    summaries = []
    for label in COMPOSITIONS:
        for level in CONTENTION:
            for policy in POLICIES:
                def in_cell(row):
                    return (row["composition"], row["contention"], row["policy"]) == (label, level, policy)
                norm = [r["normalized"] for r in individuals if in_cell(r) and r["normalized"] is not None]
                makespans = [r["normalized"] for r in spans if in_cell(r) and r["normalized"] is not None]
                statuses = [r["status"] for r in attempts if in_cell(r)]
                summaries.append({"composition": label, "contention": level, "policy": policy,
                                  "trials_passed": statuses.count("passed"), "trials_failed": statuses.count("failed"),
                                  "trials_missing": statuses.count("not_run"), "normalized_individual_n": len(norm),
                                  "normalized_individual_geomean": geometric_mean(norm) if norm else None,
                                  "normalized_makespan_n": len(makespans),
                                  "normalized_median_makespan": median(makespans) if makespans else None})
    return {"compositions": list(COMPOSITIONS), "contention_levels": list(CONTENTION), "policies": list(POLICIES),
            "trials": attempts, "individuals": individuals, "makespans": spans, "summary": summaries,
            "b1_individual_references": references, "b1_makespan_references": span_references}
