"""Offline grading and source-readiness checks for the optional SWE-bench reserve."""

from contextlib import ExitStack, redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_grader as grader
import pin_benchmark_images as pinner
import prepare_benchmark_sources as sources


BASE = "followup07-candidates.json"
PINS = "followup07-grader-pins.json"
RESERVE = "followup07-reserve-candidates.json"
OVERLAY = "followup07-reserve-grader-pins.json"


class ReserveGradingTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(TemporaryDirectory()))
        self.evidence = self.root / "evidence"
        self.evidence.mkdir()
        for name in (BASE, PINS, RESERVE):
            shutil.copyfile(grader.EVIDENCE / name, self.evidence / name)
        self.candidates = self.read(RESERVE)["candidates"]
        self.original = {name: (self.evidence / name).read_bytes() for name in (BASE, PINS)}
        for module in (grader, pinner, sources):
            self.stack.enter_context(patch.object(module, "EVIDENCE", self.evidence))
        self.stack.enter_context(patch.object(sources.os, "geteuid", return_value=1000))
        self.stack.enter_context(redirect_stdout(io.StringIO()))
        self.stack.enter_context(redirect_stderr(io.StringIO()))
        old_mask = os.umask(0o077)
        self.addCleanup(os.umask, old_mask)

    def read(self, name):
        return json.loads((self.evidence / name).read_bytes())

    @staticmethod
    def fake_image(row):
        # Distinct, deterministic index and manifest digest for each fake registry image.
        image = row["image"].removesuffix(":latest")
        def digest(kind):
            return "sha256:" + hashlib.sha256((image + kind).encode()).hexdigest()
        return dict(instance_id=row["instance_id"], base_commit=row["base_commit"],
                    repository=image, index_digest=digest("index"),
                    platform_manifest_digest=digest("linux-amd64"), compressed_size_bytes=1024)

    def pin(self, count):
        previous = len(self.read(OVERLAY)["instances"]) if (self.evidence / OVERLAY).exists() else 0
        with patch.object(pinner, "resolve", side_effect=self.fake_image) as registry:
            self.assertFalse(pinner.main(["--reserve-through", str(count)]))
        self.assertCountEqual([call.args[0]["position"] for call in registry.call_args_list],
                              range(31 + previous, count + 1))
        return self.read(OVERLAY)["instances"]

    def test_incremental_pins_preserve_base_and_provide_official_grader_lookup(self):
        self.assertEqual(len(grader.candidate_inventory()["candidates"]), 30)
        self.assertEqual(len(grader.candidate_inventory(40)["candidates"]), 40)
        first = self.candidates[30]
        with self.assertRaises((ValueError, FileNotFoundError)):
            grader.candidate_row(first["instance_id"])
        first_wave = self.pin(40)
        self.assertEqual(first_wave, list(map(self.fake_image, self.candidates[30:40])))
        inventory, row = grader.candidate_row(first["instance_id"])
        self.assertEqual(grader.grading_pins(inventory, row)[0], first_wave[0])
        with self.assertRaises((ValueError, FileNotFoundError)):
            grader.candidate_row(self.candidates[40]["instance_id"])
        final_wave = self.pin(50)
        self.assertEqual(final_wave[:10], first_wave)
        self.assertEqual(final_wave[10:], list(map(self.fake_image, self.candidates[40:])))
        overlay = (self.evidence / OVERLAY).read_bytes()
        self.assertEqual(self.pin(50), final_wave)
        self.assertEqual((self.evidence / OVERLAY).read_bytes(), overlay)
        self.assertEqual(self.original, {n: (self.evidence / n).read_bytes() for n in self.original})
        self.assertEqual(grader.candidate_inventory()["candidates"], self.candidates[:30])

    def test_modified_draw_is_rejected_before_registry_access(self):
        draw = self.read(RESERVE)
        draw["candidates"][30]["instance_id"] = draw["candidates"][0]["instance_id"]
        (self.evidence / RESERVE).write_text(json.dumps(draw))
        with patch.object(pinner, "resolve") as registry:
            with self.assertRaises(ValueError):
                pinner.main(["--reserve-through", "40"])
        registry.assert_not_called()
        self.assertFalse((self.evidence / OVERLAY).exists())

    def test_registry_error_extending_existing_pin_set_preserves_last_complete_prefix(self):
        self.pin(40)
        prior = (self.evidence / OVERLAY).read_bytes()
        with patch.object(pinner, "resolve", side_effect=OSError("registry unavailable")):
            with self.assertRaises(OSError):
                pinner.main(["--reserve-through", "50"])
        self.assertEqual((self.evidence / OVERLAY).read_bytes(), prior)
        self.assertEqual(len(self.pin(50)), 20)

    def test_invalid_digest_and_base_overlay_collision_fail_closed(self):
        self.pin(40)
        valid = self.read(OVERLAY)
        reserve = self.candidates[30]
        for change in ("invalid_digest", "overlapping_base"):
            with self.subTest(change=change):
                overlay = json.loads(json.dumps(valid))
                if change == "invalid_digest":
                    overlay["instances"][0]["platform_manifest_digest"] = "sha256:abc"
                else:
                    overlay["instances"].append(self.read(PINS)["instances"][0])
                (self.evidence / OVERLAY).write_text(json.dumps(overlay))
                with self.assertRaises(ValueError):
                    grader.grading_pins(grader.candidate_inventory(40), reserve)

    def test_verify_only_missing_or_wrong_cache_never_prepares_sources(self):
        self.pin(40)
        cache = self.root / "cache"
        cache.mkdir(mode=0o700)
        row = self.candidates[30]
        state = cache / row["instance_id"] / "state"
        args = ["--cache", str(cache), "--verify-only", "--first", "31", "--last", "40",
                "--reserve-through", "40"]
        with patch.object(sources, "prepare", side_effect=AssertionError("unexpected fetch")) as fetch:
            self.assertTrue(sources.main(args))
            self.assertEqual(list(cache.iterdir()), [])
            state.mkdir(parents=True)
            (state / "prompt.txt").write_bytes(b"incorrect prompt")
            self.assertTrue(sources.main(args))
            self.assertEqual(list(cache.iterdir()), [state.parent])
        fetch.assert_not_called()

    def test_verify_only_requires_pins_and_checks_each_requested_source(self):
        cache = self.root / "cache"
        cache.mkdir(mode=0o700)
        args = ["--cache", str(cache), "--verify-only", "--first", "31", "--last", "40",
                "--reserve-through", "40"]
        with patch.object(sources, "verify") as verify, patch.object(sources, "prepare") as fetch:
            self.assertTrue(sources.main(args))
            verify.assert_not_called()
            self.pin(40)
            self.assertFalse(sources.main(args))
        self.assertCountEqual([c.args[0] for c in verify.call_args_list],
                              [cache / row["instance_id"] for row in self.candidates[30:40]])
        fetch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
