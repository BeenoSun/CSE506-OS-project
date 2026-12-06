"""Record Responses from literal loopback, the Codex backend or the public OpenAI API.

The two TLS destinations are fixed. Public API authentication is supplied by
the relay itself and never forwarded from a Codex client. No transport redirects.
"""
import hashlib
import http.client
import json
import re
from contextlib import contextmanager

from replay_http_treatment import UnsupportedTreatment, read_treatment


_UPSTREAM_HOST = "chatgpt.com"
_UPSTREAM_PATH = "/backend-api/codex/responses"
_PUBLIC_API_HOST = "api.openai.com"
_PUBLIC_API_PATH = "/v1/responses"
_QWEN_ALIASES = {"qwen3-4b-local", "qwen3.5-4b-local"}
_LOCAL_URL = re.compile(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/v1/responses")
_SSE_HEADERS = {"Content-Type": "application/json", "Accept": "text/event-stream",
                "Accept-Encoding": "identity"}
_MAX_EVENT_BYTES = 4 * 1024 * 1024
_MAX_SSE_PROBE_BYTES = 256 * 1024
MEDIA_FAMILIES = frozenset(("event_stream", "missing", "octet_stream", "html", "json", "other"))
_API_ERROR_CODES = {
    "invalid_api_key": "invalid_api_key", "insufficient_quota": "insufficient_quota",
    "rate_limit_exceeded": "rate_limit_exceeded", "model_not_found": "model_not_found",
    "unsupported_parameter": "unsupported_parameter", "unknown_parameter": "unsupported_parameter",
    "unsupported_value": "unsupported_value", "invalid_value": "invalid_value",
    "content_policy_violation": "provider_restriction", "account_deactivated": "provider_restriction",
    "unsupported_country_region_territory": "provider_restriction",
}
API_ERROR_CLASSES = frozenset(_API_ERROR_CODES.values())
API_ERROR_PARAMETERS = frozenset((
    "model", "input", "tools", "client_metadata", "stream_options", "stream_options.reasoning_summary_delivery",
    "access_programs", "prompt_cache_options", "max_output_tokens", "service_tier", "include", "reasoning",
    "text", "store",
))

# Forward only provider parameters and the client's model/session identity.
# Neither these headers nor upstream response headers enter the recording.
_CLIENT_HEADERS = (
    "authorization", "chatgpt-account-id", "user-agent", "originator",
    "openai-beta", "session_id", "conversation_id", "x-client-request-id",
    "session-id", "thread-id", "x-codex-turn-state", "x-codex-turn-metadata",
    "x-codex-window-id", "x-codex-beta-features", "x-openai-internal-codex-responses-lite",
)

_AUTH_HEADERS = frozenset(("authorization", "proxy-authorization", "cookie", "chatgpt-account-id",
                           "x-api-key", "api-key", "openai-organization", "openai-project"))


def has_auth_headers(headers):
    return not _AUTH_HEADERS.isdisjoint(name.lower() for name in headers)


class UpstreamError(RuntimeError):
    """A recording failure safe to persist as a short diagnostic."""

    def __init__(self, reason, status=None, media_family=None, *, treatment_issue=None):
        super().__init__(reason)
        self.status = status
        self.media_family = media_family
        self.treatment_issue = treatment_issue


def _upstream_headers(headers):
    incoming = {name.lower(): value for name, value in headers.items()}
    authorization = incoming.get("authorization", "")
    if not authorization.startswith("Bearer ") or not authorization[7:].strip():
        raise UpstreamError("upstream_auth_missing")
    if incoming.get("content-encoding", "identity").lower() != "identity":
        raise UpstreamError("upstream_request_compressed")
    outbound = {name: incoming[name] for name in _CLIENT_HEADERS if name in incoming}
    outbound.update(_SSE_HEADERS)
    return outbound


def _api_receipt(response):
    """Extract only the documented billing fields, independently of tape export."""
    from replay_api_budget import BudgetError, normalize_usage

    if not isinstance(response, dict):
        return None
    # A refused/incomplete response can consume billable tokens. Its native
    # disposition is checked separately before delivery and tape validation.
    billing = {key: response[key] for key in ("model", "usage", "service_tier") if key in response}
    try:
        valid = normalize_usage(billing)
    except BudgetError:
        return None
    usage = response["usage"]
    counts = {field: valid[field] for field in ("input_tokens", "output_tokens", "total_tokens")}
    for group, field, key in (("input_tokens_details", "cached_tokens", "cached_input_tokens"),
                              ("output_tokens_details", "reasoning_tokens", "reasoning_tokens")):
        if isinstance(usage.get(group), dict) and field in usage[group]:
            counts[group] = {field: valid[key]}
    receipt = {"model": valid["model"], "usage": counts}
    if response.get("service_tier") == "default":
        receipt["service_tier"] = "default"
    return receipt


def _api_json_object(pairs):
    parsed = dict(pairs)
    if len(parsed) != len(pairs):
        raise ValueError("ambiguous API event")
    return parsed


def _invalid_json_constant(_):
    raise ValueError("nonstandard JSON number")


def _model_frame(lines, blank, require_created=False, hosted=False, api_observation=None,
                 private_controls=False):
    """Discard account control events and keepalives before client delivery."""
    names = []
    data = []
    for raw in lines:
        line = raw.rstrip(b"\r\n")
        key, _, value = line.partition(b":")
        if key == b"event":
            names.append(value.strip().decode("utf-8"))
        elif key == b"data":
            data.append(value.removeprefix(b" "))
    if not data:
        return None, False
    payload = b"\n".join(data)
    parsed = None
    if payload.strip() != b"[DONE]":
        try:
            if api_observation is None:
                parsed = json.loads(payload)
            else:
                parsed = json.loads(payload, object_pairs_hook=_api_json_object,
                                    parse_constant=_invalid_json_constant)
        except (ValueError, RecursionError):
            raise UpstreamError("upstream_invalid_event") from None
        if not isinstance(parsed, dict):
            raise UpstreamError("upstream_invalid_event")
        if isinstance(parsed.get("type"), str):
            names.append(parsed["type"])
    kind = parsed.get("type") if isinstance(parsed, dict) else None
    if api_observation is not None:
        from replay_tape import validate_public_api_event

        if isinstance(kind, str) and kind in ("response.completed", "response.failed", "response.incomplete",
                                              "response.canceled", "response.cancelled"):
            receipt = _api_receipt(parsed.get("response"))
            if receipt is not None:
                api_observation["api_response_receipt"] = receipt
            elif kind == "response.completed":
                raise UpstreamError("upstream_api_invalid_receipt")
        if not isinstance(kind, str) or any(name != kind for name in names):
            raise UpstreamError("upstream_invalid_event")
        # Acquisition can retain a private, audit-only item. Replay eligibility
        # is checked independently when loading the tape for execution.
        validate_public_api_event(parsed, private_controls=private_controls, archive=private_controls)
    if isinstance(kind, str) and kind.startswith(("codex.", "account.", "rate_limits.")):
        # Codex interprets the JSON type; an optional SSE "event" label must
        # never cause a real response.metadata / completion / failure to vanish.
        if hosted and (parsed.get("safety_buffering") or isinstance(parsed.get("metadata"), dict)
                       and parsed["metadata"].get("type") == "safety_buffering"):
            raise UpstreamError("upstream_unsupported_control_envelope")
        return None, False
    if require_created and (not isinstance(parsed, dict) or parsed.get("type") != "response.created" or
                            not isinstance(parsed.get("response"), dict) or
                            any(name != "response.created" for name in names)):
        raise UpstreamError("upstream_unrecognized_sse")
    terminal = kind if hosted and isinstance(kind, str) and kind in (
        "response.completed", "response.failed", "response.incomplete", "response.cancelled", "error") else None
    if terminal == "response.completed":
        response = parsed.get("response")
        if not isinstance(response, dict) or not isinstance(response.get("id"), str) or not response["id"]:
            raise UpstreamError("upstream_invalid_completion")
    # Strip optional comments, IDs, or retry hints. The model event and data
    # fields, including multiline content, remain byte-for-byte intact.
    return b"".join(line for line in lines if line.startswith((b"event:", b"data:"))) + blank, terminal


def _events(response, probe=False, hosted=False, api_observation=None, private_controls=False):
    lines, length = [], 0
    pending = probe
    probe_bytes = 0
    while True:
        try:
            remaining = _MAX_EVENT_BYTES - length
            if pending:
                remaining = min(remaining, _MAX_SSE_PROBE_BYTES - probe_bytes)
            line = response.readline(remaining + 1)
        except (OSError, http.client.HTTPException) as error:
            raise UpstreamError("upstream_transport_" + type(error).__name__) from None
        if not line:
            if pending:
                raise UpstreamError("upstream_unrecognized_sse")
            if lines:
                raise UpstreamError("upstream_incomplete_event")
            if api_observation is not None:
                raise UpstreamError("upstream_api_missing_terminal")
            return
        if pending:
            probe_bytes += len(line)
            if probe_bytes > _MAX_SSE_PROBE_BYTES:
                raise UpstreamError("upstream_unrecognized_sse")
        if (probe and line not in (b"\n", b"\r\n") and
                not line.startswith((b"event:", b"data:", b":", b"id:", b"retry:"))):
            raise UpstreamError("upstream_unrecognized_sse")
        length += len(line)
        if length > _MAX_EVENT_BYTES:
            raise UpstreamError("upstream_event_too_large")
        if line not in (b"\n", b"\r\n"):
            lines.append(line)
            continue
        try:
            frame, terminal = _model_frame(lines, line, require_created=pending, hosted=hosted,
                                          api_observation=api_observation, private_controls=private_controls)
        except UnicodeError:
            raise UpstreamError("upstream_invalid_event") from None
        if frame is not None:
            pending = False
            yield frame
            if terminal == "response.completed":
                return  # Native Codex resolves the request at the provider's completed event.
            if terminal:
                raise UpstreamError("upstream_terminal_failure")
        lines, length = [], 0


def validate_local_upstream(local_url):
    """Return the port of an explicitly configured, anonymous loopback Responses server."""
    match = _LOCAL_URL.fullmatch(local_url) if isinstance(local_url, str) else None
    if not match or int(match[1]) > 65535:
        raise UpstreamError("upstream_invalid_local_url")
    return int(match[1])


def _leading_qwen35_instructions(body):
    """Encode only the leading role messages in Qwen3.5's single system slot."""
    items = body.get("input")
    if body.get("model") != "qwen3.5-4b-local" or not isinstance(items, list):
        return body
    sections = []
    for index, item in enumerate(items):
        if not isinstance(item, dict) or item.get("role") not in ("system", "developer"):
            continue
        # A later developer message cannot be moved ahead of observed user/tool work.
        if index != len(sections):
            raise UpstreamError("upstream_local_role_order")
        if (item.get("type", "message") != "message" or
                set(item) - {"id", "type", "role", "content", "status"}):
            raise UpstreamError("upstream_local_instruction_format")
        content = item.get("content")
        if isinstance(content, str):
            value = content
        elif (isinstance(content, list) and content and all(isinstance(part, dict) and
                  set(part) == {"type", "text"} and part["type"] == "input_text" and
                  isinstance(part["text"], str) for part in content)):
            value = "\n[Next text part]\n".join(part["text"] for part in content)
        else:
            raise UpstreamError("upstream_local_instruction_format")
        sections.append(f"[Codex {item['role']} message {index + 1}]\n{value}")
    if not sections:
        return body
    instructions = body.get("instructions", "")
    if not isinstance(instructions, str):
        raise UpstreamError("upstream_local_instruction_format")
    return {**body, "instructions": "\n\n".join([instructions, *sections]), "input": items[len(sections):]}


def _qwen_exec_request(body):
    """Advertise the measured shell operation using the local model's native JSON tools."""
    if body.get("model") not in _QWEN_ALIASES:
        return body, None, None
    body = _leading_qwen35_instructions(body)
    tools = body.get("tools", [])
    matches = [(i, tool) for i, tool in enumerate(tools)
               if isinstance(tool, dict) and tool.get("type") == "function" and tool.get("name") == "exec_command"]
    if not matches:
        return body, None, None
    if len(matches) != 1:
        raise UpstreamError("upstream_local_exec_schema")
    index, native = matches[0]
    params = native.get("parameters", {})
    if not isinstance(params, dict) or not isinstance(params.get("properties"), dict):
        raise UpstreamError("upstream_local_exec_schema")
    command = params["properties"].get("cmd")
    if (params.get("type") != "object" or params.get("required") != ["cmd"] or
            not isinstance(command, dict) or command.get("type") != "string"):
        raise UpstreamError("upstream_local_exec_schema")
    effective = {**native, "strict": True, "parameters": {"type": "object",
                 "properties": {"cmd": command}, "required": ["cmd"], "additionalProperties": False}}
    return {**body, "tools": [*tools[:index], effective, *tools[index + 1:]]}, native, effective


def _json_bytes(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def local_schema_evidence(body):
    """Fingerprints of both canonical requests and the one changed tool declaration."""
    request, native, effective = _qwen_exec_request(body)
    if native is None:
        return {}
    folded = body.get("input") is not request.get("input")
    profile = "qwen35_exec_cmd_only_leading_instructions_v1" if folded else "qwen_exec_cmd_only_v1"
    return {"profile": profile,
            "native_exec_sha256": hashlib.sha256(_json_bytes(native)).hexdigest(),
            "effective_exec_sha256": hashlib.sha256(_json_bytes(effective)).hexdigest(),
            "native_request_sha256": hashlib.sha256(_json_bytes(body)).hexdigest(),
            "effective_request_sha256": hashlib.sha256(_json_bytes(request)).hexdigest()}


def upstream_local_response(request_bytes, headers, local_url):
    """Send the local model the original history with its supported tool declaration."""
    port = validate_local_upstream(local_url)
    incoming = {name.lower(): value for name, value in headers.items()}
    if has_auth_headers(incoming):
        raise UpstreamError("upstream_local_auth_forbidden")
    if incoming.get("content-encoding", "identity").lower() != "identity":
        raise UpstreamError("upstream_request_compressed")
    parsed = json.loads(request_bytes)
    effective, _, _ = _qwen_exec_request(parsed)
    if effective is not parsed:
        request_bytes = _json_bytes(effective)
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=240)
    return _response_stream(connection, "/v1/responses", request_bytes, _SSE_HEADERS)


def upstream_response(request_bytes, headers, media_observation=None, *, private_controls=False):
    """Send this request to the fixed, authenticated Codex HTTPS endpoint."""
    outbound = _upstream_headers(headers)
    connection = http.client.HTTPSConnection(_UPSTREAM_HOST, timeout=45)
    return _response_stream(connection, _UPSTREAM_PATH, request_bytes, outbound, hosted=True,
                            media_observation=media_observation, private_controls=private_controls)


def upstream_api_response(request_bytes, client_headers, api_key, media_observation, *, private_controls=False):
    """Post the budget-approved body exactly once using the relay's in-memory credential."""
    if has_auth_headers(client_headers):
        raise UpstreamError("upstream_api_client_auth_forbidden")
    incoming = {k.lower(): v for k, v in client_headers.items()}
    if incoming.get("content-encoding", "identity").lower() != "identity":
        raise UpstreamError("upstream_request_compressed")
    if not isinstance(api_key, str) or not re.fullmatch(r"[!-~]{1,4096}", api_key):
        raise UpstreamError("upstream_api_invalid_credential")
    if not isinstance(media_observation, dict):
        raise UpstreamError("upstream_api_missing_accounting")
    outbound = {**_SSE_HEADERS, "Authorization": "Bearer " + api_key}
    connection = http.client.HTTPSConnection(_PUBLIC_API_HOST, timeout=45)
    return _response_stream(connection, _PUBLIC_API_PATH, request_bytes, outbound, hosted=True,
                            public_api=True, media_observation=media_observation,
                            private_controls=private_controls)


def _media_family(response):
    media = response.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
    if media.endswith("+json") or media == "application/json":
        return "json"
    return {"": "missing", "text/event-stream": "event_stream", "application/octet-stream": "octet_stream",
            "text/html": "html", "application/xhtml+xml": "html"}.get(media, "other")


def _observe_api_error(response, family, observation):
    """Retain only known API codes and parameter names; provider messages can contain secrets."""
    if (family != "json" or response.status not in (400, 401, 403, 404, 429)
            or response.getheader("Content-Encoding", "identity").strip().lower() != "identity"):
        return
    try:
        raw = response.read(8193)
        if len(raw) > 8192:
            return
        body = json.loads(raw, object_pairs_hook=_api_json_object, parse_constant=_invalid_json_constant)
    except (OSError, http.client.HTTPException, UnicodeError, ValueError, RecursionError):
        return
    error = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error, dict):
        return
    code, param = error.get("code"), error.get("param")
    if isinstance(code, str) and code in _API_ERROR_CODES:
        category = _API_ERROR_CODES[code]
        observation["api_error_class"] = category
        if (category in ("unsupported_parameter", "unsupported_value", "invalid_value") and
                isinstance(param, str) and param in API_ERROR_PARAMETERS):
            observation["api_error_parameter"] = param


