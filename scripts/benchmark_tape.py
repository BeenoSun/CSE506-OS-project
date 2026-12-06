"""Private, instance-bound native Responses recordings for SWE-bench."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from benchmark_budget import MODEL, supported_model
from replay_private_controls import private_tape_location
from replay_tape import MAX_TAPE_BYTES, PUBLIC_API_SIGNATURE, TapeError, _private_pairs, _validate_exchange
from verify_api_usage import completed_response, digest


MAX_EXCHANGES = 128
REASONING = {"effort": "medium", "mode": "standard"}
FORMAT = "swe-bench-responses-v1"
PRACTICAL_FORMAT = "swe-bench-responses-practical-v1"
PRACTICAL_PROFILE = "native-tools-v3"
INSTANCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}__[A-Za-z0-9][A-Za-z0-9_.-]{0,99}-[1-9][0-9]{0,9}")


def _visibility(instance, exchanges, *, archive, practical=False):
    if not isinstance(instance, str) or not INSTANCE.fullmatch(instance):
        raise TapeError("invalid SWE-bench instance")
    if not isinstance(exchanges, list) or not 1 <= len(exchanges) <= MAX_EXCHANGES:
        raise TapeError("invalid benchmark exchange count")
    level = 0
    for exchange in exchanges:
        if (not isinstance(exchange, dict) or not isinstance(exchange.get("request"), dict)
                or exchange["request"].get("normalization") != PUBLIC_API_SIGNATURE):
            raise TapeError("expected public Responses request signature")
        if practical:
            wire = {k: v for k, v in exchange.items() if k != "request_components"}
        else:
            wire = exchange
        level = max(level, _validate_exchange(wire, private_controls=True, archive=archive))
        if practical:
            from benchmark_practical_match import validate_components
            validate_components(exchange.get("request_components"), exchange["request"])
        if exchange["request"]["fields"].get("model") != digest(MODEL):
            raise TapeError("benchmark request model mismatch")
        response = completed_response(exchange)
        if not supported_model(response.get("model")):
            raise TapeError("benchmark response model mismatch")
        reasoning = response.get("reasoning")
        if reasoning is None:
            reasoning = {}
        if (not isinstance(reasoning, dict) or response.get("reasoning_effort") not in (None, REASONING["effort"])
                or any(reasoning.get(key) not in (None, expected) for key, expected in REASONING.items())):
            raise TapeError("benchmark response reasoning mismatch")
    return "private_archive_only" if level == 2 else "private"


def save_tape(path, instance, exchanges, *, workflow_profile="legacy"):
    """Validate and atomically publish an owner-only tape without replacing a recording."""
    path = Path(path)
    if not private_tape_location(path, reading=False):
        raise TapeError("invalid private tape location")
    if workflow_profile not in ("legacy", PRACTICAL_PROFILE):
        raise TapeError("unknown benchmark recording profile")
    practical = workflow_profile == PRACTICAL_PROFILE
    visibility = _visibility(instance, exchanges, archive=True, practical=practical)
    tape = {"format": PRACTICAL_FORMAT if practical else FORMAT, "instance": instance, "model": MODEL, "reasoning": REASONING,
            "visibility": visibility, "exchanges": exchanges}
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            for part in json.JSONEncoder(ensure_ascii=False, separators=(",", ":"), allow_nan=False).iterencode(tape):
                data = part.encode("utf-8")
                if tmp.tell() + len(data) > MAX_TAPE_BYTES:
                    raise TapeError("tape exceeds size limit")
                tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.link(tmp.name, path)
        finally:
            os.unlink(tmp.name)


def read_tape(path, instance, *, workflow_profile=None):
    """Validate identity, controls and all exchanges before serving the first replay frame."""
    exchanges, _ = read_tape_with_digest(path, instance, workflow_profile=workflow_profile)
    return exchanges


def read_tape_with_digest(path, instance, *, workflow_profile=None):
    """Bind the validated exchanges to a digest of those same private file bytes."""
    path = Path(path)
    if not private_tape_location(path, reading=True):
        raise TapeError("invalid private tape location")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not os.path.samestat(info, path.lstat()) or not stat.S_ISREG(info.st_mode)
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
                or info.st_uid != path.parent.stat().st_uid):
            raise TapeError("private tape changed during open")
        if info.st_size > MAX_TAPE_BYTES:
            raise TapeError("tape exceeds size limit")
        raw = stream.read(MAX_TAPE_BYTES + 1)
    if len(raw) > MAX_TAPE_BYTES:
        raise TapeError("tape exceeds size limit")
    tape = json.loads(raw, object_pairs_hook=_private_pairs)
    if (not isinstance(tape, dict)
            or set(tape) != {"format", "instance", "model", "reasoning", "visibility", "exchanges"}
            or tape["format"] not in (FORMAT, PRACTICAL_FORMAT)
            or tape["instance"] != instance or tape["model"] != MODEL
            or tape["reasoning"] != REASONING):
        raise TapeError("benchmark tape identity or configuration mismatch")
    practical = tape["format"] == PRACTICAL_FORMAT
    if workflow_profile is not None and workflow_profile != (PRACTICAL_PROFILE if practical else "legacy"):
        raise TapeError("benchmark tape request matching profile mismatch")
    if tape["visibility"] != "private" or _visibility(instance, tape["exchanges"], archive=False, practical=practical) != "private":
        raise TapeError("private benchmark tape requires offline review")
    return tape["exchanges"], sha256(raw).hexdigest()
