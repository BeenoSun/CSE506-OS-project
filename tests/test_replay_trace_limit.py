"""Check trace-volume settings at the loader's normal entry point without attaching BPF."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class ReplayTraceLimitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[1]
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        scratch = Path(temporary.name)
        build = root / "build"
        if not (build / "scx_agent").is_file():
            build = scratch / "build"
            subprocess.run(["make", "-s", f"BUILD={build}"], cwd=root, check=True)
        cls.loader = build / "scx_agent"
        cls.shim = scratch / "fixture.so"
        subprocess.run(["cc", "-shared", "-fPIC", "-O2", "-Wall", "-Wextra", "-Werror",
                        "-I", str(build), "-I", str(root / "src"),
                        str(root / "tests/replay_trace_loader_fixture.c"), "-o", str(cls.shim)], check=True)

    def invoke(self, *options):
        return subprocess.run([self.loader, "--socket", "/unused", "--runtime-socket", "/unused-runtime",
                               "--runtime-uid", "1000", *options], env={**os.environ, "LD_PRELOAD": str(self.shim)},
                              capture_output=True, text=True, timeout=5)

    def test_only_observation_limit_changes(self):
        for mode, value in (("off", 0), ("single", 1), ("process", 2), ("refined", 3)):
            with self.subTest(mode=mode):
                self.assertEqual(self.invoke("--real-policy", mode).stdout.strip(), f"2048 {value} 1")
        self.assertEqual(self.invoke("--replay-trace", "--real-policy", "refined").stdout.strip(), "32768 3 1")

    def test_refinement_is_required_for_extended_tracing(self):
        for options in ([], ["--real-policy", "off"], ["--real-policy", "single"], ["--real-policy", "process"]):
            with self.subTest(options=options):
                result = self.invoke(*options, "--replay-trace")
                self.assertEqual(result.returncode, 2)
                self.assertIn("Usage:", result.stderr)
