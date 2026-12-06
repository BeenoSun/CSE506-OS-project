"""Schema, privacy, and native CLI/hook ordering checks for the v3 action projection."""
from hashlib import sha256
import json
from pathlib import Path
import shlex
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_native_actions import action_row, changes_digest, execution_spans, validate_actions


WORK = Path("/private/work")
SCRIPT = "printf '%s\\n' \"$HOME\"\ncat 'space name.txt'"
COMMAND = shlex.join(["/bin/bash", "-c", SCRIPT])
DIGEST = sha256(SCRIPT.encode()).hexdigest()
MS = 1_000_000


def item(event, idx, kind, at, **fields):
    return action_row({"type": "item." + event,
                       "item": {"id": "item_" + str(idx), "type": kind,
                                "status": "in_progress" if event == "started" else "completed", **fields}},
                      WORK, at * MS)


def command(at=40, end=50, idx=1):
    return [item("started", idx, "command_execution", at),
            item("completed", idx, "command_execution", end, command=COMMAND, exit_code=2,
                 status="failed", aggregated_output="a private error message")]


def patch(at=40, end=50, idx=1):
    return [item("started", idx, "file_change", at),
            item("completed", idx, "file_change", end,
                 changes=[{"kind": "update", "path": str(WORK / "code.py")}])]


def hook(event, at, **fields):
    return {"event": event, "entry_ns": at * MS,
            "guard": {"decision": "allow" if event == "PreToolUse" else "observe", "violations": []},
            **fields}


def model(at, end):
    return [hook("PreModelRequest", at, request_key="request"), hook("PostModelRequest", end,
                 request_key="request", status="completed", error_present=False)]


def hooks(*tools):
    return [*model(10, 20), *tools, *model(65, 80), hook("Stop", 90)]


def intent(event, at, name="Bash"):
    return hook(event, at, tool_use_id="a" * 64, tool_name=name, command_sha256=DIGEST,
                tool_response_present=(event == "PostToolUse"))


class NativeActionTests(unittest.TestCase):
    def test_failed_shell_hashes_original_argv_and_actual_output(self):
        rows = command()
        action, = validate_actions(rows, hooks(intent("PreToolUse", 30), intent("PostToolUse", 55)), 1, 100 * MS)
        self.assertEqual(action, {"kind": "command_execution", "status": "failed", "command_sha256": DIGEST,
                                  "exit_code": 2, "output_sha256": sha256(b"a private error message").hexdigest(),
                                  "decision_sha256": DIGEST})
        self.assertNotIn("private", json.dumps(rows))

    def test_cli_only_patch_and_intercepted_hook(self):
        rows = patch()
        action, = validate_actions(rows, hooks(), 1, 100 * MS)
        self.assertNotIn("decision_sha256", action)
        self.assertEqual(action["changes_sha256"], changes_digest([("code.py", "update")]))
        action, = validate_actions(rows, hooks(intent("PreToolUse", 30)), 1, 100 * MS)
        self.assertEqual(action["decision_sha256"], DIGEST)
        self.assertNotIn("code.py", json.dumps(rows))

    def test_paths_and_item_ids_cannot_publish_uncontrolled_data(self):
        for path in ("/etc/passwd", str(WORK / "../other"), "../outside", ".", ""):
            with self.subTest(path=path), self.assertRaises(ValueError):
                item("completed", 1, "file_change", 10, changes=[{"kind": "update", "path": path}])
        for kind in ("private-output", "mcp_tool_call", "collab_tool_call", "web_search", "todo_list"):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                item("started", 1, kind, 10)
        with self.assertRaises(ValueError):
            action_row({"type": "item.started", "item": {"id": "private string", "type": "file_change",
                       "status": "in_progress"}}, WORK, 1)
        with self.assertRaises(ValueError):
            item("completed", 0, "command_execution", 10, status="declined", command=COMMAND)
        with self.assertRaises(ValueError):
            changes_digest([("code.py", "add"), ("code.py", "add")])
        self.assertEqual(changes_digest([("α", "delete"), ("a", "update")]),
                         sha256(b'[["a","update"],["\\u03b1","delete"]]').hexdigest())

    def test_completed_native_hook_can_bound_delayed_cli_delivery(self):
        observed = command(end=70)
        self.assertEqual(len(execution_spans(observed, hooks(intent("PreToolUse", 30),
                         intent("PostToolUse", 52)), 1, 100 * MS)), 1)
        with self.assertRaises(ValueError):
            execution_spans(observed, hooks(intent("PreToolUse", 30)), 1, 100 * MS)

    def test_reject_overlap_false_model_completions_and_unmatched_tools(self):
        a, b = command(), patch(at=45, end=60, idx=2)
        for rows in ([a[0], b[0], a[1], b[1]], [a[1]], [a[0]], a + a):
            with self.assertRaises(ValueError):
                validate_actions(rows, hooks(), 1, 100 * MS)
        invalid = hooks()
        invalid[1]["request_key"] = "wrong"
        with self.assertRaises(ValueError):
            validate_actions(a, invalid, 1, 100 * MS)
        with self.assertRaises(ValueError):
            validate_actions(a, hooks(intent("PostToolUse", 55)), 1, 100 * MS)
        denial = intent("PreToolUse", 30)
        denial["guard"]["decision"] = "deny"
        with self.assertRaises(ValueError):
            validate_actions(a, hooks(denial), 1, 100 * MS)

    def test_reject_duplicate_start_missing_turn_and_reused_ids(self):
        rows = command()
        with self.assertRaises(ValueError):
            validate_actions(rows, hooks()[:-1], 1, 100 * MS)
        with self.assertRaises(ValueError):
            validate_actions(rows + patch(at=52, end=56, idx=1), hooks(), 1, 100 * MS)


if __name__ == "__main__":
    unittest.main()
