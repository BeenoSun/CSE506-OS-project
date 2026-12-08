"""Follow-up 07 text-only Responses billing. All money is integer nanodollars.

Rates: https://developers.openai.com/api/docs/models/gpt-6.2-sol
Usage: https://developers.openai.com/api/docs/guides/prompt-caching
"""
from contextlib import contextmanager
from datetime import date
import fcntl
import json
import os
from pathlib import Path
import stat
from threading import Lock

from replay_api_budget import BudgetError, _append, _integer, _local_tools, _text_only


MODEL = "gpt-6.2-sol"
MAX_REQUEST_BYTES = 240 * 1024
MAX_OUTPUT_TOKENS = 16_384
SHORT_INPUT_LIMIT = 272_000
MODEL_INPUT_LIMIT = 922_000
INPUT_RATE, READ_RATE, WRITE_30M_RATE, WRITE_12H_RATE, OUTPUT_RATE = 2000, 100, 2500, 5000, 10000
SCREENING_TARGET = 60_000_000_000
ROUND_LIMIT = 90_000_000_000
_FILE_LOCK = Lock()
_HEADER = {"ledger": "followup07-sol-standard-v1"}
# The fixed, already-dispatched compatibility POST preceded the native relay.
# Receipt in docs/evidence/followup07-api-preflight.json: zero cache reads/writes.
CAPABILITY_COST = 10 * INPUT_RATE + 5 * OUTPUT_RATE
_CAPABILITY = {"external_post": "followup07-direct-capability-1", "uncached_input_tokens": 10,
               "output_tokens": 5, "cost_nanousd": CAPABILITY_COST}
_REQUEST_FIELDS = frozenset("""
    model input instructions reasoning tools tool_choice parallel_tool_calls include stream store
    client_metadata prompt_cache_key service_tier max_output_tokens
""".split())
SAFE_BUDGET_ERRORS = frozenset("""
    unsupported_benchmark_request unsupported_benchmark_reasoning unsupported_benchmark_context_or_tier
    invalid_benchmark_output_limit invalid_benchmark_request_encoding benchmark_request_size_limit
    unexpected_benchmark_usage_model_or_tier unexpected_benchmark_usage_reasoning missing_benchmark_usage
    invalid_benchmark_token_usage invalid_benchmark_cache_usage unsafe_benchmark_ledger invalid_benchmark_ledger
    invalid_benchmark_round_limit unknown_benchmark_phase benchmark_phase_budget_exhausted
    benchmark_unsettled_reservations_limit
    unknown_or_settled_benchmark_reservation incomplete_api_ledger_write
""".split())


def supported_model(model):
    if model == MODEL:
        return True
    if not isinstance(model, str) or not model.startswith(MODEL + "-"):
        return False
    version = model[len(MODEL) + 1:]
    try:
        return date.fromisoformat(version).isoformat() == version
    except ValueError:
        return False


