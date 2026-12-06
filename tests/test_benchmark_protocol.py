"""Offline checks for the versioned feasibility rerun."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_protocol as protocol


class ProtocolTests(unittest.TestCase):
    def test_revised_paths_and_readonly_status_do_not_touch_historical_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            spool = Path(tmp)
            historical = protocol.protocol_layout(spool, protocol.LEGACY_PROFILE)
            revised = protocol.protocol_layout(spool, protocol.CURRENT_PROFILE)
            self.assertEqual(historical.jobs, spool / "tasks")
            self.assertEqual(historical.reports, spool / "reports")
            self.assertEqual(revised.root, spool / "protocols/foreground-shell-v2")
            self.assertEqual(revised.directories, (revised.root.parent, revised.root,
                                                  revised.root / "tasks", revised.root / "reports"))
            self.assertEqual(revised.ledger, historical.ledger)
            self.assertEqual(revised.lock, historical.lock)
            self.assertEqual(revised.ledger, spool / "budget/usage.jsonl")
            self.assertEqual(list(spool.iterdir()), [])
            for invalid in ("../tasks", "unknown", protocol.CURRENT_PROFILE + "/.."):
                with self.assertRaisesRegex(ValueError, "invalid_benchmark_protocol"):
                    protocol.protocol_layout(spool, invalid)

    def test_revised_order_changes_only_the_three_pilot_dispatches(self):
        mpl, astro, pytest = protocol.PILOTS
        ids = [astro, mpl, pytest, "mock__repo-1", "mock__repo-2"]
        inventory = [{"instance_id": name, "position": i} for i, name in enumerate(ids, 1)]
        revised = protocol.candidates_in_order(inventory, protocol.CURRENT_PROFILE)
        self.assertEqual([row["instance_id"] for row in revised], [mpl, astro, pytest, *ids[3:]])
        self.assertEqual([row["position"] for row in revised], [2, 1, 3, 4, 5])
        self.assertEqual([row["instance_id"] for row in inventory], ids)
        self.assertEqual(protocol.candidates_in_order(inventory, protocol.LEGACY_PROFILE), inventory)
        with self.assertRaisesRegex(ValueError, "unexpected_benchmark_pilot_pool"):
            protocol.candidates_in_order(inventory[1:], protocol.CURRENT_PROFILE)

    def test_reports_label_earlier_attempts_and_distinguish_round_wide_costs(self):
        receipt = {"settled_receipts": 2, "upper_cost_nanousd": 130}
        first = {"instance_id": "one", "screening": "failed", "stage": "done"}
        later = {**first, "screening": "rejected", "recorded_usage": receipt,
                 "diagnostic_recording": "tasks/one/record-relay/tape.json",
                 "previous_attempts": [first], "diagnostic_path": "private"}
        pending = {"instance_id": "two", "screening": "pending", "replay": "pending"}
        attempts = protocol.previous_profile_attempts([later, pending])
        self.assertEqual([(a["attempt"], a["screening"]) for a in attempts], [(1, "failed"), (2, "rejected")])
        self.assertEqual(attempts[1]["recorded_usage"], receipt)
        self.assertEqual(attempts[1]["diagnostic_recording"], later["diagnostic_recording"])
        self.assertTrue(all(a["protocol_profile"] == protocol.LEGACY_PROFILE for a in attempts))
        self.assertNotIn("diagnostic_path", attempts[1])
        self.assertNotIn("previous_attempts", attempts[1])
        self.assertEqual(protocol.report_scopes(protocol.CURRENT_PROFILE), {
            "protocol_profile": "foreground-shell-v2", "characterization_scope": "current_protocol_only",
            "resource_usage_scope": "all_followup07_protocols_including_direct_probe"})

    def test_native_profile_uses_new_paths_same_ledger_and_same_three_pilots(self):
        spool = Path("/var/lib/cse506-followup07")
        layouts = [protocol.protocol_layout(spool, p) for p in protocol.PROFILES]
        original, revised, native, stable = layouts
        self.assertEqual(native.root, spool / "protocols/native-tools-v3")
        self.assertEqual((native.jobs, native.reports), (native.root / "tasks", native.root / "reports"))
        self.assertEqual(stable.root, spool / "protocols/native-tools-v3-stable-home")
        self.assertEqual(len({item.jobs for item in layouts}), 4)
        self.assertEqual(len({item.reports for item in layouts}), 4)
        self.assertEqual(len({item.ledger for item in layouts}), 1)
        self.assertEqual(len({item.lock for item in layouts}), 1)
        self.assertEqual(protocol.workflow_profile(protocol.STABLE_HOME_PROFILE), protocol.NATIVE_PROFILE)
        mpl, astro, pytest = protocol.PILOTS
        ids = [astro, mpl, pytest, "sample__later-53", "sample__next-58"]
        order = protocol.candidates_in_order([{"instance_id": i} for i in ids], protocol.NATIVE_PROFILE)
        self.assertEqual([r["instance_id"] for r in order], [mpl, astro, pytest, *ids[3:]])
        self.assertEqual(protocol.report_scopes(protocol.NATIVE_PROFILE)["protocol_profile"], "native-tools-v3")

    def test_native_history_preserves_both_profile_labels_and_independent_attempt_numbers(self):
        v1, v2, v3, stable = protocol.PROFILES
        row = {"instance_id": protocol.PILOTS[0], "screening": "rejected", "stage": "done"}
        earlier = protocol.previous_profile_attempts([row], v1)
        retried = dict(row, workflow_profile=v2, previous_attempts=[dict(row, workflow_profile=v2)])
        earlier.extend(protocol.previous_profile_attempts([retried], v2))
        self.assertEqual(protocol.previous_profiles(v1), ())
        self.assertEqual(protocol.previous_profiles(v2), (v1,))
        self.assertEqual(protocol.previous_profiles(v3), (v1, v2))
        self.assertEqual(protocol.previous_profiles(stable), (v1, v2, v3))
        self.assertEqual([(a["protocol_profile"], a["attempt"]) for a in earlier], [(v1, 1), (v2, 1), (v2, 2)])
        for wrong_label in ("workflow_profile", "protocol_profile"):
            with self.subTest(wrong_label=wrong_label), self.assertRaisesRegex(ValueError, "prior_attempt_protocol_mismatch"):
                protocol.previous_profile_attempts([{**row, wrong_label: v1}], v2)
        with self.assertRaisesRegex(ValueError, "invalid_historical_benchmark_protocol"):
            protocol.previous_profile_attempts([row], stable)
        revised = dict(row, workflow_profile=v3, attempt_scope="offline_replay",
                       replay_transport={"outbound_post_attempts": 0}, independent_replay_grade="accepted")
        historical, = protocol.previous_profile_attempts([revised], v3)
        self.assertEqual(historical["protocol_profile"], v3)
        self.assertEqual(historical["replay_transport"], {"outbound_post_attempts": 0})
        self.assertEqual(historical["independent_replay_grade"], "accepted")
