"""Fixed public Responses transport with benchmark-specific usage extraction."""
from contextlib import contextmanager
import http.client
import json
import re

import replay_record as transport
from replay_http_treatment import UnsupportedTreatment, read_treatment
from replay_tape import validate_public_api_event


API_ERROR_PARAMETERS = transport.API_ERROR_PARAMETERS | {"reasoning.mode", "reasoning.effort"}
TERMINALS = {"response.completed", "response.failed", "response.incomplete", "response.canceled",
             "response.cancelled"}


def _json(payload):
    return json.loads(payload, object_pairs_hook=transport._api_json_object,
                      parse_constant=transport._invalid_json_constant)


def _http_error(response, family, observation):
    if (family != "json" or response.status not in (400, 401, 403, 404, 429)
            or response.getheader("Content-Encoding", "identity").strip().lower() != "identity"):
        return
    try:
        raw = response.read(8193)
        if len(raw) > 8192:
            return
        body = _json(raw)
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        return
    error = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error, dict) or not isinstance(error.get("code"), str):
        return
    category = transport._API_ERROR_CODES.get(error["code"])
    if category:
        observation["api_error_class"] = category
        param = error.get("param")
        if (category in ("unsupported_parameter", "unsupported_value", "invalid_value")
                and isinstance(param, str) and param in API_ERROR_PARAMETERS):
            observation["api_error_parameter"] = param


def _events(response, observation, private_controls, extract_receipt):
    """Emit original event/data lines with request-local timing supplied by the caller."""
    fields = []
    size = 0
    while True:
        try:
            line = response.readline(transport._MAX_EVENT_BYTES - size + 1)
        except (OSError, http.client.HTTPException) as error:
            raise transport.UpstreamError("upstream_transport_" + type(error).__name__) from None
        if not line:
            raise transport.UpstreamError("upstream_incomplete_event" if size else "upstream_api_missing_terminal")
        size += len(line)
        if size > transport._MAX_EVENT_BYTES:
            raise transport.UpstreamError("upstream_event_too_large")
        if line not in (b"\n", b"\r\n"):
            if line.startswith((b"event:", b"data:")):
                fields.append(line)
            continue
        data = [row[5:].rstrip(b"\r\n").removeprefix(b" ") for row in fields if row.startswith(b"data:")]
        if data:
            try:
                event = _json(b"\n".join(data))
                kind = event.get("type") if isinstance(event, dict) else None
            except (ValueError, RecursionError):
                raise transport.UpstreamError("upstream_invalid_event") from None
            if not isinstance(kind, str) or not kind.isascii():
                raise transport.UpstreamError("upstream_invalid_event")
            if kind in TERMINALS:
                receipt = extract_receipt(event.get("response"))
                if receipt is not None:
                    observation["api_response_receipt"] = receipt
                elif kind == "response.completed":
                    raise transport.UpstreamError("upstream_api_invalid_receipt")
            if any(row[6:].strip() != kind.encode("ascii") for row in fields if row.startswith(b"event:")):
                raise transport.UpstreamError("upstream_invalid_event")
            validate_public_api_event(event, private_controls=private_controls, archive=private_controls)
            yield b"".join(fields) + line
            if kind == "response.completed":
                return
        fields = []
        size = 0


@contextmanager
def upstream_api_response(request_bytes, client_headers, api_key, media_observation, *, private_controls=True,
                          receipt_extractor):
    """Post once. The caller's extractor selects validated billing fields from a terminal object."""
    if transport.has_auth_headers(client_headers):
        raise transport.UpstreamError("upstream_api_client_auth_forbidden")
    headers = {key.lower(): value for key, value in client_headers.items()}
    if headers.get("content-encoding", "identity").lower() != "identity":
        raise transport.UpstreamError("upstream_request_compressed")
    if not isinstance(api_key, str) or not re.fullmatch(r"[!-~]{1,4096}", api_key):
        raise transport.UpstreamError("upstream_api_invalid_credential")
    if not isinstance(media_observation, dict) or not callable(receipt_extractor):
        raise transport.UpstreamError("upstream_api_missing_accounting")
    outbound = {**transport._SSE_HEADERS, "Authorization": "Bearer " + api_key}
    connection = http.client.HTTPSConnection(transport._PUBLIC_API_HOST, timeout=45)
    try:
        try:
            media_observation["post_attempted"] = True
            connection.request("POST", transport._PUBLIC_API_PATH, body=request_bytes, headers=outbound)
            response = connection.getresponse()
        except (OSError, ValueError, http.client.HTTPException) as error:
            raise transport.UpstreamError("upstream_transport_" + type(error).__name__) from None
        family = transport._media_family(response)
        if response.getheader("CF-Mitigated", "").strip().lower() == "challenge":
            raise transport.UpstreamError("upstream_access_challenge", response.status, family)
        if response.status != 200:
            _http_error(response, family, media_observation)
            raise transport.UpstreamError(f"upstream_http_{response.status}", response.status, family)
        if family != "event_stream":
            raise transport.UpstreamError("upstream_not_event_stream", response.status, family)
        if response.getheader("Content-Encoding", "identity").strip().lower() != "identity":
            raise transport.UpstreamError("upstream_response_compressed", response.status, family)
        media_observation["upstream_media_family"] = family
        try:
            treatment = read_treatment(response, private_controls=private_controls)
        except UnsupportedTreatment as error:
            raise transport.UpstreamError("upstream_unsupported_http_safety_treatment", response.status, family,
                                          treatment_issue=error.issue) from None
        if treatment is not None:
            media_observation["http_safety_treatment"] = treatment
        try:
            yield _events(response, media_observation, private_controls, receipt_extractor)
        except transport.UpstreamError as error:
            error.status = response.status
            error.media_family = family
            raise
    finally:
        connection.close()
