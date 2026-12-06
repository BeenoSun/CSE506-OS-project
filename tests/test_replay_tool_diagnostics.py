"""Only reviewed tool-field shapes and fingerprints may enter local-provider diagnostics."""
import hashlib
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from replay_tool_diagnostics import completed_tools, previous_results


def function_call(name, arguments):
    return {"type": "function_call", "id": "private-function-item-id", "call_id": "private-call-id",
            "name": name, "arguments": json.dumps(arguments)}


def completion(items):
    event = {"type": "response.completed", "response": {"output": items,
             "instructions": "private-system-instructions", "id": "private-response-id"}}
    return [(100, b"data: " + json.dumps(event).encode() + b"\n\n")]


class ToolDiagnosticsTests(unittest.TestCase):
    def assert_absent(self, diagnostics, *private):
        serialized = json.dumps(diagnostics)
        for value in (*private, "private-function-item-id", "private-call-id",
                      "private-system-instructions", "private-response-id"):
            self.assertNotIn(value, serialized)

    def test_public_exec_arguments_keep_only_their_shape_and_command_fingerprint(self):
        workspace = "/tmp/private-workspace-marker"
        cmd = "cat /tmp/private-source-file"
        tool = function_call("exec_command", {"cmd": cmd, "workdir": workspace, "shell": "/bin/bash",
                                             "sandbox_permissions": "use_default", "yield_time_ms": 75,
                                             "max_output_tokens": 100, "private_option_name": "private_option_value"})
        tool["namespace"] = "functions"
        rows, pending = completed_tools(completion([tool]), workspace)
        self.assertEqual(pending, ["private-call-id"])
        row, = rows
        self.assertEqual((row["namespace"], row["name"], row["argument_status"]),
                         ("functions", "exec_command", "object"))
        self.assertEqual(row["arguments"]["cmd"], "string")
        self.assertEqual(row["arguments"]["workdir"], "string")
        self.assertTrue(row["unknown_arguments"])
        self.assertEqual((row["workdir"], row["shell"], row["approval"]), ("matching", "bash", "use_default"))
        self.assertEqual(row["cmd_sha256"], hashlib.sha256(cmd.encode()).hexdigest())
        self.assert_absent(rows, cmd, workspace, "private_option_name", "private_option_value")

    def test_only_enumerated_categories_leave_the_parser(self):
        root = "/tmp/active-fixture"
        for workdir, shell, approval, labels in (
            ("/tmp/private-external-directory", "/tmp/private-shell", "private-approval", ("outside", "other", "other")),
            ("some-relative-dir", "/bin/sh", "require_escalated", ("relative", "sh", "require_escalated")),
            ({"private-path-key": 4}, ["private-shell-value"], True, ("invalid", "invalid", "invalid")),
        ):
            with self.subTest(labels=labels):
                item = function_call("exec_command", {"cmd": ["private-command"], "workdir": workdir,
                                                     "shell": shell, "sandbox_permissions": approval})
                rows, _ = completed_tools(completion([item]), root)
                row, = rows
                self.assertEqual((row["workdir"], row["shell"], row["approval"]), labels)
                self.assertNotIn("cmd_sha256", row)
                self.assert_absent(rows, "some-relative-dir", "private-external-directory", "private-approval",
                                   "private-shell", "private-path-key", "private-command")

    def test_unknown_names_arguments_and_nontool_outputs_stay_private(self):
        func = function_call("private-tool-name", {})
        func.update(namespace="private-namespace", arguments="private-malformed-json")
        patch = {"type":"custom_tool_call", "name":"apply_patch", "call_id":"private-patch-id",
                 "input":"private patch payload"}
        message = {"type": "message", "content": [{"type": "output_text", "text": "private answer text"}]}
        rows, pending = completed_tools(completion([func, patch, message]), "/tmp/ws")
        self.assertEqual(pending, ["private-call-id", "private-patch-id"])
        self.assertEqual([(row["namespace"], row["name"]) for row in rows],
                         [("other", "other"), ("absent", "apply_patch")])
        self.assertEqual(set(rows[0]), {"namespace", "name"})
        self.assert_absent(rows, "private-tool-name", "private-namespace", "private-malformed-json",
                           "private patch payload", "private answer text", "private-patch-id")

    def test_malformed_public_exec_arguments_are_classified_without_retaining_them(self):
        tool = function_call("functions.exec_command", {})
        tool["arguments"] = "private-argument-parse-error"
        rows, _ = completed_tools(completion([tool]), "/tmp/ws")
        row, = rows
        self.assertEqual((row["namespace"], row["argument_status"]), ("functions", "invalid"))
        self.assertEqual(row["arguments"], {})
        self.assertEqual((row["workdir"], row["shell"], row["approval"]), ("default", "default", "default"))
        self.assertNotIn("cmd_sha256", row)
        self.assert_absent(rows, "private-argument-parse-error")

    def test_prior_outputs_are_joined_to_call_ids_and_only_outcome_classes_are_serialized(self):
        previous = ["id-ok", "id-cwd", "id-running", "id-unrelated"]
        outputs = [
            ("id-running", "Process running with session ID 120"),
            ("id-cwd", 'exec_command failed: CreateProcess { message: "failed to spawn process: No such file or directory (os error 2)" }'),
            ("id-ok", "Wall time: 0.1 seconds\nProcess exited with code 0\nOutput:\nprivate result including failed to spawn process"),
            ("private-extra-id", "private-extra-output"),
        ]
        items = [{"type": "function_call_output", "call_id": key, "output": text} for key, text in outputs]
        items.append({"type": "message", "role": "user", "content": "private prompt"})
        result = previous_results({"input": items}, previous)
        self.assertEqual(result, ["command_succeeded", "cwd_missing", "outstanding", "no_result"])
        self.assert_absent(result, "private", "120", "id-ok", "id-running", "No such file")

    def test_failure_categories_ignore_private_stdout_and_keep_fixed_labels(self):
        cases = [
            ("exec_command failed: operation not permitted: private-file", "permissions"),
            ("exec_command failed: user rejected approval: private reason", "approval"),
            ("invalid arguments: missing field private_arg", "invalid_arguments"),
            ("Process exited with code 2\nOutput:\nprivate failure", "command_failed"),
            ("Output:\npermission denied in private source fixture", "other"),
            ({"private": "unusual structured output"}, "other"),
        ]
        for output, expected in cases:
            with self.subTest(expected=expected):
                request = {"input": [{"type": "function_call_output", "call_id": "private-id", "output": output}]}
                rows = previous_results(request, ["private-id"])
                self.assertEqual(rows, [expected])
                self.assert_absent(rows, "private")


if __name__ == "__main__":
    unittest.main()
