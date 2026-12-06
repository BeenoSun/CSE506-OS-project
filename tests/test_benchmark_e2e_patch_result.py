import copy
from hashlib import sha256
import json
from types import SimpleNamespace
import unittest

from benchmark_budget import encode_request
import benchmark_e2e_patch_result as match
from benchmark_patch_intent import patch_effects
from benchmark_practical_match import practical_request
from restricted_hook import digest


WORK = "/test/workspace"
CALL = {"type": "custom_tool_call", "name": "apply_patch", "call_id": "call_test",
        "input": "*** Begin Patch\n*** Add File: a.py\n+new\n*** Update File: b.py\n@@\n-old\n+new\n"
                 "*** Update File: c.py\n@@\n-old\n+new\n*** End Patch"}
ROWS = ["A a.py", "M b.py", "M c.py"]


def body(lines=ROWS, *, text=False, duration=0.12, status=0, ending="\n", as_list=False):
    summary = match.HEADER + "\n".join(lines) + ending
    out = (f"Exit code: {status}\nWall time: {duration} seconds\nOutput:\n" + summary if text else
           json.dumps({"metadata": {"duration_seconds": duration, "exit_code": status}, "output": summary}))
    if as_list:
        out = [{"type": "input_text", "text": out}]
    padding = [{"role": "user", "content": str(i)} for i in range(match.POSITION - 1)]
    return {"model": "frozen", "input": [*padding, dict(CALL), {"type": "custom_tool_call_output",
                                                               "call_id": CALL["call_id"], "output": out}]}


def exchange(request):
    sig, parts = practical_request(request, WORK)
    return {"request": sig, "request_components": parts}


def match_request(current, old, **kw):
    return match.patch_display_request(current, WORK, old, match.INSTANCE, match.TAPE, **kw)


