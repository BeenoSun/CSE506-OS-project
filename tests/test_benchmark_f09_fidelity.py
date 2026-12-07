"""Exercise full signed request and native-log checks independently of the bounded output matcher."""
from copy import deepcopy
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_f09_fidelity as verify
from benchmark_directory_result_fidelity import render_clipped
from benchmark_practical_match import practical_request
from benchmark_tool_result_evidence import _sealed_calls
from restricted_hook import digest
from test_benchmark_directory_fidelity import completed_action, request, result, sha
from test_benchmark_native_fidelity import exchange, shell_call


WORK = "/tmp/example-workspace"
TAPE = "9" * 64
COMMAND = "ls -la ."


class CorrectedFidelityTests(unittest.TestCase):
    def fixture(self, clipped=False):
        self.enterContext(patch.object(verify, "frozen_reference", return_value=(TAPE, None)))
        shell = shell_call("call_listing", COMMAND)
        self.key = digest(shell["call_id"])
        self.old = "drwxr-xr-x 2 root root 4096 Dec  6 03:01 .\n" + ("z" * 12000 if clipped else "")
        self.now = self.old.replace("Dec  6 03:01", "Dec  7 01:00")
        self.was = result(shell, render_clipped(self.old) if clipped else self.old)
        self.is_now = result(shell, render_clipped(self.now) if clipped else self.now)
        self.record = completed_action(shell, 0, COMMAND, self.old)
        self.replay = completed_action(shell, 0, COMMAND, self.now)
        self.tape = [exchange([shell], prior=[]), exchange([], prior=[shell, self.was]), exchange([], prior=[shell, self.was])]
        self.call = _sealed_calls(self.tape[0])[self.key]
        self.enterContext(patch.dict(sys.modules, {"benchmark_f09_result": SimpleNamespace(
            restore_result=lambda *args, **kwargs:
            (self.call, self.is_now["output"], self.was["output"], self.now, self.old))}))
        self.rows = []
        for i, ex in enumerate(self.tape):
            row = {"type": "exchange", "index": i, "request_sha256": verify._stamp(ex["request"]),
                   "request_components": ex["request_components"]}
            if i:
                sig, parts = practical_request(request([shell, self.is_now]), WORK)
                row["followup09_observations"] = [{"call_id_sha256": self.key, "input_index": 1, "model_index": 0,
                    "item_shape": {k: v for k, v in self.was.items() if k != "output"}, "changes": {},
                    "current_raw_sha256": sha(self.now), "recorded_raw_sha256": sha(self.old)}]
                row.update(followup09_observed_signature=sig, followup09_observed_components=parts,
                           followup09_observed_sha256=verify._stamp(sig))
            self.rows.append(row)

    def verify(self):
        return verify.verify_rows("instance", TAPE, self.tape, self.rows, [self.record], [self.replay], WORK, {})

    def test_counts_repeated_receiving_exchanges_and_single_native_execution(self):
        self.fixture()
        counts, original = self.verify()
        self.assertEqual(counts, {"verified_followup09_actions": 1, "verified_followup09_exchanges": 2})
        self.assertEqual(original, {self.key: sha(self.old)})

    def test_real_matcher_and_verifier_round_trip_over_a_clipped_output(self):
        import benchmark_f09_fields as fields
        import benchmark_f09_result as projector
        self.fixture(clipped=True)
        self.enterContext(patch.dict(sys.modules, {"benchmark_f09_result": projector}))
        self.enterContext(patch.dict(projector.TAPES, {"instance": TAPE}))
        self.enterContext(patch.object(fields, "DIRECTORY_COMMANDS", {sha(COMMAND)}))
        from benchmark_e2e_shell_witness import NativeShellResult
        entry = NativeShellResult(0, self.call, 1, self.tape[1]["request"]["sha256"],
                                  digest(self.was["output"]), self.was["output"], self.old)
        entries = {self.key: entry}
        for i, row in enumerate(self.rows[1:], 1):
            body = request([shell_call("call_listing", COMMAND), self.is_now])
            restored, details = projector.project_results(body, WORK, entries, self.tape, i, "instance", TAPE)
            self.assertEqual(practical_request(restored, WORK), (self.tape[i]["request"], self.tape[i]["request_components"]))
            row["followup09_observations"] = details
        counts, _ = verify.verify_rows("instance", TAPE, self.tape, self.rows,
                                       [self.record], [self.replay], WORK, entries)
        self.assertEqual(counts["verified_followup09_actions"], 1)
        self.rows[1]["followup09_observations"][0]["recorded_raw_sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            verify.verify_rows("instance", TAPE, self.tape, self.rows, [self.record], [self.replay], WORK, entries)

    def test_hidden_clipped_bytes_and_native_outcomes_are_bound(self):
        self.fixture(clipped=True)
        self.verify()
        for field, value in (("model_index", 1), ("command_sha256", "0" * 64), ("exit_code", 1), ("status", "failed")):
            with self.subTest(field=field), patch.dict(self.replay, {field: value}), self.assertRaises(ValueError):
                self.verify()
        self.now = self.now[:6200] + "s" + self.now[6201:]
        for row in self.rows[1:]:
            row["followup09_observations"][0]["current_raw_sha256"] = sha(self.now)
        with self.assertRaises(ValueError):
            self.verify()

    def test_missing_proof_or_changed_nonresult_component_is_rejected(self):
        self.fixture()
        raw = self.rows[-1]
        for name in verify.PROOF:
            mutated = {k: v for k, v in raw.items() if k != name}
            self.rows[-1] = mutated
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.verify()
        self.rows[-1] = {k: v for k, v in raw.items() if k not in verify.PROOF}
        with self.assertRaises(ValueError):
            self.verify()
        self.rows[-1] = deepcopy(raw)
        changed = self.rows[-1]["followup09_observed_signature"]
        changed["fields"]["model"] = "0" * 64
        changed["sha256"] = digest({k: v for k, v in changed.items() if k != "sha256"})
        self.rows[-1]["followup09_observed_sha256"] = verify._stamp(changed)
        with self.assertRaises(ValueError):
            self.verify()

    def test_intermediate_gnu_request_may_change_only_a_different_shell_result(self):
        self.fixture()
        other = shell_call("other-call", "ls missing")
        shell = shell_call("call_listing", COMMAND)
        old_other, new_other = result(other, "original order"), result(other, "changed order")
        self.tape[0] = exchange([shell, other], prior=[])
        for i in (1, 2):
            self.tape[i] = ex = exchange([], prior=[shell, self.was, other, old_other])
            row = self.rows[i]
            row.update(request_sha256=verify._stamp(ex["request"]), request_components=ex["request_components"],
                       gnu_order_observations=[{"call_id_sha256": digest(other["call_id"])}])
            for prefix, changed in ((verify.PREFIX, self.is_now), ("gnu_order_observed_", self.was)):
                sig, parts = practical_request(request([shell, changed, other, new_other]), WORK)
                row.update({prefix + "signature": sig, prefix + "components": parts, prefix + "sha256": verify._stamp(sig)})
        self.verify()
        self.rows[1].pop("gnu_order_observed_sha256")
        with self.assertRaises(ValueError):
            self.verify()


if __name__ == "__main__":
    unittest.main()
