"""Recheck generic directory observations against a real private sidecar and both native runs."""
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_budget import encode_request
from benchmark_directory_fidelity import directory_or_historical_receipt, validate_directory_rows
from benchmark_practical_match import practical_request, sealed_directory_request
from benchmark_tape import save_tape
from benchmark_tool_result_evidence import ToolResultEvidence, read_sealed_tool_results
from restricted_hook import digest
from test_benchmark_context import environment, grant, message
from test_benchmark_native_fidelity import exchange, shell_call
from test_benchmark_relay import INSTANCE


WORKSPACE = "/tmp/directory-fixture/work/workspace"
HEADER = "Chunk ID: 123a\nWall time: 0.1520 seconds\nProcess exited with code 0\nOutput:\n"
RECORD_BODY = ("total 12\n"
               "drwxr-xr-x 2 root root 4096 Dec  6 10:01 .\n"
               "drwxr-xr-x 4 root root 4096 Dec  1 09:40 ..\n"
               "-rwxr-xr-x 1 root root 1000 Dec  3 11:55 codex\n")
REPLAY_BODY = RECORD_BODY.replace("10:01", "13:40").replace("09:40", "13:41")


def sha(value):
    return sha256(value.encode()).hexdigest()


def request(items):
    return {"input": items, "model": "gpt-6.2-sol", "stream": True}


def completed_action(call, index, command, body):
    return {"model_index": index, "call_id_sha256": digest(call["call_id"]), "actual_kind": "command_execution",
            "command_sha256": sha(command), "status": "completed", "exit_code": 0, "output_sha256": sha(body)}


def result(call, body):
    return {"type": "function_call_output", "call_id": call["call_id"], "output": HEADER + body}