class PatchDisplayTests(unittest.TestCase):
    def test_only_full_historical_request_and_concrete_retained_value(self):
        for kwargs in ({}, {"as_list": True}, {"text": True}, {"text": True, "ending": ""}):
            with self.subTest(kwargs=kwargs):
                old = body(**kwargs)
                expected = exchange(old)
                current = body([ROWS[0], ROWS[2], ROWS[1]], **kwargs)
                raw = old["input"][-1]["output"]
                retained = {digest(CALL["call_id"]): SimpleNamespace(call=CALL, output=raw, raw_sha256=digest(raw))}
                got = match_request(current, expected, retained=retained)
                self.assertEqual(got[:2], (expected["request"], expected["request_components"]))
                self.assertEqual(got[2]["order"], [0, 2, 1])
                self.assertIsNone(match_request(old, expected))
                wrong = current["input"][-1]["output"]
                retained[digest(CALL["call_id"])] = SimpleNamespace(call=CALL, output=wrong, raw_sha256=digest(wrong))
                self.assertIsNone(match_request(current, expected, retained=retained))

    def test_fails_for_any_unproven_change(self):
        expected = exchange(body())
        for current in (
            body(["A a.py", "M c.py", "M other.py"]),
            body(["M b.py", "M c.py", "M b.py"]),
            body(["A a.py", "M c.py", "M /elsewhere/b.py"]),
            body(["A a.py", "M c.py", "M b.py", "elapsed: 2"]),
            body(["A a.py", "M c.py", "M b.py"], status=1),
            body(["A a.py", "M c.py", "M b.py"], ending=""),
            body(["A a.py", "M c.py", "M b.py"], as_list=True),
        ):
            self.assertIsNone(match_request(current, expected))
        for mutate in (lambda req: req.update(model="changed"),
                       lambda req: req["input"][-2].update(input=CALL["input"].replace("+new", "+changed")),
                       lambda req: req["input"][-1].update(call_id="other"),
                       lambda req: req["input"][-2].update(type="function_call"),
                       lambda req: req["input"][-2].update(name="other"),
                       lambda req: req["input"][-1].update(extraneous=True),
                       lambda req: req["input"].insert(0, {"role": "user", "content": "new"})):
            current = body([ROWS[0], ROWS[2], ROWS[1]])
            mutate(current)
            self.assertIsNone(match_request(current, expected))
        self.assertIsNone(match_request(body(ROWS[::-1], text=True, duration=0.19), exchange(body(text=True))))
        self.assertIsNone(match.patch_display_request(body(ROWS[::-1]), WORK, expected, match.INSTANCE, "x" * 64))
        self.assertIsNone(match.patch_display_request(body(ROWS[::-1]), WORK, expected, "other", match.TAPE))

    def test_native_verifier_reconstructs_both_request_and_result_hashes(self):
        old, current = exchange(body()), body([ROWS[0], ROWS[2], ROWS[1]])
        first = exchange({"input": []})
        event = {"type": "response.output_item.done", "item": CALL}
        first["frames"] = [{"offset_ns": 1, "data": "data: " + json.dumps(event) + "\n\n"}]
        sig, parts = practical_request(current, WORK)
        _, _, detail = match_request(current, old)
        def h(sig):
            return sha256(encode_request(sig)).hexdigest()
        row = {"type": "exchange", "index": 1, "request_sha256": h(old["request"]),
               "request_components": old["request_components"], "patch_display_order": detail,
               "patch_observed_signature": sig, "patch_observed_components": parts, "patch_observed_sha256": h(sig)}
        stage = [{"kind": "direct_patch", "call_id_sha256": digest(CALL["call_id"]), "model_index": 0,
                  "status": "completed", "actual_kind": "file_change", **patch_effects(CALL["input"], WORK)}]
        exchanges = [first, old]
        journal = [{"type": "start"}, {"type": "exchange", "index": 0}, row, {"type": "end"}]
        def verify(rows, repeated=stage, ev=True):
            return match.verify_patch_display(match.INSTANCE, match.TAPE, exchanges, rows, stage, repeated, WORK, ev)
        self.assertEqual(verify(journal), {"verified_patch_display_order_actions": 1,
                                           "verified_patch_display_order_exchanges": 1})
        for edit in (lambda r: r["patch_display_order"].update(order=[2, 1, 0]),
                     lambda r: r.update(patch_observed_components=old["request_components"]),
                     lambda r: r.update(index=0),
                     lambda r: r["patch_display_order"].update(input_index=99),
                     lambda r: r["patch_display_order"]["current_item"].update(call_id="other"),
                     lambda r: r.pop("patch_display_order"),
                     lambda r: r.update(patch_observed_sha256="0" * 64)):
            rows = copy.deepcopy(journal)
            edit(rows[2])
            with self.assertRaises(ValueError):
                verify(rows)
        for attr in ({"change_count": 2}, {"changes_sha256": "0" * 64}, {"status": "failed"}, {"model_index": 1}):
            with self.assertRaises(ValueError):
                verify(journal, [{**stage[0], **attr}])
        with self.assertRaises(ValueError):
            verify(journal, ev=None)
        with self.assertRaises(ValueError):
            verify(journal + [row])
        self.assertEqual(verify([]), {})

    def test_mismatch_diagnostics_are_content_free(self):
        recognized = match.patch_display_diagnostic(body(), WORK, {})
        self.assertEqual(recognized, {"input_index": 21, "item_kind": "custom_tool_call_output",
                                     "direct_patch_call": True, "verified_success_paths": 3, "wrapper_kind": "json"})
        reference = body(text=True)["input"][-1]["output"]
        retained = {digest(CALL["call_id"]): SimpleNamespace(call=CALL, output=reference, raw_sha256=digest(reference))}
        diag = match.patch_display_diagnostic(body(ROWS[::-1], text=True, duration=0.45), WORK,
                                             exchange(body(text=True)), retained)
        self.assertFalse(diag["retained_order_equal"])
        self.assertFalse(diag["retained_nonpath_bytes_equal"])
        self.assertEqual(diag["matching_display_orders"], 0)
        wrong = body()
        wrong["input"][-1]["type"] = "private content"
        self.assertEqual(match.patch_display_diagnostic(wrong, WORK, {})["item_kind"], "other")


if __name__ == "__main__":
    unittest.main()
