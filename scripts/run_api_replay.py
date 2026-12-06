#!/usr/bin/env python3
"""Record one native Codex intervals repair with the public OpenAI Responses API and replay it."""
import argparse
import json
import os
from pathlib import Path
import sys

from replay_api_budget import DEFAULT_MODEL, EXTENSION_REQUESTS, MAX_REQUESTS
from restricted_workloads import API_INTERVALS_PROFILE
from run_hosted_replay import PreparationError, STAGES, ensure_private_staging, private_parent
from run_replay_trials import ROOT, run_batch, server_cpu_for, sha256, write_json
from verify_api_replay import verify_api, verify_api_recording


def run_api_pilot(output, uid, codex, cpu, server_cpu, *, task_timeout=None, max_requests=None, reference=None,
                  record_only=False, authorized_extension=False):
    if record_only and reference is not None:
        raise PreparationError("a recording requires a fresh acquisition")
    if authorized_extension and not record_only:
        raise PreparationError("the authorized extension requires one dedicated recording")
    ensure_private_staging(output, uid)
    original_sha = None
    tapes = None
    clarified_intervals = authorized_extension
    if reference is not None:
        private_parent(reference, uid)
        source = reference / "batch.json"
        original_sha = sha256(source)
        report = json.loads(source.read_text())
        if report.get("record_only") is True:
            verify_api_recording(reference)
        else:
            verify_api(reference)
        if (sha256(source) != original_sha or report.get("response_source") != "openai_responses_api"
                or report.get("public_api") is not True or report.get("model") != DEFAULT_MODEL):
            raise PreparationError("expected the original verified public API acquisition")
        tapes = report["tapes"]
        clarified_intervals = report.get("fixture_profile") == API_INTERVALS_PROFILE
        recorded_cap = report["max_model_attempts_per_agent"]
        if max_requests is not None and max_requests != recorded_cap:
            raise PreparationError("offline replay must use the recording's request limit")
        max_requests = recorded_cap
        if task_timeout is None:
            task_timeout = report["task_timeout_seconds"]

    timeout = 180 if task_timeout is None else task_timeout
    limit = EXTENSION_REQUESTS if authorized_extension else MAX_REQUESTS
    requests = limit if max_requests is None else max_requests
    if type(timeout) is not int or not 30 <= timeout <= 180:
        raise PreparationError("task timeout must be 30..180 seconds")
    if type(requests) is not int or not 2 <= requests <= limit:
        raise PreparationError(f"model request limit must be 2..{limit}")
    acquired = run_batch(output, uid, codex, cpu, server_cpu, model=DEFAULT_MODEL, task_timeout=timeout,
                         trials=STAGES[:1] if record_only else STAGES,
                         tapes_from=reference / "tapes" if reference else None,
                         expected_tapes=tapes, hosted_tool_scope=True, max_requests=requests,
                         private_controls=True, public_api=True, authorized_extension=authorized_extension,
                         clarified_intervals=clarified_intervals)
    manifest = output / "batch.json"
    report = json.loads(manifest.read_text())
    report["driver_sha256"] = report["acquisition_sha256"]["scripts/run_api_replay.py"]
    if record_only:
        report["record_only"] = True
    if original_sha is not None:
        report["reference_manifest_sha256"] = original_sha
    write_json(manifest, report)
    if not acquired:
        return False
    try:
        if reference is not None and sha256(reference / "batch.json") != original_sha:
            raise ValueError("original manifest changed during offline replay")
        if record_only:
            verify_api_recording(output)
        else:
            verify_api(output, reference=reference)
    except (OSError, KeyError, TypeError, ValueError, RuntimeError):
        report.update(ok=False, error="public_api_verification_failed")
        write_json(manifest, report)
        return False
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="new child of an owner-only staging directory")
    parser.add_argument("--uid", required=True, type=int, help="ordinary owner of the fixture and Codex processes")
    parser.add_argument("--codex", required=True, type=Path, help="installed Codex CLI")
    parser.add_argument("--cpu", type=int, default=0)
    parser.add_argument("--server-cpu", type=int, default=10)
    parser.add_argument("--task-timeout", type=int, help="30..180 seconds per task")
    parser.add_argument("--max-requests", type=int, help=f"2..{MAX_REQUESTS} actual provider attempts")
    parser.add_argument("--authorized-extension", action="store_true",
                        help="consume the one-time eight-request grant for a clarified intervals recording")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--reference", type=Path, help="run only local inference-free replay of an accepted public API batch")
    mode.add_argument("--record-only", action="store_true",
                      help="record and independently verify one task for separate offline replays")
    args = parser.parse_args()
    if os.geteuid() != 0 or args.uid <= 0 or not args.codex.is_file() or not (ROOT / "build/scx_agent").is_file():
        parser.error("requires sched_ext privileges, a non-root --uid, the built scheduler and the installed CLI")
    try:
        relay = server_cpu_for(args.cpu, args.server_cpu, os.sched_getaffinity(0))
        ok = run_api_pilot(args.output.absolute(), args.uid, args.codex.resolve(), args.cpu, relay,
                           task_timeout=args.task_timeout, max_requests=args.max_requests,
                           reference=args.reference.resolve() if args.reference else None, record_only=args.record_only,
                           authorized_extension=args.authorized_extension)
    except PreparationError as exc:
        parser.error(str(exc))
    except (OSError, KeyError, TypeError, ValueError, RuntimeError) as exc:
        print(f"API pilot preparation failed ({type(exc).__name__}).", file=sys.stderr)
        return 1
    if not ok:
        print("API pilot failed. See the private batch.json and endpoint journal.", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
