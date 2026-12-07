"""Frozen corrected evidence and prospective order for the heavy contention extension."""
from hashlib import sha256
import json
from pathlib import Path

from benchmark_e2e_design import trial_order


REVISED = Path(__file__).resolve().parents[2] / "docs/evidence/followup08-reliability/snapshot.json"
REVISED_SHA256 = "13f02a52b302ba734857e9ded69467cec831062c886a1987a6f9e6d215814345"


def load_revised(path=REVISED):
    """Authenticate the 54 corrected observations before deriving any extension."""
    raw = Path(path).read_bytes()
    if sha256(raw).hexdigest() != REVISED_SHA256:
        raise ValueError("corrected Follow-up 08 snapshot digest differs")
    return json.loads(raw)


def heavy_order():
    """Reuse the balanced policy and composition sequence of the former higher-load arm."""
    prior = [row for row in trial_order() if row["contention"] == "high"]
    return [{**row, "order": index, "trial_id": "heavy-" + row["trial_id"]}
            for index, row in enumerate(prior, 1)]
