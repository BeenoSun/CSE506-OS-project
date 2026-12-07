"""Project a private Follow-up 07 relay journal into bounded public error counts."""
from collections import Counter, defaultdict
import json
import os
import re
import stat

from benchmark_budget import SAFE_BUDGET_ERRORS
from benchmark_practical_match import COMPONENT_LABELS
from benchmark_stream import API_ERROR_PARAMETERS
from benchmark_tape import MAX_EXCHANGES
from replay_http_treatment import TREATMENT_ISSUES
from replay_private_controls import ARCHIVE_REJECTION_CODES
from replay_record import API_ERROR_CLASSES, MEDIA_FAMILIES
from replay_server import SAFE_TRANSPORT_ERRORS, SAFE_UPSTREAM_ERRORS, _TAPE_REASONS, tape_error_category
from replay_tape import KNOWN_FIELDS


ALLOWED = {
    "reason": frozenset("""
        stream_error request_limit_reached unexpected_auth_headers unsupported_request_encoding
        invalid_content_length stream_required unexpected_extra_request request_signature_mismatch
        final_tape_invalid invalid_request_json
    """.split()),
    "error_type": frozenset("""
        TapeError BudgetError UpstreamError ValueError TypeError OSError TimeoutError BrokenPipeError
        ConnectionResetError JSONDecodeError UnicodeDecodeError other_error
    """.split()),
    "api_error_class": API_ERROR_CLASSES,
    "api_error_parameter": API_ERROR_PARAMETERS,
    "budget_reason": SAFE_BUDGET_ERRORS | {"benchmark_reasoning_receipt_mismatch",
                                          "invalid_benchmark_accounting", "missing_api_terminal_usage"},
    "upstream_reason": SAFE_UPSTREAM_ERRORS | {"upstream_transport_" + kind for kind in SAFE_TRANSPORT_ERRORS}
                       | {f"upstream_http_{status}" for status in range(100, 600)},
    "upstream_media_family": MEDIA_FAMILIES,
    "tape_error_category": {tape_error_category(reason) for reason in _TAPE_REASONS} | {"other_tape_error"},
    "private_moderation_rejection": ARCHIVE_REJECTION_CODES,
    "treatment_issue": TREATMENT_ISSUES,
}
MAX_JOURNAL = 64 * 1024 * 1024
MAX_LINE = 8 * 1024 * 1024
SIGNATURE_LABELS = KNOWN_FIELDS | COMPONENT_LABELS | {"other_fields", "prompt_cache_key", "input_type", "input_length", "signature"}
INPUT_POSITION = re.compile(r"input\[(0|[1-9][0-9]{0,3})\]")
MAX_SIGNATURE_LABELS = 64
PATCH_TIMING_COUNTS = ("direct_patch_results", "signed_result_mismatches", "missing_originals",
                       "unrecognized_current", "unrecognized_original", "unrelated_differences",
                       "proved_durations", "proved_orders", "projected_results")


def _count_signature_fields(report, fields, category="signature_mismatch_fields"):
    if not isinstance(fields, list):
        return
    counts = report["categories"][category]
    omitted = 0
    for field in fields:
        if not isinstance(field, str):
            omitted += 1
            continue
        position = INPUT_POSITION.fullmatch(field)
        if (field not in SIGNATURE_LABELS and not (position and int(position[1]) <= 4095)
                or len(counts) >= MAX_SIGNATURE_LABELS and field not in counts):
            omitted += 1
            continue
        counts[field] += 1
    if omitted:
        report["signature_mismatch_omitted_count"] = report.get("signature_mismatch_omitted_count", 0) + omitted


def _e2e_divergence(report, row):
    """Copy only known field names, exact finite labels and bounded counts."""
    from benchmark_e2e_git_metadata import BOOLS, ENUMS, TURN_CONTEXT_FIELDS

    reason = row.get("initial_git_check")
    if isinstance(reason, str) and reason in {"workspace_differs_from_clean_pin", "git_projection_did_not_match",
                                               "git_projection_matched_unreviewed_shape"}:
        report["initial_git_check"] = reason
        report["initial_git_diagnostic_count"] = report.get("initial_git_diagnostic_count", 0) + 1
        count = row.get("initial_git_unknown_key_count")
        if type(count) is int and 0 <= count <= 64:
            report["initial_git_unknown_key_count"] = count
        fields = row.get("initial_git_unreviewed_known_fields")
        if isinstance(fields, list):
            known = set(ENUMS) | TURN_CONTEXT_FIELDS | BOOLS | {"window_number", "tool_namespaces_info"}
            report["initial_git_unreviewed_known_fields"] = sorted({v for v in fields if isinstance(v, str)} & known)
    raw = row.get("patch_display_diagnostic")
    if not isinstance(raw, dict) or type(raw.get("input_index")) is not int or raw["input_index"] != 21:
        return
    safe = {"input_index": 21}
    for field, choices in (("item_kind", {"custom_tool_call_output", "function_call_output", "custom_tool_call",
                                         "function_call", "message", "other"}),
                           ("wrapper_kind", {"json", "timed_text", "unrecognized"})):
        if isinstance(raw.get(field), str) and raw[field] in choices:
            safe[field] = raw[field]
    for field in ("direct_patch_call", "historical_result_equal", "retained_order_equal", "retained_nonpath_bytes_equal"):
        if type(raw.get(field)) is bool:
            safe[field] = raw[field]
    for field, allowed in (("verified_success_paths", (0, 3)), ("matching_display_orders", range(7))):
        if type(raw.get(field)) is int and raw[field] in allowed:
            safe[field] = raw[field]
    report["patch_display_diagnostic"] = safe
    report["patch_display_diagnostic_count"] = report.get("patch_display_diagnostic_count", 0) + 1


