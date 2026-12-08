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

from benchmark_native_catalog import CATALOG_SHA256
from benchmark_protocol import CURRENT_PROFILE as FOREGROUND_PROFILE, NATIVE_PROFILE, STABLE_NATIVE_HOME_LAYOUT

SCRIPTS = Path(__file__).resolve().parent
HASH = re.compile(r"[0-9a-f]{64}")
EVENTS = {"PreModelRequest", "PostModelRequest", "PreToolUse", "PostToolUse", "Stop"}
GRADE_STATUSES = {"accepted", "unresolved", "empty_patch", "grader_error"}
NATIVE_FAILURES = {"timeout", "native_exit", "invalid_native_workflow", "invalid_tool_cpu_accounting",
                   "foreground_measurement_invalid", "foreground_no_tool_progress",
                   "native_no_tool_progress", "native_observation_failed", "native_cli_failed",
                   "native_model_request_failed"}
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


def native_actions(rows):
    """Project completed CLI items without retaining shell text, filenames or patches."""
    if not isinstance(rows, list):
        raise ValueError("invalid_native_actions")
    actions = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("invalid_native_action")
        kind, status = row["kind"], row["status"]
        if kind not in ("command_execution", "file_change") or status not in ("completed", "failed"):
            raise ValueError("invalid_native_action")
        item = {"kind": kind, "status": status}
        if kind == "command_execution":
            if type(row.get("exit_code")) is not int:
                raise ValueError("invalid_command_exit")
            item["exit_code"] = row["exit_code"]
            hashes = ["command_sha256", "output_sha256"]
        else:
            changes = row.get("change_count")
            if not nonnegative(changes) or (status == "completed" and changes == 0):
                raise ValueError("invalid_file_change_count")
            item["change_count"] = changes
            hashes = ["changes_sha256"]
        if "decision_sha256" in row:
            hashes.append("decision_sha256")
        for key in hashes:
            digest = row.get(key)
            if not isinstance(digest, str) or not HASH.fullmatch(digest):
                raise ValueError("invalid_native_action_digest")
            item[key] = digest
        actions.append(item)
    return actions


def add_native_metrics(summary, metrics):
    from benchmark_native_metrics import ACCOUNTING, METHOD

    counts = ("shell_actions", "patch_actions", "measured_actions", "shell_cpu_ns", "patch_cpu_ns", "cpu_resolution_ns")
    if (metrics.get("method") != METHOD or metrics.get("accounting") != ACCOUNTING
            or not all(nonnegative(metrics.get(key)) for key in counts)
            or not nonnegative(metrics.get("tool_calls")) or not metrics["cpu_resolution_ns"]):
        raise ValueError("invalid_native_accounting")
    actions = summary["actions"]
    shells = sum(row["kind"] == "command_execution" for row in actions)
    if (not actions or shells != metrics["shell_actions"] or len(actions) - shells != metrics["patch_actions"]
            or len(actions) != metrics["measured_actions"] or len(actions) != metrics["tool_calls"]
            or len(actions) != summary.get("tool_calls")
            or metrics["shell_cpu_ns"] + metrics["patch_cpu_ns"] != summary["tool_cpu_ns"]):
        raise ValueError("inconsistent_native_accounting")
    summary.update({key: metrics[key] for key in counts})
    summary.update(method=METHOD, accounting=ACCOUNTING)
    if "unavailable_cli_cpu_samples" in metrics:
        missing = metrics["unavailable_cli_cpu_samples"]
        if not nonnegative(missing) or missing > len(actions) * 2:
            raise ValueError("invalid count of unavailable CLI CPU samples")
        summary["unavailable_cli_cpu_samples"] = missing


