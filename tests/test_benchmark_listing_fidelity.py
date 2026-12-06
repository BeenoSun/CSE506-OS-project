"""Check protected replay journal lineage against independently sampled native shell outputs."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_budget import encode_request
from benchmark_listing_fidelity import _load_witnesses, _validate_rows, listing_receipt
from benchmark_listing_match import Witness
from benchmark_practical_match import practical_request
from restricted_hook import digest


class ListingFidelityTests(unittest.TestCase):
    def setUp(self):
        raw = "directory 13:46\n"
        new = "directory 13:48\n"
        call_id = "test-shell-listing"
        self.key = digest(call_id)
        command = "ls -la"
        command_pin = patch("benchmark_listing_model.COMMAND_SHA256", sha256(command.encode()).hexdigest())
        command_pin.start()
        self.addCleanup(command_pin.stop)
        self.witnesses = {call_id: Witness(0, raw, ((10, 15),), command)}
        self.original = [{"call_id_sha256": self.key, "model_index": 0, "actual_kind": "command_execution",
                          "exit_code": 0, "command_sha256": sha256(command.encode()).hexdigest(),
                          "output_sha256": sha256(raw.encode()).hexdigest()}]
        self.repeated = [{**self.original[0], "output_sha256": sha256(new.encode()).hexdigest()}]
        def request(text):
            return {"model": "gpt-6.2-sol", "input": [
                {"type": "function_call", "name": "exec_command", "call_id": call_id, "arguments": '{"cmd":"ls -la"}'},
                {"type": "function_call_output", "call_id": call_id, "output": "Process exited with code 0\nOutput:\n" + text}]}
        expected, components = practical_request(request(raw), "/tmp/test")
        observed, observed_components = practical_request(request(new), "/tmp/test")
        self.exchanges = [None] + [{"request": expected, "request_components": components}] * 2
        self.row = {"index": 1, "request_components": components, "request_sha256": sha256(encode_request(expected)).hexdigest(),
                    "historical_listing_call_ids": [self.key], "historical_listing_observations": 1,
                    "observed_request_components": observed_components, "observed_request_signature": observed,
                    "observed_request_sha256": sha256(encode_request(observed)).hexdigest(),
                    "historical_listing_raw": [{"call_id_sha256": self.key, "input_index": 1,
                                                "observed_minutes": ["13:48"], "output_sha256": self.repeated[0]["output_sha256"],
                                                "changed_fields": 1}]}

    def test_one_action_repeated_across_model_requests_is_counted_once(self):
        self.assertEqual(_validate_rows([self.row, {**self.row, "index": 2}], self.exchanges, self.witnesses,
                                        self.original, self.repeated),
                         {"verified_listing_timestamp_actions": 1, "verified_listing_timestamp_fields": 1,
                          "verified_listing_proc_link_actions": 0, "verified_listing_proc_link_fields": 0})

    def test_two_witnesses_require_both_raw_and_structured_results(self):
        first_id, first = next(iter(self.witnesses.items()))
        second_id = "another-native-command"
        second_key = digest(second_id)
        source = "14:12 360 group 14:13\n"
        fresh = "14:36 363 group 14:37\n"
        second = SimpleNamespace(index=1, original=source, spans=((0, 5), (16, 21)),
                                 command=first.command, proc_link_span=(6, 9))
        witnesses = {**self.witnesses, second_id: second}
        old_action = {**self.original[0], "call_id_sha256": second_key, "model_index": 1,
                      "output_sha256": sha256(source.encode()).hexdigest()}
        new_action = {**old_action, "output_sha256": sha256(fresh.encode()).hexdigest()}
        original, repeated = self.original + [old_action], self.repeated + [new_action]
        def signature(second_output, first_output):
            inputs = []
            for call_id, output in ((first_id, first_output), (second_id, second_output)):
                inputs.extend([{"type": "function_call", "name": "exec_command", "call_id": call_id,
                                "arguments": '{"cmd":"ls -la"}'},
                               {"type": "function_call_output", "call_id": call_id,
                                "output": "Process exited with code 0\nOutput:\n" + output}])
            return practical_request({"model": "gpt-6.2-sol", "input": inputs}, "/tmp/test")
        old, expected = signature(source, first.original)
        new, observed = signature(fresh, first.original.replace("13:46", "13:48"))
        final = {**self.row, "index": 2, "request_components": expected,
                 "request_sha256": sha256(encode_request(old)).hexdigest(), "observed_request_signature": new,
                 "observed_request_components": observed, "observed_request_sha256": sha256(encode_request(new)).hexdigest(),
                 "historical_listing_call_ids": [self.key, second_key], "historical_listing_observations": 2,
                 "historical_listing_raw": self.row["historical_listing_raw"] + [
                     {"call_id_sha256": second_key, "input_index": 3, "changed_fields": 3, "observed_proc_link_count": 363,
                      "observed_minutes": ["14:36", "14:37"], "output_sha256": new_action["output_sha256"]}]}
        exchanges = self.exchanges[:2] + [{"request": old, "request_components": expected}]
        rows = [self.row, final]
        self.assertEqual(_validate_rows(rows, exchanges, witnesses, original, repeated),
                         {"verified_listing_timestamp_actions": 2, "verified_listing_timestamp_fields": 3,
                          "verified_listing_proc_link_actions": 1, "verified_listing_proc_link_fields": 1})
        for fault in ("first_missing_earlier", "second_missing", "swapped_outputs", "duplicate_position",
                      "missing_proc_links", "wrong_proc_links", "extra_proc_links", "wrong_second_minutes"):
            with self.subTest(fault=fault):
                records = deepcopy(rows)
                if fault == "first_missing_earlier":
                    records[0] = {"index": 1}
                elif fault == "second_missing":
                    records[1] = {**self.row, "index": 2}
                elif fault == "swapped_outputs":
                    outputs = records[1]["observed_request_components"]["tool_results"]
                    outputs[0]["output_sha256"], outputs[1]["output_sha256"] = outputs[1]["output_sha256"], outputs[0]["output_sha256"]
                elif fault == "duplicate_position":
                    records[1]["historical_listing_raw"][1]["input_index"] = 1
                elif fault == "missing_proc_links":
                    del records[1]["historical_listing_raw"][1]["observed_proc_link_count"]
                elif fault == "wrong_proc_links":
                    records[1]["historical_listing_raw"][1]["observed_proc_link_count"] = 362
                elif fault == "extra_proc_links":
                    records[1]["historical_listing_raw"][0]["observed_proc_link_count"] = 363
                else:
                    records[1]["historical_listing_raw"][1]["observed_minutes"].reverse()
                with self.assertRaises(ValueError):
                    _validate_rows(records, exchanges, witnesses, original, repeated)

    def test_cumulative_proof_must_preserve_exact_first_witness(self):
        with tempfile.TemporaryDirectory() as tmp:
            task = Path(tmp)
            tape = task / "record-relay" / "tape"
            def write(name, values):
                path = task / name
                if path.exists():
                    path.chmod(0o600)
                path.write_text(json.dumps({"observations": [
                    {"call_id_sha256": digest(key), "replay_output_sha256": value} for key, value in values]}))
                path.chmod(0o400)
            write("listing-proof.json", [("key1", "original")])
            write("listing-proof-2.json", [("key1", "original"), ("key2", "new")])
            with patch("benchmark_listing_fidelity.load_listing_proof",
                       side_effect=[{"key1": "witness"}, {"key1": "witness", "key2": "extra"}]):
                self.assertEqual(_load_witnesses(tape, "digest", []), {"key1": "witness", "key2": "extra"})
            write("listing-proof-2.json", [("key1", "different"), ("key2", "new")])
            with patch("benchmark_listing_fidelity.load_listing_proof",
                       side_effect=[{"key1": "witness"}, {"key1": "witness", "key2": "extra"}]), self.assertRaises(ValueError):
                _load_witnesses(tape, "digest", [])

    def test_rejects_inconsistent_derived_new_or_old_cli_raw_outputs(self):
        for stage in ("original", "repeated"):
            with self.subTest(stage=stage):
                old, new = deepcopy(self.original), deepcopy(self.repeated)
                (old if stage == "original" else new)[0]["output_sha256"] = "0" * 64
                with self.assertRaises(ValueError):
                    _validate_rows([self.row], self.exchanges, self.witnesses, old, new)

    def test_rejects_misbound_or_altered_request(self):
        for field in ("output_sha256", "input_index", "changed_fields", "observed_minutes", "observed_request_sha256", "status",
                      "unrelated_input", "altered_environment", "unknown_call_id"):
            with self.subTest(field=field):
                row = deepcopy(self.row)
                if field in ("output_sha256", "input_index", "changed_fields", "observed_minutes"):
                    row["historical_listing_raw"][0][field] = {
                        "output_sha256": "d" * 64, "input_index": 0, "changed_fields": 3, "observed_minutes": ["13:47"]}[field]
                elif field == "observed_request_sha256":
                    row[field] = "b" * 64
                elif field == "status":
                    row["observed_request_components"]["tool_results"][0]["status"] = "executed_failure"
                elif field == "unrelated_input":
                    row["observed_request_signature"]["input"][0] = "d" * 64
                elif field == "altered_environment":
                    row["observed_request_components"]["environment"] = [{"index": 0, "fields": {"timezone": "d" * 64}}]
                else:
                    row["historical_listing_call_ids"] = ["d" * 64]
                with self.assertRaises(ValueError):
                    _validate_rows([row], self.exchanges, self.witnesses, self.original, self.repeated)

    def test_exact_replay_does_not_require_a_private_listing_proof(self):
        with tempfile.TemporaryDirectory() as tmp:
            journal = Path(tmp) / "journal"
            journal.write_text('{"type":"exchange","index":0}\n')
            self.assertEqual(listing_receipt(Path(tmp) / "tape", "", [], journal, [], []),
                             {"verified_listing_timestamp_actions": 0, "verified_listing_timestamp_fields": 0,
                              "verified_listing_proc_link_actions": 0, "verified_listing_proc_link_fields": 0})


if __name__ == "__main__":
    unittest.main()
