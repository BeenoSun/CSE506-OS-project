"""Verify the independent A→B proof with real request signatures and synthetic sealed frames."""
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_e2e_gnu_fidelity as verify
import benchmark_e2e_gnu_result as projector
from benchmark_directory_result_fidelity import render_clipped
from benchmark_practical_match import practical_request
from benchmark_tool_result_evidence import SealedToolResult, _sealed_calls
from restricted_hook import digest
from test_benchmark_directory_fidelity import completed_action, request, result, sha
from test_benchmark_native_fidelity import exchange, shell_call


WORK = "/tmp/example-workspace"
TAPE = "1" * 64
CMD = "ls -l missing ."


class GnuFidelityTests(unittest.TestCase):
    def fixture(self, clipped=False):
        self.enterContext(patch.object(verify, "frozen_reference", return_value=(TAPE, None)))
        call = shell_call("gnu-call", CMD)
        key = self.key = digest(call["call_id"])
        body = "listing entry 10:15\n" + ("x\n" * 5500 if clipped else "")
        err = "ls: cannot access 'missing': No such file or directory\n"
        recorded = err + body
        middle = (err + body).replace("10:15", "12:44")
        current = body.replace("10:15", "12:44") + err
        self.full = [recorded, current, middle]

        def mk(raw):
            val = result(call, render_clipped(raw) if clipped else raw)
            val["output"] = [{"type": "input_text", "text": val["output"].replace("code 0", "code 2")}]
            return val
        self.values = vals = [mk(raw) for raw in self.full]
        self.frozen = [exchange([call], prior=[]), exchange([], prior=[call, vals[0]]),
                       exchange([], prior=[call, vals[0]])]
        self.entry = SealedToolResult(0, _sealed_calls(self.frozen[0])[key], 1,
                                      self.frozen[1]["request"]["sha256"], digest(vals[0]["output"]),
                                      vals[0]["output"])
        # Historical command pins and GNU grammar have a separate test suite. Feed
        # this verifier concrete reconstructed texts to exercise the independent hashes.
        def reconstruct(*args, **kwargs):
            return (self.values[1]["output"], self.values[2]["output"], self.full[1], self.full[2], self.full[0])
        self.enterContext(patch.dict(sys.modules, {"benchmark_e2e_gnu_result": SimpleNamespace(
            source_for=lambda *args, **kwargs: self.entry, restore_gnu_item=reconstruct)}))
        self.record = completed_action(call, 0, CMD, recorded)
        self.replay = completed_action(call, 0, CMD, current)
        for r in [self.record, self.replay]:
            r.update(status="failed", exit_code=2)
        self.rows = []
        for i, ex in enumerate(self.frozen):
            row = {"type": "exchange", "index": i, "request_components": ex["request_components"],
                   "request_sha256": verify._stamp(ex["request"])}
            if i:
                row["gnu_order_observations"] = [{
                    "input_index": 1, "call_id_sha256": key, "model_index": 0,
                    "item_shape": {"type": vals[0]["type"], "call_id": call["call_id"]},
                    "order": [1], "recorded_raw_sha256": sha(recorded), "current_raw_sha256": sha(current),
                    "intermediate_raw_sha256": sha(middle), "listing": [1]}]
                row["historical_listing_raw"] = [{"call_id_sha256": key}]
                for prefix, value in [(verify.PREFIX, vals[1]), ("observed_request_", vals[2])]:
                    sig, parts = practical_request(request([call, value]), WORK)
                    row.update({prefix + "signature": sig, prefix + "components": parts, prefix + "sha256": verify._stamp(sig)})
            self.rows.append(row)
        return self

    def run_proof(self, **opts):
        return verify.verify_gnu_rows("test-instance", TAPE, self.frozen, self.rows,
                                      [self.record], [self.replay], WORK, {}, **opts)

    def test_two_signed_stages_and_repeated_history(self):
        self.fixture()
        counts, intermediate = self.run_proof()
        self.assertEqual(counts, {"verified_gnu_order_actions": 1, "verified_gnu_order_exchanges": 2})
        self.assertEqual(intermediate, {self.key: sha(self.full[2])})

    def test_real_projector_matches_signed_request(self):
        self.fixture()
        self.enterContext(patch.dict(sys.modules, {"benchmark_e2e_gnu_result": projector}))
        self.enterContext(patch.dict(projector.SCOPE, {"test-instance": (TAPE, {0: 1})}))
        self.enterContext(patch.dict(projector.CALL_PINS, {("test-instance", 0): (self.key, sha(CMD))}))
        call = shell_call("gnu-call", CMD)
        recorded = self.full[0]
        actual = self.full[1].replace("12:44", "10:15")
        self.replay["output_sha256"] = sha(actual)
        received = deepcopy(self.values[1])
        received["output"][0]["text"] = received["output"][0]["text"].replace("12:44", "10:15")
        entries = {self.key: self.entry}
        for i, row in enumerate(self.rows[1:], 1):
            for k in list(row):
                if k.startswith("observed_request_") or k == "historical_listing_raw":
                    del row[k]
            raw = request([call, received])
            restored, details = projector.project_gnu_results(raw, WORK, entries, self.frozen, i, "test-instance", TAPE)
            expected = self.frozen[i]
            self.assertEqual(practical_request(restored, WORK), (expected["request"], expected["request_components"]))
            sig, parts = practical_request(raw, WORK)
            row.update(gnu_order_observations=details, gnu_order_observed_signature=sig,
                       gnu_order_observed_components=parts, gnu_order_observed_sha256=verify._stamp(sig))
        proof, intermediate = verify.verify_gnu_rows("test-instance", TAPE, self.frozen, self.rows,
                                                    [self.record], [self.replay], WORK, entries)
        self.assertEqual(proof["verified_gnu_order_exchanges"], 2)
        self.assertEqual(intermediate[self.key], sha(recorded))

    def test_hidden_clipped_bytes_must_match_actual_native_receipt(self):
        self.fixture(clipped=True)
        self.run_proof()
        # Same visible halves, token count, line count and exit. Raw native hash detects the changed middle.
        previous = self.full[1]
        pos = previous.index("x", 5401)
        self.full[1] = previous[:pos] + "z" + previous[pos+1:]
        for row in self.rows[1:]:
            row["gnu_order_observations"][0]["current_raw_sha256"] = sha(self.full[1])
        with self.assertRaises(ValueError):
            self.run_proof()

    def test_composed_matplotlib_requires_same_call_directory_witness(self):
        self.fixture()
        extra = [exchange([], prior=[]) for _ in range(4)]
        self.frozen[:0] = extra
        self.entry = replace(self.entry, model_index=4, exchange_index=5)
        self.record["model_index"] = self.replay["model_index"] = 4
        for row in self.rows:
            row["index"] += 4
            if verify.PROOF.intersection(row):
                row["gnu_order_observations"][0]["model_index"] = 4
        self.rows[:0] = [{"type": "exchange", "index": i} for i in range(4)]
        def checked():
            return verify.verify_gnu_rows("matplotlib__matplotlib-23987", TAPE, self.frozen, self.rows,
                                          [self.record], [self.replay], WORK, {}, historical={"gnu-call": object()})
        cert = self.enterContext(patch("benchmark_matplotlib_stream_listing.verify_matplotlib_stream_listing",
                                       return_value=sha(self.full[2])))
        checked()
        self.assertEqual(cert.call_count, 2)
        self.assertEqual(cert.call_args.kwargs["observed_native_sha"], self.replay["output_sha256"])
        self.rows[-1]["historical_listing_raw"][0]["call_id_sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            checked()

    def test_unrelated_input_or_action_fails(self):
        self.fixture()
        for attr, value in (("exit_code", 0), ("command_sha256", "0" * 64), ("model_index", 1)):
            with self.subTest(attr=attr):
                with patch.dict(self.replay, {attr: value}), self.assertRaises(ValueError):
                    self.run_proof()
        row = self.rows[1]
        altered = deepcopy(row[verify.PREFIX + "signature"])
        altered["input"][0] = "0" * 64
        altered["sha256"] = digest({k: v for k, v in altered.items() if k != "sha256"})
        with patch.dict(row, {verify.PREFIX + "signature": altered, verify.PREFIX + "sha256": verify._stamp(altered)}), self.assertRaises(ValueError):
            self.run_proof()

    def test_diagnostic_prefix_and_missing_repeated_proof(self):
        self.fixture()
        del self.rows[-1]
        self.assertEqual(self.run_proof(complete=False)[0]["verified_gnu_order_exchanges"], 1)
        with self.assertRaises(ValueError):
            self.run_proof()
        row = deepcopy(self.rows[1])
        row["index"] = 2
        for key in verify.PROOF:
            del row[key]
        self.rows.append(row)
        with self.assertRaises(ValueError):
            self.run_proof()


if __name__ == "__main__":
    unittest.main()
