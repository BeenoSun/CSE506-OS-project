"""Offline fixtures for the public recording and replay receipt projection."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_protocol import NATIVE_PROFILE, STABLE_HOME_PROFILE, STABLE_NATIVE_HOME_LAYOUT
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


def mixed_action_status():
    row = public_status()
    row["record_verification"].update(workflow_profile="native-tools-v3", shell_actions=3, patch_actions=4,
                                      direct_patch_actions=1, intercepted_patch_actions=3)
    row["replay_verification"].update(workflow_profile="native-tools-v3", matching_shell_actions=3,
                                      matching_patch_actions=4, matching_direct_patch_actions=1,
                                      matching_intercepted_patch_actions=3, matching_action_statuses=7,
                                      matching_exit_codes=3, matching_raw_output_digests=2)
    return row


def stable_home_status():
    row = mixed_action_status()
    for receipt in (row, row["record_verification"], row["replay_verification"]):
        receipt.update(workflow_profile=NATIVE_PROFILE, native_home_layout=STABLE_NATIVE_HOME_LAYOUT)
    return row


class RecordingInventoryTests(unittest.TestCase):
    def test_validated_pair_exports_exact_identity_counts_and_millisecond_timing(self):
        row = public_status()
        secret = "fixture private transcript"
        for container in (row, row["record_verification"], row["replay_verification"]):
            container["diagnostic"] = secret
        text = "\n".join(recording_inventory_lines([row]))
        self.assertIn(f"| `{INSTANCE}` | passed | 2 | 12 | 7 | 81 | 0.425 / 1.275 | `{SHA}` | `{TAPE}` |", text)
        self.assertNotIn(secret, text)

    def test_v3_accepts_shell_exit_codes_and_statuses_for_all_actions(self):
        text = "\n".join(recording_inventory_lines([mixed_action_status()]))
        self.assertIn(TAPE, text)
        self.assertIn(SHA, text)
        self.assertIn("passed", text)
        self.assertIn(f"| `{INSTANCE}` | 3 | 1 | 3 |", text)

    def test_native_inventory_distinguishes_exact_output_matches_from_verified_listing_fields(self):
        row = mixed_action_status()
        replay = row["replay_verification"]
        replay.update(matching_raw_output_digests=2, verified_listing_timestamp_actions=1,
                      verified_listing_timestamp_fields=4)
        lines = recording_inventory_lines([row])
        self.assertTrue(any("Exact shell output digests | Listing actions verified | Changed display-time fields"
                            in line for line in lines))
        self.assertFalse(any("Actions with verified /proc links" in line for line in lines))
        self.assertIn(f"| `{INSTANCE}` | 2 | 1 | 4 |", lines)
        # The verified listing can itself be an exact shell match when no display minute changed.
        replay.update(matching_raw_output_digests=3, verified_listing_timestamp_fields=0)
        self.assertIn(f"| `{INSTANCE}` | 3 | 1 | 0 |", recording_inventory_lines([row]))
        for key in ("matching_raw_output_digests", "verified_listing_timestamp_actions",
                    "verified_listing_timestamp_fields"):
            del replay[key]
        self.assertIn(TAPE, "\n".join(recording_inventory_lines([row])))

    def test_native_inventory_rejects_impossible_listing_or_raw_output_counts(self):
        for raw, actions, fields in ((8, 0, 0), (4, 0, 0), (0, 4, 4), (2, 0, 1), (3, 1, 1)):
            with self.subTest(raw=raw, actions=actions, fields=fields), self.assertRaises(ValueError):
                row = mixed_action_status()
                row["replay_verification"].update(matching_raw_output_digests=raw,
                                                  verified_listing_timestamp_actions=actions,
                                                  verified_listing_timestamp_fields=fields)
                recording_inventory_lines([row])
        # All seven actions are patches. A listing needs at least one observed shell action.
        row = mixed_action_status()
        row["record_verification"].update(shell_actions=0, patch_actions=7, intercepted_patch_actions=6)
        row["replay_verification"].update(matching_shell_actions=0, matching_patch_actions=7,
                                          matching_intercepted_patch_actions=6, matching_exit_codes=0,
                                          matching_raw_output_digests=0, verified_listing_timestamp_actions=1,
                                          verified_listing_timestamp_fields=0)
        with self.assertRaises(ValueError):
            recording_inventory_lines([row])

    def test_timestamp_and_proc_changes_can_belong_to_the_same_listing(self):
        row = mixed_action_status()
        # One shell result matched exactly. One changed one minute and the other
        # changed six minutes plus the /proc link count. Three shell actions suffice.
        row["replay_verification"].update(matching_raw_output_digests=1, verified_listing_timestamp_actions=2,
                                          verified_listing_timestamp_fields=7, verified_listing_proc_link_actions=1,
                                          verified_listing_proc_link_fields=1)
        lines = recording_inventory_lines([row])
        self.assertTrue(any("Actions with verified /proc links | Changed /proc link-count fields" in line
                            for line in lines))
        self.assertIn(f"| `{INSTANCE}` | 1 | 2 | 7 | 1 | 1 |", lines)

    def test_directory_scope_separates_full_and_model_visible_output_checks(self):
        row = mixed_action_status()
        replay = row["replay_verification"]
        replay.update(matching_raw_output_digests=0, verified_listing_timestamp_actions=3,
                      verified_listing_timestamp_fields=7, verified_listing_proc_link_actions=0,
                      verified_listing_proc_link_fields=0)
        header = ("| Instance | Directory actions with full outputs matched outside time fields | "
                  "Directory actions checked on model-visible output only |")
        self.assertNotIn(header, recording_inventory_lines([row]))
        replay.update(verified_directory_full_output_actions=1, verified_directory_model_visible_only_actions=2)
        lines = recording_inventory_lines([row])
        self.assertIn(header, lines)
        self.assertIn(f"| `{INSTANCE}` | 1 | 2 |", lines)
        self.assertIn(f"| `{INSTANCE}` | 0 | 3 | 7 | 0 | 0 |", lines)

    def test_directory_scope_requires_both_counts_within_verified_actions(self):
        for full, visible, timestamps in ((-1, 2, 3), (1, -1, 3), (None, 2, 3), (1, None, 3),
                                          (1, 2, 2), (2, 2, 3)):
            with self.subTest(full=full, visible=visible, timestamps=timestamps), self.assertRaises(ValueError):
                row = mixed_action_status()
                replay = row["replay_verification"]
                replay.update(matching_raw_output_digests=0, verified_listing_timestamp_actions=timestamps,
                              verified_listing_timestamp_fields=7, verified_listing_proc_link_actions=0,
                              verified_listing_proc_link_fields=0)
                if full is not None:
                    replay["verified_directory_full_output_actions"] = full
                if visible is not None:
                    replay["verified_directory_model_visible_only_actions"] = visible
                recording_inventory_lines([row])

    def test_equal_clipped_outputs_count_only_shells_outside_raw_matches_and_directory_changes(self):
        row = mixed_action_status()  # Three shell actions and four native patches.
        replay = row["replay_verification"]
        header = "| Instance | Clipped shell actions with equal model-visible output and different native hashes |"
        self.assertNotIn(header, recording_inventory_lines([row]))
        replay.update(matching_raw_output_digests=2, verified_equal_model_visible_clipped_actions=1)
        lines = recording_inventory_lines([row])
        self.assertIn(header, lines)
        self.assertIn(f"| `{INSTANCE}` | 1 |", lines)
        replay["verified_equal_model_visible_clipped_actions"] = 2
        with self.assertRaises(ValueError):
            recording_inventory_lines([row])

        # One exact output, one verified changed directory clock, and one equal clipped output.
        replay.update(matching_raw_output_digests=1, verified_equal_model_visible_clipped_actions=1,
                      verified_listing_timestamp_actions=1, verified_listing_timestamp_fields=2,
                      verified_directory_full_output_actions=1, verified_directory_model_visible_only_actions=0)
        lines = recording_inventory_lines([row])
        self.assertIn(f"| `{INSTANCE}` | 1 |", lines)
        self.assertIn(f"| `{INSTANCE}` | 1 | 0 |", lines)
        replay["verified_equal_model_visible_clipped_actions"] = 2
        with self.assertRaises(ValueError):
            recording_inventory_lines([row])

    def test_expanded_listing_counts_reject_impossible_category_or_raw_matches(self):
        for raw, time_actions, times, proc_actions, links in (
                (1, 0, 2, 0, 0), (0, 2, 1, 0, 0), (0, 0, 0, 0, 1), (0, 0, 0, 2, 1),
                (2, 2, 3, 1, 1), (2, 1, 1, 2, 2), (4, 0, 0, 0, 0)):
            with self.subTest(counts=(raw, time_actions, times, proc_actions, links)), self.assertRaises(ValueError):
                row = mixed_action_status()
                row["replay_verification"].update(
                    matching_raw_output_digests=raw, verified_listing_timestamp_actions=time_actions,
                    verified_listing_timestamp_fields=times, verified_listing_proc_link_actions=proc_actions,
                    verified_listing_proc_link_fields=links)
                recording_inventory_lines([row])

    def test_stable_home_namespace_binds_relative_reference_and_native_counts(self):
        text = "\n".join(recording_inventory_lines([stable_home_status()], STABLE_HOME_PROFILE))
        self.assertIn(f"`/var/lib/cse506-followup07/protocols/{STABLE_HOME_PROFILE}`", text)
        self.assertIn(f"| `{SHA}` | `{TAPE}` |", text)
        self.assertIn(f"| `{INSTANCE}` | 3 | 1 | 3 |", text)

    def test_stable_home_requires_matching_layout_for_candidate_and_both_verifications(self):
        for location in (None, "record_verification", "replay_verification"):
            for replacement in (None, "different-home-layout"):
                with self.subTest(location=location, replacement=replacement), self.assertRaises(ValueError):
                    row = stable_home_status()
                    receipt = row if location is None else row[location]
                    if replacement is None:
                        del receipt["native_home_layout"]
                    else:
                        receipt["native_home_layout"] = replacement
                    recording_inventory_lines([row], STABLE_HOME_PROFILE)

    def test_v3_rejects_wrong_action_partitions_and_incomplete_status_matches(self):
        for location, changes in (
                ("record_verification", {"shell_actions": 4}),
                ("record_verification", {"intercepted_patch_actions": 2}),
                ("replay_verification", {"matching_shell_actions": 4, "matching_patch_actions": 3}),
                ("replay_verification", {"matching_direct_patch_actions": 2, "matching_intercepted_patch_actions": 2}),
                ("replay_verification", {"matching_action_statuses": 3}),
                ("replay_verification", {"matching_exit_codes": 7})):
            with self.subTest(location=location, changes=changes), self.assertRaises(ValueError):
                row = mixed_action_status()
                row[location].update(changes)
                recording_inventory_lines([row])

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
