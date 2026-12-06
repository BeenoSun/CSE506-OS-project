"""Join privately authenticated listing projections to actual native command outcomes."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat

from benchmark_budget import encode_request
from benchmark_listing_match import LIMIT, MINUTE, load_listing_proof
from benchmark_listing_model import verify_structured_pair
from benchmark_practical_match import validate_components
from replay_tape import _validate_signature, signature_differences
from restricted_hook import digest
from verify_real_demo import read_jsonl, require


FIELDS = {"observed_request_sha256", "observed_request_signature", "observed_request_components", "historical_listing_observations",
          "historical_listing_call_ids", "historical_listing_raw"}


def _hash(text):
    return sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _counts(verified):
    times = [minutes for minutes, _ in verified.values()]
    links = [changed for _, changed in verified.values()]
    return {"verified_listing_timestamp_actions": sum(bool(n) for n in times),
            "verified_listing_timestamp_fields": sum(times),
            "verified_listing_proc_link_actions": sum(links),
            "verified_listing_proc_link_fields": sum(links)}


def _observed_stdout(witness, detail):
    minutes = detail["observed_minutes"]
    require(isinstance(minutes, list) and len(minutes) == len(witness.spans)
            and all(isinstance(value, str) and re.fullmatch(MINUTE, value) for value in minutes),
            "listing projection lacks the observed display minutes")
    replacements = list(zip(witness.spans, minutes, strict=True))
    original = witness.original
    changed_minutes = sum(original[start:end] != value for (start, end), value in replacements)
    proc_span = getattr(witness, "proc_link_span", None)
    require(("observed_proc_link_count" in detail) == (proc_span is not None),
            "listing projection has a missing or unexpected procfs observation")
    changed_links = 0
    if proc_span is not None:
        count = detail["observed_proc_link_count"]
        start, end = proc_span
        require(type(count) is int and 1 <= count < 2 ** 32 and re.fullmatch("[1-9][0-9]*", original[start:end]),
                "invalid witnessed procfs link count")
        changed_links = int(original[start:end] != str(count))
        replacements.append((proc_span, str(count)))
    # Retain original offsets when a verified decimal link count has a different width.
    raw = original
    for (start, end), value in sorted(replacements, reverse=True):
        raw = raw[:start] + value + raw[end:]
    return raw, (changed_minutes, changed_links)


def _load_witnesses(tape_path, stamp, exchanges):
    directory = Path(tape_path).parent.parent
    def load(name):
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(directory / name, flags), "rb") as source:
            require(stat.S_IMODE(os.fstat(source.fileno()).st_mode) == 0o400,
                    "listing proof is not sealed read-only")
            witnesses = load_listing_proof(source.fileno(), stamp, exchanges)
            observations = json.loads(os.pread(source.fileno(), LIMIT + 1, 0))["observations"]
            # Keep the original failed replay's full stdout and both raw digests bound,
            # including fields the matcher no longer needs after loading the root proof.
            hashes = {item["call_id_sha256"]: digest(item) for item in observations}
            require(hashes.keys() == {digest(key) for key in witnesses}, "listing proof observation identities differ")
            return witnesses, hashes
    first, first_hashes = load("listing-proof.json")
    try:
        extended, extended_hashes = load("listing-proof-2.json")
    except FileNotFoundError:
        return first
    require(len(extended) == len(first) + 1 and first_hashes.items() <= extended_hashes.items(),
            "second listing proof lacks the original evidence")
    return extended


def _validate_rows(rows, exchanges, witnesses, original, repeated):
    by_call = {digest(key): (key, witness) for key, witness in witnesses.items()}
    record = {action["call_id_sha256"]: action for action in original}
    replay = {action["call_id_sha256"]: action for action in repeated}
    changed_commands = {key for key in by_call.keys() & record.keys() & replay.keys()
                        if record[key]["output_sha256"] != replay[key]["output_sha256"]}
    verified = {}
    for row in rows:
        index = row["index"]
        exchange = exchanges[index]
        expected = exchange["request_components"]
        necessary = [result["call_id_sha256"] for result in expected["tool_results"]
                     if result["call_id_sha256"] in changed_commands]
        require(necessary == row.get("historical_listing_call_ids", []),
                "listing evidence does not cover the changed command results in this request")
        if not FIELDS.intersection(row):
            continue
        ids = row["historical_listing_call_ids"]
        details = row["historical_listing_raw"]
        require(FIELDS <= row.keys() and isinstance(ids, list) and bool(ids) and len(ids) == len(set(ids))
                and type(row["historical_listing_observations"]) is int
                and len(ids) == row["historical_listing_observations"] and set(ids) <= by_call.keys()
                and [item["call_id_sha256"] for item in details] == ids,
                "invalid listing projection count or call identity")
        observed = row["observed_request_components"]
        signature = row["observed_request_signature"]
        _validate_signature(signature)
        validate_components(observed, signature)
        positions = [detail["input_index"] for detail in details]
        require(all(type(p) is int and 0 <= p < len(signature["input"]) for p in positions)
                and len(set(positions)) == len(positions)
                and signature.get("normalization") == exchange["request"].get("normalization")
                and signature_differences(signature, exchange["request"]) == [f"input[{p}]" for p in positions],
                "listing projection altered an unrelated request input or setting")
        request_sha = sha256(encode_request(exchange["request"])).hexdigest()
        require(row["request_sha256"] == request_sha and row["request_components"] == expected
                and row["observed_request_sha256"] == sha256(encode_request(signature)).hexdigest()
                and row["observed_request_sha256"] != request_sha
                and observed["environment"] == expected["environment"]
                and len(observed["tool_results"]) == len(expected["tool_results"]),
                "listing projection altered other request components")
        changed = {}
        for old, new in zip(expected["tool_results"], observed["tool_results"], strict=True):
            if old != new:
                require(old["call_id_sha256"] == new["call_id_sha256"] and
                        old["status"] == new["status"] == "executed_success"
                        and old["output_sha256"] != new["output_sha256"],
                        "listing projection changed another result field")
                changed[new["call_id_sha256"]] = (old["output_sha256"], new["output_sha256"])
        require(list(changed) == ids, "listing projection changed extra or misordered tool results")
        for detail in details:
            key = detail["call_id_sha256"]
            call_id, witness = by_call[key]
            require(key in record and key in replay and
                    all(action["model_index"] == witness.index < index
                        and action["actual_kind"] == "command_execution" and action["exit_code"] == 0
                        and action["command_sha256"] == _hash(witness.command)
                        for action in (record[key], replay[key])),
                    "listing projection does not belong to the verified native command")
            count = detail["changed_fields"]
            raw, differences = _observed_stdout(witness, detail)
            require(record[key]["output_sha256"] == _hash(witness.original)
                    and replay[key]["output_sha256"] == detail["output_sha256"] == _hash(raw)
                    and replay[key]["output_sha256"] != record[key]["output_sha256"]
                    and type(count) is int and count == sum(differences) and count > 0
                    and verified.get(key, differences) == differences,
                    "listing projection does not match measured stdout or field count")
            verify_structured_pair(witness.command, call_id, witness.original, raw, *changed[key])
            verified[key] = differences
    return _counts(verified)


def listing_receipt(tape_path, stamp, exchanges, replay_journal, original, repeated):
    """Count distinct native executions once, even when their results recur in later requests."""
    rows = read_jsonl(replay_journal)
    projected = [row for row in rows if FIELDS.intersection(row)]
    task = Path(tape_path).parent.parent
    if not projected and not os.path.lexists(task / "listing-proof.json") and not os.path.lexists(task / "listing-proof-2.json"):
        return _counts({})
    require(all(row.get("type") == "exchange" and FIELDS <= row.keys() and
                type(row.get("index")) is int and 0 <= row["index"] < len(exchanges) for row in projected),
            "invalid listing projection journal row")
    return _validate_rows([row for row in rows if row.get("type") == "exchange"], exchanges,
                          _load_witnesses(tape_path, stamp, exchanges), original, repeated)
