#!/usr/bin/env python3
"""Serve one Codex Responses recording or replay session over loopback TCP."""
import argparse
from collections import Counter
import ctypes
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import re
import resource
import stat
from pathlib import Path
import secrets
import signal
import sys
import time

from replay_record import (API_ERROR_CLASSES, API_ERROR_PARAMETERS, MEDIA_FAMILIES, UpstreamError, has_auth_headers, local_schema_evidence, upstream_local_response,
                           upstream_api_response, upstream_response, validate_local_upstream)
from replay_api_budget import ApiBudget, BudgetError, MAX_REQUESTS, normalize_usage
from replay_http_treatment import ENABLED, FASTER_MODEL, TREATMENT_ISSUES, treatment_digest, validate_treatment
from replay_tool_diagnostics import completed_tools, previous_results
from replay_tape import (HOSTED_SIGNATURE, PUBLIC_API_SIGNATURE, MAX_STREAM_BYTES, TapeError, frame_bytes, load_tape, make_exchange, request_signature,
                         signature_differences, write_tape)


MAX_REQUEST_BYTES = 16 * 1024 * 1024

# Provider diagnostics originate in replay_record. Free-form exception text
# can carry response bodies or account data and must never enter a journal.
SAFE_UPSTREAM_ERRORS = {
    'upstream_auth_missing', 'upstream_request_compressed', 'upstream_invalid_event',
    'upstream_api_client_auth_forbidden', 'upstream_api_invalid_credential', 'upstream_api_missing_accounting',
    'upstream_api_invalid_receipt', 'upstream_api_missing_terminal',
    'upstream_incomplete_event', 'upstream_event_too_large', 'upstream_not_event_stream',
    'upstream_unrecognized_sse', 'upstream_access_challenge', 'upstream_invalid_completion',
    'upstream_unsupported_http_safety_treatment', 'upstream_terminal_failure', 'upstream_unsupported_control_envelope',
    'upstream_response_compressed', 'upstream_invalid_local_url', 'upstream_local_auth_forbidden', 'upstream_local_exec_schema',
}
SAFE_BUDGET_ERRORS = {
    'unsupported_api_pilot_request', 'unsupported_api_billing_mode', 'unsupported_api_input_or_tool',
    'invalid_api_output_limit', 'api_request_size_limit', 'unexpected_api_usage_model_or_tier',
    'missing_api_usage', 'invalid_api_usage', 'unsafe_api_ledger_directory', 'unsafe_api_ledger_file',
    'invalid_api_ledger', 'incomplete_api_ledger_write', 'invalid_api_pilot_limits', 'api_request_limit',
    'api_pilot_budget_exhausted', 'no_pending_api_request', 'missing_api_terminal_usage',
}
SAFE_TRANSPORT_ERRORS = {
    'TimeoutError', 'ConnectionResetError', 'ConnectionRefusedError', 'BrokenPipeError',
    'SSLError', 'SSLCertVerificationError', 'gaierror', 'RemoteDisconnected',
    'IncompleteRead', 'BadStatusLine', 'ConnectionAbortedError', 'OSError', 'ValueError',
}


_API_SCHEMA_REASONS = frozenset((
    "unsupported public API lifecycle event fields", "unsupported public API response fields",
    "invalid public API response object", "invalid public API response field",
    "unsupported public API response control",
))


