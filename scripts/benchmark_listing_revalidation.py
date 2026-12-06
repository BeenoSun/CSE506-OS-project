"""Resume offline listing replays admitted by distinct, sealed failure evidence."""
from argparse import Namespace
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from benchmark_protocol import NATIVE_PROFILE, STABLE_HOME_PROFILE, STABLE_NATIVE_HOME_LAYOUT
from benchmark_tape import INSTANCE
from benchmark_diagnostics import relay_diagnostics


ADMISSION = "listing-revalidation-admission.json"
WITNESS_PREFIX = "listing-revalidation-witness-"
SHA = re.compile("[0-9a-f]{64}")


class ListingRevalidationError(ValueError):
    """A fixed stop category safe to publish."""


def eligible_retry(paths):
    from benchmark_listing_sidecar import eligible_retry as check_listing
    return check_listing(paths)


def retry_witness(paths, **options):
    from benchmark_listing_sidecar import retry_witness as check
    return check(paths, **options)


def supersedes_retry(previous, current):
    from benchmark_listing_sidecar import supersedes_retry as check
    return check(previous, current)


def status_digest(status):
    encoded = json.dumps(status, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def write_once(path, value, read, write):
    """Publish atomically without replacing a decision after an interrupted batch."""
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".listing-admission-") as scratch:
        staged = Path(scratch) / "admission.json"
        write(staged, value)
        staged.chmod(0o400)
        try:
            os.link(staged, path)
        except FileExistsError:
            if read(path) != value:
                raise ListingRevalidationError("listing_admission_conflict") from None
        dirfd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)


def read_admission(path, read):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o400
            or info.st_uid != path.parent.stat().st_uid):
        raise ListingRevalidationError("listing_admission_conflict")
    return read(path)


