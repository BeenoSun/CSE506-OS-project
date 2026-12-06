"""Versioned workload characterization with a single round-wide billing ledger."""
from dataclasses import dataclass
from pathlib import Path


LEGACY_PROFILE = "foreground-shell-v1"
CURRENT_PROFILE = "foreground-shell-v2"
NATIVE_PROFILE = "native-tools-v3"
STABLE_HOME_PROFILE = "native-tools-v3-stable-home"
STABLE_NATIVE_HOME_LAYOUT = "stable-private-tmp-v1"
PROFILES = (LEGACY_PROFILE, CURRENT_PROFILE, NATIVE_PROFILE, STABLE_HOME_PROFILE)
PILOTS = ("matplotlib__matplotlib-23987", "astropy__astropy-7746", "pytest-dev__pytest-5221")


@dataclass(frozen=True)
class ProtocolLayout:
    root: Path
    jobs: Path
    reports: Path
    ledger: Path
    lock: Path
    directories: tuple


def protocol_layout(spool_root, profile):
    """Compute paths without changing state, including during status-only queries.

    The caller creates directories in the given order, root-owned and mode 0711.
    The ledger parent remains separately root-owned and mode 0700.
    """
    spool = Path(spool_root)
    if not spool.is_absolute() or profile not in PROFILES:
        raise ValueError("invalid_benchmark_protocol")
    namespace = spool
    directories = []
    if profile != LEGACY_PROFILE:
        namespace = spool / "protocols" / profile
        directories.extend((namespace.parent, namespace))
    jobs, reports = namespace / "tasks", namespace / "reports"
    directories.extend((jobs, reports))
    return ProtocolLayout(namespace, jobs, reports, spool / "budget/usage.jsonl",
                          spool / "batch.lock", tuple(directories))


def candidates_in_order(inventory, profile):
    """Preserve the original draw. Later protocols try the independently solved pilot first."""
    if profile not in PROFILES:
        raise ValueError("invalid_benchmark_protocol")
    rows = list(inventory)
    if profile == LEGACY_PROFILE:
        return rows
    first = {row["instance_id"]: row for row in rows[:len(PILOTS)]}
    if first.keys() != set(PILOTS):
        raise ValueError("unexpected_benchmark_pilot_pool")
    return [*(first[instance] for instance in PILOTS), *rows[len(PILOTS):]]


def report_scopes(profile):
    if profile not in PROFILES:
        raise ValueError("invalid_benchmark_protocol")
    return {"protocol_profile": profile, "characterization_scope": "current_protocol_only",
            "resource_usage_scope": "all_followup07_protocols_including_direct_probe"}


def workflow_profile(profile):
    """The stable-home cohort changes the local layout while retaining v3 native actions."""
    if profile not in PROFILES:
        raise ValueError("invalid_benchmark_protocol")
    return NATIVE_PROFILE if profile == STABLE_HOME_PROFILE else profile


def previous_profiles(profile):
    """Return earlier protocol versions in their original execution order."""
    if profile not in PROFILES:
        raise ValueError("invalid_benchmark_protocol")
    return PROFILES[:PROFILES.index(profile)]


def previous_profile_attempts(rows, profile=LEGACY_PROFILE):
    """Flatten one earlier protocol's screened attempts without adding them to the active cohort."""
    if profile not in previous_profiles(STABLE_HOME_PROFILE):
        raise ValueError("invalid_historical_benchmark_protocol")
    fields = ("instance_id", "screening", "replay", "stage", "phase", "reason", "replay_reason", "attempt_scope",
              "execution_elapsed_ns", "model_requests", "tool_calls", "recorded_usage",
              "independent_grade", "independent_tests", "diagnostic_recording",
              "replay_transport", "independent_replay_grade")
    attempts = []
    for row in rows:
        for number, entry in enumerate([*row.get("previous_attempts", []), row], start=1):
            if entry["instance_id"] != row["instance_id"]:
                raise ValueError("prior_attempt_instance_mismatch")
            if entry.get("workflow_profile", profile) != profile or entry.get("protocol_profile", profile) != profile:
                raise ValueError("prior_attempt_protocol_mismatch")
            if entry.get("screening") == "pending" and "stage" not in entry:
                continue
            summary = {field: entry[field] for field in fields if field in entry}
            attempts.append({**summary, "protocol_profile": profile, "attempt": number})
    return attempts