# Enumerate local exception messages and protocol event names. Unknown strings can
# contain model text or account data and must never become public diagnostic keys.
_TAPE_REASONS = _API_SCHEMA_REASONS | frozenset((
    "public API response refused", "invalid public API event", "unsupported public API content part",
    "unsupported public API output item", "unsupported public API response envelope",
    "unsupported public API event",
    "unsupported opaque reasoning field", "unsupported raw reasoning content",
    "unsupported encrypted function arguments", "invalid SSE event", "unsupported streamed private response field",
    "unsupported provider guardian metadata", "unsupported provider verification metadata",
    "unsupported provider moderation metadata", "unsupported provider safety buffering metadata",
    "unsupported provider control metadata", "expected a Responses request with input", "invalid Responses input item",
    "invalid request signature", "invalid request signature components", "invalid request digest",
    "request signature digest mismatch", "invalid encoded stream frame", "invalid stream frame",
    "invalid SSE encoding", "incomplete SSE frame", "unexpected SSE end marker", "event after completed stream",
    "invalid SSE event JSON", "unprojected private response field in tape", "unsuccessful model response",
    "duplicate response.created", "unmatched response.completed", "missing response.completed",
    "invalid exchange", "invalid response timing", "unordered or empty response frame", "response exceeds tape limit",
    "response content digest mismatch", "invalid tape structure", "unsupported tape version or workload",
    "invalid tape exchange count", "tape exceeds size limit", "private moderation projection mismatch",
    "private message metadata projection mismatch",
))
_EVENT_NAMES = frozenset((
    "response.created", "response.in_progress", "response.completed", "response.failed", "response.incomplete",
    "response.cancelled", "response.output_item.added", "response.output_item.done",
    "response.content_part.added", "response.content_part.done", "response.output_text.delta",
    "response.output_text.done", "response.function_call_arguments.delta", "response.function_call_arguments.done",
    "response.custom_tool_call_input.delta", "response.custom_tool_call_input.done",
    "response.reasoning_summary_part.added", "response.reasoning_summary_part.done",
    "response.reasoning_summary_text.delta", "response.reasoning_summary_text.done",
    "response.reasoning_text.delta", "response.reasoning_text.done", "response.metadata", "response.headers", "error",
))


def tape_error_category(exc):
    message = str(exc)
    return message.lower().replace(".", "_").replace(" ", "_") if message in _TAPE_REASONS else "other_tape_error"


def hosted_tape_diagnostic(exc, frames, *, private_controls=False):
    """Count already delivered events only on rejection; publish no raw event data or digests."""
    names = Counter()
    for _, data in frames:
        payload = b"\n".join(line[5:].lstrip(b" ") for line in data.splitlines() if line.startswith(b"data:"))
        if payload == b"[DONE]":
            name = "done_marker"
        else:
            try:
                event = json.loads(payload)
                kind = event.get("type") if isinstance(event, dict) else None
                name = kind if isinstance(kind, str) and kind in _EVENT_NAMES else "other_event"
            except (ValueError, RecursionError):
                name = "invalid_event"
        names[name] += 1
    category = tape_error_category(exc)
    result = {"tape_error_category": category, "delivered_frame_count": len(frames),
              "delivered_events": dict(names)}
    if private_controls and category == "unsupported_provider_moderation_metadata":
        from replay_private_controls import ARCHIVE_REJECTION_CODES
        reason = getattr(exc, "private_moderation_rejection", None)
        if isinstance(reason, str) and reason in ARCHIVE_REJECTION_CODES:
            result["private_moderation_rejection"] = reason
    return result


def process_info():
    # The name in field 2 can contain spaces and closing parentheses.
    start_ticks = int(Path('/proc/self/stat').read_text().rsplit(')', 1)[1].split()[19])
    return {'pid': os.getpid(), 'uid': os.getuid(), 'start_ticks': start_ticks,
            'cpu_affinity': sorted(os.sched_getaffinity(0)),
            'scheduler_policy': os.sched_getscheduler(0),
            'process_cpu_ns': time.process_time_ns(), 'monotonic_ns': time.monotonic_ns()}


def protect_api_relay():
    # Codex starts after the ready file. Make this process inaccessible to
    # ordinary same-UID ptrace/proc readers before touching either capability.
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if ctypes.CDLL(None, use_errno=True).prctl(4, 0, 0, 0, 0) != 0:  # PR_SET_DUMPABLE
        raise RuntimeError('cannot protect public API recorder')


def read_api_key(fd):
    # The privileged supervisor reads its protected store and fills this pipe.
    # Neither the file path nor an authentication header comes from Codex.
    with os.fdopen(fd, 'rb') as pipe:
        if (not stat.S_ISFIFO(os.fstat(pipe.fileno()).st_mode)
                or not re.fullmatch(r'pipe:\[\d+\]', os.readlink(f'/proc/self/fd/{pipe.fileno()}'))):
            raise ValueError('expected a dedicated API credential pipe')
        raw = pipe.read(4097)
    if len(raw) > 4096:
        raise ValueError('invalid credential pipe data')
    key = raw.removesuffix(b'\n').removesuffix(b'\r')
    if not key or any(byte < 33 or byte > 126 for byte in key):
        raise ValueError('invalid credential pipe data')
    return key.decode('ascii')


