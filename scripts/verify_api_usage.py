"""Reconcile the pilot's fixed-price ledger with completed Responses SSE events."""
from functools import lru_cache
from hashlib import sha256
import json

from replay_api_budget import (API_BUDGET_NANOUSD, DEFAULT_MODEL, INPUT_TOKEN_LIMIT, MAX_OUTPUT_TOKENS,
                               MAX_REQUESTS, SUPPORTED_RESPONSE_MODELS)
from replay_tape import HEX_DIGEST, frame_bytes
from verify_real_demo import EvidenceError, integer, require


TOKEN_FIELDS = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_tokens", "total_tokens")
# The last pre-grant receipt priced eight requests at 20,579,250 nanodollars;
# the four earlier attempts still reserve their full 318,432,000 each.
GRANT_OPENING_UPPER = 1_294_307_250
GRANT_OPENING_REQUESTS = 12
GRANT_MAX_REQUESTS = 8
GRANT_COST_CEILING = 3_821_184_000
GRANT_FIELDS = {"authorized_extension", "ledger_request_limit", "ledger_ceiling_nanousd",
                "ledger_opening_upper_nanousd"}


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                             allow_nan=False).encode()).hexdigest()


@lru_cache(maxsize=1)
def native_output_limits():
    # Only caps below the pilot maximum can change the outgoing limit. The native tape
    # stores digests of request fields, so reconstruct this small finite domain once.
    return {digest(n): n for n in range(1, MAX_OUTPUT_TOKENS)}


def completed_response(exchange):
    wire = b"".join(data for _, data in frame_bytes(exchange)).replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    completed = []
    for block in wire.split(b"\n\n"):
        payload = b"\n".join(line[5:].removeprefix(b" ") for line in block.split(b"\n") if line.startswith(b"data:"))
        if not payload or payload == b"[DONE]":
            continue
        try:
            event = json.loads(payload)
        except (ValueError, RecursionError):
            raise EvidenceError("malformed API usage stream") from None
        require(isinstance(event, dict), "invalid API event")
        if event.get("type") == "response.completed":
            completed.append(event.get("response"))
    require(len(completed) == 1 and isinstance(completed[0], dict), "missing or repeated completed API response")
    return completed[0]


def metered_usage(response, output_limit):
    """Derive a receipt independently of the relay's live budget accounting."""
    require(isinstance(response.get("model"), str) and response["model"] in SUPPORTED_RESPONSE_MODELS
            and response.get("status", "completed") == "completed"
            and response.get("service_tier") in (None, "default"), "response model, state or tier is outside pilot pricing")
    if response.get("max_output_tokens") is not None:
        require(integer(response["max_output_tokens"], 1) and response["max_output_tokens"] == output_limit,
                "response output cap differs from the effective API request")
    usage = response.get("usage")
    require(isinstance(usage, dict) and all(integer(usage.get(k)) for k in ("input_tokens", "output_tokens", "total_tokens")),
            "missing or malformed provider token counts")
    inputs, outputs, total = (usage[k] for k in ("input_tokens", "output_tokens", "total_tokens"))
    input_details = usage.get("input_tokens_details", {})
    output_details = usage.get("output_tokens_details", {})
    require(isinstance(input_details, dict) and isinstance(output_details, dict), "malformed provider token details")
    cached = input_details.get("cached_tokens", 0)
    reasoning = output_details.get("reasoning_tokens", 0)
    require(integer(cached) and integer(reasoning) and cached <= inputs <= INPUT_TOKEN_LIMIT
            and reasoning <= outputs <= output_limit and inputs + outputs == total,
            "provider token counts exceed limits or fail reconciliation")
    return {"model": response["model"], "input_tokens": inputs, "cached_input_tokens": cached, "output_tokens": outputs,
            "reasoning_tokens": reasoning, "total_tokens": total,
            "cost_nanousd": (inputs - cached) * 750 + cached * 75 + outputs * 4500}


def check_dispatch(exchange, row, model):
    dispatch = row.get("api_request")
    require(isinstance(dispatch, dict) and dispatch.get("model") == model and dispatch.get("store") is False
            and dispatch.get("service_tier") == "default" and integer(dispatch.get("max_output_tokens"), 1)
            and dispatch["max_output_tokens"] <= MAX_OUTPUT_TOKENS
            and all(isinstance(dispatch.get(k), str) and HEX_DIGEST.fullmatch(dispatch[k])
                    for k in ("native_sha256", "effective_sha256")), "missing or unbounded API dispatch")
    native = exchange["request"]
    fields = native["fields"]
    require(fields.get("model") == digest(model), "native request has a different billable model")
    cap = MAX_OUTPUT_TOKENS
    if "max_output_tokens" in fields:
        cap = native_output_limits().get(fields["max_output_tokens"], MAX_OUTPUT_TOKENS)
    require(dispatch["max_output_tokens"] == cap, "dispatch changed the native or configured output limit")
    effective = {k: v for k, v in native.items() if k != "sha256"}
    effective["fields"] = {**fields, "store": digest(False), "service_tier": digest("default"), "max_output_tokens": digest(cap)}
    require(dispatch.get("effective_signature_sha256") == digest(effective), "dispatch changed other native request semantics")
    require((dispatch["native_sha256"] == dispatch["effective_sha256"]) == (native["fields"] == effective["fields"]),
            "native and outbound body digests disagree with the bounded field changes")
    return dispatch["max_output_tokens"]