def client_summary(result):
    """Return metrics, decisions and digests suitable for comparing fresh executions."""
    summary = {"ok": result.get("ok") is True, "timed_out": result.get("timed_out") is True}
    if type(result.get("turn_completed")) is bool:
        summary["turn_completed"] = result["turn_completed"]
    for key in ("pid", "uid", "cpu", "policy", "started_ns", "finished_ns", "model_requests", "tool_calls"):
        if nonnegative(result.get(key)):
            summary[key] = result[key]
    if "affinity" in result:
        cpus = result["affinity"]
        if (not isinstance(cpus, list) or not cpus or not all(nonnegative(c) for c in cpus)
                or cpus != sorted(set(cpus)) or summary.get("cpu") != cpus[0]
                or summary.get("policy") not in (0, 7)):
            raise ValueError("invalid_evaluation_placement")
        summary["affinity"] = cpus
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
        if result["workflow_profile"] not in (FOREGROUND_PROFILE, NATIVE_PROFILE):
            raise ValueError("unexpected_workflow_profile")
        summary["workflow_profile"] = result["workflow_profile"]
    if summary.get("workflow_profile") == NATIVE_PROFILE and ("codex_sha256" in result or "catalog_sha256" in result):
        if result.get("catalog_sha256") != CATALOG_SHA256:
            raise ValueError("unexpected_native_catalog")
        summary["catalog_sha256"] = CATALOG_SHA256
    if "native_home_layout" in result:
        if summary.get("workflow_profile") != NATIVE_PROFILE or result["native_home_layout"] != STABLE_NATIVE_HOME_LAYOUT:
            raise ValueError("unexpected_native_home_layout")
        summary["native_home_layout"] = STABLE_NATIVE_HOME_LAYOUT
    if "runtime_image" in result:
        image = result["runtime_image"]
        if not isinstance(image, str) or not IMAGE.fullmatch(image):
            raise ValueError("invalid_runtime_image")
        summary["runtime_image"] = image
    if not summary["ok"]:
        if "observation_diagnostic" in result:
            from benchmark_native_session import OBSERVATION_CAUSES, OBSERVATION_SITES
            diagnostic = result["observation_diagnostic"]
            if (not isinstance(diagnostic, dict) or diagnostic.get("cause") not in OBSERVATION_CAUSES
                    or diagnostic.get("site") not in OBSERVATION_SITES):
                raise ValueError("invalid_native_observation_diagnostic")
            summary["observation_diagnostic"] = {key: diagnostic[key] for key in ("site", "cause")}
        reason = result.get("error")
        summary["reason"] = reason if isinstance(reason, str) and reason in NATIVE_FAILURES else "native_failed"
        if "workflow_counts" in result:
            counts = result["workflow_counts"]
            if not isinstance(counts, dict) or not all(nonnegative(counts.get(key)) for key in WORKFLOW_COUNTS):
                raise ValueError("invalid_workflow_counts")
            summary["workflow_counts"] = {key: counts[key] for key in WORKFLOW_COUNTS}
        if result.get("outcomes"):
            summary["outcomes"] = tool_outcomes(result["outcomes"])
        if summary.get("workflow_profile") == NATIVE_PROFILE and "actions" in result:
            summary["actions"] = native_actions(result["actions"])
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

    events = result["events"]
    if not isinstance(events, list) or not all(isinstance(value, str) and value in EVENTS for value in events):
        raise ValueError("invalid_hook_evidence")
    summary["events"] = events
    if summary.get("workflow_profile") == NATIVE_PROFILE:
        summary["actions"] = native_actions(result["actions"])
        add_native_metrics(summary, metrics)
        return summary
    commands = result["command_sha256"]
    if not isinstance(commands, list) or not all(isinstance(value, str) and HASH.fullmatch(value) for value in commands):
        raise ValueError("invalid_command_digest")
    summary["command_sha256"] = commands
    summary["outcomes"] = tool_outcomes(result["outcomes"])
    return summary


