from pathlib import Path
import json
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_directory_result_fidelity import render_clipped
from benchmark_e2e_shell_capture import ShellCapture, call_sha, string_sha
from benchmark_e2e_shell_witness import NativeShellResult, PYTEST_INSTANCE, load_shell_witness
from benchmark_practical_match import practical_request
from test_benchmark_native_fidelity import exchange, shell_call


class PrivateShellCaptureTests(unittest.TestCase):
    def test_only_exact_sealed_first_receiving_result_is_retained(self):
        call = shell_call("ordinary", "ls -a")
        item = {"type": "function_call_output", "call_id": "ordinary",
                "output": "Process exited with code 2\nOutput:\na\n"}
        raw = {"input": [call, item]}
        first, second = exchange([call], prior=[]), exchange([], prior=raw["input"])
        second["request"], second["request_components"] = practical_request(raw, "/task")
        cap = ShellCapture("matplotlib__matplotlib-23987", [first, second], "/task", [call_sha(call)])
        result, = cap.observe(raw, second, 1)
        self.assertEqual(result["output"], item["output"])
        self.assertEqual(result["observed_item_sha256"], second["request"]["input"][1])
        self.assertNotIn("command", result)
        self.assertEqual(cap.observe({"input": [item]}, second, 1), [])
        self.assertEqual(cap.observe(raw, second, 2), [])
        changed = {**item, "output": "Process exited with code 2\nOutput:\nb\n"}
        current, = cap.observe({"input": [call, changed]}, second, 1)
        self.assertNotEqual(current["observed_item_sha256"], second["request"]["input"][1])
        self.assertEqual(cap.observe({"input": [call, {**changed, "output": "Authorization: secret"}]}, second, 1), [])

    def test_signed_clipped_witness_retains_separate_original_native_bytes(self):
        raw = "one printed listing row\n" * 520
        call = shell_call("bounded", "ls")
        item = {"type": "function_call_output", "call_id": "bounded",
                "output": "Process exited with code 2\nOutput:\n" + render_clipped(raw)}
        ex = [exchange([call], prior=[]), exchange([], prior=[call, item])]
        commands = [call_sha(call)]
        cap = ShellCapture(PYTEST_INSTANCE, ex, "/tmp/example-workspace", commands)
        data, = cap.observe({"input": [call, item]}, ex[1], 1)
        key = data["call_id_sha256"]
        native = {"command_sha256": commands[0], "output": raw, "output_sha256": string_sha(raw), "exit_code": 2}
        source = {"native": native, "recording_sha256": "a"*64, "observation": data, "summary": {
            "action": 3, "wire_matches_original": True, "native_matches_original": True, "original_verified": True}}
        original = [{**native, "actual_kind": "command_execution", "call_id_sha256": key, "model_index": 0}]

        def load():
            with patch("benchmark_e2e_shell_witness._bytes", return_value=json.dumps(source)):
                return load_shell_witness(3, instance=PYTEST_INSTANCE, tape_sha256="a"*64, exchanges=ex,
                                          workspace="/tmp/example-workspace", original=original)[key]

        result = load()
        self.assertIsInstance(result, NativeShellResult)
        self.assertEqual(result.full_output, raw)
        self.assertEqual(result.output, item["output"])
        # Alter only the clipped-out middle. Wire evidence still matches but the original
        # native completion uniquely identifies the complete bytes, so the pair is rejected.
        native["output"] = raw[:5500] + "x" + raw[5501:]
        native["output_sha256"] = string_sha(native["output"])
        with self.assertRaises(ValueError):
            load()
