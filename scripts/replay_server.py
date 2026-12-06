#!/usr/bin/env python3
"""Serve one Codex Responses recording or replay session over loopback TCP."""
import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import re
from pathlib import Path
import secrets
import signal
import sys
import time

from replay_record import (MEDIA_FAMILIES, UpstreamError, has_auth_headers, local_schema_evidence, upstream_local_response,
                           upstream_response, validate_local_upstream)
from replay_tool_diagnostics import completed_tools, previous_results
from replay_tape import (MAX_STREAM_BYTES, frame_bytes, load_tape, make_exchange, request_signature,
                         signature_differences, write_tape)


MAX_REQUEST_BYTES = 16 * 1024 * 1024

# Provider diagnostics originate in replay_record. Free-form exception text
# can carry response bodies or account data and must never enter a journal.
SAFE_UPSTREAM_ERRORS = {
    'upstream_auth_missing', 'upstream_request_compressed', 'upstream_invalid_event',
    'upstream_incomplete_event', 'upstream_event_too_large', 'upstream_not_event_stream',
    'upstream_unrecognized_sse', 'upstream_access_challenge',
    'upstream_response_compressed', 'upstream_invalid_local_url', 'upstream_local_auth_forbidden', 'upstream_local_exec_schema',
}
SAFE_TRANSPORT_ERRORS = {
    'TimeoutError', 'ConnectionResetError', 'ConnectionRefusedError', 'BrokenPipeError',
    'SSLError', 'SSLCertVerificationError', 'gaierror', 'RemoteDisconnected',
    'IncompleteRead', 'BadStatusLine', 'ConnectionAbortedError', 'OSError', 'ValueError',
}


def process_info():
    # The name in field 2 can contain spaces and closing parentheses.
    start_ticks = int(Path('/proc/self/stat').read_text().rsplit(')', 1)[1].split()[19])
    return {'pid': os.getpid(), 'uid': os.getuid(), 'start_ticks': start_ticks,
            'cpu_affinity': sorted(os.sched_getaffinity(0)),
            'scheduler_policy': os.sched_getscheduler(0),
            'process_cpu_ns': time.process_time_ns(), 'monotonic_ns': time.monotonic_ns()}


def sleep_until(deadline_ns):
    remaining = deadline_ns - time.monotonic_ns()
    if remaining > 0:
        time.sleep(remaining / 1e9)


