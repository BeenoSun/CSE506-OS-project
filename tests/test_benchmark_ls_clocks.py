"""Exercise clock projection and native/hook identity binding without live workloads."""
import hashlib
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_ls_clocks import shell_clocks
from benchmark_native_actions import action_row


SECOND = 1_000_000_000
OFFSET = 1_800_000_000 * SECOND


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


def hook(event, second, **fields):
    at = second * SECOND
    return {"event": event, "type": "codex_hook", "schema_version": 1, "valid_json": True,
            "synthetic": False, "entry_ns": at, "write_ns": at + 100, "request_key": sha("request"),
            "guard": {"decision": "allow" if event == "PreToolUse" else "observe", "violations": []}, **fields}


class ShellClockTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.native = []
        self.hooks = []
        for number, second in enumerate((12, 360)):
            command = f"echo private-fixture-command-{number}"
            identity = {"tool_name": "Bash", "tool_use_id": sha(f"call-{number}"),
                        "tool_key": sha(f"tool-{number}"), "command_sha256": sha(command)}
            self.hooks.extend([hook("PreModelRequest", second - 4),
                               hook("PostModelRequest", second - 3, status="completed", error_present=False),
                               hook("PreToolUse", second - 2, **identity),
                               hook("PostToolUse", second + 2, **identity, tool_response_present=True)])
            item = {"id": f"item_{number}", "type": "command_execution", "status": "in_progress"}
            self.native.append(action_row({"type": "item.started", "item": item}, self.directory, second * SECOND))
            item.update(command=shlex.join(["/bin/bash", "-c", command]), exit_code=number,
                        status="failed" if number else "completed", aggregated_output=f"private-fixture-output-{number}")
            self.native.append(action_row({"type": "item.completed", "item": item}, self.directory, (second + 1) * SECOND))
        self.hooks.append(hook("Stop", 365))

    def write_logs(self):
        for filename, rows, timestamp in (("native-tools.jsonl", self.native, "ts_ns"),
                                          ("hooks.jsonl", self.hooks, "write_ns")):
            path = self.directory / filename
            path.write_text("".join(json.dumps(row) + "\n" for row in rows))
            path.chmod(0o600)
            when = OFFSET + rows[-1][timestamp]
            os.utime(path, ns=(when, when))

    def test_wall_minutes_and_ordinal_survive_command_filter(self):
        self.write_logs()
        receipts = shell_clocks(self.directory)
        self.assertEqual(receipts["clock_offsets_ns"], {"native": OFFSET, "hooks": OFFSET})
        first, second = receipts["actions"]
        self.assertEqual([first["index"], second["index"]], [0, 1])
        for index, action in enumerate((first, second)):
            minute = OFFSET // (60 * SECOND) + 6 * index
            self.assertEqual((action["start_minute"], action["end_minute"]), (minute, minute))
            self.assertEqual(action["minute_candidates"], list(range(minute - 2, minute + 3)))
            self.assertEqual(action["kind"], "command_execution")
            self.assertTrue(action["corroborated"])
            self.assertEqual(action["status"], "failed" if index else "completed")
            self.assertEqual(action["exit_code"], index)
            self.assertEqual(action["command_sha256"], sha(f"echo private-fixture-command-{index}"))
            self.assertEqual(action["output_sha256"], sha(f"private-fixture-output-{index}"))
            self.assertEqual(action["call_id_sha256"], sha(f"call-{index}"))
        self.assertEqual(shell_clocks(self.directory, second["command_sha256"])["actions"], [second])
        self.assertEqual(shell_clocks(self.directory, sha("absent"))["actions"], [])
        self.assertNotIn("private-fixture", json.dumps(receipts))
        self.assertNotIn(str(self.directory), json.dumps(receipts))

    def test_repeated_command_keeps_its_distinct_native_hook_pairs(self):
        repeated = self.native[1]["command_sha256"]
        self.native[3]["command_sha256"] = repeated
        for hook_row in self.hooks[6:8]:
            hook_row["command_sha256"] = repeated
        self.write_logs()
        observed = shell_clocks(self.directory, repeated)["actions"]
        self.assertEqual([a.get("call_id_sha256") for a in observed], [sha("call-0"), sha("call-1")])

    def test_mismatching_tool_key_or_guard_cannot_corroborate_native_output(self):
        self.hooks[3]["tool_key"] = sha("different tool identity")
        self.hooks[6]["guard"]["violations"].append("synthetic violation")
        self.write_logs()
        actions = shell_clocks(self.directory)["actions"]
        self.assertEqual(len(actions), 2)
        for action in actions:
            self.assertFalse(action["corroborated"])
            self.assertNotIn("call_id_sha256", action)


if __name__ == "__main__":
    unittest.main()