def _count_patch_comparisons(report, row):
    raw = row.get("patch_timing_diagnostic")
    if not isinstance(raw, dict):
        return
    counts = report.setdefault("patch_timing_diagnostic", {})
    available = raw.get("source_sidecar_available")
    if type(available) is bool:
        key = "exchanges_with_sidecar" if available else "exchanges_without_sidecar"
        counts[key] = counts.get(key, 0) + 1
    if raw.get("qualified_witness_available") is True:
        counts["exchanges_with_qualification_witness"] = counts.get("exchanges_with_qualification_witness", 0) + 1
    for key in PATCH_TIMING_COUNTS:
        value = raw.get(key)
        if type(value) is int and 0 <= value <= 4096:
            counts[key] = counts.get(key, 0) + value


def relay_diagnostics(journal_path):
    """Only a consistent final summary can establish the outbound request count."""
    categories = defaultdict(Counter)
    report = dict(journal_status="incomplete", exchange_count=0, divergence_count=0, categories=categories)
    try:
        fd = os.open(journal_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        report["journal_status"] = "unavailable"
        return report
    summary = None
    mode = None
    observed_outbound = 0
    try:
        with os.fdopen(fd, "rb") as journal:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_JOURNAL:
                raise ValueError
            total = 0
            while line := journal.readline(MAX_LINE + 1):
                total += len(line)
                if len(line) > MAX_LINE or total > MAX_JOURNAL or summary is not None:
                    raise ValueError
                if not line.endswith(b"\n"):
                    return report
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError
                if row.get("type") == "server_start":
                    if mode is not None or (row.get("mode"), row.get("source")) not in (
                        ("record", "openai_responses_api"), ("replay", "tape")
                    ):
                        raise ValueError
                    mode = row["mode"]
                elif mode is None or row.get("mode") != mode:
                    raise ValueError
                elif row.get("type") == "exchange":
                    report["exchange_count"] += 1
                    if mode == "replay":
                        # These are relay observations; the native verifier separately validates both wire hashes.
                        for proof, tally in (("initial_git_enrichment", "relay_initial_git_matched_exchanges"),
                                             ("patch_display_order", "relay_patch_display_matched_exchanges")):
                            if isinstance(row.get(proof), dict):
                                report[tally] = report.get(tally, 0) + 1
                        if isinstance(row.get("patch_timing_observations"), list) and row["patch_timing_observations"]:
                            key = "relay_patch_timing_matched_exchanges"
                            report[key] = report.get(key, 0) + 1
                            _count_patch_comparisons(report, row)
                        captures = row.get("patch_capture_observations")
                        if isinstance(captures, list) and 0 < len(captures) <= 128:
                            key = "qualification_signed_patch_items"
                            report[key] = report.get(key, 0) + len(captures)
                elif row.get("type") == "divergence":
                    report["divergence_count"] += 1
                    if mode == "replay" and row.get("reason") == "request_signature_mismatch":
                        _count_signature_fields(report, row.get("fields"))
                        if "initial_git_check" in row or "patch_display_diagnostic" in row:
                            _e2e_divergence(report, row)
                        _count_patch_comparisons(report, row)
                        if "residual_fields" in row:
                            _count_signature_fields(report, row["residual_fields"], "residual_signature_mismatch_fields")
                    if "outbound_post_attempts" in row:
                        attempts = row["outbound_post_attempts"]
                        if type(attempts) is not int or not 0 <= attempts <= MAX_EXCHANGES:
                            raise ValueError
                        observed_outbound = max(observed_outbound, attempts)
                    for field, choices in ALLOWED.items():
                        value = row.get(field)
                        if isinstance(value, str) and value in choices:
                            categories[field][value] += 1
                    status = row.get("upstream_status")
                    if type(status) is int and 100 <= status <= 599:
                        categories["upstream_status"][str(status)] += 1
                elif row.get("type") == "summary":
                    summary = row
        if summary is None:
            return report
        counts = (summary.get("requests"), summary.get("errors"), summary.get("outbound_post_attempts"))
        if (type(summary.get("ok")) is not bool
                or any(type(n) is not int or not 0 <= n <= MAX_EXCHANGES + 1 for n in counts)
                or counts[:2] != (report["exchange_count"], report["divergence_count"])
                or counts[2] < observed_outbound or (mode == "record" and counts[2] < counts[0])
                or (mode == "replay" and counts[2] != 0)):
            raise ValueError
        report.update(journal_status="complete", outbound_post_attempts=counts[2])
    except (OSError, ValueError, RecursionError):
        report["journal_status"] = "invalid"
    return report
