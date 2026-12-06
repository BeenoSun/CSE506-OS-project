"""Seal one stable-home Matplotlib acquisition while retaining the original private trajectory."""
import hashlib
import json
import os
import re
import stat
import tempfile

from benchmark_diagnostics import relay_diagnostics
from benchmark_protocol import (NATIVE_PROFILE, PILOTS, STABLE_HOME_PROFILE, STABLE_NATIVE_HOME_LAYOUT,
                                protocol_layout)
from benchmark_tape import read_tape_with_digest


INSTANCE = PILOTS[0]
ORIGINAL_SHA256 = "f84dad906f0ac48bfccf39c4bc81a52f834eef6cb940c4e142d4093eab38be49"
TEST_COUNTS = {"FAIL_TO_PASS": {"expected": 1, "passed": 1, "failed": 0},
               "PASS_TO_PASS": {"expected": 43, "passed": 43, "failed": 0}}
HELPER_CHECKS = ("applicable", "retained_replay_helper_matches_permissions", "complete_client_evidence_scan",
                 "original_other_components_match")
CONTROL_CHECKS = ("ok", "workspace_outside_slash_tmp", "restored_pinned_checkout", "public_api_payload_preflight_passed",
                  "same_tool_results", "same_final_files", "shell_loopback_denied",
                  "shell_private_read_denied", "shell_key_environment_absent")


class RecaptureError(ValueError):
    """A fixed failure category without private paths or trace contents."""


def _control(control):
    layers = control.get("identical_initial_permission_layers", {})
    if (not all(control.get(k) is True for k in CONTROL_CHECKS)
            or control.get("workflow_profile") != NATIVE_PROFILE
            or control.get("native_home_layout") != STABLE_NATIVE_HOME_LAYOUT
            or type(control.get("external_api_requests")) is not int or control["external_api_requests"] != 0
            or control.get("fresh_clients") != 2 or control.get("matching_request_signatures") != 4
            or not isinstance(layers, dict) or layers.get("filesystem_entries") != 3
            or type(layers.get("arg0_read_grants")) is not int or layers["arg0_read_grants"] != 0
            or not all(re.fullmatch(r"[0-9a-f]{64}", str(layers.get(k))) for k in
                       ("environment_xml_sha256", "permission_profile_sha256", "permission_instructions_sha256"))
            or sorted(control.get("verified_actions_per_client", [])) != ["Bash", "direct_apply_patch", "intercepted_apply_patch"]):
        raise RecaptureError("stable_home_native_control_unproven")
    # Control timing varies between executions. Bind the policy and tool proofs.
    return {k: control[k] for k in (*CONTROL_CHECKS, "workflow_profile", "native_home_layout",
                                    "external_api_requests", "fresh_clients", "matching_request_signatures",
                                    "verified_actions_per_client", "identical_initial_permission_layers")}


