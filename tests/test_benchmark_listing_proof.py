"""Authenticate reconstruction against native raw hashes and the observed replay divergence."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_listing_proof import _divergence, _read, reconstruct


def listing(generated, checkout):
    def row(role, when):
        return f"drwxr-xr-x 2 test test 60 Jan  6 {when} {role}\n"
    return ("source line\ntotal 8\n" + row(".", generated) + row("..", generated) +
            row("workspace", checkout) + "total 4\n" + row(".", generated) + row("..", generated) +
            "-r-xr-xr-x 1 root root 2 Jan  2 11:11 binary\n")


class ListingProofTests(unittest.TestCase):
    def test_recovers_all_raw_bytes_only_at_bound_minutes(self):
        expected = listing("02:05", "02:04")
        result = reconstruct(listing("04:15", "02:04").encode(), sha256(expected.encode()).hexdigest(),
                             ["02:04", "02:05"], ["02:04", "02:05"])
        self.assertEqual(expected, result)

    def test_other_observations_and_bytes_are_never_rewritten(self):
        original = listing("03:00", "03:00")
        for changed in (original.replace("source line", "changed"), original.replace("test test", "test root", 1),
                        original.replace("workspace", "newdir"), original.replace("60 Jan", "45 Jan", 1),
                        original.replace("binary", "elsewhere")):
            with self.subTest(change=changed[:15]), self.assertRaises(ValueError):
                reconstruct(changed.encode(), sha256(original.encode()).hexdigest(), ["03:00"], ["03:00"])

    def test_protected_inputs_reject_links_and_wrong_modes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "file"
            path.write_text('{"n":1}')
            path.chmod(0o600)
            self.assertEqual(_read(path, path.stat().st_uid)[0], {"n": 1})
            link = path.with_name("link")
            link.symlink_to(path)
            with self.assertRaises(ValueError):
                _read(link, path.stat().st_uid)
            path.chmod(0o644)
            with self.assertRaises(ValueError):
                _read(path, path.stat().st_uid)

    def test_single_return_changed_at_known_offline_divergence(self):
        results = [{"call_id_sha256": str(i), "status": "executed_success", "output_sha256": str(i)} for i in range(4)]
        expected = {"tool_results": results, "environment": []}
        actual = deepcopy(expected)
        actual["tool_results"][-1]["output_sha256"] = "new"
        rows = [{"type":"server_start", "source":"tape", "workflow_profile":"native-tools-v3"},
                *[{"type":"exchange","index":i} for i in range(4)],
                {"type":"divergence","index":4,"reason":"request_signature_mismatch","fields":["input[12]","tool_results"],
                 "request_components":actual}, {"type":"summary","ok":False,"outbound_post_attempts":0}]
        rows = [{"mode":"replay", **r} for r in rows]
        exchanges = [None] * 4 + [{"request_components": expected}]
        self.assertEqual(_divergence(rows, exchanges, "3"), ("3", "new"))
        actual["tool_results"][0]["output_sha256"] = "different"
        with self.assertRaises(ValueError):
            _divergence(rows, exchanges, "3")

    def test_fifth_action_preserves_the_already_verified_fourth_result(self):
        results = [{"call_id_sha256": str(i), "status": "executed_success", "output_sha256": str(i)} for i in range(5)]
        original = {"tool_results": results, "environment": []}
        observed = deepcopy(original)
        observed["tool_results"][3]["output_sha256"] = "earlier listing"
        observed["tool_results"][4]["output_sha256"] = "new listing"
        old_four = {**original, "tool_results": original["tool_results"][:4]}
        new_four = {**observed, "tool_results": deepcopy(observed["tool_results"][:4])}
        rows = [{"type": "server_start", "source": "tape", "workflow_profile": "native-tools-v3"},
                *[{"type": "exchange", "index": i} for i in range(4)],
                {"type": "exchange", "index": 4, "historical_listing_call_ids": ["3"],
                 "request_components": old_four, "observed_request_components": new_four},
                {"type": "divergence", "index": 5, "reason": "request_signature_mismatch",
                 "fields": ["input[12]", "input[14]", "tool_results"], "request_components": observed},
                {"type": "summary", "ok": False, "outbound_post_attempts": 0}]
        rows = [{"mode": "replay", **r} for r in rows]
        exchanges = [None] * 4 + [{"request_components": old_four}, {"request_components": original}]
        self.assertEqual(("4", "new listing"), _divergence(rows, exchanges, "4", prior={"call_id_sha256": "3"}))
        observed["tool_results"][3]["output_sha256"] = "different"
        with self.assertRaises(ValueError):
            _divergence(rows, exchanges, "4", prior={"call_id_sha256": "3"})


if __name__ == "__main__":
    unittest.main()
