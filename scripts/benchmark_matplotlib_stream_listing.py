"""Prove that Matplotlib's fifth native shell result differs only on the two witnessed displays."""
from hashlib import sha256

from benchmark_gnu_stream_order import _operands, diagnostic_kind, project_gnu_order, restore_gnu_order
from benchmark_listing_capture import FIFTH_COMMAND_SHA256
from benchmark_listing_fidelity import _observed_stdout
from benchmark_listing_match import _observe
from benchmark_listing_model import BYTE_BUDGET, verify_structured_pair
from restricted_hook import digest


HEADER = "Process exited with code 0\nOutput:\n"


def _hash(raw):
    return sha256(raw.encode("utf-8", "surrogatepass")).hexdigest()


def checked_matplotlib_stream_listing(command, original_raw, current_raw, witness):
    """First restore the signed ls diagnostic position; then prove exactly the six mount clocks and proc nlink.

    Returns the intermediate, with every *current* clock preserved, for the independent listing protocol.
    Both inputs are full native bodies. A clipped model result cannot establish those bodies here.
    """
    if (not isinstance(command, str) or _hash(command) != FIFTH_COMMAND_SHA256
            or witness is None or witness.index != 4 or witness.command != command
            or witness.original != original_raw or len(witness.spans) != 6 or witness.proc_link_span is None
            or not all(isinstance(v, str) and v.isascii() and 0 < len(v) <= BYTE_BUDGET
                       for v in (original_raw, current_raw))):
        return None
    merged = project_gnu_order(command, original_raw, current_raw)
    if merged is None:
        return None
    intermediate, detail = merged
    # This observation pinned the fifth command's single GNU ls diagnostic. Other errors stay strict.
    positions = detail["original_error_positions"]
    if (len(positions) != 1 or
            diagnostic_kind(original_raw.splitlines(keepends=True)[positions[0]], _operands(command)) != "ls"):
        return None
    listing = _observe(HEADER + intermediate, original_raw, witness.spans, witness.proc_link_span)
    if (listing is None or listing[0] != HEADER + original_raw or listing[1] != _hash(intermediate)
            or not 0 < listing[2] <= 7):
        return None
    return merged


def verify_matplotlib_stream_listing(command, call_id, witness, detail, listing_detail, *, original_native_sha,
                                     observed_native_sha, original_result_sha, observed_result_sha, intermediate_result_sha):
    """Rebuild all three full native bodies and compare their recorded and model-facing hashes.

    The caller supplies the actual native record/replay receipt hashes and the separately validated
    signed, observed and intermediate request components. A returned hash belongs *only* to the
    listing-only verifier's intermediate, after validation of the untouched replay native receipt.
    """
    if (not isinstance(listing_detail, dict) or listing_detail.get("call_id_sha256") != digest(call_id)
            or witness is None or not isinstance(witness.original, str)):
        raise ValueError("Matplotlib listing observation belongs to another call")
    intermediate, changes = _observed_stdout(witness, listing_detail)
    if (sum(changes) <= 0 or sum(changes) != listing_detail.get("changed_fields")
            or _hash(intermediate) != listing_detail.get("output_sha256")):
        raise ValueError("invalid intermediate Matplotlib listing observation")
    current = restore_gnu_order(command, intermediate, detail)
    original = witness.original
    if (_hash(original) != original_native_sha or _hash(current) != observed_native_sha
            or checked_matplotlib_stream_listing(command, original, current, witness) != (intermediate, detail)):
        raise ValueError("Matplotlib listing and stream order differ from native evidence")
    for raw, expected in ((current, observed_result_sha), (intermediate, intermediate_result_sha)):
        verify_structured_pair(command, call_id, original, raw, original_result_sha, expected)
    return _hash(intermediate)
