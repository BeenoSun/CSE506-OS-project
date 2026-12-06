"""Check the disposable public replay fixtures against both starter and repaired code."""
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_restricted_workloads import REPAIRS, workloads


class ReplayFixtureProfileTests(unittest.TestCase):
    def test_profile_is_opt_in_and_restores_the_same_bytes(self):
        profile = workloads.REPLAY_CONTRACT_PROFILE
        self.assertEqual(profile, "replay-public-contract-v1")
        for name in ("intervals", "ledger"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                baseline_dir = Path(directory) / "baseline"
                expected = {path: source.encode() for path, source in workloads.FILES[name].items()}
                self.assertNotIn("test_replay_contract.py", expected)
                self.assertEqual(workloads.fixture_files(name), workloads.FILES[name])
                snapshots = []
                for stage in ("record", "replay"):
                    root = Path(directory) / stage
                    fixture = workloads.prepare(name, root, profile=profile)
                    self.assertEqual(fixture["profile"], profile)
                    contents = {p.name: p.read_bytes() for p in root.iterdir()}
                    self.assertEqual(set(contents), set(expected) | {"test_replay_contract.py"})
                    self.assertEqual(contents, {key: value.encode() for key, value in
                                                workloads.fixture_files(name, profile=profile).items()})
                    self.assertEqual(fixture["source_sha256"],
                                     {key: hashlib.sha256(value).hexdigest() for key, value in contents.items()})
                    snapshots.append((fixture, contents))
                self.assertEqual(snapshots[0], snapshots[1])
                baseline = workloads.prepare(name, baseline_dir)
                self.assertIsNone(baseline.get("profile"))
                self.assertEqual({p.name: p.read_bytes() for p in baseline_dir.iterdir()}, expected)

    def test_public_contract_rejects_starter_and_accepts_known_repair(self):
        for name in ("intervals", "ledger"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                fixture = workloads.prepare(name, root, profile=workloads.REPLAY_CONTRACT_PROFILE)
                command = [sys.executable, "-B", "-m", "unittest", "-v", "test_replay_contract"]
                broken = subprocess.run(command, cwd=root, capture_output=True, text=True, timeout=10)
                self.assertNotEqual(broken.returncode, 0, broken.stderr)
                self.assertRegex(broken.stderr, r"Ran [1-9][0-9]* tests? in")
                (root / fixture["implementation_files"][0]).write_text(REPAIRS[name])
                repaired = subprocess.run(command, cwd=root, capture_output=True, text=True, timeout=10)
                self.assertEqual(repaired.returncode, 0, repaired.stderr)
                self.assertRegex(repaired.stderr, r"Ran [1-9][0-9]* tests? in")

    def test_ledger_v2_distinguishes_json_type_order_and_totals(self):
        profile = workloads.REPLAY_LEDGER_PROFILE
        self.assertEqual(workloads.REPLAY_FIXTURE_PROFILES["ledger"], profile)
        self.assertEqual(workloads.REPLAY_FIXTURE_PROFILES["intervals"], workloads.REPLAY_CONTRACT_PROFILE)
        with self.assertRaises(ValueError):
            workloads.fixture_files("intervals", profile)
        previous = workloads.fixture_files("ledger", workloads.REPLAY_CONTRACT_PROFILE)
        old_sha = hashlib.sha256(previous["test_replay_contract.py"].encode()).hexdigest()
        self.assertEqual(old_sha, "f24f16f073e8c7978441fcb9cb38574fdc90a94fa676255f82bd37bf9874f051")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workloads.prepare("ledger", root, profile)
            command = [sys.executable, "-B", "-m", "unittest",
                       "test_replay_contract.PublicContract.test_cli_sorts_accounts_and_retains_zero"]
            for output, error in (('[["red,blue",161],["zinc",0]]', "must print a JSON object"),
                                  ('{"zinc":0,"red,blue":161}', "ascending order"),
                                  ('{"red,blue":162,"zinc":0}', "162"),
                                  ('{"red,blue":161,"zinc":0}', None)):
                with self.subTest(output=output):
                    (root / "ledger.py").write_text("def summarize(text): pass\n"
                        + f"if __name__ == '__main__': print({output!r})\n")
                    run = subprocess.run(command, cwd=root, capture_output=True, text=True, timeout=10)
                    if error:
                        self.assertNotEqual(run.returncode, 0)
                        self.assertIn(error, run.stderr)
                    else:
                        self.assertEqual(run.returncode, 0, run.stderr)


if __name__ == "__main__":
    unittest.main()
