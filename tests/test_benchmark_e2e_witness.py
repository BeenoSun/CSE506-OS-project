from copy import deepcopy
from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_e2e_witness as witness
from benchmark_e2e_patch_capture import PatchCapture
from test_benchmark_e2e_patch_timing import CALL, WORK, body, seal, value
from test_benchmark_native_fidelity import exchange


class QualifiedPatchWitnessTests(unittest.TestCase):
    def test_actual_capture_reconstructs_signed_item_and_component(self):
        request = body(value("0.1"))
        request["input"][-1]["id"] = "ctco_123e4567-e89b-12d3-a456-426614174000"
        first, last = exchange([CALL], prior=[]), exchange([], prior=request["input"])
        last.update(seal(request))
        exchanges = [first, last]
        capture, = PatchCapture(exchanges).observe(request, WORK, last, 1)
        key, checked = witness.verify_captured_result(capture, exchanges, WORK)
        self.assertEqual(checked.output, value("0.1"))
        self.assertEqual(key, capture["call_id_sha256"])
        self.assertEqual(checked.exchange_index, 1)
        for change in ({"output": value("0.2")}, {"has_result_id": False}, {"input_index": 0},
                       {"call_id_sha256": "a" * 64}, {"request_sha256": "0" * 64}, {"private": "other"}):
            with self.assertRaises((ValueError, TypeError, KeyError)):
                witness.verify_captured_result({**capture, **change}, exchanges, WORK)

    def test_ordinary_owner_file_is_not_a_trusted_archive(self):
        if os.getuid() == 0:
            self.skipTest("exercise ordinary-owner rejection")
        with tempfile.NamedTemporaryFile(mode="w+") as data:
            data.write("{}")
            data.flush()
            with witness._open(data.name) as fd, self.assertRaises(ValueError):
                witness.load_witness_fd(fd, instance="fixture", tape_sha256="f"*64, exchanges=[], workspace=WORK)

    def test_empty_qualified_inventory_is_atomic_and_stable(self):
        ids = [f"repo__package-{i+1}" for i in range(10)]
        with tempfile.TemporaryDirectory() as temp:
            parent = Path(temp)
            directory = parent / "qualify-patches-mixed-a1"
            directory.mkdir()
            target = parent / "shared-two-patch-witnesses"
            trial = {"policy": "B1", "workers": 0, "trial_id": "qualify-patches-mixed", "attempt": 1,
                     "workload_cpus": [2, 4], "capture_patch_originals": True,
                     "agents": [{"instance_id": name, "ok": False} for name in ids]}
            with (patch.object(witness, "_root_directory"), patch.object(witness.os, "geteuid", return_value=0),
                  patch.object(witness, "_frozen_ids", return_value=ids),
                  patch.object(witness, "frozen_reference", return_value=("a" * 64, {})),
                  patch.object(witness, "_private_file", side_effect=lambda fd: os.pread(fd, 100000, 0))):
                result = witness.freeze_witnesses(Mock(), [(directory, trial)], target)
                self.assertEqual(result, witness.freeze_witnesses(Mock(), [(directory, trial)], target))
                self.assertTrue(result["frozen"])
                self.assertTrue(all(row["entries"] == 0 for row in result["instances"].values()))
                self.assertEqual(set(p.name for p in target.iterdir()), {"manifest.json"})
                lost = deepcopy(trial)
                lost["agents"].pop()
                with self.assertRaises(ValueError):
                    witness.freeze_witnesses(Mock(), [(directory, lost)], parent / "another")
                self.assertFalse((parent / "another").exists())
                changed = dict(trial, note="new source receipt")
                with self.assertRaises(ValueError):
                    witness.freeze_witnesses(Mock(), [(directory, changed)], target)
                with self.assertRaises(ValueError):
                    witness.freeze_witnesses(Mock(), [(directory, dict(trial, policy="B3"))], target)


if __name__ == "__main__":
    unittest.main()
