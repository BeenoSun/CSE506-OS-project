#!/usr/bin/python3
"""Send one fixed, billable Responses request and print only screened capability evidence."""
import http.client
import json
from pathlib import Path
import re
import ssl
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from probe_benchmark_model import ERROR_CODES, HOST, MODEL, open_key
from replay_http_treatment import ENABLED, FASTER_MODEL
from replay_tape import API_TERMINALS, TapeError, validate_public_api_event


PATH = "/v1/responses"
REQUEST = {"model": MODEL, "input": "Reply with OK.", "reasoning": {"mode": "standard", "effort": "medium"},
           "service_tier": "default", "store": False, "stream": True, "max_output_tokens": 128}
MODEL_RECEIPT = re.compile(re.escape(MODEL) + r"(?:-\d{4}-\d{2}-\d{2})?\Z")
LIMIT = 512 * 1024
CODES = ERROR_CODES | {"unsupported_parameter", "unsupported_value", "invalid_value", "invalid_request_error",
                       "organization_not_verified", "verification_required", "content_policy_violation",
                       "permission_denied", "invalid_model", "billing_hard_limit_reached"}


def record_error(error, result):
    if isinstance(error, dict):
        code = error.get("code")
        if isinstance(code, str) and code in CODES:
            result["provider_error_code"] = code
        param = error.get("param")
        if isinstance(param, str) and param in {*REQUEST, "reasoning.mode", "reasoning.effort"}:
            result["provider_error_parameter"] = param
        message = error.get("message")
        if isinstance(message, str) and any(term in message.lower() for term in
                ("must be verified", "verify your organization", "organization verification")):
            result["organization_verification_required"] = True


def record_usage(usage, result):
    if not isinstance(usage, dict):
        return False
    counts = {key: usage.get(key) for key in ("input_tokens", "output_tokens", "total_tokens")}
    if any(type(n) is not int or n < 0 for n in counts.values()):
        return False
    if counts["input_tokens"] + counts["output_tokens"] != counts["total_tokens"]:
        return False
    for key, fields, limit in (
            ("input_tokens_details", ("cached_tokens", "cache_write_tokens", "cache_creation_tokens"), "input_tokens"),
            ("output_tokens_details", ("reasoning_tokens",), "output_tokens")):
        details = usage.get(key)
        if details is None:
            continue
        if not isinstance(details, dict):
            return False
        screened = {field: details[field] for field in fields if field in details}
        if any(type(n) is not int or not 0 <= n <= counts[limit] for n in screened.values()):
            return False
        counts[key] = screened
    result["usage"] = counts
    return True


def event_outcome(event, result):
    if not isinstance(event, dict) or not isinstance(event.get("type"), str):
        return "unsupported_control"
    kind = event["type"]
    if kind in API_TERMINALS:
        response = event.get("response")
        record_error(response.get("error") if isinstance(response, dict) else event, result)
        return "provider_terminal_error"
    try:
        validate_public_api_event(event, private_controls=True)
    except TapeError as exc:
        if str(exc) == "public API response refused":
            return "response_refused"
        shape = getattr(exc, "api_schema_shape", {})
        if shape:
            # All three values are enumerated locally by the shared validator.
            result["schema_rejection"] = {key: shape[key] for key in ("event", "layer", "check")}
        return "unsupported_control"
    if kind != "response.completed":
        return None
    receipt = event["response"]
    if receipt.get("status") != "completed":
        return "incomplete_stream"
    model = receipt.get("model")
    if not isinstance(model, str) or not MODEL_RECEIPT.fullmatch(model):
        return "model_mismatch"
    result["response_model"] = model
    if not record_usage(receipt.get("usage"), result):
        return "invalid_usage"
    reasoning = receipt.get("reasoning") or {}
    if not isinstance(reasoning, dict):
        return "settings_mismatch"
    for key, expected in REQUEST["reasoning"].items():
        if reasoning.get(key) is not None:
            if reasoning[key] != expected:
                return "settings_mismatch"
            result["returned_reasoning_" + key] = expected
    tier = receipt.get("service_tier")
    if tier is not None:
        if tier != REQUEST["service_tier"]:
            return "settings_mismatch"
        result["returned_service_tier"] = tier
    return "inference_completed"


def read_stream(response, result):
    total = 0
    data = []
    declared = None
    while total < LIMIT:
        line = response.readline(LIMIT - total + 1)
        total += len(line)
        if not line:
            return "incomplete_stream"
        if total > LIMIT:
            break
        line = line.rstrip(b"\r\n")
        if line.startswith(b"event:"):
            declared = line[6:].lstrip(b" ")
        elif line.startswith(b"data:"):
            data.append(line[5:].lstrip(b" "))
        elif not line:
            if data:
                content = b"\n".join(data)
                if content == b"[DONE]":
                    return "incomplete_stream"
                try:
                    event = json.loads(content)
                except (ValueError, UnicodeError, RecursionError):
                    return "malformed_stream"
                if declared is not None and (not isinstance(event, dict) or not isinstance(event.get("type"), str)
                        or event["type"].encode("utf-8") != declared):
                    return "unsupported_control"
                result["event_count"] = result.get("event_count", 0) + 1
                status = event_outcome(event, result)
                if status:
                    return status
            data = []
            declared = None
        elif not line.startswith(b":"):
            return "unsupported_control"
    return "stream_limit"


def probe(key, result):
    connection = http.client.HTTPSConnection(
        HOST, timeout=30, context=ssl.create_default_context(cafile="/etc/ssl/certs/ca-certificates.crt"))
    try:
        result["responses_post_attempts"] = 1
        connection.request("POST", PATH, body=json.dumps(REQUEST).encode(),
                           headers={"Authorization": b"Bearer " + key, "Content-Type": "application/json",
                                    "Accept": "text/event-stream"})
        response = connection.getresponse()
        result["http_status"] = response.status
        if response.status != 200:
            body = response.read(16385)
            if len(body) <= 16384:
                try:
                    parsed = json.loads(body)
                except (ValueError, UnicodeError, RecursionError):
                    parsed = None
                if isinstance(parsed, dict):
                    record_error(parsed.get("error"), result)
            return {400: "invalid_request", 401: "credential_rejected", 403: "access_denied",
                    404: "model_not_visible", 429: "rate_or_quota_limit"}.get(response.status, "http_error")
        if response.getheader("Content-Type", "").partition(";")[0].strip().lower() != "text/event-stream":
            return "unexpected_content_type"
        if any(response.getheader(header) is not None for header in (ENABLED, FASTER_MODEL)):
            return "unsupported_control"
        return read_stream(response, result)
    finally:
        connection.close()


def main():
    result = {"endpoint": "https://" + HOST + PATH, "model": MODEL, "reasoning": REQUEST["reasoning"],
              "service_tier": REQUEST["service_tier"], "max_output_tokens": REQUEST["max_output_tokens"],
              "store": False, "stream": True, "native_validation": False, "responses_post_attempts": 0}
    try:
        key = open_key()
    except (KeyError, OSError, ValueError):
        result["outcome"] = "credential_setup_failed"
    else:
        try:
            result["outcome"] = probe(key, result)
        except (OSError, ValueError, RecursionError, http.client.HTTPException):
            result["outcome"] = "transport_error"
    print(json.dumps(result, sort_keys=True))
    return 0 if result["outcome"] == "inference_completed" else 1


if __name__ == "__main__":
    sys.exit(main())
