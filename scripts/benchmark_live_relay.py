"""Forward a bounded native Responses stream and retain only timing and usage receipts."""
import secrets
import time

from benchmark_budget import BenchmarkBudget, SAFE_BUDGET_ERRORS, encode_request
from benchmark_practical_http import _read_request
from benchmark_relay import billing_fields, reasoning_echo
from benchmark_stream import upstream_api_response
from replay_api_budget import BudgetError
from replay_record import UpstreamError, has_auth_headers
from replay_server import Handler, Session, read_api_key
from replay_tape import TapeError


class LiveSession(Session):
    def __init__(self, args, journal):
        self.mode = "live"
        self.private_controls = self.public_api = True
        self.journal = journal
        self.max_requests = args.max_requests
        self.errors = self.count = self.posts = 0
        self.api_key = read_api_key(args.api_key_fd)
        self.budget = BenchmarkBudget(args.api_budget_ledger_fd, live=True)

    def finish(self):
        ok = self.count > 0 and self.errors == 0
        self.log("summary", ok=ok, requests=self.count, posts=self.posts, errors=self.errors)
        return ok


class LiveHandler(Handler):
    def do_POST(self):
        session = self.server.session
        if not self.path.isascii() or not secrets.compare_digest(self.path, self.server.endpoint):
            return self.reply(404)
        if session.errors:
            return self.reply(409)
        if session.count >= session.max_requests or has_auth_headers(self.headers):
            session.reject("request_limit" if session.count >= session.max_requests else "unexpected_auth")
            return self.reply(403)
        parsed = _read_request(self)
        if parsed is None:
            return
        request, received = parsed
        self.streaming = False
        media, row = {}, {"index": session.count, "received_ns": received}
        reservation = None
        first_hold_ns = None
        hold_denials = 0
        try:
            # Reserve the maximum model context before every POST. Contemporaneous
            # reservations can clear as other relays receive terminal usage.
            deadline = time.monotonic() + 65
            while True:
                try:
                    reservation, body = session.budget.reserve(request, phase="screening")
                    break
                except BudgetError as exc:
                    if str(exc) != "benchmark_unsettled_reservations_limit":
                        raise
                    if first_hold_ns is None:
                        first_hold_ns = time.monotonic_ns()
                    hold_denials += 1
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.1)
            row.update(reservation=reservation, start_ns=time.monotonic_ns(),
                       settings={k: body[k] for k in ("model", "reasoning", "service_tier", "max_output_tokens", "store")})
            with upstream_api_response(encode_request(body), self.headers, session.api_key, media,
                                       private_controls=True, receipt_extractor=billing_fields) as events:
                row["headers_ns"] = time.monotonic_ns()
                self.start_stream(media.get("http_safety_treatment"))
                for frame in events:
                    self.send_frame(frame)
                row["terminal_ns"] = time.monotonic_ns()
            if "api_response_receipt" not in media:
                raise BudgetError("missing_benchmark_usage")
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
            row["delivered"] = True
        except (OSError, ValueError, RuntimeError) as exc:
            reason = "transport_or_control_error"
            if isinstance(exc, BudgetError) and str(exc) in SAFE_BUDGET_ERRORS:
                reason = str(exc)
            elif isinstance(exc, UpstreamError):
                reason = "provider_error"
                row["http_status"] = exc.status
                row["provider_error"] = media.get("api_error_class")
            elif isinstance(exc, TapeError):
                reason = "provider_stream_control"
            session.reject(reason)
            row["error"] = reason
            if not self.streaming:
                try:
                    self.reply(502)
                except OSError:
                    pass
        finally:
            row.update(end_ns=time.monotonic_ns(), posted=media.get("post_attempted") is True)
            row["hold_denials"] = hold_denials
            row["hold_wait_ns"] = row.get("start_ns", row["end_ns"]) - first_hold_ns if first_hold_ns is not None else 0
            if row["posted"]:
                session.posts += 1
            receipt = media.get("api_response_receipt")
            if receipt is not None and reservation is not None:
                try:
                    echo = reasoning_echo(receipt)
                    amounts = session.budget.settle(reservation, receipt)
                    row.update(usage=receipt["usage"], amounts=amounts, reasoning_echo=echo,
                               returned_tier=receipt.get("service_tier"))
                except (BudgetError, OSError, ValueError):
                    session.reject("billing_receipt_invalid")
            session.count += 1
            session.log("request", **row)
