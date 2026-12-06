"""Confidentiality and native-intervention screens use synthetic values only."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from replay_private_screen import private_moderation_payload_ok, private_moderation_payload_storable


class PrivateScreenTests(unittest.TestCase):
    def test_owner_scoped_fields_and_unknown_nested_ui_values_stay_unmodified(self):
        value = {"account_id": "test-account", "ui": {"presentation": "inline", "scores": [0.1, False]},
                 "user_id": "sample-owner", "email": "synthetic@example.invalid"}
        before = json.dumps(value)
        self.assertTrue(private_moderation_payload_storable(value))
        self.assertTrue(private_moderation_payload_ok(value))
        self.assertEqual(json.dumps(value), before)

    def test_sensitive_values_never_qualify_even_in_quarantine(self):
        for nested in ({"accessToken": "test"}, {"raw_reasoning": "private"},
                       {"notes": "Bearer synthetic-test-token"}, {"x-api-key": "ignored"},
                       {"label": "/home/example/private"}, {"metadata": {"role": "user", "content": "private"}},
                       {"item": {"type": "reasoning_text", "text": "synthetic"}},
                       {"blob": json.dumps({"model": "test", "input": "private"})},
                       {"blob": '{"x":{"token":"unseen"},"x":false}'},
                       {"blob": '{"secret": {"cookie":"private"}}'}, {"text": "api_key=private"}):
            with self.subTest(case=tuple(nested)):
                self.assertFalse(private_moderation_payload_storable(nested))
                self.assertFalse(private_moderation_payload_ok(nested))

    def test_active_intervention_allows_only_offline_quarantine(self):
        for key, value in (("requiresReview", True), ("final_answer_moderation", {"label": "unknown"}),
                           ("verification_required", True), ("safety_block", {}),
                           ("safety_recourse", "show"), ("decision", "deny"), ("action", "requires_review")):
            obj = {"nested": {key: value}}
            self.assertTrue(private_moderation_payload_storable(obj))
            self.assertFalse(private_moderation_payload_ok(obj))

    def test_depth_size_nonfinite_and_structural_limits(self):
        nested = {}
        for _ in range(14):
            nested = {"child": nested}
        for obj in (nested, {"list": list(range(513))}, {"long": "x" * 16384},
                    {"large": "☃" * 8192}, {"float": float("nan")}, {"json": "[" * 1024}):
            self.assertFalse(private_moderation_payload_storable(obj))


if __name__ == "__main__":
    unittest.main()
