"""Durable spend reservations for one text-only public Responses pilot."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import stat


DEFAULT_MODEL = "gpt-5.4-mini"
SUPPORTED_RESPONSE_MODELS = frozenset((DEFAULT_MODEL, "gpt-5.4-mini-2026-03-17"))
MAX_REQUESTS = 12
EXTENSION_REQUESTS = 8
EXTENDED_MAX_REQUESTS = MAX_REQUESTS + EXTENSION_REQUESTS
MAX_OUTPUT_TOKENS = 4096
INPUT_TOKEN_LIMIT = 400_000
MAX_REQUEST_BYTES = 256 * 1024
API_BUDGET_NANOUSD = 10_000_000_000
# Standard text rates from https://developers.openai.com/api/docs/models/gpt-5.4-mini .
# A nanodollar per token is $0.001 per million tokens.
INPUT_RATE = 750
CACHED_RATE = 75
OUTPUT_RATE = 4500
MAX_POST_COST = INPUT_TOKEN_LIMIT * INPUT_RATE + MAX_OUTPUT_TOKENS * OUTPUT_RATE
PILOT_CEILING_NANOUSD = MAX_REQUESTS * MAX_POST_COST
EXTENSION_MARKER = {"grant": "followup06_additional_recording"}
TOKEN_FIELDS = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_tokens", "total_tokens")


class BudgetError(ValueError):
    """Fixed-category error suitable for reporting without request or response data."""


def _integer(value, maximum, *, minimum=0):
    return type(value) is int and minimum <= value <= maximum


def usage_cost_nanousd(input_tokens, cached_input_tokens, output_tokens):
    return ((input_tokens - cached_input_tokens) * INPUT_RATE
            + cached_input_tokens * CACHED_RATE + output_tokens * OUTPUT_RATE)


def _local_tools(tools):
    if not isinstance(tools, list):
        return False
    for tool in tools:
        if not isinstance(tool, dict):
            return False
        kind = tool.get("type")
        if kind in ("function", "custom"):
            continue
        if kind == "namespace" and _local_tools(tool.get("tools")):
            continue
        if kind == "tool_search" and tool.get("execution") == "client":
            continue
        return False
    return True


def _text_only(items):
    if isinstance(items, str):
        return True
    if not isinstance(items, list):
        return False
    for item in items:
        if not isinstance(item, dict):
            return False
        kind = item.get("type", "message")
        if kind in ("message", "agent_message"):
            content = item.get("content")
            if isinstance(content, str):
                continue
            if not isinstance(content, list) or any(not isinstance(part, dict) or part.get("type") not in
                    ("input_text", "output_text", "refusal") for part in content):
                return False
        elif kind in ("function_call_output", "custom_tool_call_output"):
            if not _text_only([{"content": item.get("output")}]):
                return False
        elif kind in ("additional_tools", "tool_search_output"):
            if not _local_tools(item.get("tools")):
                return False
        elif kind not in ("reasoning", "function_call", "custom_tool_call", "tool_search_call"):
            return False
    return True


def prepare_api_request(request, model=DEFAULT_MODEL):
    """Keep native text, context and local tools while explicitly bounding the paid operation."""
    if (not isinstance(request, dict) or model != DEFAULT_MODEL or request.get("model") != model
            or request.get("stream") is not True):
        raise BudgetError("unsupported_api_pilot_request")
    if (request.get("service_tier") not in (None, "auto", "default")
            or request.get("background") or request.get("previous_response_id") is not None
            or request.get("conversation") is not None or request.get("prompt") is not None
            or request.get("prompt_cache_retention") not in (None, "in_memory")
            or request.get("prompt_cache_options") is not None):
        raise BudgetError("unsupported_api_billing_mode")
    if not _local_tools(request.get("tools", [])) or not _text_only(request.get("input")):
        raise BudgetError("unsupported_api_input_or_tool")
    cap = request.get("max_output_tokens", MAX_OUTPUT_TOKENS)
    if not _integer(cap, 2**63 - 1, minimum=1):
        raise BudgetError("invalid_api_output_limit")
    outbound = dict(request, max_output_tokens=min(cap, MAX_OUTPUT_TOKENS), service_tier="default", store=False)
    if len(json.dumps(outbound, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()) > MAX_REQUEST_BYTES:
        raise BudgetError("api_request_size_limit")
    return outbound


def normalize_usage(response, max_output_tokens=MAX_OUTPUT_TOKENS):
    """Validate the known text model, service tier, and terminal Responses usage."""
    if (not isinstance(response, dict) or not isinstance(response.get("model"), str)
            or response["model"] not in SUPPORTED_RESPONSE_MODELS
            or response.get("service_tier") not in (None, "default")
            or response.get("status", "completed") != "completed"):
        raise BudgetError("unexpected_api_usage_model_or_tier")
    usage = response.get("usage")
    if not isinstance(usage, dict):
        raise BudgetError("missing_api_usage")
    input_details = usage.get("input_tokens_details", {})
    output_details = usage.get("output_tokens_details", {})
    if not isinstance(input_details, dict) or not isinstance(output_details, dict):
        raise BudgetError("invalid_api_usage")
    counts = {"input_tokens": usage.get("input_tokens"), "output_tokens": usage.get("output_tokens"),
              "cached_input_tokens": input_details.get("cached_tokens", 0),
              "reasoning_tokens": output_details.get("reasoning_tokens", 0), "total_tokens": usage.get("total_tokens")}
    if (not _integer(counts["input_tokens"], INPUT_TOKEN_LIMIT)
            or not _integer(counts["output_tokens"], max_output_tokens)
            or not _integer(counts["cached_input_tokens"], counts["input_tokens"])
            or not _integer(counts["reasoning_tokens"], counts["output_tokens"])
            or type(counts["total_tokens"]) is not int
            or counts["total_tokens"] != counts["input_tokens"] + counts["output_tokens"]):
        raise BudgetError("invalid_api_usage")
    return {"model": response["model"], **counts, "cost_nanousd": usage_cost_nanousd(
        counts["input_tokens"], counts["cached_input_tokens"], counts["output_tokens"])}


@contextmanager
def _ledger_file(ledger):
    """Serialize independent relay executions, including startup after an interrupted POST."""
    if type(ledger) is int:
        if fcntl.fcntl(ledger, fcntl.F_GETFL) & os.O_ACCMODE != os.O_RDWR:
            raise BudgetError("unsafe_api_ledger_file")
        fd = os.dup(ledger)
    else:
        path = Path(ledger).absolute()
        directory = path.parent.stat()
        if (path.parent != path.parent.resolve() or directory.st_uid != os.geteuid()
                or stat.S_IMODE(directory.st_mode) != 0o700):
            raise BudgetError("unsafe_api_ledger_directory")
        fd = os.open(path, os.O_NOFOLLOW | os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600)
        # Persist the new directory entry as well as the file's later reservation.
        dfd = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    with os.fdopen(fd, "r+b", buffering=0) as stream:
        meta = os.fstat(fd)
        if (not stat.S_ISREG(meta.st_mode) or stat.S_IMODE(meta.st_mode) != 0o600
                or meta.st_uid not in (0, os.geteuid()) or meta.st_nlink != 1):
            raise BudgetError("unsafe_api_ledger_file")
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            stream.seek(0)
            data = stream.read(64 * 1024 + 1)
            if len(data) > 64 * 1024 or (data and not data.endswith(b"\n")):
                raise BudgetError("invalid_api_ledger")
            charges = []
            extension = False
            for line in data.splitlines():
                try:
                    entry = json.loads(line)
                except (ValueError, RecursionError):
                    raise BudgetError("invalid_api_ledger") from None
                if entry == EXTENSION_MARKER:
                    if extension or len(charges) != MAX_REQUESTS:
                        raise BudgetError("invalid_api_ledger")
                    extension = True
                    continue
                if not isinstance(entry, dict) or type(entry.get("attempt")) is not int:
                    raise BudgetError("invalid_api_ledger")
                index = entry["attempt"]
                limit = EXTENDED_MAX_REQUESTS if extension else MAX_REQUESTS
                if set(entry) == {"attempt"} and index == len(charges) + 1 and index <= limit:
                    charges.append(None)
                elif (set(entry) == {"attempt", "cost_nanousd"} and 1 <= index <= len(charges)
                      and charges[index - 1] is None and _integer(entry["cost_nanousd"], MAX_POST_COST)):
                    charges[index - 1] = entry["cost_nanousd"]
                else:
                    raise BudgetError("invalid_api_ledger")
            yield stream, charges, extension
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)


def _append(stream, record):
    data = (json.dumps(record, separators=(",", ":")) + "\n").encode()
    stream.seek(0, os.SEEK_END)
    if stream.write(data) != len(data):
        raise BudgetError("incomplete_api_ledger_write")
    os.fsync(stream.fileno())


def _upper(charges):
    return sum(MAX_POST_COST if charge is None else charge for charge in charges)


class ApiBudget:
    """Reserve before dispatch. Missing or invalid receipts leave the whole reservation charged."""
    def __init__(self, model=DEFAULT_MODEL, max_requests=MAX_REQUESTS, *, ledger, authorized_extension=False):
        limit = EXTENSION_REQUESTS if authorized_extension else MAX_REQUESTS
        if (type(authorized_extension) is not bool or model != DEFAULT_MODEL
                or not _integer(max_requests, limit, minimum=1)):
            raise BudgetError("invalid_api_pilot_limits")
        self.model = model
        self.max_requests = max_requests
        self.ledger = ledger
        self.attempts = 0
        self.completed = []
        self.pending = None
        self.authorized_extension = authorized_extension
        if authorized_extension:
            with _ledger_file(ledger) as (stream, charges, claimed):
                if claimed or len(charges) != MAX_REQUESTS:
                    raise BudgetError("api_extension_unavailable")
                self.opening_upper = _upper(charges)
                if self.opening_upper + MAX_POST_COST > PILOT_CEILING_NANOUSD:
                    raise BudgetError("api_pilot_budget_exhausted")
                # Consume the single-run grant even if the relay exits before its first POST.
                _append(stream, EXTENSION_MARKER)
            self.grant_pid = os.getpid()

    def reserve(self, request):
        prepared = prepare_api_request(request, self.model)
        if self.pending is not None:
            raise BudgetError("unsettled_api_request")
        if self.attempts >= self.max_requests:
            raise BudgetError("api_request_limit")
        with _ledger_file(self.ledger) as (stream, charges, claimed):
            if self.authorized_extension and (not claimed or self.grant_pid != os.getpid()
                                               or len(charges) != MAX_REQUESTS + self.attempts):
                raise BudgetError("api_extension_unavailable")
            limit = EXTENDED_MAX_REQUESTS if self.authorized_extension else MAX_REQUESTS
            if len(charges) >= limit or _upper(charges) + MAX_POST_COST > PILOT_CEILING_NANOUSD:
                raise BudgetError("api_pilot_budget_exhausted")
            number = len(charges) + 1
            _append(stream, {"attempt": number})
            self.attempts += 1
            self.pending = number, prepared["max_output_tokens"]
        return prepared

    def complete(self, response):
        if self.pending is None:
            raise BudgetError("no_pending_api_request")
        number, cap = self.pending
        receipt = normalize_usage(response, cap)
        with _ledger_file(self.ledger) as (stream, charges, _):
            if len(charges) < number or charges[number - 1] is not None:
                raise BudgetError("invalid_api_ledger")
            _append(stream, {"attempt": number, "cost_nanousd": receipt["cost_nanousd"]})
            self.completed.append(receipt)
            self.pending = None
        return dict(receipt)

    def summary(self):
        known = sum(r["cost_nanousd"] for r in self.completed)
        unsettled = self.attempts - len(self.completed)
        with _ledger_file(self.ledger) as (_, charges, _claimed):
            extension = ({"authorized_extension": True, "ledger_request_limit": EXTENDED_MAX_REQUESTS,
                          "ledger_ceiling_nanousd": PILOT_CEILING_NANOUSD,
                          "ledger_opening_upper_nanousd": self.opening_upper} if self.authorized_extension else {})
            return {**extension, "model": self.model, "request_limit": self.max_requests,
                    "output_token_limit": MAX_OUTPUT_TOKENS, "input_token_limit": INPUT_TOKEN_LIMIT,
                    "budget_nanousd": API_BUDGET_NANOUSD, "reserved_attempts": self.attempts,
                    "completed_requests": len(self.completed), "unsettled_attempts": unsettled,
                    **{key: sum(r[key] for r in self.completed) for key in TOKEN_FIELDS},
                    "known_cost_nanousd": known, "upper_cost_nanousd": known + MAX_POST_COST * unsettled,
                    "ledger_reserved_attempts": len(charges), "ledger_upper_cost_nanousd": _upper(charges)}
