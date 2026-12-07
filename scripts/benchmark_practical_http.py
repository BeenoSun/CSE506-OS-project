"""Loopback Responses handler for the practical native benchmark protocol."""
import hashlib
import json
import os
import re
import secrets
import time

from benchmark_budget import MAX_REQUEST_BYTES, encode_request
from benchmark_diagnostics import ALLOWED
from benchmark_practical_match import component_differences, practical_request
from replay_api_budget import BudgetError
from replay_http_treatment import treatment_digest
from replay_record import UpstreamError, _api_json_object, _invalid_json_constant, has_auth_headers
from replay_server import hosted_tape_diagnostic
from replay_tape import TapeError, request_signature, signature_differences


def _reject(handler, reason, status, **details):
    handler.server.session.reject(reason, **details)
    handler.reply(status)


def _read_request(handler):
    headers = handler.headers
    encodings = headers.get_all("Content-Encoding", [])
    if headers.get_all("Transfer-Encoding") or encodings not in ([], ["identity"]):
        _reject(handler, "unsupported_request_encoding", 415)
        return None
    lengths = headers.get_all("Content-Length", [])
    if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,9}", lengths[0]):
        _reject(handler, "invalid_content_length", 413)
        return None
    length = int(lengths[0])
    if not 0 < length <= MAX_REQUEST_BYTES:
        _reject(handler, "invalid_content_length", 413)
        return None
    body = handler.rfile.read(length)
    start_ns = time.monotonic_ns()
    if len(body) != length:
        _reject(handler, "invalid_content_length", 400)
        return None
    try:
        request = json.loads(body, object_pairs_hook=_api_json_object, parse_constant=_invalid_json_constant)
    except (ValueError, RecursionError):
        _reject(handler, "invalid_request_json", 400)
        return None
    if not isinstance(request, dict) or request.get("stream") is not True:
        _reject(handler, "stream_required", 400)
        return None
    return request, start_ns


def _record(handler, request, signature, components, start_ns):
    session = handler.server.session
    # Matching is performed on a projection. The broker bills and sends the
    # unprojected native instructions, model inputs, controls and tool schemas.
    native_digest = hashlib.sha256(encode_request(request)).hexdigest()
    effective = session.api_budget.reserve(request)
    body = encode_request(effective)
    handler.api_request = {field: effective[field] for field in
                           ("model", "max_output_tokens", "store", "service_tier")}
    handler.api_request.update(native_sha256=native_digest, effective_sha256=hashlib.sha256(body).hexdigest(),
                               effective_signature_sha256=request_signature(
                                   effective, session.workspace, public_api=True)["sha256"])
    try:
        headers_ns, frames, exchange = handler.record(body, signature, start_ns)
    except Exception:
        # The stream can fail after a genuine billable terminal. Preserve the
        # initial rejection even if the ledger cannot settle the receipt.
        try:
            handler.capture_api_usage()
        except (BudgetError, OSError):
            pass
        raise
    handler.capture_api_usage()
    if handler.api_usage is None:
        raise BudgetError("missing_api_terminal_usage")
    exchange["request_components"] = components
    return headers_ns, frames, exchange


def _stream_failure(handler, exc):
    session = handler.server.session
    media = handler.media_observation
    kind = type(exc).__name__
    details = {"error_type": kind if kind in ALLOWED["error_type"] else "other_error"}
    if session.public_api:
        details["outbound_post_attempts"] = session.hosted_post_attempts + int(media.get("post_attempted") is True)
        for key in ("api_request", "api_usage", "api_observed_usage"):
            value = getattr(handler, key)
            if value is not None:
                details[key] = value
        for key in ("api_error_class", "api_error_parameter", "upstream_media_family"):
            value = media.get(key)
            if isinstance(value, str) and value in ALLOWED[key]:
                details[key] = value
    if isinstance(exc, BudgetError) and str(exc) in ALLOWED["budget_reason"]:
        details["budget_reason"] = str(exc)
    if isinstance(exc, UpstreamError):
        if type(exc.status) is int and 100 <= exc.status <= 599:
            details["upstream_status"] = exc.status
        for key, value in (("upstream_reason", str(exc)), ("upstream_media_family", exc.media_family),
                           ("treatment_issue", exc.treatment_issue)):
            if isinstance(value, str) and value in ALLOWED[key]:
                details[key] = value
    if isinstance(exc, TapeError) and session.public_api:
        details.update(hosted_tape_diagnostic(exc, handler.hosted_frames, private_controls=True))
        details.update(session.private_schema_diagnostic(exc))
    session.reject("stream_error", **details)
    handler.close_connection = True
    if not handler.streaming:
        try:
            handler.reply(502)
        except OSError:
            pass


