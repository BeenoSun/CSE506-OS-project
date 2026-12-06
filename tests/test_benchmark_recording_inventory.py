"""Offline fixtures for the public recording and replay receipt projection."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_recording_inventory import recording_inventory_lines


INSTANCE = "demo__repo-42"
TAPE = f"tasks/{INSTANCE}/record-relay/tape.json"
SHA = "37" * 32


def public_status():
    usage = {"input_tokens": 120, "output_tokens": 80, "lower_cost_nanousd": 1_040_000,
             "upper_cost_nanousd": 1_040_000, "response_models": ["gpt-6.2-sol"]}
    identity = {"ok": True, "instance_id": INSTANCE, "recording_sha256": SHA, "usage": usage}
    record = {**identity, "model_requests": 12, "tool_calls": 7, "frames": 81}
    times = {"n": 81, "p50": 200_000, "p95": 1_275_000, "max": 2_000_000}
    boundary = {**times, "n": 12}
    replay = {**identity, "matching_model_requests": 12, "matching_tool_calls": 7,
              "matching_exit_codes": 7, "matching_raw_output_digests": 5, "matching_patch": True,
              "independent_grades": 2, "replay_outbound_requests": 0, "frames": 81, "bytes": 12000,
              "record_frame_lateness_ns": {**times, "p95": 425_000}, "replay_frame_lateness_ns": times,
              "replay_gap_abs_error_ns": {**times, "n": 69},
              "first_frame_abs_delay_change_ns": boundary, "last_frame_abs_delay_change_ns": boundary}
    return {"instance_id": INSTANCE, "screening": "accepted", "replay": "passed", "stage": "done",
            "model_requests": 12, "tool_calls": 7, "record_verification": record,
            "replay_verification": replay, "private_recording": TAPE}


class RecordingInventoryTests(unittest.TestCase):
    def test_validated_pair_exports_exact_identity_counts_and_millisecond_timing(self):
        row = public_status()
        secret = "fixture private transcript"
        for container in (row, row["record_verification"], row["replay_verification"]):
            container["diagnostic"] = secret
        text = "\n".join(recording_inventory_lines([row]))
        self.assertIn(f"| `{INSTANCE}` | passed | 2 | 12 | 7 | 81 | 0.425 / 1.275 | `{SHA}` | `{TAPE}` |", text)
        self.assertNotIn(secret, text)

    def test_verified_record_can_be_listed_while_replay_is_pending(self):
        row = public_status()
        row.update(replay="pending", stage="graded")
        del row["replay_verification"], row["private_recording"]
        text = "\n".join(recording_inventory_lines([row]))
        self.assertIn(f"| `{INSTANCE}` | pending | 1 | 12 | 7 | 81 | — | `{SHA}` | — |", text)
        self.assertNotIn(TAPE, text)

    def test_status_without_receipts_cannot_publish_a_recording(self):
        row = {"instance_id": INSTANCE, "screening": "accepted", "replay": "passed", "private_recording": TAPE}
        text = "\n".join(recording_inventory_lines([row]))
        self.assertNotIn(TAPE, text)
        self.assertNotIn(SHA, text)

    def test_mismatched_receipt_identity_path_or_counts_are_rejected(self):
        for location, field, value in (
                (None, "private_recording", f"../private/{INSTANCE}/tape.json"),
                ("record_verification", "instance_id", "demo__repo-43"),
                ("replay_verification", "recording_sha256", "7f" * 32),
                ("replay_verification", "frames", 80),
                ("replay_verification", "matching_patch", False),
                ("replay_verification", "independent_grades", 1),
                ("replay_verification", "replay_outbound_requests", 1),
                ("replay_verification", "matching_tool_calls", 8),
                ("replay_verification", "matching_model_requests", 11)):
            with self.subTest(field=field, location=location), self.assertRaises(ValueError):
                row = public_status()
                (row if location is None else row[location])[field] = value
                recording_inventory_lines([row])


if __name__ == "__main__":
    unittest.main()
