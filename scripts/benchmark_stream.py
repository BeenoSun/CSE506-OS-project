"""Fixed public Responses transport with benchmark-specific usage extraction."""
from contextlib import contextmanager
import http.client
import json
import re
import socket
from threading import Timer
import time

from benchmark_budget import MAX_OUTPUT_TOKENS, _usage_bounds

import replay_record as transport
from replay_http_treatment import UnsupportedTreatment, read_treatment
from replay_tape import validate_public_api_event


API_ERROR_PARAMETERS = transport.API_ERROR_PARAMETERS | {"reasoning.mode", "reasoning.effort"}
MAX_DRAIN_BYTES = 8 * 1024 * 1024
MAX_DRAIN_SECONDS = 5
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


def _recovery_receipt(response, cap):
    """Return only receipt fields whose values were checked for this reservation."""
    _usage_bounds(response, cap)
    if response.get("reasoning_effort") not in (None, "medium"):
        return None
    usage = response["usage"]
    counts = {k: usage[k] for k in ("input_tokens", "output_tokens", "total_tokens")}
    if "input_tokens_details" in usage:
        details = usage["input_tokens_details"]
        clean = {k: details[k] for k in ("cached_tokens", "cache_write_tokens") if k in details}
        if "cache_write_tokens_details" in details:
            clean["cache_write_tokens_details"] = {
                k: details["cache_write_tokens_details"][k] for k in ("ttl_30m_tokens", "ttl_12h_tokens")}
        counts["input_tokens_details"] = clean
    receipt = {"model": response["model"], "usage": counts}
    if response.get("service_tier") == "default":
        receipt["service_tier"] = "default"
    if response.get("reasoning") is not None:
        receipt["reasoning"] = {k: response["reasoning"][k] for k in ("mode", "effort") if k in response["reasoning"]}
    if response.get("reasoning_effort") == "medium":
        receipt["reasoning_effort"] = "medium"
    return receipt


class _PaidStream:
    """Read one provider response once. The recovery path never yields data to Codex."""

    def __init__(self, response):
        self.response = response
        self.response_id = None
        self.identity_conflict = False
        self.terminal = False
        self.remaining = None
        self.deadline = None
        self.frames = self._frames()

    def _readline(self, size):
        if self.remaining is not None:
            if self.remaining <= 0 or time.monotonic() >= self.deadline:
                raise TimeoutError
            size = min(size, self.remaining)
        line = self.response.readline(size)
        if self.remaining is not None:
            self.remaining -= len(line)
        return line

    def _frames(self):
        fields = []
        size = 0
        while True:
            try:
                line = self._readline(transport._MAX_EVENT_BYTES - size + 1)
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
                label_ok = all(row[6:].strip() == kind.encode("ascii") for row in fields if row.startswith(b"event:"))
                if kind == "response.created":
                    body = event.get("response")
                    ident = body.get("id") if isinstance(body, dict) else None
                    if self.response_id is not None or not label_ok or not isinstance(ident, str) or not ident:
                        self.identity_conflict = True
                    else:
                        self.response_id = ident
                self.terminal = kind in TERMINALS
                yield event, b"".join(fields) + line, label_ok
                if self.terminal:
                    return
            fields = []
            size = 0

    def events(self, observation, private_controls, extract_receipt):
        for event, frame, label_ok in self.frames:
            if self.terminal:
                receipt = extract_receipt(event.get("response"))
                if receipt is not None:
                    observation["api_response_receipt"] = receipt
                elif event["type"] == "response.completed":
                    raise transport.UpstreamError("upstream_api_invalid_receipt")
            if not label_ok:
                raise transport.UpstreamError("upstream_invalid_event")
            validate_public_api_event(event, private_controls=private_controls, archive=private_controls)
            yield frame

    def recover(self, request_bytes, observation, extract_receipt, wire_socket):
        if self.terminal or self.identity_conflict:
            return
        # A stalled TLS read, including a peer trickling a single line, must
        # not keep a rejected recording open indefinitely.
        def interrupt_read():
            if wire_socket is not None:
                try:
                    wire_socket.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

        self.remaining = MAX_DRAIN_BYTES
        self.deadline = time.monotonic() + MAX_DRAIN_SECONDS
        timer = Timer(MAX_DRAIN_SECONDS, interrupt_read)
        timer.daemon = True
        try:
            timer.start()
            for event, _, label_ok in self.frames:
                if not label_ok or self.identity_conflict:
                    return
                if not self.terminal:
                    continue
                body = event.get("response")
                if (not self.response_id or not isinstance(body, dict) or body.get("id") != self.response_id or
                        body.get("status") not in (None, event["type"].split(".", 1)[1])):
                    return
                cap = _json(request_bytes).get("max_output_tokens", MAX_OUTPUT_TOKENS)
                if type(cap) is not int or not 1 <= cap <= MAX_OUTPUT_TOKENS:
                    return
                screened = _recovery_receipt(body, cap)
                if screened is not None:
                    receipt = extract_receipt(screened)
                    if receipt is not None:
                        observation["api_response_receipt"] = receipt
                return
        except Exception:
            # Missing or malformed receipts leave the original reservation in
            # force. A recovery error must never replace the stream rejection.
            return
        finally:
            timer.cancel()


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
            wire_socket = connection.sock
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
        stream = _PaidStream(response)
        try:
            yield stream.events(media_observation, private_controls, receipt_extractor)
        except transport.UpstreamError as error:
            error.status = response.status
            error.media_family = family
            raise
        finally:
            stream.recover(request_bytes, media_observation, receipt_extractor, wire_socket)
    finally:
        connection.close()