def _tool_projection(session, request, observed, exchange, residual):
    if getattr(session, "followup09", False) and session.count > 0:
        from benchmark_f09_result import project_results
        changed = project_results(request, session.workspace, session.sealed_directory_results,
                                  session.exchanges, session.count, session.workload, session.tape_sha256,
                                  historical=session.listing_witnesses, witnessed=session.diagnostic_witnesses)
        if changed is not None:
            projected, observations = changed
            intermediate = practical_request(projected, session.workspace)
            expected = exchange["request"], exchange["request_components"]
            after = {} if intermediate == expected else _reliability_projection(
                session, projected, intermediate, exchange, residual)
            if after is not None:
                return {**after, "followup09_observations": observations,
                        "followup09_observed_signature": observed[0], "followup09_observed_components": observed[1],
                        "followup09_observed_sha256": hashlib.sha256(encode_request(observed[0])).hexdigest()}
    return _reliability_projection(session, request, observed, exchange, residual)


def _reliability_projection(session, request, observed, exchange, residual):
    """Check stream order first, then independently reconcile earlier patch/listing projections."""
    if getattr(session, "reliability_v2", False):
        from benchmark_e2e_gnu_result import project_gnu_results
        changed = project_gnu_results(request, session.workspace, session.sealed_directory_results,
                                      session.exchanges, session.count, session.workload, session.tape_sha256,
                                      historical=session.listing_witnesses,
                                      witnessed=getattr(session, "diagnostic_witnesses", {}))
        if changed is not None:
            projected, details = changed
            middle = practical_request(projected, session.workspace)
            expected = (exchange["request"], exchange["request_components"])
            after = {} if middle == expected else _original_projection(session, projected, middle, exchange, residual)
            if after is not None:
                return {**after, "gnu_order_observations": details,
                        "gnu_order_observed_signature": observed[0], "gnu_order_observed_components": observed[1],
                        "gnu_order_observed_sha256": hashlib.sha256(encode_request(observed[0])).hexdigest()}
    return _original_projection(session, request, observed, exchange, residual)


def _original_projection(session, request, observed, exchange, residual):
    """Compose independently checkable result edits and require the full sealed request."""
    expected = exchange["request"], exchange["request_components"]
    evidence = {}
    current, intermediate = request, observed
    retained = getattr(session, "sealed_directory_results", None)
    historical = getattr(session, "listing_witnesses", None)
    evaluation = getattr(session, "initial_git_head", None) is not None
    if evaluation and session.count > 0:
        from benchmark_e2e_patch_timing import project_patch_displays
        facts = {}
        qualified = getattr(session, "qualified_patch_results", {})
        entries = {**(retained or {}), **qualified} if qualified else retained or {}
        patches = project_patch_displays(request, session.workspace, entries, exchange, session.count,
                                         diagnostic=facts)
        if facts.get("signed_result_mismatches", 0):
            facts["source_sidecar_available"] = getattr(session, "sealed_sidecar_available", False)
            facts["qualified_witness_available"] = bool(qualified)
            residual["patch_timing_diagnostic"] = facts
        if patches is not None:
            evidence["patch_timing_diagnostic"] = facts
            current, evidence["patch_timing_observations"] = patches
            intermediate = practical_request(current, session.workspace)
            evidence["patch_timing_observed_signature"], evidence["patch_timing_observed_components"] = observed
            evidence["patch_timing_observed_sha256"] = hashlib.sha256(encode_request(observed[0])).hexdigest()
            if intermediate == expected:
                return evidence

    listing = None
    if historical:
        from benchmark_listing_match import historical_request
        listing = historical_request(current, session.workspace, historical, session.count)
    elif retained:
        from benchmark_practical_match import sealed_directory_request
        listing = sealed_directory_request(current, session.workspace, retained, session.count)
    if listing is not None:
        if listing[:2] == expected:
            evidence["observed_request_signature"], evidence["observed_request_components"] = intermediate
            evidence["observed_request_sha256"] = hashlib.sha256(encode_request(intermediate[0])).hexdigest()
            if historical:
                evidence["historical_listing_raw"] = listing[2]
                evidence["historical_listing_observations"] = len(listing[2])
                evidence["historical_listing_call_ids"] = [row["call_id_sha256"] for row in listing[2]]
            else:
                evidence["sealed_directory_observations"] = listing[2]
            return evidence
        intermediate = listing[:2]
    if intermediate != observed:
        residual["residual_fields"] = (signature_differences(intermediate[0], expected[0])
                                       + component_differences(intermediate[1], expected[1]))

    # Preserve the earlier per-tape order-only match. It begins at the actual
    # received request, so an unsuccessful intermediate projection cannot leak in.
    if evaluation and session.workload == "pytest-dev__pytest-5692":
        from benchmark_e2e_patch_result import TAPE, patch_display_diagnostic, patch_display_request
        if session.tape_sha256 == TAPE:
            order = patch_display_request(request, session.workspace, exchange, session.workload,
                                          session.tape_sha256, retained)
            if order is not None and order[:2] == expected:
                return {"patch_display_order": order[2], "patch_observed_signature": observed[0],
                        "patch_observed_components": observed[1],
                        "patch_observed_sha256": hashlib.sha256(encode_request(observed[0])).hexdigest()}
            residual["patch_display_diagnostic"] = patch_display_diagnostic(request, session.workspace, exchange, retained)
    return None


