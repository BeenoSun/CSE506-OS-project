"""Check a disposable replay archive for accidental retention before publication."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
import sys

from replay_tape import (ITEM_METADATA, OPAQUE_REASONING_FIELDS, PUBLIC_API_SIGNATURE, RESPONSE_ECHO_FIELDS,
                         frame_bytes, load_tape, public_model_headers)
from replay_private_screen import PRIVATE_PATH, PRIVATE_REFERENCE, SENSITIVE_TEXT, private_moderation_payload_storable
from restricted_workloads import IMPLEMENTATIONS


SECRET_KEYS = {"authorization", "cookie", "set-cookie", "access_token", "refresh_token", "id_token",
               "api_key", "client_secret", "chatgpt-account-id", "account_id", "organization_id",
               "project_id", "email", "user_id"}
STREAM_IDENTITY_KEYS = {"session_id", "thread_id", "conversation_id", "client_metadata",
                        "installation_id", "safety_identifier", "prompt_cache_key"}
PRIVATE_NAMES = {"auth.json", "config.toml", ".env", "ready.json", "token", "credentials",
                 "state.json", ".git", ".codex", "sessions"}
TAPE_FILES = {name + ".json" for name in IMPLEMENTATIONS}
TRIAL_NAME = re.compile(r"(?:(?:record|scripted)-(?:intervals|ledger)|replay-(?:pair|intervals)-[12])\Z")
TRIAL_FILES = {"environment.json", "result.json", "run.json", "scheduler.jsonl", "scheduler.stderr",
               "source-sha256.json", "workers.jsonl", "verification.json"}
AGENT_FILES = {"acceptance.json", "fixture.json", "hooks.jsonl", "tasks.jsonl", "workspace.json"}
IMPLEMENTATION_FILES = {name for names in IMPLEMENTATIONS.values() for name in names}
PROJECTED = re.compile(r"cse506-replay-sha256:[0-9a-f]{64}\Z")


def collect_fields(value, findings, counts, stream=False):
    """Inspect decoded structures so JSON escapes cannot hide private values."""
    if isinstance(value, list):
        for item in value:
            collect_fields(item, findings, counts, stream)
        return
    if isinstance(value, str):
        for key, pattern in SENSITIVE_TEXT.items():
            if pattern.search(value):
                findings.add(key)
        if stream and (PRIVATE_PATH.search(value) or PRIVATE_REFERENCE.search(value)):
            findings.add("nonfixture_home_path")
        return
    if not isinstance(value, dict):
        return
    if "model" in value and isinstance(value.get("input"), (list, str)):
        findings.add("raw_model_request_or_echo")
    for key, item in value.items():
        if item:
            if stream and key == ITEM_METADATA:
                findings.add("unreviewed_provider_item_metadata")
            if stream and key == "encrypted_function_args":
                if isinstance(item, list) and all(isinstance(v, str) and PROJECTED.fullmatch(v) for v in item):
                    counts["projected_function_arg_fields"] += len(item)
                else:
                    findings.add("unprojected_function_args")
            if key.lower() in SECRET_KEYS or (stream and key.lower() in STREAM_IDENTITY_KEYS):
                findings.add("sensitive_field")
            if stream and key in OPAQUE_REASONING_FIELDS:
                if isinstance(item, str) and PROJECTED.fullmatch(item):
                    counts["projected_reasoning_fields"] += 1
                else:
                    findings.add("unprojected_reasoning_field")
        collect_fields(item, findings, counts, stream)
        if stream and key == "arguments" and isinstance(item, str):
            try:
                arguments = json.loads(item)
            except ValueError:
                continue
            collect_fields(arguments, findings, counts, stream)


def inspect_tape(path, findings, counts, *, private_controls=False):
    if private_controls:
        from replay_private_controls import is_archivable_control_event
        from replay_tape import load_tape_for_private_audit
        tape = load_tape_for_private_audit(path)
    else:
        tape = load_tape(path)
    if path.name != tape["workload"] + ".json":
        findings.add("fixture_tape_mismatch")
    totals = Counter()
    for exchange in tape["exchanges"]:
        raw = b"".join(data for _, data in frame_bytes(exchange))
        text = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
        totals["response_bytes"] += len(raw)
        totals["frames"] += len(exchange["frames"])
        deltas = defaultdict(list)
        for block in text.split("\n\n"):
            if not block:
                continue
            lines = block.splitlines()
            if any(line != ":" and not line.startswith(("data:", "event:")) for line in lines):
                findings.add("unexpected_sse_field")
            payload = "\n".join(line[5:].removeprefix(" ") for line in lines if line.startswith("data:"))
            if payload in ("", "[DONE]"):
                continue
            event = json.loads(payload)
            kind = event.get("type", "")
            labels = [line[6:].strip() for line in lines if line.startswith("event:")]
            if (not isinstance(kind, str) or not kind.startswith("response.")
                    or any(label not in (kind, "message") for label in labels)):
                findings.add("non_model_sse_event")
            if private_controls and tape["version"] == 2 and is_archivable_control_event(event):
                # Only this field has the owner-only scope. Every sibling goes
                # through exactly the same identity/content checks as public SSE.
                metadata = dict(event["metadata"])
                moderation = metadata.pop("openai_chatgpt_moderation_metadata")
                if not private_moderation_payload_storable(moderation):
                    findings.add("private_moderation_screen")
                counts["private_control_frames"] += 1
                collect_fields({**event, "metadata": metadata}, findings, counts, stream=True)
                continue
            envelope = event.get("response")
            if private_controls and tape["version"] == 2 and exchange["request"].get("normalization") == PUBLIC_API_SIGNATURE:
                items = envelope.get("output", []) if isinstance(envelope, dict) else [event.get("item")]
                annotated_kinds = {item["type"] for item in items if isinstance(item, dict) and item.get("metadata")}
                if annotated_kinds:
                    counts["private_item_metadata_frames"] += 1
                if "message" in annotated_kinds:
                    counts["private_message_metadata_frames"] += 1
            for container in (event, envelope):
                if isinstance(container, dict) and "headers" in container:
                    if container["headers"] != public_model_headers(container["headers"]):
                        findings.add("unreviewed_sse_headers")
            if isinstance(envelope, dict) and any(envelope.get(key) for key in RESPONSE_ECHO_FIELDS):
                findings.add("unreviewed_request_envelope")
            collect_fields(event, findings, counts, stream=True)
            if isinstance(event.get("delta"), str):
                identity = (kind, event.get("item_id"), event.get("output_index"), event.get("content_index"))
                deltas[identity].append(event["delta"])
        # A credential or path can span multiple individually harmless tokens.
        for identity, pieces in deltas.items():
            full = "".join(pieces)
            collect_fields(full, findings, counts, stream=True)
            if identity[0] == "response.function_call_arguments.delta":
                try:
                    arguments = json.loads(full)
                except ValueError:
                    continue
                collect_fields(arguments, findings, counts, stream=True)
    return {"sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "requests": len(tape["exchanges"]),
            **totals}


def expected_file(parts):
    if parts == ("origins", "interval-prefix", "batch.json"):
        return True
    if len(parts) == 1:
        return parts[0] in {"batch.json", "verification.json"}
    if parts[0] == "tapes":
        return len(parts) == 2 and parts[1] in TAPE_FILES
    if parts[0] == "streams":
        return (len(parts) == 3 and TRIAL_NAME.fullmatch(parts[1]) and
                parts[2] in {name + ".jsonl" for name in IMPLEMENTATIONS})
    if not TRIAL_NAME.fullmatch(parts[0]):
        return False
    if len(parts) == 2:
        return parts[1] in TRIAL_FILES
    if len(parts) < 4 or parts[1] != "agents" or parts[2] not in {"1", "2"}:
        return False
    return ((len(parts) == 4 and parts[3] in AGENT_FILES) or
            (len(parts) == 5 and parts[3] == "implementation" and parts[4] in IMPLEMENTATION_FILES))


def _audit_archive(directory, *, private_controls=False):
    root = Path(directory)
    findings = []
    counts = Counter()
    tapes = {}
    expected_tapes = None
    tree_digest = hashlib.sha256()
    if not root.is_dir() or root.is_symlink():
        raise ValueError("expected archive directory")
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        issues = set()
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            issues.add("nonregular_file")
        elif PRIVATE_NAMES.intersection(relative.parts):
            issues.add("private_file")
        elif path.is_dir():
            continue
        elif not expected_file(relative.parts):
            issues.add("unexpected_archive_file")
        elif path.stat().st_size > 64 * 1024 * 1024:
            issues.add("oversized_file")
        else:
            counts["files"] += 1
            try:
                with path.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").digest()
                tree_digest.update(relative.as_posix().encode() + b"\0" + digest)
                if relative.parts[0] == "tapes":
                    tapes[path.stem] = inspect_tape(path, issues, counts, private_controls=private_controls)
                elif path.suffix in {".json", ".jsonl", ".stderr", ".py", ".c", ".h", ".txt", ".log"}:
                    body = path.read_text()
                    if path.suffix == ".json":
                        obj = json.loads(body)
                        if relative.parts == ("batch.json",) and isinstance(obj, dict):
                            expected_tapes = obj.get("tapes")
                        collect_fields(obj, issues, counts)
                    elif path.suffix == ".jsonl":
                        for line in body.splitlines():
                            if line.strip():
                                collect_fields(json.loads(line), issues, counts)
                    else:
                        collect_fields(body, issues, counts, stream="implementation" in relative.parts)
                else:
                    issues.add("unexpected_file_type")
            except (ValueError, KeyError, TypeError, UnicodeError, RecursionError, OSError):
                issues.add("unreadable_or_invalid_artifact")
        if issues:
            # Untrusted evidence can include private labels in its paths as well.
            locator = hashlib.sha256(str(relative).encode()).hexdigest()[:16]
            findings.append({"path_sha256_prefix": locator, "issues": sorted(issues)})
    if expected_tapes is not None and expected_tapes != {k: v["sha256"] for k, v in tapes.items()}:
        findings.append({"issues": ["batch_tape_digests_mismatch"]})
    if not tapes:
        findings.append({"issues": ["no_valid_tapes"]})
    return {"ok": not findings, "findings": findings, "tapes": tapes, "counts": dict(counts),
            "tree_sha256": tree_digest.hexdigest(),
            "tree_hash_method": "Sorted UTF-8 relative path, NUL, binary SHA-256 of file bytes, repeated for each file.",
            "scope": "Decoded replay payloads, reassembled text deltas and retained artifacts scanned for credential signatures, private home paths in responses, raw request echoes and local capability URLs. Pattern checks do not establish the origin of arbitrary prose."}


def _publication_flags(directory):
    root = Path(directory)
    batch = root / "batch.json"
    if root.is_symlink() or batch.is_symlink() or not batch.is_file() or batch.stat().st_size > 64 * 1024 * 1024:
        return False, False
    try:
        manifest = json.loads(batch.read_text())
    except (ValueError, OSError, UnicodeError):
        return False, False
    if not isinstance(manifest, dict):
        return False, False
    return manifest.get("private_controls") is True, manifest.get("publication_status") == "withheld"


def audit_archive(directory):
    if any(_publication_flags(directory)):
        # An explicit withheld decision applies even when every control happened
        # to be public, and survives relocating the archive to another directory.
        return {"ok": False, "findings": [{"issues": ["private_archive_withheld"]}],
                "tapes": {}, "counts": {}}
    return _audit_archive(directory)


def audit_private_hosted_archive(directory):
    """Review one owner-local capture and return only nonidentifying counters."""
    if not all(_publication_flags(directory)):
        return {"ok": False, "findings": ["missing_private_archive_declaration"], "counts": {}}
    full = _audit_archive(directory, private_controls=True)
    tapes = list(full["tapes"].values())
    return {"ok": full["ok"],
            "findings": sorted({issue for item in full["findings"] for issue in item["issues"]}),
            "counts": {"files": full["counts"].get("files", 0), "tapes": len(tapes),
                       "requests": sum(t["requests"] for t in tapes), "frames": sum(t["frames"] for t in tapes),
                       "response_bytes": sum(t["response_bytes"] for t in tapes),
                       "private_control_frames": full["counts"].get("private_control_frames", 0),
                       "private_item_metadata_frames": full["counts"].get("private_item_metadata_frames", 0),
                       "private_message_metadata_frames": full["counts"].get("private_message_metadata_frames", 0)}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--output", type=Path, help="write report outside the input archive")
    args = parser.parse_args()
    if args.output and args.output.resolve().is_relative_to(args.archive.resolve()):
        parser.error("place the report outside the audited tree")
    result = audit_archive(args.archive)
    encoded = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.write_text(encoded)
    else:
        sys.stdout.write(encoded)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
