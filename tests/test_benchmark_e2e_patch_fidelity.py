"""Verify real signed request projections, including a simultaneous directory listing difference."""
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import unittest
from unittest.mock import patch

import benchmark_e2e_patch_fidelity as fidelity
from benchmark_directory_fidelity import validate_directory_rows
from benchmark_e2e_patch_timing import project_patch_displays
from benchmark_patch_intent import patch_effects
from benchmark_practical_match import practical_request, sealed_directory_request
from benchmark_tool_result_evidence import SealedToolResult
from restricted_hook import digest
from test_benchmark_directory_fidelity import (RECORD_BODY, REPLAY_BODY, WORKSPACE, completed_action,
                                               request, result, shell_call)
from test_benchmark_native_fidelity import exchange


TEXT = "Exit code: 0\nWall time: {} seconds\nOutput:\nSuccess. Updated the following files:\nM a.py\nM b.py\n"
PATCH = {"call_id": "call_patch", "type": "custom_tool_call", "name": "apply_patch",
         "input": "*** Begin Patch\n*** Update File: a.py\n@@\n-a\n+b\n*** Update File: b.py\n@@\n-a\n+b\n*** End Patch"}
LS = "ls -la /opt/cse506-offline/bin"
KEY = digest(PATCH["call_id"])


def observed(row, name, body):
    sig, parts = practical_request(body, WORKSPACE)
    row.update({name + "signature": sig, name + "components": parts, name + "sha256": fidelity._stamp(sig)})


class PatchFidelityTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(fidelity, "frozen_reference", return_value=("sealed-tape", {})))
        listing = shell_call("call_listing", LS)
        self.old_text = TEXT.format("0.1")
        new_text = TEXT.format("0.2").replace("M a.py\nM b.py", "M b.py\nM a.py")
        def body(value, listing_stdout):
            return request([PATCH, {"type": "custom_tool_call_output", "call_id": PATCH["call_id"], "output": value},
                            listing, result(listing, listing_stdout)])
        signed = body(self.old_text, RECORD_BODY)
        self.raw = body(new_text, REPLAY_BODY)
        self.exchanges = [exchange([PATCH, listing], prior=[]), exchange([], prior=signed["input"]),
                          exchange([], prior=signed["input"])]
        for ex, req in zip(self.exchanges, (request([]), signed, signed), strict=True):
            ex["request"], ex["request_components"] = practical_request(req, WORKSPACE)
        self.retained = {}
        for call, item in zip(signed["input"][::2], signed["input"][1::2], strict=True):
            self.retained[digest(call["call_id"])] = SealedToolResult(0, call, 1, self.exchanges[1]["request"]["sha256"],
                                                                       digest(item["output"]), item["output"])
        action = {"model_index": 0, "call_id_sha256": KEY, "kind": "direct_patch", "actual_kind": "file_change",
                  "status": "completed", "argument_sha256": sha256(PATCH["input"].encode()).hexdigest(),
                  **patch_effects(PATCH["input"], WORKSPACE)}
        self.old = [action, completed_action(listing, 0, LS, RECORD_BODY)]
        self.new = [dict(action), completed_action(listing, 0, LS, REPLAY_BODY)]
        self.rows = []
        for i, ex in enumerate(self.exchanges):
            row = {"type": "exchange", "index": i, "request_components": ex["request_components"],
                   "request_sha256": fidelity._stamp(ex["request"])}
            if i:
                middle, row["patch_timing_observations"] = project_patch_displays(self.raw, WORKSPACE,
                                                                                self.retained, ex, i)
                observed(row, "patch_timing_observed_", self.raw)
                observed(row, "observed_request_", middle)
                sig, parts, row["sealed_directory_observations"] = sealed_directory_request(
                    middle, WORKSPACE, self.retained, i)
                self.assertEqual((sig, parts), (ex["request"], ex["request_components"]))
            self.rows.append(row)

    def verify(self, rows=None, retained=None, new=None, evaluation=True):
        return fidelity.verify_patch_timing("case", "sealed-tape", self.exchanges,
                                            self.rows if rows is None else rows, self.old,
                                            self.new if new is None else new, WORKSPACE, evaluation,
                                            retained=self.retained if retained is None else retained)

    def test_independent_composed_checks_cover_the_same_chain(self):
        self.assertEqual(self.verify(), {"verified_patch_timing_actions": 1, "verified_patch_timing_exchanges": 2,
                                        "verified_patch_duration_changes": 1, "verified_patch_path_order_changes": 1})
        def directory(rows):
            return validate_directory_rows(rows, self.exchanges, self.retained, WORKSPACE, self.old, self.new)
        self.assertEqual(directory(self.rows)["verified_listing_timestamp_actions"], 1)
        # An altered listing witness is still independently rejected after a valid patch comparison.
        rows = deepcopy(self.rows)
        rows[-1]["sealed_directory_observations"][0]["observed_minutes"][0] = "01:01"
        self.assertEqual(self.verify(rows), self.verify())
        with self.assertRaises(ValueError):
            directory(rows)

    def test_missing_or_changed_sealed_originals_and_native_actions(self):
        for retained in ({}, {KEY: replace(self.retained[KEY], raw_sha256="0" * 64)},
                         {KEY: replace(self.retained[KEY], model_index=1)},
                         {KEY: replace(self.retained[KEY], request_sha256="0" * 64)}):
            with self.assertRaises(ValueError):
                self.verify(retained=retained)
        for fields in ({"status": "failed"}, {"kind": "intercepted_patch"}, {"change_count": 1},
                       {"changes_sha256": "0" * 64}, {"argument_sha256": "0" * 64}):
            with self.assertRaises(ValueError):
                self.verify(new=[{**self.new[0], **fields}, self.new[1]])
        with self.assertRaises(ValueError):
            self.verify(evaluation=None)
        with patch.object(fidelity, "frozen_reference", return_value=("another-tape", {})), self.assertRaises(ValueError):
            self.verify()

    def test_duration_projection_without_listing_proof(self):
        rows = deepcopy(self.rows)
        wire = deepcopy(self.raw)
        wire["input"][-1]["output"] = result(wire["input"][-2], RECORD_BODY)["output"]
        wire["input"][1]["output"] = TEXT.format("7")
        for index, row in enumerate(rows[1:], start=1):
            for key in ("observed_request_sha256", "observed_request_signature", "observed_request_components",
                        "sealed_directory_observations"):
                del row[key]
            observed(row, "patch_timing_observed_", wire)
            _, row["patch_timing_observations"] = project_patch_displays(wire, WORKSPACE, self.retained,
                                                                        self.exchanges[index], index)
        verified = self.verify(rows)
        self.assertEqual(verified["verified_patch_duration_changes"], 1)
        self.assertEqual(verified["verified_patch_path_order_changes"], 0)
        for key in fidelity.PROOF:
            broken = deepcopy(rows)
            del broken[-1][key]
            with self.assertRaises(ValueError):
                self.verify(broken)

    def test_unrelated_or_omitted_wire_differences_fail(self):
        for field, value in (("tool_choice", "none"), ("reasoning", {"effort": "low"})):
            rows = deepcopy(self.rows)
            observed(rows[-1], "patch_timing_observed_", {**self.raw, field: value})
            with self.assertRaises(ValueError):
                self.verify(rows)
        for change in ("duration", "shape", "item", "stamp", "status", "omitted", "repeated", "handoff"):
            with self.subTest(change=change):
                rows = deepcopy(self.rows)
                row = rows[-1]
                detail = row["patch_timing_observations"][0]
                if change == "duration":
                    detail["observed_seconds"] = "0.3"
                elif change == "shape":
                    detail["item_shape"]["status"] = "completed"
                elif change == "item":
                    detail["input_index"] = 3
                elif change == "stamp":
                    row["patch_timing_observed_sha256"] = row["request_sha256"]
                elif change == "status":
                    row["patch_timing_observed_components"]["tool_results"][0]["status"] = "executed_failure"
                elif change == "omitted":
                    rows.pop()
                elif change == "repeated":
                    rows.append(row)
                else:
                    del row["observed_request_sha256"]
                with self.assertRaises(ValueError):
                    self.verify(rows)
