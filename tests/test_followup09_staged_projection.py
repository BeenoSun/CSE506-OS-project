import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from run_benchmark_cohort import stage_relay
from test_benchmark_native_fidelity import exchange, shell_call


COMMAND = "ls missing.dat; pwd"
ERROR = "ls: cannot access 'missing.dat': No such file or directory\n"
HEADER = "Wall time: 0.01 seconds\nProcess exited with code 0\nOutput:\n"
# This executes inside the installed relay's module search path. It must not
# accidentally import the private inventory or find any files in the checkout.
STAGED = """
from pathlib import Path
import json
import sys
from types import SimpleNamespace
sys.path.insert(0, sys.argv[1])
from benchmark_f09_fields import sha
from benchmark_f09_result import TAPES, restore_result
from benchmark_practical_http import _tool_projection
from benchmark_practical_match import practical_request

fixture = json.load(sys.stdin)
tape, request = fixture["tape"], fixture["request"]
workspace = "/tmp/work/workspace"
session = SimpleNamespace(count=1, followup09=True, reliability_v2=True, exchanges=tape, workspace=workspace,
                          sealed_directory_results={}, listing_witnesses={}, diagnostic_witnesses={},
                          workload="matplotlib__matplotlib-23987", tape_sha256=TAPES["matplotlib__matplotlib-23987"])
observed = practical_request(request, workspace)
assert _tool_projection(session, request, observed, tape[1], {}) is None

import benchmark_f09_witness as witness
assert Path(witness.__file__).parent == Path(sys.argv[1])
assert "followup09.witness" not in sys.modules and "diagnose_f08_remaining" not in sys.modules
session.workload = "fixture"
session.tape_sha256 = TAPES["fixture"] = witness.RECORDINGS["fixture"] = "a" * 64
witness.TARGETS["fixture"] = (0, sha(fixture["command"]), sha(fixture["original"]))
proof = _tool_projection(session, request, observed, tape[1], {})
detail, = proof["followup09_observations"]
values = restore_result("fixture", session.tape_sha256, tape, 1, detail, workspace, {})
assert values[3:] == (fixture["actual"], fixture["original"])
request["input"][1]["output"] += "content changed"
assert _tool_projection(session, request, practical_request(request, workspace), tape[1], {}) is None
"""


class StagedProjectionTests(unittest.TestCase):
    def test_project_and_verify_with_only_the_staged_relay_distribution(self):
        call = shell_call("call_staged", COMMAND)
        original, actual = ERROR + "ready\n", "ready\n" + ERROR
        sealed = {"input": [call, {"type": "function_call_output", "call_id": call["call_id"],
                                  "output": HEADER + original}], "model": "gpt-6.2-sol", "stream": True}
        tape = [exchange([call], prior=[]), exchange([], prior=sealed["input"])]
        request = copy.deepcopy(sealed)
        request["input"][1]["output"] = HEADER + actual
        payload = {"command": COMMAND, "original": original, "actual": actual, "request": request, "tape": tape}
        with tempfile.TemporaryDirectory() as temp:
            runtime = stage_relay(Path(temp))
            proc = subprocess.run([sys.executable, "-I", "-B", "-c", STAGED, str(runtime)], cwd=temp,
                                  input=json.dumps(payload), text=True, capture_output=True, timeout=20)
            self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main()