class DirectoryFidelityTests(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.tape = Path(self.temp) / "tape.json"
        command = "ls -la /opt/cse506-offline/bin"
        listing = shell_call("call_directory", command)
        nearby = shell_call("call_other", "pwd")
        self.key = digest(listing["call_id"])
        context = message(environment(WORKSPACE, entries=grant(WORKSPACE, "write")))
        def history(body):
            initial = [context, message("inspect the checkout")]
            one = [*initial, listing, result(listing, body)]
            two = [*one, nearby, result(nearby, WORKSPACE + "\n")]
            return [initial, one, two, [*two, message("continue inspecting the checkout")]]
        self.record = history(RECORD_BODY)
        self.replay = history(REPLAY_BODY)
        issued = [[listing], [nearby], [], []]
        self.exchanges = [exchange(calls, prior=items) for calls, items in zip(issued, self.record, strict=True)]
        collector = ToolResultEvidence()
        for index, (items, ex) in enumerate(zip(self.record, self.exchanges, strict=True)):
            ex["request"], ex["request_components"] = practical_request(request(items), WORKSPACE)
            collector.observe(request(items), ex, index, WORKSPACE)
        save_tape(self.tape, INSTANCE, self.exchanges, workflow_profile="native-tools-v3")
        self.seal = collector.save(self.tape, INSTANCE, WORKSPACE)["sidecar_sha256"]
        self.sealed = read_sealed_tool_results(self.tape, INSTANCE, WORKSPACE, expected_sha256=self.seal)
        self.assertEqual(set(self.sealed), {self.key, digest(nearby["call_id"])})
        self.old = [completed_action(listing, 0, command, RECORD_BODY),
                    completed_action(nearby, 1, "pwd", WORKSPACE + "\n")]
        self.new = [{**self.old[0], "output_sha256": sha(REPLAY_BODY)}, dict(self.old[1])]
        self.rows = []
        for index, items in enumerate(self.replay):
            ex = self.exchanges[index]
            row = {"type": "exchange", "index": index, "request_components": ex["request_components"],
                   "request_sha256": sha256(encode_request(ex["request"])).hexdigest()}
            if index:
                projected = sealed_directory_request(request(items), WORKSPACE, self.sealed, index)
                self.assertIsNotNone(projected)
                signature, components, details = projected
                self.assertEqual((signature, components), (ex["request"], ex["request_components"]))
                row["sealed_directory_observations"] = details
                self.update_observed(row, request(items))
            self.rows.append(row)

    @staticmethod
    def update_observed(row, body):
        signature, components = practical_request(body, WORKSPACE)
        row.update(observed_request_signature=signature, observed_request_components=components,
                   observed_request_sha256=sha256(encode_request(signature)).hexdigest())

    def verify(self, rows=None, sealed=None, old=None, new=None):
        return validate_directory_rows(self.rows if rows is None else rows, self.exchanges,
                                       self.sealed if sealed is None else sealed, WORKSPACE,
                                       self.old if old is None else old, self.new if new is None else new)

    def test_changes_repeated_in_subsequent_history_count_once(self):
        self.assertEqual(self.verify(), {
            "verified_listing_timestamp_actions": 1, "verified_listing_timestamp_fields": 2,
            "verified_listing_proc_link_actions": 0, "verified_listing_proc_link_fields": 0,
            "verified_directory_full_output_actions": 1, "verified_directory_model_visible_only_actions": 0})
        self.assertEqual(len(self.rows[1]["sealed_directory_observations"]), 1)
        self.assertEqual(self.rows[1]["sealed_directory_observations"][0]["changed_fields"], 2)

    def test_independent_mutations_of_other_request_fields_fail(self):
        for fault in ("controls", "settings", "permissions", "nearby_result", "cloned_input", "renamed_target"):
            with self.subTest(fault=fault):
                rows = deepcopy(self.rows)
                body = request(deepcopy(self.replay[-1]))
                inputs = body["input"]
                if fault == "controls":
                    body["tool_choice"] = "none"
                elif fault == "settings":
                    body["reasoning"] = {"effort": "low"}
                elif fault == "permissions":
                    inputs[0] = message(environment(WORKSPACE, entries=grant(WORKSPACE, "read")))
                elif fault == "nearby_result":
                    inputs[5]["output"] += "extra output\n"
                elif fault == "cloned_input":
                    inputs[5]["output"] = inputs[3]["output"]
                else:
                    inputs[3]["output"] = inputs[3]["output"].replace(" codex\n", " backup\n")
                self.update_observed(rows[-1], body)
                with self.assertRaises(ValueError):
                    self.verify(rows)

    def test_missing_occurrence_position_and_partial_witness_fail(self):
        for fault in ("omitted_observation", "wrong_position", "missing_visible_hash", "missing_span",
                      "wrong_original_span", "altered_minutes", "wrong_visible_hash", "wrong_item_shape",
                      "missing_full_digest", "unverified_coverage"):
            with self.subTest(fault=fault):
                rows = deepcopy(self.rows)
                witness = rows[2]["sealed_directory_observations"][0]
                if fault == "omitted_observation":
                    rows[2] = {"type": "exchange", "index": 2, "request_sha256": rows[2]["request_sha256"],
                               "request_components": rows[2]["request_components"]}
                elif fault == "wrong_position":
                    witness["input_index"] = 5
                elif fault == "missing_visible_hash":
                    del witness["original_visible_sha256"]
                elif fault == "missing_span":
                    witness["minute_spans"].pop()
                elif fault == "wrong_original_span":
                    witness["minute_spans"][0][0] += 1
                elif fault == "altered_minutes":
                    witness["observed_minutes"][0] = "00:00"
                elif fault == "wrong_item_shape":
                    witness["item_shape"]["call_id"] = "call_other"
                elif fault == "missing_full_digest":
                    del witness["current_raw_sha256"]
                elif fault == "unverified_coverage":
                    witness["model_visible_only"] = True
                else:
                    witness["current_visible_sha256"] = "c" * 64
                with self.assertRaises(ValueError):
                    self.verify(rows)

    def test_sidecar_identity_and_both_native_results_are_required(self):
        with self.assertRaises(ValueError):
            read_sealed_tool_results(self.tape, INSTANCE, WORKSPACE, expected_sha256="a" * 64)
        with self.assertRaises(ValueError):
            self.verify(sealed={})
        for change in ({"raw_sha256": "0" * 64}, {"request_sha256": "1" * 64}, {"model_index": 2}):
            with self.subTest(misbound_sidecar=list(change)), self.assertRaises(ValueError):
                self.verify(sealed={**self.sealed, self.key: replace(self.sealed[self.key], **change)})
        for phase in ("record", "replay"):
            for field, wrong in (("output_sha256", "d" * 64), ("command_sha256", "c" * 64),
                                 ("call_id_sha256", "b" * 64), ("exit_code", 1)):
                with self.subTest(phase=phase, field=field), self.assertRaises(ValueError):
                    old, new = deepcopy(self.old), deepcopy(self.new)
                    (old if phase == "record" else new)[0][field] = wrong
                    self.verify(old=old, new=new)


class DirectoryJournalDispatchTests(unittest.TestCase):
    def test_summary_cannot_claim_an_omitted_projected_exchange(self):
        rows = [{"type": "server_start", "sealed_directory_comparison": True},
                {"type": "exchange", "index": 0},
                {"type": "summary", "sealed_directory_projected_exchanges": 1}]
        with (patch("benchmark_directory_fidelity.read_jsonl", return_value=rows),
              patch("benchmark_directory_fidelity.recorded_tool_results") as sidecar,
              patch("benchmark_listing_fidelity.listing_receipt") as historical):
            with self.assertRaisesRegex(ValueError, "projection count"):
                directory_or_historical_receipt(INSTANCE, Path("absent/tape"), "a" * 64, [],
                                                Path("absent/replay.journal"), [], [], WORKSPACE)
            sidecar.assert_not_called()
            historical.assert_not_called()


if __name__ == "__main__":
    unittest.main()
