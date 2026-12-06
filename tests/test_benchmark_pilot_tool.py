"""Exercise the screened pilot diagnostic on synthetic private model/hook records."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from inspect_benchmark_pilot_tool import classify_tool, correlated_tool
from replay_tape import make_exchange, request_signature
from restricted_hook import digest


WORKSPACE = "/tmp/private-fixture-workspace"
MARKER = "private-pilot-fixture-marker"


def tool(name, args, position=1):
    return {"type": "function_call", "id": f"fc_{position}", "call_id": f"call_{MARKER}_{position}",
            "name": name, "arguments": json.dumps(args)}


def exchange(position, items):
    response = {"id": f"resp_{position}", "model": "gpt-6.2-sol", "status": "completed", "output": items}
    event = {"type": "response.completed", "response": response}
    body = {"model": "gpt-6.2-sol", "input": f"turn {position}", "stream": True}
    frame = b"data: " + json.dumps(event).encode() + b"\n\n"
    return make_exchange(request_signature(body, public_api=True), [(10, frame)], private_controls=True)


class PilotToolDiagnosticTests(unittest.TestCase):
    def safe(self, value):
        output = json.dumps(value)
        self.assertNotIn(MARKER, output)
        self.assertNotIn(WORKSPACE, output)

    def test_command_representation_distinguishes_shell_patch_from_an_ordinary_command(self):
        shell = classify_tool(tool("exec_command", {"cmd": f"printf {MARKER}", "workdir": WORKSPACE}), WORKSPACE)
        patch = classify_tool(tool("exec_command", {"cmd": "apply_patch <<'PATCH'\n*** Begin Patch\n"
                                   f"*** Add File: {MARKER}\n+hello\n*** End Patch\nPATCH",
                                   "workdir": WORKSPACE}), WORKSPACE)
        self.assertEqual(patch["family"], shell["family"])
        self.assertEqual((patch["command_shape"], shell["command_shape"]),
                         ("patch_helper_at_start", "other_shell_command"))
        for command, expected in [(f"cd {WORKSPACE} && /bin/apply_patch < {MARKER}", "patch_helper_after_cd"),
                                  (f"printf 'apply_patch {MARKER}'", "other_shell_command")]:
            detail = classify_tool(tool("functions.exec_command", {"cmd": command}), WORKSPACE)
            self.assertEqual((detail["namespace"], detail["command_shape"]), ("functions", expected))
            self.safe(detail)
        self.safe(shell)
        self.safe(patch)

    def test_no_unknown_names_shell_paths_or_session_payloads_disclosed(self):
        unknown = tool(MARKER, {"cmd": "echo " + MARKER, "workdir": "/tmp/" + MARKER, "shell": MARKER,
                                "sandbox_permissions": MARKER}, 3)
        unknown["namespace"] = MARKER
        session = tool("write_stdin", {"session_id": 918273641, "chars": MARKER}, 4)
        malformed = dict(unknown, name="exec_command", arguments="{" + MARKER)
        for item in (unknown, session, malformed):
            with self.subTest():
                result = classify_tool(item, WORKSPACE)
                self.safe(result)
                self.assertNotIn("918273641", json.dumps(result))
        self.assertEqual(classify_tool(malformed, WORKSPACE)["arguments"], "invalid")
        args = {"cmd": "echo " + MARKER, "tty": True, "yield_time_ms": 918273641,
                "workdir": "/" + MARKER, "shell": "/" + MARKER, "sandbox_permissions": MARKER, MARKER: MARKER}
        detail = classify_tool(tool("exec_command", args), WORKSPACE)
        self.assertTrue(detail["unknown_arguments"])
        self.assertEqual((detail["tty"], detail["yield_time"], detail["cwd"], detail["approval"], detail["shell"]),
                         ("requested", "positive", "outside", "other", "other"))
        self.safe(detail)
        self.assertNotIn("918273641", json.dumps(detail))

    def test_seventh_pre_hook_correlates_by_identity_and_reports_absence_of_a_post_hook(self):
        items = [tool("exec_command", {"cmd": "echo " + MARKER}, i) for i in range(6)]
        seventh = tool("write_stdin", {"session_id": 918273641, "chars": MARKER}, 7)
        # An additional recorded decision has no native PreToolUse hook.
        # Its position must not change the matched tool identity.
        extra = tool("update_plan", {"plan": MARKER}, 8)
        exchanges = [exchange(1, [extra] + items), exchange(2, [seventh])]
        hooks = [{"event": "Stop"}]
        for item in items + [seventh]:
            hooks.append({"event": "PreToolUse", "guard": {"decision": "allow"},
                          "tool_use_id": digest(item["call_id"])})
            if item != seventh:
                hooks.append({"event": "PostToolUse", "tool_use_id": digest(item["call_id"])})
        found = correlated_tool(exchanges, hooks, WORKSPACE)
        self.assertEqual(found["status"], "classified")
        self.assertEqual(found["tool"]["family"], "write_stdin")
        self.assertEqual((found["pre_hook"], found["post_hook"], found["native_failure_detail"]),
                         ("allow", "absent", "unavailable"))
        self.safe(found)
        self.assertNotIn(digest(seventh["call_id"]), json.dumps(found))
        post = {"event": "PostToolUse", "tool_use_id": digest(seventh["call_id"])}
        self.assertEqual(correlated_tool(exchanges, hooks + [post], WORKSPACE)["post_hook"], "present")
        self.assertEqual(correlated_tool(exchanges, hooks + [post, post], WORKSPACE)["post_hook"], "duplicate")
        self.assertEqual(correlated_tool(exchanges, hooks[:-1], WORKSPACE), {"status": "missing_seventh_decision"})
        for key in (digest("different-" + MARKER), seventh["call_id"]):
            changed = hooks[:-1] + [dict(hooks[-1], tool_use_id=key)]
            self.assertEqual(correlated_tool(exchanges, changed, WORKSPACE), {"status": "unmatched_hook"})
        self.assertEqual(correlated_tool(exchanges + [exchange(3, [seventh])], hooks, WORKSPACE),
                         {"status": "unmatched_hook"})


if __name__ == "__main__":
    unittest.main()
