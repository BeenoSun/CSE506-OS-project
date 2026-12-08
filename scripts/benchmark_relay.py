#!/usr/bin/env python3
"""Record or replay one native Codex SWE-bench trajectory on loopback."""
import argparse
import hashlib
from http.server import HTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import signal
import time

from benchmark_budget import BenchmarkBudget, MODEL, SAFE_BUDGET_ERRORS
from benchmark_stream import API_ERROR_PARAMETERS, upstream_api_response
from benchmark_tape import INSTANCE, MAX_EXCHANGES, PRACTICAL_PROFILE, REASONING, read_tape_with_digest, save_tape
from replay_api_budget import BudgetError
from replay_private_controls import (
    item_metadata_frame_digest, moderation_frame_digest, private_tape_location,
)
from replay_server import Handler, Session, process_info, protect_api_relay, read_api_key
from replay_tape import MAX_STREAM_BYTES, TapeError, frame_bytes, make_exchange


def billing_fields(response):
    """Extract receipt inputs in memory before validating the stream disposition."""
    if not isinstance(response, dict) or not isinstance(response.get("usage"), dict):
        return None
    return {k: response[k] for k in ("model", "service_tier", "usage", "reasoning", "reasoning_effort")
            if k in response}


def reasoning_echo(receipt):
    reasoning = receipt.get("reasoning") or {}
    if not isinstance(reasoning, dict):
        raise BudgetError("benchmark_reasoning_receipt_mismatch")
    efforts = [value for value in (reasoning.get("effort"), receipt.get("reasoning_effort"))
               if value is not None]
    mode = reasoning.get("mode")
    if any(value != "medium" for value in efforts) or mode not in (None, "standard"):
        raise BudgetError("benchmark_reasoning_receipt_mismatch")
    return {"effort": "medium" if efforts else None, "mode": mode}


class RelayBudget:
    """The serial session owns one outstanding reservation at a time."""

    def __init__(self, fd, phase):
        self.ledger = BenchmarkBudget(fd)
        self.phase = phase
        self.pending = None
        self.error = None

    def reserve(self, request):
        if self.pending is not None:
            raise BudgetError("benchmark_outstanding_request")
        try:
            self.pending, effective = self.ledger.reserve(request, phase=self.phase)
        except BudgetError as exc:
            self.error = str(exc) if str(exc) in SAFE_BUDGET_ERRORS else "invalid_benchmark_accounting"
            raise
        return effective

    def complete(self, receipt):
        try:
            amounts = self.ledger.settle(self.pending, receipt)
            self.pending = None
            return {**amounts, "reasoning_echo": reasoning_echo(receipt)}
        except BudgetError as exc:
            self.error = (str(exc) if str(exc) in SAFE_BUDGET_ERRORS or
                          str(exc) == "benchmark_reasoning_receipt_mismatch" else "invalid_benchmark_accounting")
            raise


