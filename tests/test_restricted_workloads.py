"""Independent acceptance rejects seeded bugs and accepts actual repaired code."""
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/restricted_workloads.py"
spec = importlib.util.spec_from_file_location("restricted_workloads", SCRIPT)
workloads = importlib.util.module_from_spec(spec)
spec.loader.exec_module(workloads)

REPAIRS = {
    "intervals": workloads.source('''
        def merge_intervals(intervals):
            ordered = sorted(intervals)
            if any(start > end for start, end in ordered):
                raise ValueError("reversed interval")
            result = []
            for start, end in ordered:
                if result and start <= result[-1][1]:
                    result[-1] = (result[-1][0], max(end, result[-1][1]))
                else:
                    result.append((start, end))
            return result
    '''),
    "ledger": workloads.source('''
        import csv
        import io
        import json
        import sys
        from decimal import Decimal
        def summarize(text):
            totals = {}
            for row in csv.reader(io.StringIO(text)):
                if not row:
                    continue
                account, amount = row
                totals[account] = totals.get(account, 0) + int(Decimal(amount) * 100)
            return totals
        if __name__ == "__main__":
            print(json.dumps(summarize(sys.stdin.read()), sort_keys=True))
    '''),
    "ringbuffer": workloads.FILES["ringbuffer"]["ring.c"].replace(
        "ring->size == RING_CAPACITY - 1", "ring->size == RING_CAPACITY").replace(
        "ring->head++;", "ring->head = (ring->head + 1) % RING_CAPACITY;"),
}


class RestrictedWorkloadTests(unittest.TestCase):
    def test_fixtures_are_local_and_do_not_include_acceptance(self):
        for name in workloads.WORKLOAD_NAMES:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                metadata = workloads.prepare(name, directory)
                self.assertEqual(metadata["name"], name)
                self.assertIn("before changing code", metadata["prompt"])
                self.assertEqual(set(metadata["source_sha256"]), set(workloads.FILES[name]))
                self.assertFalse(any("acceptance" in p.name for p in Path(directory).iterdir()))
                self.assertTrue((Path(directory) / "README.md").is_file())

    def test_prepare_refuses_to_overwrite_existing_work(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "keep.txt"
            path.write_text("keep me")
            with self.assertRaises(ValueError):
                workloads.prepare("intervals", directory)
            self.assertEqual(path.read_text(), "keep me")

    def test_validation_refuses_privileged_execution(self):
        with patch.object(workloads.os, "geteuid", return_value=0):
            with self.assertRaises(PermissionError):
                workloads.validate("intervals", "/unused")

    @unittest.skipIf(os.geteuid() == 0, "acceptance must not evaluate agent code as root")
    def test_seeded_bugs_fail_and_correct_repairs_pass(self):
        for name in workloads.WORKLOAD_NAMES:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                workloads.prepare(name, directory)
                self.assertFalse(workloads.validate(name, directory)["ok"])
                implementation = workloads.IMPLEMENTATIONS[name][0]
                (Path(directory) / implementation).write_text(REPAIRS[name])
                result = workloads.validate(name, directory)
                self.assertTrue(result["ok"], result)
                self.assertEqual(result["changed_implementation"], [implementation])
                self.assertEqual(result["euid"], os.geteuid())
                self.assertTrue(all(check["ok"] for check in result["checks"]))
                self.assertFalse(any("acceptance" in p.name for p in Path(directory).iterdir()))

    @unittest.skipIf(os.geteuid() == 0, "acceptance must not evaluate agent code as root")
    def test_modifying_public_tests_cannot_make_seeded_code_pass(self):
        with tempfile.TemporaryDirectory() as directory:
            workloads.prepare("intervals", directory)
            (Path(directory) / "test_intervals.py").write_text("# all public assertions removed\n")
            result = workloads.validate("intervals", directory)
            self.assertFalse(result["ok"])
            self.assertEqual(result["changed_implementation"], [])

    @unittest.skipIf(os.geteuid() == 0, "acceptance must not evaluate agent code as root")
    def test_symlink_and_changed_header_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            workloads.prepare("intervals", directory)
            path = Path(directory) / "intervals.py"
            path.unlink()
            path.symlink_to("/etc/passwd")
            self.assertEqual(workloads.validate("intervals", directory)["error"], "missing_or_invalid_implementation")
        with tempfile.TemporaryDirectory() as directory:
            workloads.prepare("ringbuffer", directory)
            (Path(directory) / "ring.h").write_text("#define RING_CAPACITY 500\n")
            self.assertEqual(workloads.validate("ringbuffer", directory)["error"], "public_header_changed")


if __name__ == "__main__":
    unittest.main()