def verify_record_usage(tape, record_rows, *, model, max_requests, authorized_extension=False):
    """Reconstruct the recording charge from the provider and the relay independently."""
    require(model == DEFAULT_MODEL and integer(max_requests, 1) and max_requests <= MAX_REQUESTS,
            "unsupported API pilot model or request limit")
    n = len(tape["exchanges"])
    require(0 < n <= max_requests and len(record_rows) == n + 2, "API attempt count differs from tape")
    require(record_rows[0].get("source") == "openai_responses_api", "invalid API recording source")
    receipts = []
    for i, exchange in enumerate(tape["exchanges"]):
        row = record_rows[i + 1]
        require(row.get("type") == "exchange" and integer(row.get("index")) and row["index"] == i,
                "billing receipt does not identify its exchange")
        receipt = metered_usage(completed_response(exchange), check_dispatch(exchange, row, model))
        require(digest(row.get("api_usage")) == digest(receipt), "API receipt differs from completed response usage")
        receipts.append(receipt)
    end = record_rows[-1]
    require(end.get("type") == "summary" and integer(end.get("outbound_post_attempts")) and end["outbound_post_attempts"] == n,
            "outbound API attempts differ from completed exchanges")
    accounting = end.get("api_budget")
    require(isinstance(accounting, dict), "API budget summary is missing")
    require(("authorized_extension" not in record_rows[0] and not authorized_extension) or
            (record_rows[0].get("authorized_extension") is True and authorized_extension),
            "recording endpoint grant differs from its manifest")
    tokens = {k: sum(r[k] for r in receipts) for k in TOKEN_FIELDS}
    cost = sum(r["cost_nanousd"] for r in receipts)
    expected = {"model": model, "request_limit": max_requests, "input_token_limit": INPUT_TOKEN_LIMIT,
                "output_token_limit": MAX_OUTPUT_TOKENS, "budget_nanousd": API_BUDGET_NANOUSD,
                "reserved_attempts": n, "completed_requests": n, "unsettled_attempts": 0,
                "known_cost_nanousd": cost, "upper_cost_nanousd": cost, **tokens}
    require(all(digest(accounting.get(k)) == digest(v) for k, v in expected.items()),
            "recorded budget totals differ from completed API responses")
    attempts, ceiling = (accounting.get(k) for k in ("ledger_reserved_attempts", "ledger_upper_cost_nanousd"))
    grant = {}
    if authorized_extension:
        grant = {"authorized_extension": True, "ledger_request_limit": GRANT_OPENING_REQUESTS + GRANT_MAX_REQUESTS,
                 "ledger_ceiling_nanousd": GRANT_COST_CEILING, "ledger_opening_upper_nanousd": GRANT_OPENING_UPPER}
        require(max_requests <= GRANT_MAX_REQUESTS and all(digest(accounting.get(k)) == digest(v)
                for k, v in grant.items()) and integer(attempts) and attempts == GRANT_OPENING_REQUESTS + n
                and integer(ceiling) and ceiling == GRANT_OPENING_UPPER + cost <= GRANT_COST_CEILING,
                "one-time grant ledger does not reconcile with the prior reservations and current receipts")
        # The conservative reservation must fit *before* each POST, including the last.
        before = GRANT_OPENING_UPPER
        for receipt in receipts:
            require(before + INPUT_TOKEN_LIMIT * 750 + MAX_OUTPUT_TOKENS * 4500 <= GRANT_COST_CEILING,
                    "a full pre-dispatch reservation would exceed the authorized ceiling")
            before += receipt["cost_nanousd"]
    else:
        require(GRANT_FIELDS.isdisjoint(accounting) and integer(attempts, n) and attempts <= MAX_REQUESTS
                and integer(ceiling, cost) and ceiling <= API_BUDGET_NANOUSD
                and ceiling - cost <= (attempts - n) * (INPUT_TOKEN_LIMIT * 750 + MAX_OUTPUT_TOKENS * 4500),
                "invalid cumulative API budget or unresolved reservation")
    return {"requested_model": model, "returned_models": sorted({r["model"] for r in receipts}), **tokens,
            "recorded_api_requests": n, "recorded_cost_nanousd": cost,
            "ledger_reserved_attempts": attempts, "ledger_upper_cost_nanousd": ceiling, "budget_nanousd": API_BUDGET_NANOUSD,
            **grant}


def verify_usage(tape, record_rows, replay_rows, *, model, max_requests, authorized_extension=False):
    report = verify_record_usage(tape, record_rows, model=model, max_requests=max_requests,
                                 authorized_extension=authorized_extension)
    require(len(replay_rows) == len(record_rows) and replay_rows[0].get("source") == "tape",
            "offline replay source or exchange count differs")
    for i, row in enumerate(replay_rows[1:-1]):
        require(row.get("type") == "exchange" and integer(row.get("index")) and row["index"] == i,
                "replay does not identify its exchange")
    forbidden = {"api_budget", "api_request", "api_usage", "api_origin", "api_model"} | GRANT_FIELDS
    require(all(forbidden.isdisjoint(row)
                and integer(row.get("outbound_post_attempts", 0)) and row.get("outbound_post_attempts", 0) == 0
                for row in replay_rows), "offline replay contains a billed dispatch or accounting state")
    return {**report, "replay_api_requests": 0, "replay_cost_nanousd": 0}