class BenchmarkSession(Session):
    def __init__(self, args, journal):
        self.mode = args.mode
        self.workflow_profile = getattr(args, "workflow_profile", "legacy")
        self.public_api = args.mode == "record"
        self.private_controls = True
        self.local_upstream = None
        self.max_requests = args.max_requests
        self.path = args.tape
        # The isolated recorder has no need to traverse the client's checkout.
        self.workspace = str(args.workspace)
        self.workload = args.instance
        self.initial_git_head = getattr(args, "initial_git_head", None)
        self.reliability_v2 = getattr(args, "reliability_v2", False)
        self.followup09 = getattr(args, "followup09", False)
        fixed_outcomes = getattr(args, "fixed_trajectory_outcomes", None)
        self.fixed_trajectory = None
        if fixed_outcomes is not None and (not self.followup09 or self.mode != "replay"):
            raise ValueError("fixed trajectories require an offline Follow-up 09 evaluation")
        if (type(self.followup09) is not bool or self.followup09 and
                (self.reliability_v2 is not True or self.mode != "replay")):
            raise ValueError("Follow-up 09 requires corrected offline replay")
        if self.reliability_v2 and (self.public_api or self.workflow_profile != PRACTICAL_PROFILE
                or self.initial_git_head is None or getattr(args, "capture_patch_originals", False)):
            raise ValueError("reliability v2 requires a measured offline replay")
        self.tape_sha256 = None
        self.journal = journal
        self.count = self.errors = self.hosted_post_attempts = 0
        self.exchanges = []
        self.listing_witnesses = {}
        self.sealed_directory_results = {}
        self.qualified_patch_results = {}
        self.diagnostic_witnesses = {}
        self.shell_capture = None
        self.patch_capture = None
        open_sidecar = getattr(args, "compare_retained_directories", False)
        self.sealed_sidecar_available = False
        self.sealed_directory_enabled = open_sidecar and getattr(args, "listing_proof_fd", None) is None
        self.directory_projected_exchanges = 0
        self.retain_results = getattr(args, "retain_tool_results", False)
        self.result_evidence = None
        if self.retain_results:
            if not self.public_api or self.workflow_profile != PRACTICAL_PROFILE:
                raise ValueError("tool-result retention requires a fresh native recording")
            from benchmark_tool_result_evidence import ToolResultEvidence
            self.result_evidence = ToolResultEvidence()
        self.api_key = self.api_budget = None
        self.last_error_parameter = None
        if self.public_api:
            if os.path.lexists(self.path):
                raise ValueError("recording requires a fresh tape path")
            self.api_key = read_api_key(args.api_key_fd)
            self.api_budget = RelayBudget(args.api_budget_ledger_fd, args.phase)
        else:
            self.exchanges, tape_hash = read_tape_with_digest(self.path, self.workload, workflow_profile=self.workflow_profile)
            self.tape_sha256 = tape_hash
            if fixed_outcomes is not None:
                from benchmark_fixed_trajectory import FixedTrajectory
                self.fixed_trajectory = FixedTrajectory(self.exchanges, json.loads(fixed_outcomes))
            if getattr(args, "diagnose_shell_commands", None):
                from benchmark_e2e_shell_capture import ShellCapture
                self.shell_capture = ShellCapture(self.workload, self.exchanges, self.workspace,
                                                  args.diagnose_shell_commands.split(","))
            fd = getattr(args, "listing_proof_fd", None)
            if fd is not None:
                from benchmark_listing_match import load_listing_proof
                if self.workflow_profile != PRACTICAL_PROFILE or self.workload != "matplotlib__matplotlib-23987":
                    raise ValueError("unsupported historical listing proof")
                self.listing_witnesses = load_listing_proof(fd, tape_hash, self.exchanges)
            if open_sidecar:
                from benchmark_tool_result_evidence import load_sealed_tool_results
                self.sealed_directory_results = load_sealed_tool_results(
                    tape_hash, self.exchanges, self.workload, self.workspace,
                    results_fd=args.tool_results_fd, journal_fd=args.record_journal_fd)
                self.sealed_sidecar_available = True
            shell_fd = getattr(args, "shell_witness_fd", None)
            if shell_fd is not None:
                from benchmark_e2e_shell_witness import load_shell_witness
                self.diagnostic_witnesses = load_shell_witness(
                    shell_fd, instance=self.workload, tape_sha256=tape_hash, exchanges=self.exchanges, workspace=self.workspace)
            witness_fd = getattr(args, "qualified_patch_witness_fd", None)
            if witness_fd is not None:
                from benchmark_e2e_witness import load_witness_fd
                self.qualified_patch_results = load_witness_fd(
                    witness_fd, instance=self.workload, tape_sha256=tape_hash, exchanges=self.exchanges,
                    workspace=self.workspace)
                for key in self.qualified_patch_results.keys() & self.sealed_directory_results.keys():
                    if self.qualified_patch_results[key] != self.sealed_directory_results[key]:
                        raise ValueError("original and qualification patch witnesses disagree")
            if getattr(args, "capture_patch_originals", False):
                from benchmark_e2e_patch_capture import PatchCapture
                self.patch_capture = PatchCapture(self.exchanges)

    def reject(self, reason, **details):
        if self.mode == "replay":
            details["rejected_ns"] = time.monotonic_ns()
        if self.last_error_parameter in API_ERROR_PARAMETERS:
            details["api_error_parameter"] = self.last_error_parameter
        if self.api_budget and self.api_budget.error:
            details["budget_reason"] = self.api_budget.error
        super().reject(reason, **details)

    def finish(self):
        ok = self.errors == 0 and self.count > 0 and self.count == len(self.exchanges)
        if ok and self.public_api:
            try:
                save_tape(self.path, self.workload, self.exchanges, workflow_profile=self.workflow_profile)
            except (OSError, ValueError) as exc:
                self.reject("final_tape_invalid", error_type=type(exc).__name__)
                ok = False
        fields = {}
        if self.sealed_directory_enabled:
            fields["sealed_directory_projected_exchanges"] = self.directory_projected_exchanges
        if self.retain_results:
            fields["tool_result_evidence"] = {"ok": False}
            if ok and self.result_evidence is not None:
                try:
                    fields["tool_result_evidence"] = self.result_evidence.save(self.path, self.workload)
                except (OSError, ValueError, TypeError, KeyError, RecursionError):
                    pass  # The tape has already been published; report the sidecar's failure independently.
        if self.public_api:
            fields["api_budget"] = self.api_budget.ledger.summary()
        self.log("summary", ok=ok, requests=self.count, expected=len(self.exchanges),
                 errors=self.errors, outbound_post_attempts=self.hosted_post_attempts,
                 **fields, **process_info())
        return ok