def recording_sha(paths, read):
    verification = read(paths.task / "record-verification.json")
    grade = read(paths.work / "record-grade/result.json")
    digest = verification.get("recording_sha256")
    if (verification.get("ok") is not True or verification.get("instance_id") != paths.instance
            or verification.get("workflow_profile") != NATIVE_PROFILE
            or verification.get("native_home_layout") != STABLE_NATIVE_HOME_LAYOUT
            or not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest)
            or grade.get("instance_id") != paths.instance or grade.get("status") != "accepted"):
        raise ListingRevalidationError("listing_recording_unverified")
    fd = os.open(paths.tape, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as tape:
        info = os.fstat(tape.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_uid != paths.tape.parent.stat().st_uid
                or hashlib.file_digest(tape, "sha256").hexdigest() != digest):
            raise ListingRevalidationError("listing_recording_changed")
    return digest


def screened_rows(runner, inventory, read):
    """Check the entire baseline before changing a single candidate's state."""
    if not inventory:
        raise ListingRevalidationError("listing_requires_completed_screening")
    rows = []
    ids, models = set(), set()
    for row in inventory:
        instance = row.get("instance_id")
        if not isinstance(instance, str) or not INSTANCE.fullmatch(instance) or instance in ids:
            raise ListingRevalidationError("listing_inventory_invalid")
        ids.add(instance)
        task = runner.jobs / instance
        path = task / "status.json"
        if not path.is_file():
            raise ListingRevalidationError("listing_requires_completed_screening")
        status = read(path)
        accepted = status.get("screening") == "accepted"
        terminal = status.get("stage") == "done"
        offline = accepted and status.get("stage") in {"graded", "replayed"} and status.get("replay") == "pending"
        if (status.get("instance_id") != instance or status.get("workflow_profile") != NATIVE_PROFILE
                or status.get("native_home_layout") != STABLE_NATIVE_HOME_LAYOUT
                or status.get("protocol_profile", STABLE_HOME_PROFILE) != STABLE_HOME_PROFILE
                or not (terminal or offline) or status.get("screening") not in {"accepted", "rejected"}
                or (accepted and status.get("independent_grade") != "accepted")
                or (terminal and status.get("replay") not in ({"passed", "failed"} if accepted else {"pending"}))):
            raise ListingRevalidationError("listing_requires_completed_screening")
        models.update(status.get("recorded_usage", {}).get("response_models", []))
        rows.append((row, status))
    if len(models) > 1:
        raise ListingRevalidationError("listing_requires_single_model")
    return rows


def source_archive(paths, receipt, read):
    matches = [old.parent for old in paths.task.glob("prior-*/status.json")
               if status_digest(read(old)) == receipt["original_status_sha256"]]
    if len(matches) != 1:
        raise ListingRevalidationError("listing_original_attempt_missing")
    return matches[0]


def active_witness(paths, stamp):
    witness = retry_witness(paths)
    if witness is not None and witness.get("recording_sha256") != stamp:
        raise ListingRevalidationError("listing_recording_changed")
    return witness


def plan_admission(paths, status, read):
    """Read the existing chain and return the applicable admission without modifying private evidence."""
    first = paths.task / ADMISSION
    if not first.is_file() and (status["screening"] != "accepted" or status["replay"] != "failed"
                                or not eligible_retry(paths)):
        return None
    stamp = recording_sha(paths, read)
    lane = status.get("client_cpu"), status.get("relay_cpu")
    attempt = status.get("attempt", 1)
    if (type(attempt) is not int or attempt < 1 or any(type(cpu) is not int or cpu < 0 for cpu in lane)
            or lane[0] == lane[1]):
        raise ListingRevalidationError("listing_replay_identity_invalid")
    identity = {"instance_id": paths.instance, "recording_sha256": stamp, "client_cpu": lane[0], "relay_cpu": lane[1]}
    versions = list(paths.task.glob(WITNESS_PREFIX + "*.json"))
    if not first.is_file():
        if versions:
            raise ListingRevalidationError("listing_admission_conflict")
        witness = active_witness(paths, stamp)
        if witness is None:
            return None
        return dict(identity, schema=1, original_attempt=attempt, original_status_sha256=status_digest(status),
                    witness=witness)
    receipt = read_admission(first, read)
    original = receipt.get("original_attempt")
    if type(original) is not int or original < 1:
        raise ListingRevalidationError("listing_admission_conflict")
    archive = None
    for index in range(len(versions) + 1):
        if (any(receipt.get(key) != value for key, value in identity.items()) or
                receipt.get("schema") != (2 if index else 1) or receipt.get("original_attempt") != original or
                not isinstance(receipt.get("original_status_sha256"), str) or
                not SHA.fullmatch(receipt["original_status_sha256"])):
            raise ListingRevalidationError("listing_admission_conflict")
        if original < attempt:
            archive = source_archive(paths, receipt, read)
        if index == len(versions):
            break
        original += 1
        following = paths.task / f"{WITNESS_PREFIX}{original}.json"
        if following not in versions or original > attempt:
            raise ListingRevalidationError("listing_admission_conflict")
        next_receipt = read_admission(following, read)
        if (next_receipt.get("previous_admission_sha256") != status_digest(receipt)
                or not isinstance(next_receipt.get("witness"), dict)
                or next_receipt["witness"].get("recording_sha256") != stamp):
            raise ListingRevalidationError("listing_admission_conflict")
        receipt = next_receipt
    if attempt == original:
        if (status["screening"] != "accepted" or status["stage"] != "done" or status["replay"] != "failed"
                or status_digest(status) != receipt["original_status_sha256"]):
            raise ListingRevalidationError("listing_original_attempt_changed")
        return receipt
    if attempt != original + 1:
        raise ListingRevalidationError("listing_retry_attempt_changed")
    if (status["stage"] != "done" or status.get("replay") != "failed" or
            status.get("replay_reason") != "replay_relay_failed" or not replay_complete(paths, status, receipt, read)):
        return receipt
    current = active_witness(paths, stamp)
    if current is None:
        return receipt
    previous = receipt.get("witness")
    if previous is None:
        # Legacy admissions have no witness. Reconstruct the original from its own archived failure.
        previous = retry_witness(paths, archive=archive, capabilities="v1")
    if previous is None or not supersedes_retry(previous, current):
        return receipt
    return dict(identity, schema=2, original_attempt=attempt, original_status_sha256=status_digest(status),
                previous_admission_sha256=status_digest(receipt), previous_witness=previous, witness=current)


def admission(paths, status, read, write):
    receipt = plan_admission(paths, status, read)
    if receipt is not None and receipt["original_attempt"] == status.get("attempt", 1):
        name = ADMISSION if receipt["schema"] == 1 else f"{WITNESS_PREFIX}{receipt['original_attempt']}.json"
        write_once(paths.task / name, receipt, read, write)
    return receipt


def replay_complete(paths, status, decision, read):
    if status.get("stage") != "done" or status.get("screening") != "accepted":
        return False
    guard = relay_diagnostics(paths.task / "replay-relay/journal.jsonl")
    if guard["journal_status"] != "complete" or guard.get("outbound_post_attempts") != 0:
        return False
    if status.get("replay") == "passed":
        proof = read(paths.task / "replay-verification.json")
        return (guard["divergence_count"] == 0 and proof.get("ok") is True
                and proof.get("instance_id") == paths.instance
                and proof.get("recording_sha256") == decision["recording_sha256"]
                and type(proof.get("replay_outbound_requests")) is int and proof["replay_outbound_requests"] == 0)
    if status.get("replay") != "failed":
        return False
    reason = status.get("replay_reason")
    if reason == "replay_relay_failed":
        divergences = set(guard.get("categories", {}).get("reason", {}))
        return bool(divergences) and divergences <= {"request_signature_mismatch", "unexpected_extra_request"}
    return reason in {"native_replay_failed", "independent_replay_rejected", "replay_fidelity_failed"}


def revalidate(runner, inventory, args, *, read, write, archive_retry, process_candidate, finish_validation,
               validate_batch=None):
    if (runner.profile != NATIVE_PROFILE or runner.protocol != STABLE_HOME_PROFILE
            or getattr(args, "profile", None) != NATIVE_PROFILE
            or getattr(args, "native_home_layout", None) != STABLE_NATIVE_HOME_LAYOUT
            or any(getattr(args, key, None) for key in ("retry", "record_only", "recapture", "prepare_state", "reserve_through"))):
        raise ListingRevalidationError("listing_requires_stable_offline_validation")
    offline = Namespace(**vars(args))
    offline.phase, offline.offline_retry, offline.record_only, offline.retry = "validate", True, False, None
    pending = []
    for row, status in screened_rows(runner, inventory, read):
        paths = runner.prepare(row["instance_id"])
        decision = admission(paths, status, read, write)
        if decision is None:
            continue
        original = decision["original_attempt"]
        if status.get("attempt", 1) == original:
            archive_retry(paths, status)
            status = read(paths.task / "status.json")
        if status.get("attempt") != original + 1 or status.get("screening") != "accepted":
            raise ListingRevalidationError("listing_retry_attempt_changed")
        if status["stage"] == "done":
            if not replay_complete(paths, status, decision, read):
                return 1
            continue
        if status["stage"] not in {"graded", "replayed"} or status["replay"] != "pending":
            raise ListingRevalidationError("listing_retry_requires_offline_stage")
        pending.append((row, paths, decision))
    if validate_batch is not None:
        if pending and not validate_batch(runner, [row for row, _, _ in pending], offline):
            return 1
    else:
        for row, _, decision in pending:
            if not process_candidate(runner, row, (decision["client_cpu"], decision["relay_cpu"]), offline):
                return 1
    for _, paths, decision in pending:
        if not replay_complete(paths, read(paths.task / "status.json"), decision, read):
            return 1
    return finish_validation(runner, inventory, offline)
