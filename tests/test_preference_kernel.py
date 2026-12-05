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

    def test_gate_replacement_keeps_retained_claims_on_the_original_epoch(self):
        source = Path(__file__).resolve().with_name("preference_epoch_lookup_fixture.c")
        root = source.parents[1]
        with tempfile.TemporaryDirectory() as directory:
            include = root / "build"
            if not (include / "vmlinux.h").is_file():
                include = Path(directory)
                subprocess.run(["make", "-s", f"BUILD={include}", str(include / "vmlinux.h")],
                               cwd=root, check=True)
            fixture = Path(directory) / "epoch_lookup"
            subprocess.run(["clang", "-O2", "-ffunction-sections", "-fdata-sections",
                            "-Wl,--gc-sections", "-I", str(include), str(source),
                            "-o", str(fixture)], check=True)
            subprocess.run([fixture], check=True, timeout=5)
