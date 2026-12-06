#!/usr/bin/python3
"""Re-run the fixed first v3 recording verifier and print only payload-free failure locations."""
import json
from pathlib import Path
import sys
import traceback

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
from benchmark_native_fidelity import verify_record

INSTANCE = "matplotlib__matplotlib-23987"
TASK = Path("/var/lib/cse506-followup07/protocols/native-tools-v3/tasks") / INSTANCE
MODULES = {"benchmark_native_fidelity.py", "benchmark_native_actions.py", "benchmark_native_metrics.py",
           "benchmark_trial_fidelity.py", "benchmark_tape.py", "replay_fidelity.py", "replay_tape.py",
           "verify_real_demo.py", "verify_api_usage.py", "benchmark_grader.py"}
FIELDS = {"catalog_sha256", "accounting", "actions", "model", "effort", "mode", "workflow_profile",
          "tool_calls", "tool_cpu_ns", "started_ns", "finished_ns", "input", "request_components"}


def inspect():
    client = json.loads((TASK / "record-client.json").read_text())
    out = {"instance_id": INSTANCE, "has_catalog_receipt": "catalog_sha256" in client}
    try:
        verified = verify_record(INSTANCE, TASK / "record-relay/tape.json", record_client=client,
                                 record_journal=TASK / "record-relay/journal.jsonl",
                                 record_hooks=TASK / "work/record-client/hooks.jsonl",
                                 record_grade=json.loads((TASK / "work/record-grade/result.json").read_text()))
        out["verified"] = verified.get("ok") is True
    except (KeyError, TypeError, ValueError, RuntimeError, OSError) as error:
        out.update(verified=False, error_type=type(error).__name__, checks=[])
        for frame in traceback.extract_tb(error.__traceback__):
            name = Path(frame.filename).name
            if name in MODULES:
                out["checks"].append({"module": name, "line": frame.lineno})
        if isinstance(error, KeyError) and len(error.args) == 1 and error.args[0] in FIELDS:
            out["missing_field"] = error.args[0]
    return out


if __name__ == "__main__":
    if len(sys.argv) != 1:
        raise SystemExit("This diagnostic takes no arguments.")
    result = inspect()
    print(json.dumps(result, sort_keys=True))
    raise SystemExit(0 if result["verified"] else 1)
