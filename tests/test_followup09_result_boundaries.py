"""Exercise the real relay and verifier together on a dated listing and a separate unchanged action."""
from copy import deepcopy
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_f09_fields as fields
import benchmark_f09_fidelity as fidelity
import benchmark_f09_result as results
from benchmark_practical_http import _tool_projection
from benchmark_practical_match import practical_request
from benchmark_tool_result_evidence import SealedToolResult, _sealed_calls
from restricted_hook import digest
from test_benchmark_context import environment, grant, message
from test_benchmark_directory_fidelity import RECORD_BODY, WORKSPACE, completed_action, request, result
from test_benchmark_native_fidelity import exchange, shell_call


class ResultBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.stamp = "9" * 64
        self.enterContext(patch.dict(results.TAPES, {"fixture": self.stamp}))
        self.enterContext(patch.object(fidelity, "frozen_reference", return_value=(self.stamp, None)))
        self.cmd = "ls -la /opt/cse506-offline/bin"
        self.call = shell_call("listing", self.cmd)
        self.other = shell_call("nearby", "pwd")
        self.key = digest(self.call["call_id"])
        context = message(environment(WORKSPACE, entries=grant(WORKSPACE, "write")))
        self.current_body = RECORD_BODY.replace("Dec  6 10:01", "Dec  7 01:13")
        self.items = [context, self.call, self.other, result(self.other, WORKSPACE), result(self.call, RECORD_BODY)]
        tape = [exchange([self.call, self.other], prior=[context]), exchange([], prior=self.items)]
        for row, items in zip(tape, ([context], self.items), strict=True):
            row["request"], row["request_components"] = practical_request(request(items), WORKSPACE)
        value = self.items[-1]["output"]
        entry = SealedToolResult(0, _sealed_calls(tape[0])[self.key], 1, tape[1]["request"]["sha256"],
                                 digest(value), value)
        self.session = SimpleNamespace(initial_git_head="a" * 40, followup09=True, reliability_v2=True,
                                       count=1, exchanges=tape, tape_sha256=self.stamp, workspace=WORKSPACE,
                                       workload="fixture", sealed_directory_results={self.key: entry},
                                       listing_witnesses={}, diagnostic_witnesses={})
        self.current = request(deepcopy(self.items))
        self.current["input"][-1] = result(self.call, self.current_body)

    def proof(self, req):
        return _tool_projection(self.session, req, practical_request(req, WORKSPACE), self.session.exchanges[1], {})

    def test_verified_date_change_preserves_the_other_issued_call_and_all_controls(self):
        proof = self.proof(self.current)
        self.assertEqual({r["call_id_sha256"] for r in proof["followup09_observations"]}, {self.key})
        rows = [{"type": "exchange", "index": i, "request_components": ex["request_components"],
                 "request_sha256": fidelity._stamp(ex["request"])} for i, ex in enumerate(self.session.exchanges)]
        rows[1].update(proof)
        observed, restored = fidelity.verify_rows("fixture", self.stamp, self.session.exchanges, rows,
            [completed_action(self.call, 0, self.cmd, RECORD_BODY)],
            [completed_action(self.call, 0, self.cmd, self.current_body)], WORKSPACE,
            self.session.sealed_directory_results)
        self.assertEqual(observed, {"verified_followup09_actions": 1, "verified_followup09_exchanges": 1})
        self.assertEqual(restored, {self.key: fields.sha(RECORD_BODY)})
        for label in ("permission", "instructions", "nearby output", "call arguments", "exit", "file date"):
            changed = deepcopy(self.current)
            with self.subTest(label=label):
                items = changed["input"]
                if label == "permission":
                    items[0] = message(environment(WORKSPACE, entries=grant(WORKSPACE, "read")))
                elif label == "instructions":
                    changed["instructions"] = "Changed instructions"
                elif label == "nearby output":
                    items[-2] = result(self.other, "another directory\n")
                elif label == "call arguments":
                    items[1]["arguments"] = '{"cmd":"ls -la /tmp"}'
                elif label == "exit":
                    items[-1]["output"] = items[-1]["output"].replace("code 0", "code 1")
                else:
                    items[-1]["output"] = items[-1]["output"].replace("Dec  3 11:55 codex", "Dec  7 01:00 codex")
                self.assertIsNone(self.proof(changed))

    def test_summary_looking_file_or_argument_stays_literal(self):
        text = "1 passed in 0.23s\n"
        for cmd in ("echo pytest", "cat results.txt | grep pytest", "printf '%s\\n' 'pytest -q'"):
            with self.subTest(cmd=cmd):
                self.assertEqual(fields.display_slots(text, shell_call("source", cmd), cmd, WORKSPACE), [])

    def test_pinned_python_duration_requires_one_unambiguous_elapsed_field(self):
        cmd = "python3 workload.py"
        with patch.object(fields, "DURATION", fields.sha(cmd)):
            call = shell_call("duration", cmd)
            self.assertEqual(len(fields.display_slots("Finished in 0.12s\n", call, cmd, WORKSPACE)), 1)
            self.assertEqual(fields.display_slots("Limit 0.50s; finished in 0.12s\n", call, cmd, WORKSPACE), [])


if __name__ == "__main__":
    unittest.main()