def encoded_request(body):
    return json.dumps(body, sort_keys=True, separators=(',', ':'), ensure_ascii=False,
                      allow_nan=False).encode()


def sleep_until(deadline_ns):
    remaining = deadline_ns - time.monotonic_ns()
    if remaining > 0:
        time.sleep(remaining / 1e9)


class Session:
    def __init__(self, args, journal):
        self.mode = args.mode
        self.max_requests = getattr(args, 'max_requests', None)
        self.private_controls = getattr(args, 'private_controls', False)
        self.local_upstream = getattr(args, 'local_upstream', None)
        self.public_api = getattr(args, 'public_api', False)
        self.authorized_extension = getattr(args, 'authorized_extension', False)
        self.api_budget = self.api_key = None
        key_fd = getattr(args, 'api_key_fd', None)
        ledger_fd = getattr(args, 'api_budget_ledger_fd', None)
        self.api_model = getattr(args, 'api_model', None)
        if self.mode == 'record' and args.tape.exists():
            raise ValueError('recording requires a fresh tape path')
        if self.public_api:
            if (self.mode != 'record' or self.local_upstream is not None or not self.private_controls
                    or not self.api_model or type(key_fd) is not int or type(ledger_fd) is not int
                    or min(key_fd, ledger_fd) < 3 or key_fd == ledger_fd
                    or type(self.max_requests) is not int or not 1 <= self.max_requests <= MAX_REQUESTS):
                raise ValueError('public API recording requires a private tape, bounded requests and distinct relay descriptors')
            self.api_key = read_api_key(key_fd)
            self.api_budget = ApiBudget(model=self.api_model, max_requests=self.max_requests, ledger=ledger_fd,
                                        authorized_extension=self.authorized_extension)
        elif self.authorized_extension or any(value is not None for value in (key_fd, ledger_fd, self.api_model)):
            raise ValueError('API credentials and budget are exclusive to public API recording')
        if self.local_upstream is not None:
            if self.private_controls:
                raise ValueError('--private-controls cannot be combined with --local-upstream')
            if self.mode != 'record':
                raise ValueError('--local-upstream requires recording mode')
            validate_local_upstream(self.local_upstream)
        self.workspace = str(args.workspace.resolve()) if args.workspace else None
        self.workload = args.workload
        self.path = args.tape
        self.journal = journal
        self.errors = 0
        self.hosted_post_attempts = 0
        self.count = 0
        self.prior_local_calls = []
        self.exchanges = []
        if self.mode != 'record':
            tape = load_tape(args.tape, private_controls=self.private_controls)
            if self.workload != tape['workload']:
                raise ValueError('tape workload does not match selected fixture')
            self.exchanges = tape['exchanges']

    def log(self, kind, **fields):
        self.journal.write(json.dumps({'type': kind, 'mode': self.mode, **fields},
                                      separators=(',', ':'), allow_nan=False) + '\n')
        self.journal.flush()

    def private_schema_diagnostic(self, exc):
        if (not self.public_api or not self.private_controls or self.mode != 'record'
                or type(exc) is not TapeError):
            return {}
        from replay_private_controls import private_tape_location
        from replay_tape import safe_api_schema_shape
        shape = getattr(exc, 'api_schema_shape', None)
        if not safe_api_schema_shape(shape, reason=str(exc)):
            return {}
        # Check the actual open inode, its mode and its private parent. Direct
        # test/integration callers may supply streams other than the CLI's file.
        try:
            path = Path(self.journal.name)
            info = os.fstat(self.journal.fileno())
            if (info.st_uid != os.geteuid() or not private_tape_location(path, reading=True)
                    or not os.path.samestat(info, path.lstat())):
                return {}
        except (OSError, TypeError, ValueError, AttributeError):
            return {}
        return {'api_schema_shape': shape}

    def reject(self, reason, **fields):
        self.errors += 1
        self.log('divergence', index=self.count, reason=reason, **fields)

    def finish(self):
        expected = len(self.exchanges)
        ok = self.errors == 0 and self.count > 0 and self.count == expected
        hosted = {'outbound_post_attempts': self.hosted_post_attempts} if self.mode == 'record' and not self.local_upstream else {}
        if self.public_api:
            try:
                hosted['api_budget'] = self.api_budget.summary()
            except (BudgetError, OSError):
                self.reject('api_budget_summary_unavailable')
                ok = False
        if ok and self.mode == 'record':
            try:
                write_tape(self.path, self.workload, self.exchanges, private_controls=self.private_controls)
            except TapeError as exc:
                self.reject('final_tape_invalid', tape_error_category=tape_error_category(exc),
                            **self.private_schema_diagnostic(exc), **hosted)
                ok = False
        self.log('summary', ok=ok, requests=self.count, expected=expected,
                 errors=self.errors, **hosted, **process_info())
        return ok


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    disable_nagle_algorithm = True
    timeout = 25

    def log_message(self, *args):
        # The URL carries the local session capability.
        pass

    def reply(self, status):
        body = b'{"error":{"message":"unavailable replay request"}}\n'
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Connection', 'close')
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def start_stream(self, treatment=None):
        if treatment is not None and not validate_treatment(treatment,
                                                            private_controls=self.server.session.private_controls):
            raise ValueError("unsupported HTTP safety treatment")
        self.send_response(200)
        if treatment:
            if treatment["enabled_header_present"]:
                self.send_header(ENABLED, 'true')
            if treatment["faster_model"] is not None:
                self.send_header(FASTER_MODEL, treatment["faster_model"])
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Cache-Control', 'no-cache')
        self.send_header('Transfer-Encoding', 'chunked')
        self.send_header('Connection', 'close')
        self.end_headers()
        self.wfile.flush()
        self.close_connection = True
        self.streaming = True

    def send_frame(self, data):
        self.wfile.write(b'%x\r\n' % len(data) + data + b'\r\n')
        self.wfile.flush()
        return time.monotonic_ns()

    def do_POST(self):
        if not secrets.compare_digest(self.path, self.server.endpoint):
            self.reply(404)
            return
        session = self.server.session
        self.streaming = False
        self.media_observation = {}
        self.http_safety_treatment = None
        self.hosted_frames = []
        self.api_request = self.api_usage = self.api_observed_usage = None
        if session.errors:
            self.reply(409)
            return
        if session.max_requests is not None and session.count >= session.max_requests:
            session.reject('request_limit_reached')
            self.reply(429)
            return
        if (session.mode == 'replay' or session.public_api) and has_auth_headers(self.headers):
            session.reject('unexpected_auth_headers')
            self.reply(400)
            return
        try:
            if self.headers.get('Transfer-Encoding') or self.headers.get('Content-Encoding', 'identity') != 'identity':
                session.reject('unsupported_request_encoding')
                self.reply(415)
                return
            length = int(self.headers.get('Content-Length', '-1'))
            if not 0 < length <= MAX_REQUEST_BYTES:
                session.reject('invalid_content_length')
                self.reply(413)
                return
            body = self.rfile.read(length)
            start = time.monotonic_ns()
            if len(body) != length:
                raise ValueError('incomplete request')
            request = json.loads(body)
            if not isinstance(request, dict) or request.get('stream') is not True:
                session.reject('stream_required')
                self.reply(400)
                return
            if session.local_upstream and session.prior_local_calls:
                session.log('local_tool_results', index=session.count,
                            results=previous_results(request, session.prior_local_calls))
            public_api_signature = session.public_api
            hosted = session.mode == 'record' and session.local_upstream is None and not session.public_api
            if session.mode == 'replay':
                if session.count == len(session.exchanges):
                    session.reject('unexpected_extra_request')
                    self.reply(409)
                    return
                exchange = session.exchanges[session.count]
                marker = exchange['request'].get('normalization')
                hosted = marker == HOSTED_SIGNATURE
                public_api_signature = marker == PUBLIC_API_SIGNATURE
            signature = request_signature(request, session.workspace, hosted=hosted, public_api=public_api_signature)
            if session.mode == 'replay':
                if signature != exchange['request']:
                    session.reject('request_signature_mismatch',
                                   fields=signature_differences(signature, exchange['request']))
                    self.reply(409)
                    return
                headers_ns, frames = self.replay(exchange, start)
            else:
                if session.public_api:
                    native_bytes = encoded_request(request)
                    effective = session.api_budget.reserve(request)
                    body = encoded_request(effective)
                    self.api_request = {field: effective[field] for field in
                                        ('model', 'max_output_tokens', 'store', 'service_tier')}
                    effective_signature = request_signature(effective, session.workspace, public_api=True)
                    self.api_request.update(native_sha256=hashlib.sha256(native_bytes).hexdigest(),
                                            effective_sha256=hashlib.sha256(body).hexdigest(),
                                            effective_signature_sha256=effective_signature['sha256'])
                try:
                    headers_ns, frames, exchange = self.record(body, signature, start)
                finally:
                    # A terminal receipt can precede a failed delivery or tape export.
                    self.capture_api_usage()
                if session.public_api and self.api_usage is None:
                    raise BudgetError('missing_api_terminal_usage')

            self.wfile.write(b'0\r\n\r\n')
            self.wfile.flush()
            complete = time.monotonic_ns()
            digest = hashlib.sha256(json.dumps(signature, sort_keys=True,
                                               separators=(',', ':')).encode()).hexdigest()
            diagnostics = {}
            if session.public_api:
                diagnostics.update(api_request=self.api_request, api_usage=self.api_usage)
            if self.http_safety_treatment is not None:
                diagnostics["http_safety_treatment_sha256"] = treatment_digest(self.http_safety_treatment)
            media = self.media_observation.get("upstream_media_family")
            if media in MEDIA_FAMILIES:
                diagnostics["upstream_media_family"] = media
            if session.local_upstream:
                tools, session.prior_local_calls = completed_tools(frame_bytes(exchange), session.workspace)
                diagnostics['local_tools'] = tools
                profile = local_schema_evidence(request)
                if profile:
                    diagnostics['local_schema'] = profile
            session.log('exchange', index=session.count, request_ns=start, headers_ns=headers_ns,
                        request_sha256=digest, frames=frames, complete_ns=complete,
                        serving_tid=os.getpid(), cpu_affinity=sorted(os.sched_getaffinity(0)), **diagnostics)
            if session.mode == 'record':
                session.exchanges.append(exchange)
            session.count += 1
        except Exception as exc:
            # Exceptions may contain request content or upstream headers. Keep only type
            # and reviewed diagnostic categories, and leave failed streams visibly incomplete.
            details = {'error_type': type(exc).__name__}
            if self.api_request is not None:
                details['api_request'] = self.api_request
            if self.api_usage is not None:
                details['api_usage'] = self.api_usage
            if self.api_observed_usage is not None:
                details['api_observed_usage'] = self.api_observed_usage
            if session.public_api:
                if type(exc) not in (TapeError, BudgetError, UpstreamError, ValueError, TypeError,
                                     OSError, TimeoutError, BrokenPipeError, ConnectionResetError,
                                     json.JSONDecodeError, UnicodeDecodeError):
                    details['error_type'] = 'other_error'
                for field, choices in (('api_error_class', API_ERROR_CLASSES),
                                       ('api_error_parameter', API_ERROR_PARAMETERS)):
                    value = self.media_observation.get(field)
                    if isinstance(value, str) and value in choices:
                        details[field] = value
                if type(exc) is BudgetError and str(exc) in SAFE_BUDGET_ERRORS:
                    details['budget_reason'] = str(exc)
            if type(exc) is UpstreamError:
                if type(exc.status) is int and 100 <= exc.status <= 599:
                    details["upstream_status"] = exc.status
                if exc.media_family in MEDIA_FAMILIES:
                    details["upstream_media_family"] = exc.media_family
                reason = str(exc)
                if (reason == "upstream_unsupported_http_safety_treatment" and
                        isinstance(exc.treatment_issue, str) and exc.treatment_issue in TREATMENT_ISSUES):
                    details["treatment_issue"] = exc.treatment_issue
                if (reason in SAFE_UPSTREAM_ERRORS or re.fullmatch(r'upstream_http_[1-5][0-9]{2}', reason)
                    or reason.removeprefix('upstream_transport_') in SAFE_TRANSPORT_ERRORS and
                        reason.startswith('upstream_transport_')):
                    details['upstream_reason'] = reason
            if session.mode == "record" and not session.local_upstream:
                details["outbound_post_attempts"] = session.hosted_post_attempts + int(
                    self.media_observation.get("post_attempted") is True)
                media = self.media_observation.get("upstream_media_family")
                if media in MEDIA_FAMILIES:
                    details["upstream_media_family"] = media
                if isinstance(exc, TapeError):
                    details.update(hosted_tape_diagnostic(exc, self.hosted_frames, private_controls=session.private_controls))
                    details.update(session.private_schema_diagnostic(exc))
            session.reject('stream_error', **details)
            if not self.streaming:
                try:
                    self.reply(502)
                except OSError:
                    pass
            self.close_connection = True
        finally:
            if self.media_observation.get("post_attempted") is True:
                session.hosted_post_attempts += 1
            self.hosted_frames = []

    def capture_api_usage(self):
        response = self.media_observation.pop('api_response_receipt', None)
        if response is not None and self.server.session.public_api:
            try:
                self.api_usage = self.server.session.api_budget.complete(response)
            except (OSError, BudgetError):
                # Keep a validated provider report available for a failed run if
                # local settlement failed. The persistent reserve remains binding.
                try:
                    self.api_observed_usage = normalize_usage(response, self.api_request['max_output_tokens'])
                except BudgetError:
                    pass
                raise

    def record(self, body, signature, start):
        frames = []
        observations = []
        total = 0
        session = self.server.session
        local = session.local_upstream
        if session.public_api:
            self.hosted_frames = frames
            provider = upstream_api_response(body, self.headers, session.api_key, self.media_observation,
                                             private_controls=session.private_controls)
        elif local is None:
            self.hosted_frames = frames
            provider = upstream_response(body, self.headers, self.media_observation,
                                         private_controls=self.server.session.private_controls)
        else:
            provider = upstream_local_response(body, self.headers, local)
        with provider as events:
            target_headers = time.monotonic_ns() - start
            self.http_safety_treatment = self.media_observation.get("http_safety_treatment")
            self.start_stream(self.http_safety_treatment)
            headers = time.monotonic_ns() - start
            for data in events:
                offset = time.monotonic_ns() - start
                total += len(data)
                if not data or total > MAX_STREAM_BYTES:
                    raise ValueError('invalid upstream stream size')
                emitted = self.send_frame(data) - start
                self.capture_api_usage()
                frames.append((offset, data))
                observations.append({'target_ns': offset, 'actual_ns': emitted,
                                     'sha256': hashlib.sha256(data).hexdigest()})
        exchange = make_exchange(signature, frames, headers_ns=target_headers,
                                 private_controls=self.server.session.private_controls,
                                 http_safety_treatment=self.http_safety_treatment)
        for row, (_, wire_data), (offset, public_data) in zip(observations, frames, frame_bytes(exchange), strict=True):
            if offset != row['target_ns']:
                raise ValueError('export changed frame timing')
            public_digest = hashlib.sha256(public_data).hexdigest()
            if public_digest != row['sha256']:
                if self.server.session.private_controls:
                    from replay_private_controls import moderation_frame_digest
                    native_control = moderation_frame_digest(wire_data)
                    if native_control != moderation_frame_digest(public_data):
                        raise TapeError("private moderation projection mismatch")
                    if native_control is not None:
                        row["private_moderation_sha256"] = native_control
                if session.public_api:
                    from replay_private_controls import item_metadata_frame_digest
                    native_metadata = item_metadata_frame_digest(wire_data)
                    if native_metadata != item_metadata_frame_digest(public_data):
                        raise TapeError("private message metadata projection mismatch")
                    if native_metadata is not None:
                        row["private_message_metadata_sha256"] = native_metadata
                # Keep the in-flight content private. Replay serves the portable
                # frame at the same offset and both journals identify that frame.
                row['wire_sha256'] = row['sha256']
                row['wire_bytes'] = len(wire_data)
                row['sha256'] = public_digest
        return headers, observations, exchange

    def replay(self, exchange, start):
        sleep_until(start + exchange['headers_ns'])
        self.http_safety_treatment = exchange.get('http_safety_treatment')
        self.start_stream(self.http_safety_treatment)
        headers = time.monotonic_ns() - start
        observations = []
        for offset, data in frame_bytes(exchange):
            sleep_until(start + offset)
            emitted = self.send_frame(data) - start
            observations.append({'target_ns': offset, 'actual_ns': emitted,
                                 'sha256': hashlib.sha256(data).hexdigest()})
        return headers, observations


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--private-controls', action='store_true',
                        help='allow verified private hosted tapes with the supported inline presentation event')
    parser.add_argument('--max-requests', type=int, choices=range(2, 17),
                        help='reject excess POSTs before reading or forwarding the request')
    parser.add_argument('--mode', choices=('record', 'replay'), required=True)
    parser.add_argument('--tape', type=Path, required=True)
    parser.add_argument('--ready', type=Path, required=True)
    parser.add_argument('--journal', type=Path, required=True)
    parser.add_argument('--local-upstream', metavar='URL',
                        help='record from a credential-free local Responses server at http://127.0.0.1:PORT/v1/responses')
    parser.add_argument('--public-api', action='store_true',
                        help='record a pilot through the fixed public OpenAI Responses endpoint')
    parser.add_argument('--authorized-extension', action='store_true',
                        help='consume the owner-approved one-time public recording grant')
    parser.add_argument('--api-key-fd', type=int, help='inherited credential pipe for the public recorder')
    parser.add_argument('--api-budget-ledger-fd', type=int, help='inherited persistent budget ledger for this pilot')
    parser.add_argument('--api-model', help='allowed public API model for this pilot')
    parser.add_argument('--workspace', type=Path)
    parser.add_argument('--workload', required=True)
    parser.add_argument('--cpu', type=int)
    parser.add_argument('--port', type=int, default=0)
    args = parser.parse_args(argv)
    if args.public_api:
        protect_api_relay()
    if args.cpu is not None:
        os.sched_setaffinity(0, {args.cpu})
    os.umask(0o077)
    if args.ready.exists():
        parser.error('ready file already exists')
    stopping = False

    def stop(signum, frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    with args.journal.open('x', encoding='utf-8') as journal:
        session = Session(args, journal)
        with HTTPServer(('127.0.0.1', args.port), Handler) as server:
            server.session = session
            private_path = '/' + secrets.token_hex(16) + '/v1'
            server.endpoint = private_path + '/responses'
            server.timeout = 0.15
            identity = process_info()
            source = 'tape'
            if args.mode == 'record':
                source = 'local_responses' if session.local_upstream else 'chatgpt_responses'
            limit = {} if session.max_requests is None else {'max_requests': session.max_requests}
            private = {'private_controls': True} if session.private_controls else {}
            api = {}
            if session.public_api:
                source = 'openai_responses_api'
                api = {'api_model': session.api_model, 'api_origin': 'https://api.openai.com/v1/responses'}
                if session.authorized_extension:
                    api['authorized_extension'] = True
            session.log('server_start', source=source, **identity, **limit, **private, **api)
            ready = {'base_url': f'http://127.0.0.1:{server.server_port}{private_path}',
                     **identity, 'cpu': args.cpu}
            temp = args.ready.with_name(args.ready.name + '.tmp')
            with temp.open('x', encoding='utf-8') as output:
                json.dump(ready, output)
            temp.replace(args.ready)
            while not stopping:
                server.handle_request()
        return 0 if session.finish() else 1


if __name__ == '__main__':
    sys.exit(main())
