"""Synthetic transcript/hook evidence for the prospective benchmark profile correction."""
from hashlib import sha256
import json
import unittest

from test_benchmark_pilot_tool import MARKER, WORKSPACE, exchange, tool
from benchmark_remediation_evidence import inspect_pilot
from restricted_hook import digest


def evidence(*, patch_args=None):
    commands = ["pwd", f"grep {MARKER} file", "apply_patch <<'PATCH'\n*** Begin Patch\n"
                f"*** Add File: {MARKER}\n+fixture\n*** End Patch\nPATCH", "ls"]
    hooks, turns = [], []
    for i, cmd in enumerate(commands):
        args = dict(cmd=cmd, workdir=WORKSPACE)
        if i == 2:
            args.update(patch_args or {})
        item = tool("exec_command", args, i)
        turns.append(exchange(i, [item]))
        call_key = digest(item["call_id"])
        base = dict(valid_json=True, tool_name="Bash", tool_use_id=call_key, tool_key=digest(["fixture", call_key]),
                    command_sha256=sha256(args["cmd"].encode()).hexdigest(), tool_response_present=False)
        guard = dict(decision="allow", reason="ok", violations=[], tool_overlap=False, phase_overlap=False)
        if i == 3:
            guard.update(decision="deny", reason="overlapping_tools", tool_overlap=True)
        hooks.append(dict(base, guard=guard, event="PreToolUse"))
        if i < 2:
            hooks.append(dict(base, event="PostToolUse", tool_response_present=True,
                              guard={**guard, "decision": "observe"}))
    return turns, hooks


class RemediationEvidenceTests(unittest.TestCase):
    def inspect(self, turns, hooks):
        result = inspect_pilot(turns, hooks, WORKSPACE)
        screened = json.dumps(result)
        self.assertNotIn(MARKER, screened)
        self.assertNotIn(WORKSPACE, screened)
        for h in hooks:
            if "tool_use_id" in h:
                self.assertNotIn(h["tool_use_id"], screened)
        return result

    def test_first_unclosed_ordinary_shell_patch_and_later_guard_overlap(self):
        result = self.inspect(*evidence())
        self.assertTrue(result["applicable"])
        self.assertEqual(result["cause"], "permitted_shell_patch_missing_completion")

    def test_initial_cd_must_stay_in_the_checkout(self):
        cmd = "apply_patch <<'PATCH'\n*** Begin Patch\n*** Add File: marker\n+text\n*** End Patch\nPATCH"
        for directory, expected in ((".", True), ("/outside", False)):
            with self.subTest(directory=directory):
                result = self.inspect(*evidence(patch_args={"cmd": f"cd {directory} && {cmd}"}))
                self.assertEqual(result["applicable"], expected)

    def test_provider_refusal_in_checked_stream_vetoes_even_a_separately_allowed_shell(self):
        turns, hooks = evidence()
        exchange = turns[0]
        refusal = {"type": "response.refusal.delta", "delta": MARKER}
        frame = "data: " + json.dumps(refusal) + "\n\n"
        exchange["frames"].insert(0, {"offset_ns": 0, "data": frame})
        exchange["response_sha256"] = sha256("".join(f["data"] for f in exchange["frames"]).encode()).hexdigest()
        self.assertEqual(self.inspect(turns, hooks), {"applicable": False, "cause": "provider_or_tape_validation_failed"})

    def test_other_shell_commands_and_escalation_cannot_support_correction(self):
        for change in ({"cmd": "printf 'apply_patch'"}, {"shell": "/" + MARKER},
                       {"sandbox_permissions": "require_escalated"}):
            with self.subTest(change=change):
                self.assertFalse(self.inspect(*evidence(patch_args=change))["applicable"])

    def test_incomplete_or_conflicting_identity_and_policy_evidence(self):
        for variant in ("earlier-denial", "ambiguous-approval", "unmatched-call", "duplicate-call",
                        "provider-denial", "no-later-overlap"):
            with self.subTest(variant=variant):
                turns, hooks = evidence()
                if variant == "earlier-denial":
                    hooks[0]["guard"].update(decision="deny", reason="unsupported_tool")
                elif variant == "ambiguous-approval":
                    hooks[-2]["guard"]["decision"] = MARKER
                elif variant == "unmatched-call":
                    hooks[-2]["tool_use_id"] = digest(MARKER)
                elif variant == "duplicate-call":
                    turns.append(turns[-2])
                elif variant == "provider-denial":
                    hooks[-2]["guard"].update(decision="deny", reason="provider_restriction")
                else:
                    hooks[-1]["guard"].update(decision="allow", reason="ok", tool_overlap=False)
                self.assertFalse(self.inspect(turns, hooks)["applicable"])


if __name__ == "__main__":
    unittest.main()