def encode_request(body):
    return json.dumps(body, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")


def prepare_request(request):
    if (not isinstance(request, dict) or request.get("model") != MODEL
            or request.get("stream") is not True):
        raise BudgetError("unsupported_benchmark_request")
    reasoning = request.get("reasoning")
    if (not isinstance(reasoning, dict) or set(reasoning) - {"effort", "mode", "summary"}
            or reasoning.get("effort") != "medium"
            or reasoning.get("mode", "standard") != "standard"):
        raise BudgetError("unsupported_benchmark_reasoning")
    # Closed over the observed native wire fields plus the explicit limits.
    # Remote context references, hosted tools, and new billing modes require review.
    if (set(request) - _REQUEST_FIELDS or request.get("service_tier") not in (None, "default", "auto")
            or not isinstance(request.get("instructions", ""), str)
            or not _text_only(request.get("input")) or not _local_tools(request.get("tools", []))):
        raise BudgetError("unsupported_benchmark_context_or_tier")
    cap = request.get("max_output_tokens", MAX_OUTPUT_TOKENS)
    if not _integer(cap, 2**63 - 1, minimum=1):
        raise BudgetError("invalid_benchmark_output_limit")
    body = dict(request, max_output_tokens=min(cap, MAX_OUTPUT_TOKENS), service_tier="default",
                store=False, reasoning=dict(reasoning, mode="standard"))
    try:
        size = len(encode_request(body))
    except (ValueError, TypeError, RecursionError, UnicodeError):
        raise BudgetError("invalid_benchmark_request_encoding") from None
    if size > MAX_REQUEST_BYTES:
        raise BudgetError("benchmark_request_size_limit")
    return body


def _reservation(cap):
    # Encoded bytes do not prove a bound on provider-side rendering. Hold the
    # entire model input limit at the most expensive cache-write and context
    # rates until a short-context receipt is verified.
    return MODEL_INPUT_LIMIT * (2 * WRITE_12H_RATE) + cap * (OUTPUT_RATE * 3 // 2)


def _usage_bounds(response, cap):
    if (not isinstance(response, dict) or not supported_model(response.get("model"))
            or response.get("service_tier") not in (None, "default")):
        raise BudgetError("unexpected_benchmark_usage_model_or_tier")
    reasoning = response.get("reasoning")
    if reasoning is not None and (not isinstance(reasoning, dict)
            or reasoning.get("effort", "medium") != "medium"
            or reasoning.get("mode", "standard") != "standard"):
        raise BudgetError("unexpected_benchmark_usage_reasoning")
    usage = response.get("usage")
    if not isinstance(usage, dict):
        raise BudgetError("missing_benchmark_usage")
    inputs, outputs, total = (usage.get(k) for k in ("input_tokens", "output_tokens", "total_tokens"))
    if (not _integer(inputs, SHORT_INPUT_LIMIT) or not _integer(outputs, cap)
            or type(total) is not int or total != inputs + outputs):
        raise BudgetError("invalid_benchmark_token_usage")
    details = usage.get("input_tokens_details", {})
    if not isinstance(details, dict):
        raise BudgetError("invalid_benchmark_cache_usage")
    reads, writes = details.get("cached_tokens"), details.get("cache_write_tokens")
    for key in ("cached_tokens", "cache_write_tokens"):
        if key in details and not _integer(details[key], inputs):
            raise BudgetError("invalid_benchmark_cache_usage")
    split = details.get("cache_write_tokens_details")
    if "cache_write_tokens_details" in details:
        if not isinstance(split, dict):
            raise BudgetError("invalid_benchmark_cache_usage")
        short, long = split.get("ttl_30m_tokens"), split.get("ttl_12h_tokens")
        if not _integer(short, inputs) or not _integer(long, inputs):
            raise BudgetError("invalid_benchmark_cache_usage")
        if writes is not None and writes != short + long:
            raise BudgetError("invalid_benchmark_cache_usage")
        writes = short + long
    if (reads or 0) + (writes or 0) > inputs:
        raise BudgetError("invalid_benchmark_cache_usage")
    # Each input token is billed once. With an omitted breakdown the interval
    # spans all compatible combinations of ordinary tokens, reads and writes.
    remaining = inputs - (reads or 0) - (writes or 0)
    common = outputs * OUTPUT_RATE + (reads or 0) * READ_RATE
    low = common + remaining * (READ_RATE if reads is None else INPUT_RATE)
    high = common + remaining * (WRITE_12H_RATE if writes is None else INPUT_RATE)
    if split is not None:
        low += short * WRITE_30M_RATE + long * WRITE_12H_RATE
        high += short * WRITE_30M_RATE + long * WRITE_12H_RATE
    else:
        low += (writes or 0) * WRITE_30M_RATE
        high += (writes or 0) * WRITE_12H_RATE
    return {"model": response["model"], "input_tokens": inputs, "output_tokens": outputs,
            "lower_cost_nanousd": low, "upper_cost_nanousd": high}


@contextmanager
def _records(ledger, *, live=False):
    # POSIX record locks serialize processes even if relays inherited the same
    # open file description. The mutex covers multiple threads in one process.
    with _FILE_LOCK:
        if type(ledger) is int:
            if fcntl.fcntl(ledger, fcntl.F_GETFL) & os.O_ACCMODE != os.O_RDWR:
                raise BudgetError("unsafe_benchmark_ledger")
            fd = os.dup(ledger)
        else:
            path = Path(ledger).absolute()
            directory = path.parent.stat()
            if (path.parent != path.parent.resolve() or directory.st_uid != os.geteuid()
                    or stat.S_IMODE(directory.st_mode) != 0o700):
                raise BudgetError("unsafe_benchmark_ledger")
            fd = os.open(path, os.O_NOFOLLOW | os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600)
            directory_fd = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        with os.fdopen(fd, "r+b", buffering=0) as stream:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid not in (0, os.geteuid())):
                raise BudgetError("unsafe_benchmark_ledger")
            fcntl.lockf(fd, fcntl.LOCK_EX, 0, 0, os.SEEK_SET)
            stream.seek(0)
            raw = stream.read(4 * 1024 * 1024 + 1)
            if len(raw) > 4 * 1024 * 1024 or (raw and not raw.endswith(b"\n")):
                raise BudgetError("invalid_benchmark_ledger")
            try:
                entries = [json.loads(line) for line in raw.splitlines()]
            except (ValueError, UnicodeError, RecursionError):
                raise BudgetError("invalid_benchmark_ledger") from None
            header = {"ledger": "followup10-live-standard-v1"} if live else _HEADER
            if entries and entries[0] != header:
                raise BudgetError("invalid_benchmark_ledger")
            attempts = {}
            has_capability = False
            round_limit = SCREENING_TARGET
            for entry in entries[1:]:
                if not live and entry == _CAPABILITY and not has_capability:
                    has_capability = True
                    continue
                if (not live and isinstance(entry, dict) and set(entry) == {"round_limit_nanousd"}
                        and _integer(entry["round_limit_nanousd"], ROUND_LIMIT, minimum=round_limit + 1)):
                    round_limit = entry["round_limit_nanousd"]
                    continue
                if not isinstance(entry, dict) or type(entry.get("attempt")) is not int:
                    raise BudgetError("invalid_benchmark_ledger")
                number = entry["attempt"]
                cap = entry.get("cap")
                if (set(entry) == {"attempt", "cap", "phase"} and number == len(attempts) + 1
                        and entry["phase"] in ("feasibility", "screening")
                        and _integer(cap, MAX_OUTPUT_TOKENS, minimum=1)):
                    attempts[number] = dict(entry, settled=False, lower_cost_nanousd=0,
                                            upper_cost_nanousd=_reservation(cap))
                elif (set(entry) == {"attempt", "lower_cost_nanousd", "upper_cost_nanousd"}
                      and number in attempts and not attempts[number]["settled"]
                      and _integer(entry["upper_cost_nanousd"], _reservation(attempts[number]["cap"]))
                      and _integer(entry["lower_cost_nanousd"], entry["upper_cost_nanousd"])):
                    attempts[number].update(entry, settled=True)
                else:
                    raise BudgetError("invalid_benchmark_ledger")
            if not entries:
                _append(stream, header)
            if not live and not has_capability:
                _append(stream, _CAPABILITY)
            yield stream, attempts, round_limit


class BenchmarkBudget:
    def __init__(self, ledger, *, screening_limit=None, live=False):
        if screening_limit is not None and not _integer(screening_limit, ROUND_LIMIT, minimum=1):
            raise BudgetError("invalid_benchmark_round_limit")
        self.ledger = ledger
        self.screening_limit = screening_limit
        self.live = live
        self.prior_cost = 0 if live else CAPABILITY_COST

    def set_round_limit(self, nanousd):
        """Persist an intentional increase for every relay. The supervisor owns the directory."""
        if self.live or type(self.ledger) is int or not _integer(nanousd, ROUND_LIMIT, minimum=SCREENING_TARGET):
            raise BudgetError("invalid_benchmark_round_limit")
        with _records(self.ledger) as (stream, _, current):
            if nanousd < current:
                raise BudgetError("invalid_benchmark_round_limit")
            if nanousd > current:
                _append(stream, {"round_limit_nanousd": nanousd})

    def reserve(self, request, *, phase="feasibility"):
        if phase not in ("feasibility", "screening"):
            raise BudgetError("unknown_benchmark_phase")
        body = prepare_request(request)
        cap = body["max_output_tokens"]
        with _records(self.ledger, live=self.live) as (stream, attempts, round_limit):
            total = self.prior_cost + sum(a["upper_cost_nanousd"] for a in attempts.values())
            # Both phases draw on the same round allocation. Outstanding holds
            # from earlier profiles and concurrently running relays count here.
            limit = min(round_limit, self.screening_limit or round_limit)
            hold = _reservation(cap)
            if total + hold > limit:
                unpaid = sum(a["upper_cost_nanousd"] for a in attempts.values() if not a["settled"])
                if total - unpaid + hold <= limit:
                    raise BudgetError("benchmark_unsettled_reservations_limit")
                raise BudgetError("benchmark_phase_budget_exhausted")
            number = len(attempts) + 1
            _append(stream, {"attempt": number, "phase": phase, "cap": cap})
            return number, body

    def settle(self, reservation_id, response):
        with _records(self.ledger, live=self.live) as (stream, attempts, _):
            if type(reservation_id) is not int or reservation_id not in attempts or attempts[reservation_id]["settled"]:
                raise BudgetError("unknown_or_settled_benchmark_reservation")
            receipt = _usage_bounds(response, attempts[reservation_id]["cap"])
            _append(stream, {"attempt": reservation_id, "lower_cost_nanousd": receipt["lower_cost_nanousd"],
                             "upper_cost_nanousd": receipt["upper_cost_nanousd"]})
            return receipt

    def summary(self):
        with _records(self.ledger, live=self.live) as (_, attempts, round_limit):
            rows = attempts.values()
            limit = min(round_limit, self.screening_limit or round_limit)
            return {"model": MODEL, "reasoning_effort": "medium", "reasoning_mode": "standard",
                    "feasibility_limit_nanousd": limit, "screening_limit_nanousd": limit,
                    "round_target_nanousd": 40_000_000_000 if self.live else SCREENING_TARGET,
                    "authorized_max_nanousd": round_limit if self.live else ROUND_LIMIT,
                    "request_byte_limit": MAX_REQUEST_BYTES, "output_token_limit": MAX_OUTPUT_TOKENS,
                    "capability_probe_attempts": int(not self.live), "capability_probe_cost_nanousd": self.prior_cost,
                    "total_provider_attempts": int(not self.live) + len(rows),
                    "reserved_attempts": len(rows), "settled_attempts": sum(a["settled"] for a in rows),
                    "unsettled_attempts": sum(not a["settled"] for a in rows),
                    "lower_cost_nanousd": self.prior_cost + sum(a["lower_cost_nanousd"] for a in rows),
                    "upper_cost_nanousd": self.prior_cost + sum(a["upper_cost_nanousd"] for a in rows)}


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Set the shared Follow-up 07 ceiling on the installed round ledger.")
    parser.add_argument("--set-round-limit-usd", type=int, choices=range(60, 91), required=True, metavar="60..90")
    args = parser.parse_args()
    path = Path("/var/lib/cse506-followup07/budget/usage.jsonl")
    if os.geteuid() != 0 or not path.is_file():
        parser.error("requires the existing root-owned Follow-up 07 round ledger")
    account = BenchmarkBudget(path)
    account.set_round_limit(args.set_round_limit_usd * 1_000_000_000)
    print(json.dumps(account.summary(), sort_keys=True))
