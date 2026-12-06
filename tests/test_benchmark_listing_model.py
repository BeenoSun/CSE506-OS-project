"""Exercise the pinned model-visible byte policy independently from the HTTP bridge."""
from hashlib import sha256
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_listing_model import model_stdout, verify_structured_pair


def fingerprint(value):
    encoded = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return sha256(encoded.encode("ascii")).hexdigest()


class ListingModelTest(unittest.TestCase):
    def test_clipping_matches_pinned_byte_policy(self):
        body = "A\n" * 337 + "B" * 12631 + "\n"
        self.assertEqual(len(body), 13306)
        self.assertEqual(model_stdout(body),
                         "Warning: truncated output (original token count: 3327)\n"
                         "Total output lines: 338\n\n" + body[:5000]
                         + "…3306 chars truncated…" + body[-5000:])
        self.assertEqual(model_stdout("x" * 10000), "x" * 10000)
        self.assertIn("Total output lines: 1\n\n", model_stdout("x" * 10001))
        with self.assertRaises(ValueError):
            model_stdout("non-ASCII \u2603")

    def test_verifier_binds_both_full_scalar_digests(self):
        header = "Process exited with code 0\nOutput:\n"
        first = "R" * 10001
        second = first[:-1] + "S"
        prefix = (header + "Warning: truncated output (original token count: 2501)\n"
                  "Total output lines: 1\n\n" + "R" * 5000 + "…1 chars truncated…")
        first_digest = fingerprint(prefix + "R" * 5000)
        second_digest = fingerprint(prefix + "R" * 4999 + "S")
        command = "fixture-only"
        cmd_hash = sha256(command.encode()).hexdigest()
        with patch("benchmark_listing_model.COMMAND_SHA256", cmd_hash):
            self.assertTrue(verify_structured_pair(command, "fixture-call", first, second,
                                                   first_digest, second_digest))
            for invalid in (first_digest, fingerprint(header + second),
                            fingerprint([{"type": "input_text", "text": prefix + "R" * 4999 + "S"}])):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    verify_structured_pair(command, "fixture-call", first, second, first_digest, invalid)
            with self.assertRaises(ValueError):
                verify_structured_pair("unrelated", "fixture-call", first, second, first_digest, second_digest)

    def test_fifth_command_uses_complete_scalar_under_byte_budget(self):
        command = "fixture-second-listing"
        first = "a\n" * 131 + "x" * 4976 + "\n"
        second = first.replace("x", "b", 1)
        self.assertEqual(len(first), 5239)
        prefix = "Process exited with code 0\nOutput:\n"
        with patch("benchmark_listing_model.FIFTH_COMMAND_SHA256", sha256(command.encode()).hexdigest()):
            self.assertTrue(verify_structured_pair(command, "fifth", first, second,
                                                   fingerprint(prefix + first), fingerprint(prefix + second)))
            with self.assertRaises(ValueError):
                verify_structured_pair(command, "fifth", first, second, fingerprint(prefix + first),
                                       fingerprint([{"type": "input_text", "text": prefix + second}]))


if __name__ == "__main__":
    unittest.main()