@contextmanager
def _response_stream(connection, path, request_bytes, outbound, *, hosted=False, media_observation=None,
                     private_controls=False, public_api=False):
    try:
        try:
            if hosted and media_observation is not None:
                media_observation["post_attempted"] = True
            connection.request("POST", path, body=request_bytes, headers=outbound)
            response = connection.getresponse()
        except (OSError, ValueError, http.client.HTTPException) as error:
            raise UpstreamError("upstream_transport_" + type(error).__name__) from None
        family = _media_family(response)
        if response.getheader("CF-Mitigated", "").strip().lower() == "challenge":
            raise UpstreamError("upstream_access_challenge", response.status, family)
        if response.status != 200:
            if public_api:
                _observe_api_error(response, family, media_observation)
            raise UpstreamError(f"upstream_http_{response.status}", response.status, family)
        probe = hosted and not public_api and family in ("missing", "octet_stream")
        if family != "event_stream" and not probe:
            raise UpstreamError("upstream_not_event_stream", response.status, family)
        if response.getheader("Content-Encoding", "identity").strip().lower() != "identity":
            raise UpstreamError("upstream_response_compressed", response.status, family)
        if media_observation is not None:
            media_observation["upstream_media_family"] = family
        if hosted:
            try:
                treatment = read_treatment(response, private_controls=private_controls)
            except UnsupportedTreatment as error:
                raise UpstreamError("upstream_unsupported_http_safety_treatment", response.status, family,
                                    treatment_issue=error.issue) from None
            if treatment is not None:
                if media_observation is None:
                    raise UpstreamError("upstream_unsupported_http_safety_treatment", response.status, family,
                                        treatment_issue="treatment_capture_unavailable")
                media_observation["http_safety_treatment"] = treatment
        try:
            # Leave the body lazy: headers and each frame get distinct request-relative timestamps.
            yield _events(response, probe=probe, hosted=hosted, private_controls=private_controls,
                          api_observation=media_observation if public_api else None)
        except UpstreamError as error:
            error.media_family = family
            error.status = response.status
            raise
    finally:
        connection.close()
