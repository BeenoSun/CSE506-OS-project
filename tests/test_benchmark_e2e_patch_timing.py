from copy import deepcopy
from types import SimpleNamespace
import unittest

from benchmark_e2e_patch_timing import parse_patch_display, project_patch_displays, restore_patch_display
from benchmark_practical_match import practical_request
from restricted_hook import digest


WORK = "/work/pristine"
CALL = {"type": "custom_tool_call", "name": "apply_patch", "call_id": "patch1",
        "input": "*** Begin Patch\n*** Add File: new f\n+ok\n*** Update File: a.py\n@@\n-old\n+new\n"
                 "*** Update File: b.py\n@@\n-old\n+new\n*** Delete File: d\n*** End Patch"}
LINES = ["A new f", "M a.py", "M b.py", "D d"]


def value(seconds="0", lines=LINES, *, ending="\n", array=False):
    text = "Exit code: 0\nWall time: " + seconds + " seconds\nOutput:\nSuccess. Updated the following files:\n"
    text += "\n".join(lines) + ending
    return [{"type": "input_text", "text": text}] if array else text


def body(patch, *, preceding="user prompt", call=CALL):
    return {"model": "frozen", "input": [{"role": "user", "content": preceding}, dict(call),
                                          {"type": "custom_tool_call_output", "call_id": call["call_id"], "output": patch}]}


def seal(request):
    signature, parts = practical_request(request, WORK)
    return {"request": signature, "request_components": parts}


def entries(old, exchange):
    return {digest(CALL["call_id"]): SimpleNamespace(call=CALL, raw_sha256=digest(old), output=old,
            model_index=0, exchange_index=1, request_sha256=exchange["request"]["sha256"])}


