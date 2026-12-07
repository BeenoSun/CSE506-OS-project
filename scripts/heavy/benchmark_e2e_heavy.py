"""Checkpoint the heavy EEVDF characterization and the additional balanced policy comparisons."""
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import re
import time

from benchmark_e2e_reliability import HASH, session_name
from benchmark_e2e_heavy_calibration import candidate_settings, select_high
from benchmark_e2e_heavy_design import REVISED_SHA256, heavy_order


SCRIPTS = Path(__file__).resolve().parent.parent
REPLAY_SHA256 = "a8d0b5753bea4575c17ea81784f25b078445c1215657a7b475e735c7ee25b903"
NATIVE_SHA256 = "ea0141423959dcca7f854a8943831a2f96cbecd5e86ee86e333822cc3d0f6a2a"
COMPLETED = ("completed", "completed_with_failures")


def protocol_digest():
    """Verify the published replay implementation and fingerprint the entire new runtime."""
    previous, actual = sha256(), sha256()
    for path in sorted(SCRIPTS.glob("*.py")):
        if path.name.startswith(("report_", "plot_", "diagnose_", "analyze_")) or path.name == "benchmark_e2e_failure_inventory.py":
            continue
        data = path.read_bytes()
        identifier = path.name.encode() + b"\0"
        actual.update(identifier + sha256(data).digest())
        if path.name == "benchmark_e2e_native.py":
            # The sole legacy edit permits the existing B1 sampler on a named corrected calibration.
            new = b'trial_id.startswith(("cal-", "v2-heavy-cal-"))'
            if data.count(new) != 1:
                raise ValueError("corrected calibration name gate differs")
            data = data.replace(new, b'trial_id.startswith("cal-")')
            if sha256(data).hexdigest() != NATIVE_SHA256:
                raise ValueError("native runner differs beyond the calibrated session name gate")
        previous.update(identifier + sha256(data).digest())
    if previous.hexdigest() != REPLAY_SHA256:
        raise ValueError("published corrected replay runtime differs")
    for path in sorted((SCRIPTS / "heavy").glob("*.py")):
        actual.update(path.relative_to(SCRIPTS).as_posix().encode() + b"\0" + sha256(path.read_bytes()).digest())
    return actual.hexdigest()


def new_campaign(source, *, protocol_sha256):
    prior_bytes = (json.dumps(source, indent=2, allow_nan=False) + "\n").encode()
    if (sha256(prior_bytes).hexdigest() != REVISED_SHA256
            or source["reliability"]["protocol_sha256"] != REPLAY_SHA256 or not HASH.fullmatch(protocol_sha256)):
        raise ValueError("heavy extension requires the published corrected campaign")
    host = deepcopy(source["host"])
    design = deepcopy(source["design"])
    design.update(settings=candidate_settings(host["workload_cpus"]), order=heavy_order())
    return {"schema": source["schema"], "host": host, "design": design,
            "heavy": {"source_sha256": REVISED_SHA256, "replay_protocol_sha256": REPLAY_SHA256,
                      "protocol_sha256": protocol_sha256},
            "state": "planned", "active": None, "prior_attempts": [], "characterization": [],
            "freeze": None, "trials": []}


def calibration_descriptor(setting):
    slug = re.sub(r"[^A-Za-z0-9-]", "-", setting["name"])
    return {"trial_id": "heavy-cal-" + slug, "policy": "B1", "composition": "mixed", "contention": "high"}


def assignment(state, desc, setting, attempt):
    return {**desc, "attempt": attempt, "session_id": session_name(desc["trial_id"], attempt),
            "assigned_ids": list(state["design"]["compositions"][desc["composition"]]),
            "setting": setting["name"], "workload_cpus": list(setting["workload_cpus"]),
            "workers": setting["workers"], "worker_profile": setting.get("worker_profile"),
            "protocol_sha256": state["heavy"]["protocol_sha256"]}


