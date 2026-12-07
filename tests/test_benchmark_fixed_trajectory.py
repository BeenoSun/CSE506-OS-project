"""Exercise fixed-trajectory admission and independent verification on sealed request shapes."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_fixed_trajectory import FixedTrajectory, recorded_outcomes
from benchmark_practical_match import practical_request
from restricted_hook import digest
from test_benchmark_native_fidelity import direct_call, exchange, shell_call


def result(call, text):
    return dict(type=call["type"] + "_output", call_id=call["call_id"], output=text)


def shell(code, text):
    return f"Wall time: 0.12 seconds\nProcess exited with code {code}\nOutput:\n{text}"


def patch(text):
    return json.dumps(dict(output=text, metadata=dict(exit_code=0, duration_seconds=0.02)))


class FixedTrajectoryTests(unittest.TestCase):
    def setUp(self):
        self.cmd = shell_call("call_one", "ls")
        self.patch = direct_call("call_two")
        self.other = shell_call("call_three", "false")
        self.prompt = dict(role="user", content="repair the example")
        self.prior = [self.prompt, self.cmd, result(self.cmd, shell(0, "one")), self.patch,
                      result(self.patch, patch("original")), self.other, result(self.other, shell(1, "error"))]
        self.tape = [exchange([self.cmd, self.patch], prior=[self.prompt]), exchange([self.other], prior=self.prior[:5]),
                     exchange([], prior=self.prior)]
        seq = [dict(call_id_sha256=digest(c["call_id"]), actual_kind=k, **fields)
               for c, k, fields in [(self.cmd, "command_execution", dict(exit_code=0)),
                                    (self.patch, "file_change", dict(status="completed")),
                                    (self.other, "command_execution", dict(exit_code=1))]]
        self.fixed = FixedTrajectory(self.tape, recorded_outcomes(self.tape, seq))

    def proof(self, pos, items, **extra):
        req = dict(input=items, model="gpt-6.2-sol", stream=True, **extra)
        sig, comps = practical_request(req, "/tmp/example-workspace")
        return self.fixed.match(pos, self.tape[pos], req, sig, comps)

    def test_ordinary_results_change_independently_including_repeated_history(self):
        items = deepcopy(self.prior)
        items[2]["output"] = shell(0, "two\nother body")
        items[4]["output"] = patch("another display")
        items[6]["output"] = shell(1, "other ordinary diagnostic")
        for pos, portion, count in [(1, items[:5], 2), (2, items, 3)]:
            proof = self.proof(pos, portion)
            keys = self.fixed.verify(pos, self.tape[pos], proof)
            self.assertEqual(keys, [digest(i["call_id"]) for i in portion if i.get("type", "").endswith("_output")])
            self.assertEqual(len(proof["changed"]), count)
            self.assertNotIn("other body", json.dumps(proof))
        proof["changed"][-1]["outcome"] = 0
        with self.assertRaises(ValueError):
            self.fixed.verify(2, self.tape[2], proof)

    def test_wrong_exit_denial_permissions_calls_and_prompt_are_rejected(self):
        def denied(items):
            items[6]["output"] = 'exec_command failed: CreateProcess { message: "No such file or directory (os error 2)" }'
        def relabel(items):
            items[6]["status"] = "incomplete"
        def change_call(items):
            items[5]["arguments"] = json.dumps(dict(cmd="true"))
        def change_prompt(items):
            items[0]["content"] = "different request"
        def control_part(items):
            items[6]["output"] = [dict(type="input_text", text=shell(1, "error"), approval="required")]
        def change_order(items):
            items[2], items[4] = items[4], items[2]
        def wrong_exit(items):
            items[6]["output"] = shell(2, "error")
        for edit in (denied, relabel, change_call, change_prompt, control_part, change_order, wrong_exit):
            with self.subTest(edit=edit.__name__):
                items = deepcopy(self.prior)
                items[2]["output"] = shell(0, "valid ordinary variation")
                edit(items)
                self.assertIsNone(self.proof(2, items))
        self.assertIsNone(self.proof(2, items, tool_choice="none"))

    def test_only_completed_recorded_actions_can_vary(self):
        self.fixed = FixedTrajectory(self.tape, [None, "patch_completed", 1])
        items = deepcopy(self.prior[:5])
        items[2]["output"] = shell(0, "different")
        self.assertIsNone(self.proof(1, items))
        with self.assertRaises(ValueError):
            FixedTrajectory(self.tape, [0, True, 1])