def measure(args):
    from benchmark_client import EvaluationPlacement, benchmark_prompt, run_client

    options = {"profile": args.profile} if args.profile != "legacy" else {}
    layout = getattr(args, "native_home_layout", None)
    if layout is not None:
        if args.profile != NATIVE_PROFILE or layout != STABLE_NATIVE_HOME_LAYOUT:
            raise ValueError("unexpected_native_home_layout")
        options["native_home_layout"] = layout
    evaluation_fd = getattr(args, "evaluation_fd", None)
    policy = getattr(args, "evaluation_policy", None)
    cpus = getattr(args, "evaluation_cpus", None)
    runtime_socket = getattr(args, "evaluation_socket", None)
    evaluation = None
    if any(value is not None for value in (evaluation_fd, policy, cpus, runtime_socket)):
        if (args.profile != NATIVE_PROFILE or layout != STABLE_NATIVE_HOME_LAYOUT or args.start_gate_fd is not None
                or not isinstance(cpus, str) or not re.fullmatch(r"[0-9]+(?:,[0-9]+)*", cpus)):
            raise ValueError("unexpected_evaluation_configuration")
        evaluation = EvaluationPlacement(evaluation_fd, policy, tuple(map(int, cpus.split(","))), runtime_socket)
        if evaluation.cpus[0] != args.cpu:
            raise ValueError("evaluation_cpu_mismatch")
        options["evaluation"] = evaluation
    diagnostic = getattr(args, "diagnose_shell_commands", None)
    if diagnostic is not None:
        if evaluation is None or evaluation.policy != "B1":
            raise ValueError("diagnostic_shell_capture_requires_b1_evaluation")
        options["diagnose_shell_commands"] = diagnostic
    prompt = benchmark_prompt(args.prompt_file.read_text(encoding="utf-8"))
    if args.start_gate_fd is not None:
        wait_for_start(args.start_gate_fd)
    result = run_client(workspace=args.workspace, prompt=prompt, endpoint=args.endpoint, codex=args.codex,
                        cpu=args.cpu, run_dir=args.run_dir, timeout=args.timeout, **options)
    summary = client_summary(result)
    if result.get("workflow_profile") != options.get("profile"):
        raise ValueError("requested_workflow_profile_differs")
    if summary.get("native_home_layout") != layout:
        raise ValueError("requested_native_home_layout_differs")
    if evaluation is not None and (summary.get("affinity") != list(evaluation.cpus) or
                                   summary.get("policy") != evaluation.scheduling_class):
        raise ValueError("requested_evaluation_placement_differs")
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


def grade_summary(report, *, expected_timeout=None):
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
    if "grade_reason" in report or "timeout_seconds" in report:
        if status != "unresolved" or report.get("grade_reason") != "official_test_timeout":
            raise ValueError("invalid_grade_reason")
        limit = report.get("timeout_seconds")
        if type(limit) is not int or not 1 <= limit <= 1200 or (expected_timeout is not None and limit != expected_timeout):
            raise ValueError("invalid_grade_timeout")
        run_id = report.get("official_run_id")
        if ("tests" in report or not summary.get("patch_bytes") or not isinstance(run_id, str)
                or not re.fullmatch(r"pilot-[0-9a-f]{32}", run_id)):
            raise ValueError("invalid_official_timeout_receipt")
        summary.update(grade_reason="official_test_timeout", timeout_seconds=limit)
        return summary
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
                summary = grade_summary(json.loads(receipt.read_text(encoding="utf-8")), expected_timeout=args.timeout)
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
    sub.add_argument("--evaluation-fd", type=int)
    sub.add_argument("--evaluation-policy", choices=("B1", "B2", "B3"))
    sub.add_argument("--evaluation-cpus")
    sub.add_argument("--evaluation-socket")
    from benchmark_e2e_cli_diagnostic import parse_commands
    sub.add_argument("--diagnose-shell-commands", type=parse_commands, metavar="SHA256[,SHA256]")
    sub.add_argument("--profile", choices=("legacy", FOREGROUND_PROFILE, NATIVE_PROFILE), default="legacy")
    sub.add_argument("--native-home-layout", choices=(STABLE_NATIVE_HOME_LAYOUT,))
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
