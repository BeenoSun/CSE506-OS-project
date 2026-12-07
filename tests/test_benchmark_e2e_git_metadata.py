import copy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_e2e_git_metadata import PROOF, TURN, initial_git_match, verified_git_exchanges, verify_initial_git
from benchmark_practical_match import practical_request
from replay_tape import _digest


ROOT = "/private/public-workspace"
HEAD = "a" * 40


def request(enriched, extra=None):
    turn = {"turn_id": "unique-private-session", "sandbox_mode": "workspace-write",
            "sandbox": "seccomp", "model": "gpt-6.2-sol", "reasoning_effort": "medium",
            "auto_review_enabled": False, "agent_name": "/root", "analytics_enabled": False}
    if enriched:
        turn["workspaces"] = {ROOT: {"latest_git_commit_hash": HEAD, "has_changes": False}}
    turn.update(extra or {})
    return {"client_metadata": {TURN: json.dumps(turn), "thread_id": "private-thread"}, "input": "private prompt"}


def compare(old, new, diag=None):
    sig, components = practical_request(old, ROOT)
    observed, live_components = practical_request(new, ROOT)
    exchange = {"request": sig, "request_components": components}
    return initial_git_match(new, observed, live_components, exchange, ROOT, HEAD, diag), exchange


class GitEnrichmentTests(unittest.TestCase):
    def test_both_directions_bind_full_signatures_and_contains_no_raw_payload(self):
        for direction in [True, False]:
            proof, exchange = compare(request(direction), request(not direction))
            self.assertIsNotNone(proof)
            verify_initial_git(proof, exchange["request"], ROOT, HEAD)
            self.assertNotIn("private prompt", json.dumps(proof))
            self.assertNotIn("private-thread", json.dumps(proof))
            self.assertNotIn("unique-private-session", json.dumps(proof))
            self.assertNotIn(ROOT, json.dumps(proof))
            row = {"type": "exchange", "index": 0, "request_sha256": _digest(exchange["request"]),
                   "request_components": exchange["request_components"], PROOF: proof}
            self.assertEqual(verified_git_exchanges([exchange], [row], ROOT, HEAD, {}), 1)
            for rows, policy in (([dict(row, index=1)], {}), ([row, row], {}), ([row], None)):
                with self.assertRaises(ValueError):
                    verified_git_exchanges([exchange], rows, ROOT, HEAD, policy)
            with self.assertRaises(ValueError):
                verify_initial_git(proof, exchange["request"], ROOT, "f" * 40)
            with self.assertRaises(ValueError):
                verify_initial_git(proof, exchange["request"], ROOT + "-other", HEAD)

    def test_control_input_wrong_repository_or_unknown_metadata_cannot_pass(self):
        baseline = request(False)
        changes = ({"sandbox_mode": "read-only"}, {"auto_review_enabled": True}, {"reasoning_effort": "high"},
                   {"workspaces": {ROOT: {"latest_git_commit_hash": HEAD, "has_changes": True}}},
                   {"workspaces": {ROOT: {"latest_git_commit_hash": HEAD, "has_changes": False,
                                          "associated_remote_urls": {"origin": "private-origin"}}}},
                   {"workspaces": {ROOT + "-elsewhere": {"latest_git_commit_hash": HEAD, "has_changes": False}}},
                   {"reviewer_override": "private"})
        for extra in changes:
            with self.subTest(extra=extra):
                self.assertIsNone(compare(baseline, request(True, extra))[0])
        for name in ("input", "tools", "instructions", "model"):
            modified = dict(request(True), **{name: "changed"})
            self.assertIsNone(compare(baseline, modified)[0])
        diag = {}
        self.assertIsNone(compare(request(False, {"secret-private-key": "other"}),
                                  request(True, {"secret-private-key": "other"}), diag)[0])
        self.assertEqual(diag["initial_git_check"], "git_projection_matched_unreviewed_shape")
        self.assertNotIn("secret-private-key", json.dumps(diag))

    def test_invalid_witness_cannot_change_controls_or_hide_other_fields(self):
        proof, exchange = compare(request(True), request(False))
        for field, value in (("turn_id", "<unexpected>"), ("auto_review_enabled", True),
                             ("sandbox", "none"), ("arbitrary", "private")):
            bad = copy.deepcopy(proof)
            bad["template"][TURN][field] = value
            with self.assertRaises(ValueError):
                verify_initial_git(bad, exchange["request"], ROOT, HEAD)
        bad = copy.deepcopy(proof)
        bad["observed_signature"]["fields"]["other_fields"] = "b" * 64
        with self.assertRaises(ValueError):
            verify_initial_git(bad, exchange["request"], ROOT, HEAD)

    def test_tool_inventory_is_an_exact_signed_setting(self):
        inventory = {"functions": {"name": "functions", "functions": {
            "view_image": {"name": "view_image", "source": {"kind": "harness"}, "direct": True,
                           "code_mode_name": None, "deferred": False}}}}
        old = request(False, {"tool_namespaces_info": inventory})
        new = request(True, {"tool_namespaces_info": inventory})
        self.assertIsNotNone(compare(old, new)[0])
        changed = copy.deepcopy(inventory)
        changed["functions"]["functions"]["view_image"]["direct"] = False
        self.assertIsNone(compare(old, request(True, {"tool_namespaces_info": changed}))[0])

    def test_exec_turn_trigger_is_preserved_in_both_signed_requests(self):
        # Pinned Codex exec/src/lib.rs sets this literal on the first user turn.
        trigger = {"turn_trigger": "exec"}
        for enriched in (False, True):
            old = request(enriched, trigger)
            proof, exchange = compare(old, request(not enriched, trigger))
            self.assertEqual(proof["template"][TURN]["turn_trigger"], "exec")
            verify_initial_git(proof, exchange["request"], ROOT, HEAD)
            del proof["template"][TURN]["turn_trigger"]
            with self.assertRaises(ValueError):
                verify_initial_git(proof, exchange["request"], ROOT, HEAD)
            self.assertIsNone(compare(old, request(not enriched))[0])
            for unsupported in ("user", "user_input", "daemon_recovery"):
                other = {"turn_trigger": unsupported}
                self.assertIsNone(compare(old, request(not enriched, other))[0])
                self.assertIsNone(compare(request(enriched, other), request(not enriched, other))[0])

    def test_duplicate_nested_keys_and_malformed_workspace_refused(self):
        same = request(True)
        duplicate = same["client_metadata"][TURN][:-1] + ',"auto_review_enabled":false}'
        same["client_metadata"][TURN] = duplicate
        self.assertIsNone(compare(request(False), same)[0])
        self.assertIsNone(compare(request(False), request(True, {"workspaces": None}))[0])


if __name__ == "__main__":
    unittest.main()