def validate_snapshot(state, source, protocol_sha256):
    expected = new_campaign(source, protocol_sha256=protocol_sha256)
    if any(state[k] != expected[k] for k in ("schema", "host", "design", "heavy")):
        raise ValueError("heavy campaign host, design or runtime changed")
    design, calibration, trials = state["design"], state["characterization"], state["trials"]
    settings, order = design["settings"], design["order"]
    cals = [calibration_descriptor(s) for s in settings]
    if ([r["trial_id"] for r in calibration] != [r["trial_id"] for r in cals[:len(calibration)]]
            or [r["trial_id"] for r in trials] != [r["trial_id"] for r in order[:len(trials)]]):
        raise ValueError("heavy observation order differs from the frozen design")
    if calibration and select_high(settings, calibration[:-1]) is not None:
        raise ValueError("heavy calibration continued after the first qualifying setting")
    selected = select_high(settings, calibration)
    frozen = state["freeze"]
    if frozen is not None:
        if (frozen != selected or any(type(state.get(key)) is not int or state[key] <= 0 for key in
                                      ("freeze_monotonic_ns", "freeze_unix_ns"))):
            raise ValueError("heavy freeze lacks supporting baseline observations")
    elif trials or "freeze_monotonic_ns" in state or "freeze_unix_ns" in state:
        raise ValueError("heavy trial began without a baseline freeze")

    descriptors = {c["trial_id"]: (c, s) for c, s in zip(cals, settings)}
    if frozen:
        descriptors.update({r["trial_id"]: (r, frozen["high"]) for r in order})
    schedule = [c["trial_id"] for c in cals[:len(calibration)]]
    if not frozen and len(calibration) < len(cals) and not selected:
        schedule.append(cals[len(calibration)]["trial_id"])
    if frozen:
        schedule.extend(r["trial_id"] for r in order[:len(trials) + 1])
    counts = Counter()
    prior = state["prior_attempts"]
    for receipt in prior:
        if receipt.get("ok") is not False or not (receipt.get("reason") == "interrupted" or
                                                  receipt.get("infrastructure_error") is True):
            raise ValueError("heavy retry lacks an infrastructure failure or interruption")
    receipts = [*prior, *calibration, *trials]
    active = state["active"]
    if active is not None:
        receipts.append(active)
        if (not schedule or active["trial_id"] != schedule[-1]
                or any(active["trial_id"] == r["trial_id"] for r in [*calibration, *trials])):
            raise ValueError("heavy active session differs from next measurement")
    for row in sorted(receipts, key=lambda r: (r["trial_id"], r["attempt"])):
        name = row["trial_id"]
        if name not in schedule:
            raise ValueError("unscheduled heavy measurement")
        desc, setting = descriptors[name]
        counts[name] += 1
        intent = assignment(state, desc, setting, counts[name])
        if any(row.get(k) != v or k not in row for k, v in intent.items()):
            raise ValueError("heavy receipt differs from its assigned session")
    for receipt in [*calibration, *trials, *(r for r in prior if r.get("infrastructure_error"))]:
        if receipt.get("reliability_v2") is not True or type(receipt.get("ok")) is not bool:
            raise ValueError("heavy measurement lacks corrected native replay evidence")
    if any(r.get("infrastructure_error") for r in [*calibration, *trials]):
        raise ValueError("failed heavy infrastructure retained as measurement")
    if state["state"] in COMPLETED:
        terminal = "completed" if all(row["ok"] for row in trials) else "completed_with_failures"
        if active or not frozen or len(trials) != len(order) or state["state"] != terminal:
            raise ValueError("heavy campaign terminal state differs from the measured matrix")


def execute_heavy(state, save, run_trial):
    if state["active"]:
        state["prior_attempts"].append(dict(state["active"], ok=False, reason="interrupted"))
        state["active"] = None
        save(state)

    def measure(desc, setting, destination):
        attempt = 1 + sum(row["trial_id"] == desc["trial_id"] for row in state["prior_attempts"])
        intent = assignment(state, desc, setting, attempt)
        state["active"] = intent
        save(state)
        native = run_trial(intent, intent["assigned_ids"], setting)
        if (native.get("reliability_v2") is not True or type(native.get("ok")) is not bool or
                any(k in native and native[k] != v for k, v in intent.items()) or
                native.get("infrastructure_error") and native["ok"]):
            raise ValueError("native receipt contradicts heavy assignment")
        row = {**native, **intent}
        state["active"] = None
        if row.get("infrastructure_error"):
            state["prior_attempts"].append(row)
            state["state"] = "characterization_failed" if destination is state["characterization"] else "measurement_failed"
        else:
            destination.append(row)
        save(state)
        return not row.get("infrastructure_error")

    settings, observations = state["design"]["settings"], state["characterization"]
    while state["freeze"] is None:
        selected = select_high(settings, observations)
        if selected:
            state["freeze"] = selected
            state["freeze_monotonic_ns"] = time.monotonic_ns()
            state["freeze_unix_ns"] = time.time_ns()
            save(state)
            break
        if len(observations) >= len(settings):
            state["state"] = "no_high_contention_setting"
            save(state)
            return
        setting = settings[len(observations)]
        state["state"] = "characterizing"
        if not measure(calibration_descriptor(setting), setting, observations):
            return

    state["state"] = "measuring"
    trials = state["trials"]
    for desc in state["design"]["order"][len(trials):]:
        if not measure(desc, state["freeze"]["high"], trials):
            return
    state["state"] = "completed" if all(row["ok"] for row in trials) else "completed_with_failures"
    save(state)
