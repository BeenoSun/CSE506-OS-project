from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_budget import encode_request
from benchmark_e2e_patch_capture import PatchCapture
from benchmark_practical_http import _tool_projection
from benchmark_practical_match import practical_request
from benchmark_tool_result_evidence import SealedToolResult
from replay_tape import ITEM_METADATA
from restricted_hook import digest
from test_benchmark_directory_fidelity import RECORD_BODY, REPLAY_BODY, WORKSPACE, result
from test_benchmark_e2e_patch_timing import CALL, WORK, body, entries, seal, value
from test_benchmark_native_fidelity import exchange, shell_call


class PatchReplayTests(unittest.TestCase):
    def test_sealed_patch_then_directory_proves_each_complete_boundary(self):
        shell = shell_call("listing_example", "ls -la /opt/cse506-offline/bin")
        def composite(seconds, listing):
            req = body(value(seconds))
            return {**req, "input": [*req["input"], shell, result(shell, listing)]}
        frozen = seal(composite("0.1", RECORD_BODY))
        current = composite("0.3", REPLAY_BODY)
        source = entries(value("0.1"), frozen)
        listing = result(shell, RECORD_BODY)["output"]
        source[digest(shell["call_id"])] = SealedToolResult(
            0, {k:v for k,v in shell.items() if k != "id"}, 1, frozen["request"]["sha256"], digest(listing), listing)
        session = SimpleNamespace(initial_git_head="a" * 40, count=1, workspace=WORKSPACE, workload="fixture",
                                  sealed_directory_results=source, sealed_sidecar_available=True)
        observed = practical_request(current, WORKSPACE)
        proof = _tool_projection(session, current, observed, frozen, {})
        middle = practical_request(composite("0.1", REPLAY_BODY), WORKSPACE)
        self.assertEqual(proof["observed_request_signature"], middle[0])
        self.assertEqual(proof["observed_request_components"], middle[1])
        self.assertEqual(proof["patch_timing_observed_signature"], observed[0])
        self.assertEqual(proof["patch_timing_observed_components"], observed[1])
        self.assertEqual(proof["patch_timing_observed_sha256"], sha256(encode_request(observed[0])).hexdigest())
        self.assertEqual(len(proof["sealed_directory_observations"]), 1)
        self.assertEqual(len(proof["patch_timing_observations"]), 1)
        changed = {**current, "instructions": "different"}
        self.assertIsNone(_tool_projection(session, changed, practical_request(changed, WORKSPACE), frozen, {}))
        session.initial_git_head = None
        self.assertIsNone(_tool_projection(session, current, observed, frozen, {}))
        session.initial_git_head = "a" * 40
        del source[digest(CALL["call_id"])]
        diagnostics = {}
        self.assertIsNone(_tool_projection(session, current, observed, frozen, diagnostics))
        self.assertEqual(diagnostics["patch_timing_diagnostic"]["missing_originals"], 1)
        session.qualified_patch_results = entries(value("0.1"), frozen)
        self.assertIsNotNone(_tool_projection(session, current, observed, frozen, {}))

    def test_capture_only_first_concrete_signed_item_and_reviewed_shape(self):
        from benchmark_e2e_witness import verify_captured_result
        raw = body(value("0.1"), preceding="private task prompt")
        item = raw["input"][-1]
        item["id"] = "ctco_123e4567-e89b-12d3-a456-426614174000"
        item[ITEM_METADATA] = {"turn_id": "private-id"}
        first = exchange([CALL], prior=[])
        last = exchange([], prior=raw["input"])
        last.update(seal(raw))
        capture = PatchCapture([first, last, last])
        captured, = capture.observe(raw, WORK, last, 1)
        key, entry = verify_captured_result(captured, [first, last], WORK)
        self.assertEqual((key, entry.output), (digest(CALL["call_id"]), value("0.1")))
        self.assertEqual(captured["output"], value("0.1"))
        self.assertEqual(captured["item_sha256"], last["request"]["input"][-1])
        self.assertTrue(captured["has_result_id"])
        self.assertNotIn("private", json.dumps(captured))
        self.assertNotIn(item["id"], json.dumps(captured))
        self.assertEqual(capture.observe(raw, WORK, last, 2), [])
        for change in ({"output": value("0.2")}, {ITEM_METADATA: {"private_control": "value"}}, {"id": "other"}):
            changed = deepcopy(raw)
            changed["input"][-1].update(change)
            self.assertEqual(capture.observe(changed, WORK, last, 1), [])
        # Even a fully signed item with unrelated control metadata cannot be
        # reconstructed from the safe capture format and must be skipped.
        unsafe = deepcopy(raw)
        unsafe["input"][-1][ITEM_METADATA] = {"private_control": "value"}
        recorded = {**last, **seal(unsafe)}
        self.assertEqual(PatchCapture([first, recorded]).observe(unsafe, WORK, recorded, 1), [])


if __name__ == "__main__":
    unittest.main()