def serve_practical(handler):
    """Serve one strict, bounded native record/replay request. A mismatch sends no SSE."""
    session = handler.server.session
    if not handler.path.isascii() or not secrets.compare_digest(handler.path, handler.server.endpoint):
        handler.reply(404)
        return
    if session.errors:
        handler.reply(409)
        return
    if session.count >= session.max_requests:
        _reject(handler, "request_limit_reached", 429)
        return
    if has_auth_headers(handler.headers):
        _reject(handler, "unexpected_auth_headers", 400)
        return
    handler.streaming = False
    handler.hosted_frames = []
    handler.media_observation = {}
    handler.http_safety_treatment = None
    handler.api_request = handler.api_usage = handler.api_observed_usage = None
    try:
        parsed = _read_request(handler)
        if parsed is None:
            return
        request, start_ns = parsed
        signature, components = practical_request(request, session.workspace)
        diagnostics = {}
        if session.mode == "replay":
            if session.count >= len(session.exchanges):
                _reject(handler, "unexpected_extra_request", 409)
                return
            exchange = session.exchanges[session.count]
            residual = {}
            if getattr(session, "shell_capture", None) is not None:
                from benchmark_e2e_shell_capture import CAPTURE
                observations = session.shell_capture.observe(request, exchange, session.count)
                if observations:
                    diagnostics[CAPTURE] = residual[CAPTURE] = observations
            initial_head = getattr(session, "initial_git_head", None)
            if initial_head is not None and session.count == 0 and signature != exchange["request"]:
                from benchmark_e2e_git_metadata import PROOF, initial_git_match
                witness = initial_git_match(request, signature, components, exchange, session.workspace, initial_head,
                                            diagnostic=residual)
                if witness is not None:
                    diagnostics[PROOF] = witness
                    signature = exchange["request"]
            if signature != exchange["request"] or components != exchange["request_components"]:
                fixed = getattr(session, "fixed_trajectory", None)
                if fixed is None:
                    proof = _tool_projection(session, request, (signature, components), exchange, residual)
                else:
                    match = fixed.match(session.count, exchange, request, signature, components)
                    proof = {"fixed_trajectory_match": match} if match is not None else None
                if proof is not None:
                    diagnostics.update(proof)
                    signature, components = exchange["request"], exchange["request_components"]
            if signature != exchange["request"] or components != exchange["request_components"]:
                fields = signature_differences(signature, exchange["request"])
                fields.extend(component_differences(components, exchange["request_components"]))
                _reject(handler, "request_signature_mismatch", 409, fields=fields, request_components=components, **residual)
                return
            headers_ns, frames = handler.replay(exchange, start_ns)
        elif session.mode == "record" and session.public_api:
            headers_ns, frames, exchange = _record(handler, request, signature, components, start_ns)
            diagnostics.update(api_request=handler.api_request, api_usage=handler.api_usage)
        else:
            raise ValueError("invalid relay mode")
        handler.wfile.write(b"0\r\n\r\n")
        handler.wfile.flush()
        complete_ns = time.monotonic_ns()
        if handler.http_safety_treatment is not None:
            diagnostics["http_safety_treatment_sha256"] = treatment_digest(handler.http_safety_treatment)
        family = handler.media_observation.get("upstream_media_family")
        if isinstance(family, str) and family in ALLOWED["upstream_media_family"]:
            diagnostics["upstream_media_family"] = family
        if session.mode == "replay" and getattr(session, "patch_capture", None) is not None:
            observations = session.patch_capture.observe(request, session.workspace, exchange, session.count)
            if observations:
                diagnostics["patch_capture_observations"] = observations
        session.log("exchange", index=session.count, request_ns=start_ns, headers_ns=headers_ns,
                    request_sha256=hashlib.sha256(encode_request(signature)).hexdigest(),
                    request_components=components, complete_ns=complete_ns, frames=frames,
                    serving_tid=os.getpid(), cpu_affinity=sorted(os.sched_getaffinity(0)), **diagnostics)
        if "sealed_directory_observations" in diagnostics:
            session.directory_projected_exchanges += 1
        if session.mode == "record":
            session.exchanges.append(exchange)
            if getattr(session, "result_evidence", None) is not None:
                try:
                    session.result_evidence.observe(request, exchange, session.count, session.workspace,
                                                    api_key=session.api_key)
                except (ValueError, TypeError, KeyError, RecursionError):
                    session.result_evidence = None
        session.count += 1
    except Exception as exc:
        _stream_failure(handler, exc)
    finally:
        if handler.media_observation.get("post_attempted") is True:
            session.hosted_post_attempts += 1
        handler.hosted_frames = []