def _original(task):
    from inspect_benchmark_permission_drift import recapture_evidence

    status = json.loads((task / "status.json").read_bytes())
    record = json.loads((task / "record-verification.json").read_bytes())
    grade = json.loads((task / "work/record-grade/result.json").read_bytes())
    usage = status.get("recorded_usage", {})
    try:
        exchanges, digest = read_tape_with_digest(task / "record-relay/tape.json", INSTANCE, workflow_profile=NATIVE_PROFILE)
    except (OSError, ValueError, KeyError, TypeError):
        raise RecaptureError("original_private_tape_invalid") from None
    if len(exchanges) != 13 or digest != ORIGINAL_SHA256 or record.get("recording_sha256") != digest:
        raise RecaptureError("original_tape_digest_or_count_mismatch")
    if (record.get("ok") is not True or record.get("instance_id") != INSTANCE
            or record.get("workflow_profile") != NATIVE_PROFILE or record.get("model_requests") != 13
            or status.get("workflow_profile") != NATIVE_PROFILE or status.get("instance_id") != INSTANCE
            or (status.get("stage"), status.get("screening"), status.get("replay")) != ("done", "accepted", "failed")
            or status.get("phase") != "feasibility" or (status.get("client_cpu"), status.get("relay_cpu")) != (0, 2)):
        raise RecaptureError("original_pilot_identity_mismatch")
    if (usage.get("settled_receipts") != 13 or usage.get("outbound_post_attempts") != 13
            or usage.get("complete_recording") is not True or usage.get("response_models") != ["gpt-6.2-sol"]):
        raise RecaptureError("original_billing_receipts_mismatch")
    if grade.get("instance_id") != INSTANCE or grade.get("status") != "accepted" or grade.get("tests") != TEST_COUNTS:
        raise RecaptureError("original_independent_grade_mismatch")
    replay = relay_diagnostics(task / "replay-relay/journal.jsonl")
    if (replay.get("journal_status") != "complete" or replay.get("exchange_count") != 0
            or replay.get("divergence_count") != 1 or type(replay.get("outbound_post_attempts")) is not int
            or replay["outbound_post_attempts"] != 0 or replay.get("categories") != {
                "reason": {"request_signature_mismatch": 1},
                "signature_mismatch_fields": {"input[2]": 1, "environment.permissions": 1}}):
        raise RecaptureError("original_replay_mismatch_not_isolated")
    try:
        evidence = recapture_evidence(task)
    except (ValueError, TypeError, KeyError, IndexError, OSError):
        raise RecaptureError("original_helper_evidence_unreadable") from None
    for key, expected, reason in (
            ("complete_client_evidence_scan", True, "original_helper_evidence_scan_incomplete"),
            ("original_other_components_match", True, "original_helper_other_components_differ"),
            ("retained_replay_helper_matches_permissions", True, "original_replay_helper_digest_unverified"),
            ("retained_original_helper_recoverable", False, "original_recorded_helper_recovery_not_excluded"),
            ("applicable", True, "original_helper_evidence_unproven")):
        if evidence.get(key) is not expected:
            raise RecaptureError(reason)
    return {k: evidence[k] for k in (*HELPER_CHECKS, "retained_original_helper_recoverable")}


def _receipt(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as source:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o400
                or info.st_uid != path.parent.stat().st_uid or info.st_size > 8192):
            raise RecaptureError("invalid_stable_home_authorization")
        return json.load(source)


def _seal(path, receipt):
    # A crash may leave a private temporary name; it can never replace the canonical receipt.
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8") as output:
        json.dump(receipt, output, sort_keys=True, allow_nan=False)
        output.flush()
        os.fchmod(output.fileno(), 0o400)
        os.fsync(output.fileno())
        try:
            os.link(output.name, path)
        except FileExistsError:
            if _receipt(path) != receipt:
                raise RecaptureError("conflicting_stable_home_authorization") from None
        directory = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def authorize_recapture(runner, instance, control):
    """Return the immutable receipt. Call under the round lock before any new native session."""
    layout = protocol_layout(runner.spool, STABLE_HOME_PROFILE)
    if (instance != INSTANCE or runner.protocol != STABLE_HOME_PROFILE or runner.profile != NATIVE_PROFILE
            or runner.root != layout.root or runner.jobs != layout.jobs):
        raise RecaptureError("unsupported_stable_home_recapture")
    control_proof = _control(control)
    control_hash = hashlib.sha256(json.dumps(control_proof, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    immutable = {"schema": 1, "protocol_profile": STABLE_HOME_PROFILE, "workflow_profile": NATIVE_PROFILE,
                 "native_home_layout": STABLE_NATIVE_HOME_LAYOUT, "instance_id": INSTANCE,
                 "original_recording_sha256": ORIGINAL_SHA256, "original_model_requests": 13,
                 "original_independent_tests": TEST_COUNTS, "original_replay_outbound_requests": 0,
                 "stable_home_control_sha256": control_hash, "maximum_new_recordings_of_this_instance": 1}
    path = layout.root / "recapture.json"
    try:
        existing = _receipt(path)
    except FileNotFoundError:
        existing = None
    if existing is not None:
        expected = {**immutable, "original_helper_evidence": {**dict.fromkeys(HELPER_CHECKS, True),
                                                             "retained_original_helper_recoverable": False}}
        if existing != expected:
            raise RecaptureError("conflicting_stable_home_authorization")
        return existing
    # A fresh authorization cannot bless an already-dispatched or interrupted batch.
    if any(layout.jobs.glob("*/status.json")) or any(layout.jobs.glob("*/record-relay")):
        raise RecaptureError("stable_home_attempt_precedes_authorization")
    old = protocol_layout(runner.spool, NATIVE_PROFILE).jobs / INSTANCE
    receipt = {**immutable, "original_helper_evidence": _original(old)}
    _seal(path, receipt)
    return receipt
