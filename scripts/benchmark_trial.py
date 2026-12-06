#!/usr/bin/env python3
"""Run one unprivileged stage of a Follow-up 07 benchmark trial."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import select
import stat
import subprocess
import sys
import tempfile

from benchmark_protocol import CURRENT_PROFILE as FOREGROUND_PROFILE

SCRIPTS = Path(__file__).resolve().parent
HASH = re.compile(r"[0-9a-f]{64}")
EVENTS = {"PreModelRequest", "PostModelRequest", "PreToolUse", "PostToolUse", "Stop"}
GRADE_STATUSES = {"accepted", "unresolved", "empty_patch", "grader_error"}
NATIVE_FAILURES = {"timeout", "native_exit", "invalid_native_workflow", "invalid_tool_cpu_accounting",
                   "foreground_measurement_invalid", "foreground_no_tool_progress"}
CONFIG = {"model": "gpt-6.2-sol", "effort": "medium", "mode": "standard"}
WORKFLOW_COUNTS = ("denied_shell_attempts", "opened_shells", "completed_shell_hooks", "phase_overlaps",
                   "shell_cli_completions", "file_change_cli_completions", "unfinished_at_stop")
IMAGE = re.compile(r"swebench/sweb\.eval\.x86_64\.[a-z0-9_.-]+@sha256:[0-9a-f]{64}")


def nonnegative(value):
    return type(value) is int and value >= 0


def tool_outcomes(outcomes):
    screened = []
    if not isinstance(outcomes, list):
        raise ValueError("invalid_tool_outcomes")
    for outcome in outcomes:
        digest = outcome["output_sha256"]
        if not isinstance(digest, str) or not HASH.fullmatch(digest) or type(outcome["exit_code"]) is not int:
            raise ValueError("invalid_tool_outcome")
        screened.append({"exit_code": outcome["exit_code"], "output_sha256": digest})
    return screened


def client_summary(result):
    """Return metrics, decisions and digests suitable for comparing fresh executions."""
    summary = {"ok": result.get("ok") is True, "timed_out": result.get("timed_out") is True}
    for key in ("pid", "uid", "cpu", "policy", "started_ns", "finished_ns", "model_requests", "tool_calls"):
        if nonnegative(result.get(key)):
            summary[key] = result[key]
    if type(result.get("returncode")) is int:
        summary["returncode"] = result["returncode"]
    if summary["ok"] or "codex_sha256" in result:
        if any(result.get(key) != expected for key, expected in CONFIG.items()):
            raise ValueError("unexpected_native_configuration")
        digest = result["codex_sha256"]
        if not isinstance(digest, str) or not HASH.fullmatch(digest):
            raise ValueError("invalid_executable_digest")
        summary.update(CONFIG, codex_sha256=digest)
    if "workflow_profile" in result:
        if result["workflow_profile"] != FOREGROUND_PROFILE:
            raise ValueError("unexpected_workflow_profile")
        summary["workflow_profile"] = FOREGROUND_PROFILE
    if "runtime_image" in result:
        image = result["runtime_image"]
        if not isinstance(image, str) or not IMAGE.fullmatch(image):
            raise ValueError("invalid_runtime_image")
        summary["runtime_image"] = image
    if not summary["ok"]:
        reason = result.get("error")
        summary["reason"] = reason if isinstance(reason, str) and reason in NATIVE_FAILURES else "native_failed"
        if "workflow_counts" in result:
            counts = result["workflow_counts"]
            if not isinstance(counts, dict) or not all(nonnegative(counts.get(key)) for key in WORKFLOW_COUNTS):
                raise ValueError("invalid_workflow_counts")
            summary["workflow_counts"] = {key: counts[key] for key in WORKFLOW_COUNTS}
        if result.get("outcomes"):
            summary["outcomes"] = tool_outcomes(result["outcomes"])
        return summary

    metrics = result["metrics"]
    for key in ("tool_cpu_ns", "wall_ns", "llm_to_tool", "tool_to_llm"):
        value = metrics[key]
        if not nonnegative(value):
            raise ValueError("invalid_scalar_metric")
        summary[key] = value
    if summary["wall_ns"] == 0:
        raise ValueError("invalid_wall_interval")
    summary["C"] = summary["tool_cpu_ns"] / summary["wall_ns"]
    summary["F"] = (summary["llm_to_tool"] + summary["tool_to_llm"]) * 60_000_000_000 / summary["wall_ns"]

    commands, outcomes, events = result["command_sha256"], result["outcomes"], result["events"]
    if not all(isinstance(value, list) for value in (commands, outcomes, events)):
        raise ValueError("invalid_native_evidence")
    if not all(isinstance(value, str) and HASH.fullmatch(value) for value in commands):
        raise ValueError("invalid_command_digest")
    if not all(isinstance(value, str) and value in EVENTS for value in events):
        raise ValueError("invalid_hook_evidence")
    summary["events"] = events
    summary["command_sha256"] = commands
    summary["outcomes"] = tool_outcomes(outcomes)
    return summary


def measure(args):
    from benchmark_client import benchmark_prompt, run_client

    prompt = benchmark_prompt(args.prompt_file.read_text(encoding="utf-8"))
    if args.start_gate_fd is not None:
        wait_for_start(args.start_gate_fd)
    profile = {"profile": args.profile} if args.profile == FOREGROUND_PROFILE else {}
    result = run_client(workspace=args.workspace, prompt=prompt, endpoint=args.endpoint, codex=args.codex,
                        cpu=args.cpu, run_dir=args.run_dir, timeout=args.timeout, **profile)
    summary = client_summary(result)
    if result.get("workflow_profile") != profile.get("profile"):
        raise ValueError("requested_workflow_profile_differs")
    return summary, 0 if summary["ok"] else 1


def wait_for_start(fd):
    """Consume one launch token before the native measurement interval."""
    if fd < 3:
        raise ValueError("invalid_start_gate")
    try:
        if not stat.S_ISFIFO(os.fstat(fd).st_mode) or fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE != os.O_RDONLY:
            raise ValueError("invalid_start_gate")
        if not select.select([fd], [], [], 120)[0] or os.read(fd, 1) != b"1":
            raise ValueError("start_gate_closed_or_expired")
    finally:
        os.close(fd)


def grade_summary(report):
    status = report["status"]
    if status not in GRADE_STATUSES:
        raise ValueError("invalid_grader_status")
    summary = {"ok": status == "accepted", "status": status}
    if "patch_sha256" in report:
        digest = report["patch_sha256"]
        if not isinstance(digest, str) or not HASH.fullmatch(digest) or not nonnegative(report.get("patch_bytes")):
            raise ValueError("invalid_patch_receipt")
        summary.update(patch_sha256=digest, patch_bytes=report["patch_bytes"])
    if status == "accepted" and not summary.get("patch_bytes"):
        raise ValueError("missing_accepted_patch")
    for name in ("FAIL_TO_PASS", "PASS_TO_PASS"):
        suite = report.get("tests", {}).get(name)
        if suite is not None:
            counts = {key: suite[key] for key in ("expected", "passed", "failed")}
            if not all(nonnegative(value) for value in counts.values()):
                raise ValueError("invalid_test_counts")
            summary.setdefault("tests", {})[name] = counts
    return summary


def grader_stage(args):
    stage = "checkout" if args.stage == "restore" else args.stage
    command = [sys.executable, "-E", "-s", str(SCRIPTS / "benchmark_grader.py"), stage,
               "--state", str(args.state), "--workspace", str(args.workspace)]
    if stage == "prepare":
        command.extend(("--instance", args.instance))
    if stage == "grade":
        command.extend(("--output", str(args.output), "--grader-python", str(args.grader_python),
                        "--harness-source", str(args.harness_source), "--timeout", str(args.timeout)))
    # The official grader and git can print arbitrary checkout contents or exceptions.
    # Keep their output off the screened status stream.
    with tempfile.TemporaryFile() as private_log:
        status = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=private_log, stderr=private_log,
                                close_fds=True).returncode
        if stage == "grade":
            receipt = args.output / "result.json"
            if receipt.is_file():
                summary = grade_summary(json.loads(receipt.read_text(encoding="utf-8")))
                expected_status = {"accepted": 0, "unresolved": 1, "empty_patch": 1, "grader_error": 2}
                if status != expected_status[summary["status"]]:
                    raise ValueError("inconsistent_grader_exit")
                return summary, status
    return {"ok": status == 0, "status": stage + ("_completed" if status == 0 else "_failed")}, 0 if status == 0 else 2


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    stages = root.add_subparsers(dest="stage", required=True)
    for stage in ("prepare", "restore", "grade"):
        sub = stages.add_parser(stage)
        sub.add_argument("--state", type=Path, required=True)
        sub.add_argument("--workspace", type=Path, required=True)
        if stage == "prepare":
            sub.add_argument("--instance", required=True)
        if stage == "grade":
            for flag in ("output", "grader-python", "harness-source"):
                sub.add_argument("--" + flag, type=Path, required=True)
            sub.add_argument("--timeout", type=int, default=600)
    sub = stages.add_parser("measure")
    for flag in ("workspace", "prompt-file", "codex", "run-dir"):
        sub.add_argument("--" + flag, type=Path, required=True)
    sub.add_argument("--endpoint", required=True)
    sub.add_argument("--cpu", type=int, required=True)
    sub.add_argument("--timeout", type=int, default=1200)
    sub.add_argument("--start-gate-fd", type=int)
    sub.add_argument("--profile", choices=("legacy", FOREGROUND_PROFILE), default="legacy")
    return root


def main(argv=None):
    args = parser().parse_args(argv)
    os.umask(0o077)
    if os.geteuid() == 0:
        print(json.dumps({"ok": False, "reason": "worker_requires_unprivileged_uid"}))
        return 2
    try:
        summary, code = measure(args) if args.stage == "measure" else grader_stage(args)
    except (KeyError, TypeError, ValueError, OSError, RuntimeError, subprocess.SubprocessError):
        summary, code = {"ok": False, "reason": args.stage + "_error"}, 2
    print(json.dumps(summary, sort_keys=True, allow_nan=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