class NativePatchTimingTests(unittest.TestCase):
    def test_concrete_signed_duration_and_operation_order(self):
        for array in (False, True):
            for ending in ("", "\n"):
                old = value("0", ending=ending, array=array)
                new = value("12.4", [LINES[i] for i in (0, 2, 1, 3)], ending=ending, array=array)
                expected = seal(body(old))
                stats = {}
                current = body(new)
                projected, details = project_patch_displays(current, WORK, entries(old, expected), expected, 1,
                                                           diagnostic=stats)
                self.assertEqual(projected, body(old))
                self.assertEqual(seal(projected), expected)
                self.assertEqual(current["input"][-1]["output"], new)
                self.assertEqual(stats["proved_durations"], 1)
                self.assertEqual(stats["proved_orders"], 1)
                self.assertEqual(details, [{"input_index": 2, "item_shape": {"type": "custom_tool_call_output",
                    "call_id": CALL["call_id"]}, "observed_seconds": "12.4", "observed_order": [0, 2, 1, 3]}])
                detail = details[0]
                rebuilt = restore_patch_display(CALL, old, WORK, detail["observed_seconds"], detail["observed_order"])
                self.assertEqual(rebuilt, new)
                self.assertEqual(parse_patch_display(CALL, old, WORK).effects["change_count"], 4)

    def test_unrelated_difference_survives_partial_projection(self):
        old = value()
        stored = seal(body(old))
        now = body(value("0.1"), preceding="another user prompt")
        partial, _ = project_patch_displays(now, WORK, entries(old, stored), stored, 1)
        self.assertEqual(partial["input"][0], now["input"][0])
        self.assertNotEqual(seal(partial), stored)
        # Applying the independent prior correction restores full signature and all result components.
        partial["input"][0] = body(old)["input"][0]
        self.assertEqual(seal(partial), stored)

    def test_composition_with_verified_historical_listing(self):
        import json
        from benchmark_listing_match import Witness, historical_request, listing_spans
        from test_benchmark_listing_match import BEFORE, AFTER, NATIVE, listing

        a, b = listing(BEFORE), listing(AFTER)
        key, command = "listing", "ls -la .. && ls -la ."
        shell = {"type": "function_call", "name": "exec_command", "call_id": key, "arguments": json.dumps({"cmd": command})}
        witness = {key: Witness(0, a, tuple(listing_spans(a, b)), command)}
        old = body(value())
        new = body(value("0.1"))
        for request, shown in ((old, a), (new, b)):
            request["input"][:0] = [shell, {"type": "function_call_output", "call_id": key, "output": NATIVE + shown}]
        expected = seal(old)
        partial, patches = project_patch_displays(new, WORK, entries(value(), expected), expected, 1)
        self.assertEqual([d["input_index"] for d in patches], [4])
        self.assertNotEqual(seal(partial), expected)
        self.assertNotEqual(historical_request(new, WORK, witness, 1)[:2],
                            (expected["request"], expected["request_components"]))
        sig, components, listings = historical_request(partial, WORK, witness, 1)
        self.assertEqual((sig, components), (expected["request"], expected["request_components"]))
        self.assertEqual([d["input_index"] for d in listings], [1])

    def test_missing_or_wrong_historical_value_is_never_guessed(self):
        old, new = value("0.1"), value("0.2")
        expected = seal(body(old))
        stats = {}
        self.assertIsNone(project_patch_displays(body(new), WORK, {}, expected, 1, diagnostic=stats))
        self.assertEqual(stats.get("missing_originals"), 1)
        self.assertIsNone(project_patch_displays(body(new), WORK, entries(value("0.3"), expected), expected, 1))
        key = digest(CALL["call_id"])
        for field, changed in (("raw_sha256", "0"*64), ("request_sha256", "0"*64), ("exchange_index", 2),
                               ("model_index", 1), ("call", {**CALL, "input": CALL["input"].replace("+ok", "+edit")})):
            refs = entries(old, expected)
            setattr(refs[key], field, changed)
            with self.assertRaises(ValueError):
                project_patch_displays(body(new), WORK, refs, expected, 1)
        altered = deepcopy(expected)
        altered["request"]["input"][-1] = "0"*64
        self.assertIsNone(project_patch_displays(body(new), WORK, entries(old, altered), altered, 1))

    def test_patch_grammar_and_entire_result_are_strict(self):
        old = value()
        expected = seal(body(old))
        corrupt = [value("0.1").replace("Exit code: 0", "Exit code: 1"), value("0.1") + "extra bytes",
                   value("0.1").replace("Output:", "Final output:"), value("0.1", ending=""), value("0.1", array=True),
                   value("0.1", ["A new f", "M b.py", "M b.py", "D d"]), value("0.1", ["A new f", "M ../a.py", "M b.py", "D d"]),
                   value("0.1", ["A new f", "M /elsewhere/a.py", "M b.py", "D d"]),
                   value("0.1", ["A new f", "M a.py", "D d", "M b.py"]),
                   value("0.1", ["A new f", "M /work/pristine/a.py", "M b.py", "D d"])]
        corrupt.extend(value(s) for s in ("0.11", "0.0", "+0.1", "00.1", "inf", "3e-2", "-0.1", "0.1\n"))
        for wrong in corrupt:
            with self.subTest(wrong=wrong):
                self.assertIsNone(project_patch_displays(body(wrong), WORK, entries(old, expected), expected, 1))
        current = body(value("0.1"))
        current["input"][-1]["extra_field"] = True
        self.assertIsNone(project_patch_displays(current, WORK, entries(old, expected), expected, 1))
        current = body(value("0.1"))
        current["input"][-2]["type"] = "function_call"
        self.assertIsNone(project_patch_displays(current, WORK, entries(old, expected), expected, 1))
        current = body(value("0.1"))
        current["input"][-1]["output"] = [{"type": "input_text", "text": value("0.1"), "extra": "unproven"}]
        self.assertIsNone(project_patch_displays(current, WORK, entries(old, expected), expected, 1))
        current = body(value("0.1"))
        current["input"][-1]["id"] = "new-significant-id"
        self.assertIsNone(project_patch_displays(current, WORK, entries(old, expected), expected, 1))

    def test_unchanged_value_and_nonpatch_calls_are_skipped(self):
        expected = seal(body(value()))
        self.assertIsNone(project_patch_displays(body(value()), WORK, entries(value(), expected), expected, 1))
        for name in ("functions.exec_command", "wrapped_apply_patch"):
            self.assertIsNone(parse_patch_display({**CALL, "name": name}, value(), WORK))
        for order in ([], [3, 1, 2, 0], [0, 1, 2, 2], [False, 1, 2, 3], "0,2,1,3"):
            with self.assertRaises(ValueError):
                restore_patch_display(CALL, value(), WORK, "0.1", order)


if __name__ == "__main__":
    unittest.main()