class Session:
    def __init__(self, args, journal):
        self.mode = args.mode
        self.max_requests = getattr(args, 'max_requests', None)
        self.local_upstream = getattr(args, 'local_upstream', None)
        if self.local_upstream is not None:
            if self.mode != 'record':
                raise ValueError('--local-upstream requires recording mode')
            validate_local_upstream(self.local_upstream)
        self.workspace = str(args.workspace.resolve()) if args.workspace else None
        self.workload = args.workload
        self.path = args.tape
        self.journal = journal
        self.errors = 0
        self.count = 0
        self.prior_local_calls = []
        self.exchanges = []
        if self.mode == 'record':
            if args.tape.exists():
                raise ValueError('recording requires a fresh tape path')
        else:
            tape = load_tape(args.tape)
            if self.workload != tape['workload']:
                raise ValueError('tape workload does not match selected fixture')
            self.exchanges = tape['exchanges']

    def log(self, kind, **fields):
        self.journal.write(json.dumps({'type': kind, 'mode': self.mode, **fields},
                                      separators=(',', ':'), allow_nan=False) + '\n')
        self.journal.flush()

    def reject(self, reason, **fields):
        self.errors += 1
        self.log('divergence', index=self.count, reason=reason, **fields)

    def finish(self):
        expected = len(self.exchanges)
        ok = self.errors == 0 and self.count > 0 and self.count == expected
        if ok and self.mode == 'record':
            write_tape(self.path, self.workload, self.exchanges)
        self.log('summary', ok=ok, requests=self.count, expected=expected,
                 errors=self.errors, **process_info())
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

    def start_stream(self):
        self.send_response(200)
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
        if session.errors:
            self.reply(409)
            return
        if session.max_requests is not None and session.count >= session.max_requests:
            session.reject('request_limit_reached')
            self.reply(429)
            return
        if session.mode == 'replay' and has_auth_headers(self.headers):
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
            signature = request_signature(request, session.workspace)
            if session.mode == 'replay':
                if session.count == len(session.exchanges):
                    session.reject('unexpected_extra_request')
                    self.reply(409)
                    return
                exchange = session.exchanges[session.count]
                if signature != exchange['request']:
                    session.reject('request_signature_mismatch',
                                   fields=signature_differences(signature, exchange['request']))
                    self.reply(409)
                    return
                headers_ns, frames = self.replay(exchange, start)
            else:
                headers_ns, frames, exchange = self.record(body, signature, start)

            self.wfile.write(b'0\r\n\r\n')
            self.wfile.flush()
            complete = time.monotonic_ns()
            digest = hashlib.sha256(json.dumps(signature, sort_keys=True,
                                               separators=(',', ':')).encode()).hexdigest()
            diagnostics = {}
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
            if type(exc) is UpstreamError:
                if type(exc.status) is int and 100 <= exc.status <= 599:
                    details["upstream_status"] = exc.status
                if exc.media_family in MEDIA_FAMILIES:
                    details["upstream_media_family"] = exc.media_family
                reason = str(exc)
                if (reason in SAFE_UPSTREAM_ERRORS or re.fullmatch(r'upstream_http_[1-5][0-9]{2}', reason)
                    or reason.removeprefix('upstream_transport_') in SAFE_TRANSPORT_ERRORS and
                        reason.startswith('upstream_transport_')):
                    details['upstream_reason'] = reason
            session.reject('stream_error', **details)
            if not self.streaming:
                try:
                    self.reply(502)
                except OSError:
                    pass
            self.close_connection = True

    def record(self, body, signature, start):
        frames = []
        observations = []
        total = 0
        local = self.server.session.local_upstream
        provider = upstream_local_response(body, self.headers, local) if local is not None else upstream_response(body, self.headers, self.media_observation)
        with provider as events:
            target_headers = time.monotonic_ns() - start
            self.start_stream()
            headers = time.monotonic_ns() - start
            for data in events:
                offset = time.monotonic_ns() - start
                total += len(data)
                if not data or total > MAX_STREAM_BYTES:
                    raise ValueError('invalid upstream stream size')
                emitted = self.send_frame(data) - start
                frames.append((offset, data))
                observations.append({'target_ns': offset, 'actual_ns': emitted,
                                     'sha256': hashlib.sha256(data).hexdigest()})
        exchange = make_exchange(signature, frames, headers_ns=target_headers)
        for row, (_, wire_data), (offset, public_data) in zip(observations, frames, frame_bytes(exchange), strict=True):
            if offset != row['target_ns']:
                raise ValueError('export changed frame timing')
            public_digest = hashlib.sha256(public_data).hexdigest()
            if public_digest != row['sha256']:
                # Keep the in-flight content private. Replay serves the portable
                # frame at the same offset and both journals identify that frame.
                row['wire_sha256'] = row['sha256']
                row['wire_bytes'] = len(wire_data)
                row['sha256'] = public_digest
        return headers, observations, exchange

    def replay(self, exchange, start):
        sleep_until(start + exchange['headers_ns'])
        self.start_stream()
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
    parser.add_argument('--max-requests', type=int, choices=range(2, 17),
                        help='reject excess POSTs before reading or forwarding the request')
    parser.add_argument('--mode', choices=('record', 'replay'), required=True)
    parser.add_argument('--tape', type=Path, required=True)
    parser.add_argument('--ready', type=Path, required=True)
    parser.add_argument('--journal', type=Path, required=True)
    parser.add_argument('--local-upstream', metavar='URL',
                        help='record from a credential-free local Responses server at http://127.0.0.1:PORT/v1/responses')
    parser.add_argument('--workspace', type=Path)
    parser.add_argument('--workload', required=True)
    parser.add_argument('--cpu', type=int)
    parser.add_argument('--port', type=int, default=0)
    args = parser.parse_args(argv)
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
            session.log('server_start', source=source, **identity, **limit)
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
