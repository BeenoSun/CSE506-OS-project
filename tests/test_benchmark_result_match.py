"""Verify signature-only deltas and the evidence boundary for native tool returns."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_result_match import canonical_tool_output, tool_result_evidence
from restricted_hook import digest


def shell(command="python -m pytest -q"):
    return {"type": "function_call", "call_id": "call.one", "name": "functions.exec_command",
            "arguments": json.dumps({"cmd": command})}


def result(output, *, custom=False):
    return {"type": "custom_tool_call_output" if custom else "function_call_output", "call_id": "call.one",
            "output": output, "id": "result-origin", "extra": ["keep", "ordered"]}


def wrapper(output, code=0):
    return f"Chunk ID: 01adf\nWall time: 1.23 seconds\nProcess exited with code {code}\nOutput:\n" + output


class BenchmarkMatchTests(unittest.TestCase):
    def test_anchored_pytest_footer_and_native_status_preserve_outcomes_and_call(self):
        for command in ("pytest -q tests/test_one.py", "py.test tests/test_two.py",
                        "cd '/workspace/dir with space' && FOO=1 /opt/venv/bin/python3.11 -m pytest -k 'a or b'"):
            for footer in ("12 passed in 0.16s", "===== 3 failed, 1 skipped, 1 warning in 0.16s =====",
                           "no tests ran in 0.16s"):
                with self.subTest(command=command, footer=footer):
                    call = shell(command)
                    item = result(wrapper("file.py:8: error in 0.16s\n" + footer + "\n", code=1))
                    original = deepcopy(item)
                    normalized = canonical_tool_output(item, call, None)
                    self.assertEqual(item, original)
                    self.assertEqual(normalized, {**item, "output": "Process exited with code 1\nOutput:\n"
                                     + "file.py:8: error in 0.16s\n" + footer.replace("0.16s", "<elapsed>s") + "\n"})
                    self.assertEqual(canonical_tool_output(normalized, call, None), normalized)
                    proof = tool_result_evidence(normalized, call)
                    self.assertEqual(proof, {"call_id_sha256": digest("call.one"),
                                             "output_sha256": digest(normalized["output"]), "status": "executed_failure"})

    def test_pytest_duration_does_not_hide_stdout_or_later_process_output(self):
        footer = "2 passed in 4.56s\n"
        for cmd in ("cat report.txt", "echo pytest", "pytest | tail -n 1", "pytest; cat saved",
                    "pytest && echo '2 passed in 4.56s'", "echo '&&' pytest", "pytest\ncat report",
                    "pytest $(cat file)", "./pytest", "sh -c 'pytest'"):
            with self.subTest(command=cmd):
                item = result(footer)
                self.assertIs(canonical_tool_output(item, shell(cmd), None), item)
        for data in (footer + "stderr\n", footer + "\n", "label " + footer, "=== " + footer,
                     footer.replace("passed", "changed"), "assert '2 passed in 4.56s'\n"):
            with self.subTest(data=data):
                item = result(data)
                self.assertIs(canonical_tool_output(item, shell(), None), item)

    def test_opaque_parts_unknown_calls_and_context_are_unchanged(self):
        item = result([{"type": "input_text", "text": wrapper("1 passed in 10.2s\n"), "scope": "private"}])
        out = canonical_tool_output(item, shell(), None)
        self.assertEqual(out["output"], [{"type": "input_text",
                                         "text": "Process exited with code 0\nOutput:\n1 passed in <elapsed>s\n",
                                         "scope": "private"}])
        for output, call in [(item, None), (item, dict(shell(), call_id="other")), (item, dict(shell(), name="other")),
                             (item, dict(shell(), namespace="plugin")), (dict(item, type="message"), shell()),
                             (dict(item, output=item["output"] * 2), shell())]:
            self.assertIs(canonical_tool_output(output, call, None), output)
        self.assertIsNone(tool_result_evidence(item, dict(shell(), call_id="other")))
        self.assertIsNone(tool_result_evidence(dict(item, type="message"), shell()))
        self.assertEqual(tool_result_evidence(item, dict(shell(), name="other"))["status"], "unknown")

    def test_native_patch_canonicalizes_only_time_on_closed_json_schema(self):
        call = {"type": "custom_tool_call", "name": "apply_patch", "call_id": "call.one", "input": "patch A"}
        patch = {"output": "A file.py\n", "metadata": {"exit_code": 0, "duration_seconds": 0.04}}
        first = result(json.dumps(patch), custom=True)
        expected = canonical_tool_output(first, call, None)
        patch["metadata"]["duration_seconds"] = 2.7
        self.assertEqual(expected, canonical_tool_output(result(json.dumps(patch), custom=True), call, None))
        self.assertEqual(tool_result_evidence(expected, call)["status"], "executed_success")
        for change in ({"output": "M file.py\n"}, {"metadata": {"exit_code": 1, "duration_seconds": 2.7}}):
            other = result(json.dumps(dict(patch, **change)), custom=True)
            self.assertNotEqual(expected, canonical_tool_output(other, call, None))
        for text in (json.dumps(dict(patch, other=1)), json.dumps(dict(patch, metadata={"duration_seconds": 0})),
                     '{"output":"a","output":"b","metadata":{"exit_code":0,"duration_seconds":1}}'):
            item = result(text, custom=True)
            self.assertIs(canonical_tool_output(item, call, None), item)
            self.assertEqual(tool_result_evidence(item, call)["status"], "unknown")

    def test_native_preexecution_evidence_matches_command_and_cannot_be_spoofed_inside_stdout(self):
        call = shell("printf example")
        reason = ("Command blocked by PreToolUse hook: Restricted experiment: guard_failure. "
                  "Use one foreground local tool at a time.. Command: printf example")
        missing = 'exec_command failed: CreateProcess { message: "No such file or directory (os error 2)" }'
        invalid = "failed to parse function arguments: missing field `cmd` at line 1 column 2"
        self.assertEqual(tool_result_evidence(result(reason), call)["status"], "pre_execution_denied")
        self.assertEqual(tool_result_evidence(result(reason), shell("other"))["status"], "unknown")
        self.assertEqual(tool_result_evidence(result(invalid), dict(call, arguments="{}"))["status"], "invalid_arguments")
        self.assertEqual(tool_result_evidence(result(invalid), call)["status"], "unknown")
        self.assertEqual(tool_result_evidence(result(missing), call)["status"], "missing_executable")
        for output in (missing, invalid, reason, "/bin/sh: unknown: command not found", "permission denied"):
            for code, status in ((0, "executed_success"), (127, "executed_failure")):
                self.assertEqual(tool_result_evidence(result(wrapper(output, code)), call)["status"], status)
        for output in ("operation not permitted", "Process running with session ID 123\nOutput:\n" + reason,
                       "header\n" + missing):
            self.assertEqual(tool_result_evidence(result(output), call)["status"], "unknown")
