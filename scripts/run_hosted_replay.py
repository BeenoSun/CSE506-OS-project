#!/usr/bin/env python3
"""Record the public intervals repair using hosted Codex, then replay it offline."""
import argparse
import json
import os
from pathlib import Path
import re
import stat
import sys

from audit_replay_artifacts import audit_archive
from run_replay_trials import REPLAY_MODEL, ROOT, run_batch, server_cpu_for, sha256, write_json
from verify_hosted_replay import verify_hosted


STAGES = (
    ("record-intervals", "record", ("intervals",)),
    ("replay-intervals-1", "replay", ("intervals",)),
)


class PreparationError(ValueError):
    """Public setup diagnostic containing no request, credential or response data."""


def private_parent(directory, uid):
    parent = directory.parent.stat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != uid or parent.st_mode & 0o077:
        raise PreparationError("use a private parent directory owned by the Codex user (mktemp -d)")
    if directory.resolve().is_relative_to(ROOT.resolve()):
        raise PreparationError("keep acquisition in private staging outside the repository")


def ensure_private_staging(output, uid):
    """The unprivileged client needs to traverse the output's enclosing directory."""
    if output.exists() or output.is_symlink():
        raise PreparationError("choose a new output directory")
    private_parent(output, uid)


def run_focused(output, uid, codex, cpu, server_cpu, *, model=None, task_timeout=None, reference=None,
                max_requests=None, private_controls=False):
    ensure_private_staging(output, uid)
    origin_digest = None
    tape_digests = None
    verification_options = {"private_controls": True} if private_controls else {}
    if reference is not None:
        if private_controls:
            private_parent(reference, uid)
        origin = reference / "batch.json"
        origin_digest = sha256(origin)
        # Verify the accepted hosted recording before any recorded command can execute.
        verify_hosted(reference, **verification_options)
        if (not private_controls and not audit_archive(reference)["ok"]) or sha256(origin) != origin_digest:
            raise PreparationError("hosted reference changed or did not pass the archive audit")
        original = json.loads(origin.read_text())
        if bool(original.get("private_controls")) != private_controls:
            raise PreparationError("selected control privacy mode differs from the original recording")
        if model is not None and model != original["model"]:
            raise PreparationError("replay model must match the hosted recording")
        model = original["model"]
        tape_digests = original["tapes"]
        if task_timeout is None:
            task_timeout = original["task_timeout_seconds"]
        if max_requests is None:
            max_requests = original.get("max_model_attempts_per_agent", 16)
    model = REPLAY_MODEL if model is None else model
    task_timeout = 180 if task_timeout is None else task_timeout
    if not re.fullmatch(r"gpt-[A-Za-z0-9][A-Za-z0-9._-]{0,89}", model):
        raise PreparationError("expected an OpenAI gpt-* model slug")
    if type(task_timeout) is not int or not 30 <= task_timeout <= 180:
        raise PreparationError("task timeout must be 30..180 seconds")
    cap = 15 if reference is None else 16
    max_requests = cap if max_requests is None else max_requests
    if type(max_requests) is not int or not 2 <= max_requests <= cap:
        raise PreparationError(f"model request limit must be 2..{cap}")

    driver = Path(__file__).resolve()
    driver_digest = sha256(driver)
    acquired = run_batch(output, uid, codex, cpu, server_cpu, model=model, task_timeout=task_timeout,
                         trials=STAGES, tapes_from=reference / "tapes" if reference else None,
                         expected_tapes=tape_digests, hosted_tool_scope=True, max_requests=max_requests,
                         private_controls=private_controls)
    manifest = output / "batch.json"
    report = json.loads(manifest.read_text())
    report["driver_sha256"] = driver_digest
    report["acquisition_sha256"]["scripts/run_hosted_replay.py"] = driver_digest
    if origin_digest is not None:
        report["reference_manifest_sha256"] = origin_digest
    write_json(manifest, report)
    if not acquired:
        return False
    try:
        if sha256(driver) != driver_digest or report["state_after"]["state"] != "disabled":
            raise ValueError("acquisition changed or cleanup failed")
        if reference is not None and sha256(reference / "batch.json") != origin_digest:
            raise ValueError("reference manifest changed during replay")
        verify_hosted(output, reference=reference, **verification_options)
        if not private_controls and not audit_archive(output)["ok"]:
            raise ValueError("archive privacy audit failed")
    except (OSError, KeyError, TypeError, ValueError, RuntimeError):
        report.update(ok=False, error="hosted_verification_or_privacy_audit_failed")
        write_json(manifest, report)
        return False
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path,
                        help="fresh directory under a private staging directory owned by --uid")
    parser.add_argument("--uid", required=True, type=int, help="ordinary Codex and endpoint user")
    parser.add_argument("--codex", required=True, type=Path, help="installed Codex CLI")
    parser.add_argument("--cpu", type=int, default=0)
    parser.add_argument("--server-cpu", type=int, default=10)
    parser.add_argument("--model", help="hosted OpenAI model (default: " + REPLAY_MODEL + ")")
    parser.add_argument("--task-timeout", type=int, help="seconds per task, from 30 to 180")
    parser.add_argument("--max-requests", type=int,
                        help="hosted POST limit (2..15); offline replay inherits the recording's limit")
    parser.add_argument("--private-controls", action="store_true",
                        help="preserve native provider controls for local replay; withhold the entire archive")
    parser.add_argument("--reference", type=Path, help="replay one verified hosted archive without sign-in or inference")
    args = parser.parse_args()
    if os.geteuid() != 0 or args.uid <= 0:
        parser.error("sched_ext requires root and a non-root --uid for Codex")
    if not args.codex.is_file() or not (ROOT / "build/scx_agent").is_file():
        parser.error("missing Codex executable or scheduler build")
    try:
        relay = server_cpu_for(args.cpu, args.server_cpu, os.sched_getaffinity(0))
        ok = run_focused(args.output.absolute(), args.uid, args.codex.resolve(), args.cpu, relay,
                         model=args.model, task_timeout=args.task_timeout, max_requests=args.max_requests,
                         private_controls=args.private_controls,
                         reference=args.reference.resolve() if args.reference else None)
    except PreparationError as exc:
        parser.error(str(exc))
    except (OSError, KeyError, TypeError, ValueError, RuntimeError) as exc:
        # Third-party response data and file contents never enter runner diagnostics.
        print(f"Hosted run preparation failed ({type(exc).__name__}).", file=sys.stderr)
        return 1
    if not ok:
        print("Hosted acquisition failed. Inspect the private batch.json and endpoint journal.", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