class BenchmarkHandler(Handler):
    """Inherit native request matching, HTTP controls and timed offline playback."""

    def do_POST(self):
        if self.server.session.workflow_profile == PRACTICAL_PROFILE:
            from benchmark_practical_http import serve_practical
            return serve_practical(self)
        return super().do_POST()

    def capture_api_usage(self):
        receipt = self.media_observation.pop("api_response_receipt", None)
        if receipt is not None:
            self.api_usage = self.server.session.api_budget.complete(receipt)

    def record(self, body, signature, start):
        session = self.server.session
        self.api_request["reasoning"] = REASONING
        frames = self.hosted_frames
        emitted = []
        total = 0
        try:
            with upstream_api_response(body, self.headers, session.api_key, self.media_observation,
                                       private_controls=True, receipt_extractor=billing_fields) as events:
                target_headers = time.monotonic_ns() - start
                self.http_safety_treatment = self.media_observation.get("http_safety_treatment")
                self.start_stream(self.http_safety_treatment)
                actual_headers = time.monotonic_ns() - start
                for data in events:
                    offset = time.monotonic_ns() - start
                    total += len(data)
                    if not data or total > MAX_STREAM_BYTES:
                        raise TapeError("response exceeds tape limit")
                    self.capture_api_usage()
                    emitted.append(self.send_frame(data) - start)
                    frames.append((offset, data))
        finally:
            session.last_error_parameter = self.media_observation.get("api_error_parameter")
        exchange = make_exchange(signature, frames, headers_ns=target_headers, private_controls=True,
                                 http_safety_treatment=self.http_safety_treatment)
        observations = []
        for (offset, wire), (target, data), actual in zip(frames, frame_bytes(exchange), emitted, strict=True):
            if target != offset:
                raise TapeError("export changed frame timing")
            row = {"target_ns": target, "actual_ns": actual, "sha256": hashlib.sha256(data).hexdigest()}
            if wire != data:
                for field, digest in (("private_moderation_sha256", moderation_frame_digest),
                                      ("private_message_metadata_sha256", item_metadata_frame_digest)):
                    native_control = digest(wire)
                    if native_control != digest(data):
                        raise TapeError("private message metadata projection mismatch")
                    if native_control is not None:
                        row[field] = native_control
                row["wire_sha256"] = hashlib.sha256(wire).hexdigest()
                row["wire_bytes"] = len(wire)
            observations.append(row)
        return actual_headers, observations, exchange


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", required=True, choices=("record", "replay", "live"))
    parser.add_argument("--instance", required=True)
    for field in ("tape", "workspace", "journal", "ready"):
        parser.add_argument("--" + field, type=Path, required=True)
    parser.add_argument("--cpu", required=True, type=int)
    parser.add_argument("--max-requests", required=True, type=int)
    parser.add_argument("--api-key-fd", type=int)
    parser.add_argument("--api-budget-ledger-fd", type=int)
    parser.add_argument("--listing-proof-fd", type=int)
    parser.add_argument("--compare-retained-directories", action="store_true")
    parser.add_argument("--tool-results-fd", type=int)
    parser.add_argument("--record-journal-fd", type=int)
    parser.add_argument("--phase", choices=("feasibility", "screening"), default="feasibility")
    parser.add_argument("--workflow-profile", choices=("legacy", PRACTICAL_PROFILE), default="legacy")
    parser.add_argument("--initial-git-head", help="EEVDF/evaluation supervisor's verified clean initial checkout")
    qualification = parser.add_mutually_exclusive_group()
    parser.add_argument("--diagnose-shell-commands", help="private capture for fixed historical shell commands")
    parser.add_argument("--shell-witness-fd", type=int)
    parser.add_argument("--reliability-v2", action="store_true", help="check the revised offline evaluation protocol")
    parser.add_argument("--followup09", action="store_true", help="compare verified tool presentation in Follow-up 09")
    parser.add_argument("--fixed-trajectory-outcomes", help="recorded native outcome codes for an offline fixed trajectory")
    qualification.add_argument("--capture-patch-originals", action="store_true")
    qualification.add_argument("--qualified-patch-witness-fd", type=int)
    parser.add_argument("--retain-tool-results", action="store_true",
                        help="retain bounded local tool-result evidence in this recording directory")
    args = parser.parse_args(argv)
    if args.diagnose_shell_commands is not None and (args.mode != "replay" or args.initial_git_head is None
            or args.workflow_profile != PRACTICAL_PROFILE or args.capture_patch_originals or args.reliability_v2
            or not re.fullmatch(r"[0-9a-f]{64}(?:,[0-9a-f]{64})?", args.diagnose_shell_commands)):
        parser.error("private shell diagnosis requires the original native replay protocol")
    if args.reliability_v2 and (args.mode != "replay" or args.workflow_profile != PRACTICAL_PROFILE
            or args.initial_git_head is None or args.capture_patch_originals):
        parser.error("--reliability-v2 requires measured native replay and a verified initial source")
    if args.followup09 and not args.reliability_v2:
        parser.error("--followup09 requires --reliability-v2")
    if args.fixed_trajectory_outcomes is not None and not args.followup09:
        parser.error("fixed trajectories require --followup09")
    from benchmark_e2e_shell_witness import SOURCES as HISTORICAL_SHELLS
    if args.shell_witness_fd is not None and (not args.reliability_v2 or args.instance not in HISTORICAL_SHELLS
            or args.shell_witness_fd < 3 or args.shell_witness_fd in (args.qualified_patch_witness_fd,
                args.listing_proof_fd, args.tool_results_fd, args.record_journal_fd)):
        parser.error("the historical shell witness requires its original revised replay")
    comparison_fds = (args.tool_results_fd, args.record_journal_fd)
    if args.compare_retained_directories:
        if (args.mode != "replay" or args.workflow_profile != PRACTICAL_PROFILE
                or (args.listing_proof_fd is not None and args.initial_git_head is None)
                or any(fd is None or fd < 3 for fd in comparison_fds) or len(set(comparison_fds)) != 2
                or args.listing_proof_fd in comparison_fds):
            parser.error("retained directory comparison requires an original native replay and separate evidence descriptors")
    elif any(fd is not None for fd in comparison_fds):
        parser.error("evidence descriptors require an enabled replay comparison")
    if args.listing_proof_fd is not None and (args.mode != "replay" or args.listing_proof_fd < 3
            or args.workflow_profile != PRACTICAL_PROFILE or args.instance != "matplotlib__matplotlib-23987"):
        parser.error("historical listing proof needs its original native benchmark replay")
    if args.retain_tool_results and (args.mode != "record" or args.workflow_profile != PRACTICAL_PROFILE):
        parser.error("tool-result retention requires a fresh native recording")
    if not INSTANCE.fullmatch(args.instance):
        parser.error("invalid SWE-bench instance ID")
    if args.initial_git_head is not None and (args.mode != "replay" or args.workflow_profile != PRACTICAL_PROFILE
            or not re.fullmatch("[0-9a-f]{40}", args.initial_git_head)):
        parser.error("initial checkout metadata requires offline native evaluation")
    if (args.capture_patch_originals or args.qualified_patch_witness_fd is not None) and args.initial_git_head is None:
        parser.error("patch qualification requires an offline evaluation checkout")
    if args.qualified_patch_witness_fd is not None and (
            args.qualified_patch_witness_fd < 3 or args.qualified_patch_witness_fd in (*comparison_fds, args.listing_proof_fd)):
        parser.error("patch qualification witness requires a separate read-only descriptor")
    if not args.workspace.is_absolute():
        parser.error("provide the absolute workspace path used by native Codex")
    if not 1 <= args.max_requests <= MAX_EXCHANGES:
        parser.error("invalid per-session request cap")
    fds = (args.api_key_fd, args.api_budget_ledger_fd)
    if args.mode == "live" and (args.workflow_profile != PRACTICAL_PROFILE or args.tape != args.ready.parent / "unused"):
        parser.error("live sessions require the native profile and a fresh private relay directory")
    if args.mode in ("record", "live"):
        if any(fd is None or fd < 3 for fd in fds) or fds[0] == fds[1]:
            parser.error("recording needs distinct inherited key and ledger descriptors")
        protect_api_relay()
    elif fds != (None, None):
        parser.error("replay cannot receive provider credentials or a billing descriptor")
    os.umask(0o077)
    os.sched_setaffinity(0, {args.cpu})
    for path in (args.tape, args.ready, args.journal):
        if not private_tape_location(path, reading=False):
            parser.error("relay outputs require a private directory outside Git")
    if len({path.absolute() for path in (args.tape, args.ready, args.journal)}) != 3:
        parser.error("relay inputs and outputs require distinct paths")
    if os.path.lexists(args.ready):
        parser.error("ready file already exists")
    stopping = False

    def stop(signum, frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    with args.journal.open("x", encoding="utf-8") as journal:
        handler = BenchmarkHandler
        if args.mode == "live":
            from benchmark_live_relay import LiveHandler, LiveSession
            session, handler = LiveSession(args, journal), LiveHandler
        else:
            session = BenchmarkSession(args, journal)
        directory_mode = {}
        if getattr(session, "sealed_directory_enabled", False):
            from benchmark_practical_match import DIRECTORY_MATCHER_VERSION
            directory_mode = {"sealed_directory_comparison": True,
                              "sealed_directory_matcher_version": DIRECTORY_MATCHER_VERSION}
        if args.reliability_v2:
            directory_mode["reliability_v2"] = True
        if args.followup09:
            directory_mode["followup09"] = True
        if getattr(session, "fixed_trajectory", None) is not None:
            directory_mode["fixed_trajectory"] = True
        if args.capture_patch_originals:
            directory_mode["capture_patch_originals"] = True
        if args.qualified_patch_witness_fd is not None:
            directory_mode["qualified_patch_witnesses"] = True
        with HTTPServer(("127.0.0.1", 0), handler) as server:
            server.session = session
            prefix = "/" + secrets.token_hex(16) + "/v1"
            server.endpoint = prefix + "/responses"
            server.timeout = 0.15
            identity = process_info()
            session.log("server_start", source="openai_responses_api" if session.public_api else "tape",
                        instance=args.instance, model=MODEL, effort="medium", reasoning_mode="standard",
                        max_requests=args.max_requests, **({"workflow_profile": PRACTICAL_PROFILE}
                        if args.workflow_profile == PRACTICAL_PROFILE else {}),
                        **directory_mode, **identity)
            tmp = args.ready.with_suffix(args.ready.suffix + ".tmp")
            with tmp.open("x", encoding="utf-8") as f:
                json.dump({"base_url": f"http://127.0.0.1:{server.server_port}{prefix}",
                           "cpu": args.cpu, **identity}, f)
            try:
                os.link(tmp, args.ready)
            finally:
                tmp.unlink()
            while not stopping:
                server.handle_request()
        return 0 if session.finish() else 1


if __name__ == "__main__":
    raise SystemExit(main())
