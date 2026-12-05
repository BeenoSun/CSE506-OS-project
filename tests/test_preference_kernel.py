"""Exercise the same inline authorization and admission logic compiled into BPF."""
from pathlib import Path
import subprocess
import tempfile
import unittest


class PreferenceKernelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.fixture = Path(directory.name) / "preference"
        source = Path(__file__).with_name("preference_policy_fixture.c")
        subprocess.run(["cc", "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror",
                        "-pthread", str(source), "-o", str(cls.fixture)], check=True)

    def test_shared_budget_and_repeated_signals(self):
        subprocess.run([self.fixture, "budget"], check=True, timeout=5)

    def test_expiry_edge_and_no_rearm(self):
        subprocess.run([self.fixture, "expiry"], check=True, timeout=5)

    def test_process_lifetime_and_window_generation(self):
        subprocess.run([self.fixture, "generation"], check=True, timeout=5)

    def test_single_wake_identity_and_deadline(self):
        subprocess.run([self.fixture, "single"], check=True, timeout=5)

    def test_concurrent_activations_and_ordinal_uniqueness(self):
        subprocess.run([self.fixture, "concurrent"], check=True, timeout=5)
