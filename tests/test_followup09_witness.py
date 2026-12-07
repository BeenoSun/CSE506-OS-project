from pathlib import Path
import json
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from followup09 import witness
from followup09 import failure_receipt as failures
from test_benchmark_native_fidelity import exchange, shell_call


HEADER = "Wall time: 0.0124 seconds\nProcess exited with code 0\nOutput:\n"
CMD = "ls missing.proj; printf '%s\\n' ready"
ERROR = "ls: cannot access 'missing.proj': No such file or directory\n"
ORIGINAL = ERROR + "ready\n"
OBSERVED = "ready\n" + ERROR


class ExceptionalWitnessTests(unittest.TestCase):
    def test_scoped_recovery_requires_original_native_and_signed_components(self):
        call = shell_call("call_nine", CMD)
        sealed = {k: v for k, v in call.items() if k != "id"}
        shape = {"type": "function_call_output", "call_id": call["call_id"]}
        ex = [exchange([call], prior=[]), exchange([], prior=[call, dict(shape, output=HEADER + ORIGINAL)])]
        record = (0, witness._sha(CMD), witness._sha(ORIGINAL))
        with (patch.dict(witness.RECORDINGS, {"fixture": "a" * 64}),
              patch.dict(witness.TARGETS, {"fixture": record})):
            def recover(text, stamp="a" * 64):
                return witness.recovered_entry("fixture", stamp, 0, sealed, HEADER + text,
                                               ex, "/tmp/work/workspace", shape=shape)
            entry = recover(OBSERVED)
            self.assertEqual(entry.full_output, ORIGINAL)
            self.assertEqual(entry.output, HEADER + ORIGINAL)
            self.assertIsNone(recover(OBSERVED, "b" * 64))
            self.assertIsNone(recover(OBSERVED.replace("ready", "failed")))
            ex[1]["request_components"]["tool_results"][0]["output_sha256"] = "0" * 64
            self.assertIsNone(recover(OBSERVED))

    def test_rejects_denials_clips_and_unrelated_seconds(self):
        for raw in ["permission denied\n" + OBSERVED,
                    "Warning: truncated output (original token count: 1234)\nTotal output lines: 3\n\n" + OBSERVED]:
            self.assertIsNone(witness._recover_body(CMD, raw, witness._sha(raw)))
        original = "==== 2 passed in 1.27s ====\n"
        observed = original.replace("1.27s", "2.34s")
        self.assertEqual(witness._recover_body("python3 -m pytest tests", observed, witness._sha(original)), original)
        self.assertIsNone(witness._recover_body("cat log", observed, witness._sha(original)))
        self.assertIsNone(witness._recover_body("python3 -m pytest tests", observed, witness._sha(original.replace("2 passed", "3 passed"))))

    def test_first_rejection_emits_no_source_text_and_keeps_ambiguous_actions(self):
        call = shell_call("call_secret", "ls top_secret_filename; python3 some_private_file")
        command = json.loads(call["arguments"])["cmd"]
        old = {"command_sha256": witness._sha(command), "kind": "command_execution",
               "output_sha256": "a" * 64, "exit_code": 2}
        new = {**old, "output_sha256": "b" * 64}
        key = "d" * 64
        def compare(original):
            return failures.compare_result(key, {"output_sha256": "f" * 64}, {"output_sha256": "e" * 64},
                                           {key: (4, call)}, [original, [new]], {}, {}, "fixture")
        report = compare([old])
        self.assertIs(report["same_native_exit"], True)
        self.assertIs(report["same_native_output"], False)
        self.assertEqual(report["recorded_native"]["ordinal"], 1)
        self.assertNotIn("top_secret_filename", str(report))
        self.assertNotIn("some_private_file", str(report))
        self.assertEqual(compare([old, old])["recorded_native"], {"matched_actions": 2})
        self.assertNotIn("same_native_exit", compare([old, old]))
        self.assertEqual(failures.indices(["input[12]", "instructions", "input[3]", "input[12]"]), [3, 12])
