"""Verify an unchanged model-visible result whose native shell streams differ in omitted bytes."""
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_budget import encode_request
from benchmark_directory_fidelity import equal_clipped_count
from benchmark_directory_result_fidelity import render_clipped
from benchmark_practical_match import practical_request
from benchmark_tape import save_tape
from benchmark_tool_result_evidence import ToolResultEvidence, read_sealed_tool_results
from restricted_hook import digest
from test_benchmark_context import message
from test_benchmark_directory_fidelity import WORKSPACE, completed_action, request, result
from test_benchmark_native_fidelity import exchange, shell_call
from test_benchmark_relay import INSTANCE


class EqualClippedTests(unittest.TestCase):
    def setUp(self):
        self.fixture_root = self.enterContext(tempfile.TemporaryDirectory())
        self.tape = Path(self.fixture_root) / "tape.json"
        command = "cat build.log"
        self.call = shell_call("call_build_log", command)
        self.call["arguments"] = json.dumps({"cmd": command, "max_output_tokens": 100})
        self.key = digest(self.call["call_id"])
        prefix, suffix = "H" * 199 + "\n", "T" * 199 + "\n"
        recorded, repeated = prefix + "original!!" * 40 + suffix, prefix + "repetition" * 40 + suffix
        self.assertNotEqual(recorded, repeated)
        self.visible = render_clipped(recorded, 100)
        self.assertEqual(render_clipped(repeated, 100), self.visible)
        other = shell_call("call_nearby", "pwd")
        self.old = [completed_action(self.call, 0, command, recorded), completed_action(other, 1, "pwd", "fixture\n")]
        self.new = [completed_action(self.call, 0, command, repeated), dict(self.old[1])]
        initial = [message("inspect the build output")]
        first = [*initial, self.call, result(self.call, self.visible)]
        final = [*first, other, result(other, "fixture\n")]
        self.histories = [initial, first, final]
        issued = [[self.call], [other], []]
        self.exchanges = [exchange(calls, prior=items) for calls, items in zip(issued, self.histories, strict=True)]
        evidence = ToolResultEvidence()
        self.rows = []
        for i, (items, ex) in enumerate(zip(self.histories, self.exchanges, strict=True)):
            signature, components = practical_request(request(items), WORKSPACE)
            ex["request"], ex["request_components"] = signature, components
            evidence.observe(request(items), ex, i, WORKSPACE)
            self.rows.append({"type": "exchange", "index": i, "request_components": components,
                              "request_sha256": sha256(encode_request(signature)).hexdigest()})
        save_tape(self.tape, INSTANCE, self.exchanges, workflow_profile="native-tools-v3")
        seal = evidence.save(self.tape, INSTANCE, WORKSPACE)["sidecar_sha256"]
        self.sealed = read_sealed_tool_results(self.tape, INSTANCE, WORKSPACE, expected_sha256=seal)

    def count(self, *, rows=None, exchanges=None, sealed=None, new=None, normalized=()):
        return equal_clipped_count(self.rows if rows is None else rows, self.exchanges if exchanges is None else exchanges,
                                   self.sealed if sealed is None else sealed, WORKSPACE, self.old,
                                   self.new if new is None else new, set(normalized))

    def test_identical_clip_counts_once_through_real_signed_history(self):
        self.assertEqual(self.count(), 1)
        # A later request can cease carrying history. One signed delivery suffices.
        self.assertEqual(self.count(rows=self.rows[:2], exchanges=self.exchanges[:2]), 1)
        self.assertEqual(self.count(normalized={self.key}), 0)
        self.assertEqual(self.count(new=self.old), 0)
        self.assertEqual(self.count(sealed={}), 0)

    def test_rejects_freshly_signed_different_input_controls_or_tool_result(self):
        for index, change in ((1, "target"), (2, "target"), (2, "nearby"), (2, "control")):
            with self.subTest(exchange=index, change=change):
                req = request(deepcopy(self.histories[index]))
                if change == "target":
                    req["input"][2]["output"] = req["input"][2]["output"].replace("TTTT", "TTTX", 1)
                elif change == "nearby":
                    req["input"][-1]["output"] += "extra bytes"
                else:
                    req["tool_choice"] = "none"
                signature, components = practical_request(req, WORKSPACE)
                rows = deepcopy(self.rows)
                rows[index].update(request_sha256=sha256(encode_request(signature)).hexdigest(),
                                   request_components=components)
                with self.assertRaises(ValueError):
                    self.count(rows=rows)

    def test_snapshot_cannot_replace_the_original_receiving_exchange_or_action(self):
        source = self.sealed[self.key]
        for change in ({"exchange_index": 2, "request_sha256": self.exchanges[2]["request"]["sha256"]},
                       {"raw_sha256": "d" * 64}, {"model_index": 1}):
            with self.subTest(change=list(change)), self.assertRaises(ValueError):
                self.count(sealed={**self.sealed, self.key: replace(source, **change)})
        for field, value in (("exit_code", 1), ("status", "failed"), ("command_sha256", "a" * 64)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                current = deepcopy(self.new)
                current[0][field] = value
                self.count(new=current)

    def test_every_recorded_occurrence_needs_its_ordered_replay_row(self):
        for missing in (1, 2):
            with self.subTest(missing=missing), self.assertRaises(ValueError):
                self.count(rows=[row for i, row in enumerate(self.rows) if i != missing])
        with self.assertRaises(ValueError):
            self.count(rows=[self.rows[0], self.rows[2], self.rows[1]])


if __name__ == "__main__":
    unittest.main()
