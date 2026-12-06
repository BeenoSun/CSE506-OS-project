"""Limit historical shell comparisons to their witnessed listing fields."""
from copy import deepcopy
from email.message import Message
import io
import json
import hashlib
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_listing_match import (
    Witness, _observe, historical_output, historical_request, listing_spans, root_listing_spans,
)
from benchmark_diagnostics import relay_diagnostics
from benchmark_practical_http import serve_practical
from restricted_hook import digest
from benchmark_practical_match import practical_request


NAMES = (".", "..", "workspace", ".", "..")
BEFORE = ("08:13", "08:14", "08:15", "08:16", "08:17")
AFTER = ("11:23", "11:24", "11:25", "11:26", "11:27")
NATIVE = "Chunk ID: 3a\nWall time: 0.0012 seconds\nProcess exited with code 0\nOutput:\n"
CANONICAL = "Process exited with code 0\nOutput:\n"


def row(name, time):
    return f"drwxr-x---  2 runner staff 4096 Dec  6 {time} {name}\n"


def listing(times, *, names=NAMES, separate=True):
    header = "source α\ntotal 16\n"
    rows = [row(name, stamp) for name, stamp in zip(names, times, strict=True)]
    if separate:
        rows.insert(3, "-rw-r-----  1 runner staff   10 Nov 28 09:00 readme.txt\n\ntotal 8\n")
    return header + "".join(rows) + "done\n"


ROOT_NAMES = (".", "..", "bin", "dev", "etc", "home", "mnt", "opt", "proc", "root", "usr", "var")
ROOT_BEFORE = (*BEFORE, "08:18")
ROOT_AFTER = (*AFTER, "11:28")


def root_listing(times, proc_links):
    changed_times = dict(zip((".", "..", "dev", "opt", "proc", "var"), times, strict=True))
    lines = ["total 48\n"]
    for name in ROOT_NAMES:
        count = proc_links if name == "proc" else 2
        lines.append(f"drwxr-xr-x {count:3d} root root 4096 Dec  6 {changed_times.get(name, '07:01')} {name}\n")
    return "".join(lines)


class HistoricalListingMatchTests(unittest.TestCase):
    def test_root_listing_returns_only_six_minutes_and_proc_link_count(self):
        original = root_listing(ROOT_BEFORE, 235)
        replay = root_listing(ROOT_AFTER, 247)
        spans, proc = root_listing_spans(original, replay)
        self.assertEqual([original[a:b] for a, b in spans], list(ROOT_BEFORE))
        self.assertEqual([replay[a:b] for a, b in spans], list(ROOT_AFTER))
        a, b = proc
        self.assertEqual((original[a:b], replay[a:b]), ("235", "247"))
        self.assertEqual(_observe(NATIVE + replay, original, spans, proc),
                         (NATIVE + original, hashlib.sha256(replay.encode()).hexdigest(), 7, list(ROOT_AFTER), 247))

        key = "call-root-listing"
        witness = Witness(4, original, tuple(spans), "ls -la /", proc)
        call = {"type": "function_call", "name": "exec_command", "call_id": key,
                "arguments": json.dumps({"cmd": witness.command})}
        result = {"type": "function_call_output", "call_id": key, "output": NATIVE + replay}
        workspace = "/tmp/synthetic-root-listing"
        current = {"input": [call, result], "model": "gpt-6.2-sol", "stream": True}
        expected = {**current, "input": [call, {**result, "output": NATIVE + original}]}
        receipt = {"call_id_sha256": digest(key), "input_index": 1,
                   "output_sha256": hashlib.sha256(replay.encode()).hexdigest(),
                   "changed_fields": 7, "observed_minutes": list(ROOT_AFTER), "observed_proc_link_count": 247}
        self.assertEqual(historical_request(current, workspace, {key: witness}, 5),
                         (*practical_request(expected, workspace), [receipt]))

    def test_root_listing_rejects_unproven_fields_and_directory_layouts(self):
        original, replay = root_listing(ROOT_BEFORE, 235), root_listing(ROOT_AFTER, 247)
        spans, proc = root_listing_spans(original, replay)
        for old, new in (("  2 root", "  3 root"), ("drwxr-xr-x", "drwxrwxr-x"),
                         ("Dec  6", "Dec  7"), (" bin\n", " tmp\n"), ("247 root", "abc root")):
            with self.subTest(change=(old, new)):
                altered = replay.replace(old, new, 1)
                with self.assertRaises(ValueError):
                    root_listing_spans(original, altered)
                self.assertIsNone(_observe(NATIVE + altered, original, spans, proc))

        for old, new in (("total 48\n", ""), ("total 48", "total aa"), ("total 48\n", "total 48\n\n"),
                         (" proc\n", " ./proc\n"), (" bin\n", " bin\nextra row\n")):
            with self.subTest(layout=(old, new)), self.assertRaises(ValueError):
                root_listing_spans(original.replace(old, new), replay.replace(old, new))
        def swap_dev_opt(text):
            return text.replace(" dev\n", " temporary\n").replace(" opt\n", " dev\n").replace(" temporary\n", " opt\n")

        with self.assertRaises(ValueError):
            root_listing_spans(swap_dev_opt(original), swap_dev_opt(replay))
        with self.assertRaises(ValueError):
            root_listing_spans(original, root_listing(ROOT_AFTER, 235))
        for index, before in enumerate(ROOT_BEFORE):
            mixed = list(ROOT_AFTER)
            mixed[index] = before
            with self.subTest(unchanged=index), self.assertRaises(ValueError):
                root_listing_spans(original, root_listing(mixed, 247))

    def test_raw_digest_detects_changes_hidden_by_native_middle_clipping(self):
        from benchmark_listing_model import model_stdout
        prefix = "synthetic static output\n" * 650
        original = prefix + root_listing(ROOT_BEFORE, 235)
        replay = prefix + root_listing(ROOT_AFTER, 247)
        modified = replay[:6250] + "!" + replay[6251:]
        spans, proc = root_listing_spans(original, replay)
        with self.assertRaises(ValueError):
            root_listing_spans(original, modified)
        self.assertEqual(model_stdout(modified), model_stdout(replay))
        observed = _observe(NATIVE + model_stdout(modified), original, spans, proc)
        self.assertIsNotNone(observed)
        self.assertEqual(observed[1], hashlib.sha256(replay.encode()).hexdigest())
        self.assertNotEqual(observed[1], hashlib.sha256(modified.encode()).hexdigest())

    def test_replay_serves_only_when_both_correlated_witnesses_restore_the_entire_request(self):
        workspace = "/tmp/synthetic-two-witness-workspace"
        request = {"model": "gpt-6.2-sol", "stream": True, "input": []}
        current = deepcopy(request)
        witnesses, observed_outputs = {}, []
        keys = ("call-first", "call-second", "call-unrelated")
        for index, key in enumerate(keys):
            command = ("ls -la .. && ls -la .", "ls -la ./.. && ls -la ./", "false")[index]
            call = {"type": "function_call", "call_id": key, "name": "exec_command",
                    "arguments": json.dumps({"cmd": command})}
            if index < 2:
                original, replay = [f"listing {index}\n" + listing(times) for times in (BEFORE, AFTER)]
                witnesses[key] = Witness(3 + index, original, tuple(listing_spans(original, replay)), command)
                observed_outputs.append(hashlib.sha256(replay.encode()).hexdigest())
                previous, following = NATIVE + original, NATIVE + replay
            else:
                previous = following = NATIVE.replace("code 0", "code 1") + "command failed\n"
            for target, body in ((request, previous), (current, following)):
                target["input"].extend((call, {"type": "function_call_output", "call_id": key, "output": body}))

        sealed, components = practical_request(request, workspace)
        self.assertEqual([r["status"] for r in components["tool_results"]],
                         ["executed_success", "executed_success", "executed_failure"])
        self.assertEqual([r["call_id_sha256"] for r in components["tool_results"]], list(map(digest, keys)))
        self.assertEqual(len({r["output_sha256"] for r in components["tool_results"]}), 3)
        exchange = {"request": sealed, "request_components": components}

        def serve(body, proofs):
            payload = json.dumps(body).encode()
            headers = Message()
            headers["Content-Length"] = str(len(payload))
            session = SimpleNamespace(workspace=workspace, count=5, max_requests=6, mode="replay", errors=0,
                                      exchanges=[None] * 5 + [exchange], listing_witnesses=proofs,
                                      log=Mock(), reject=Mock())
            endpoint = "/fixture/v1/responses"
            handler = SimpleNamespace(server=SimpleNamespace(session=session, endpoint=endpoint), path=endpoint,
                                      headers=headers, rfile=io.BytesIO(payload), wfile=io.BytesIO(),
                                      reply=Mock(), replay=Mock(return_value=(1, [])))
            serve_practical(handler)
            return session, handler

        # Witness iteration order must never reorder the call-specific evidence.
        both = dict(reversed(witnesses.items()))
        matched, handler = serve(current, both)
        handler.replay.assert_called_once()
        matched.reject.assert_not_called()
        self.assertEqual(matched.count, 6)
        details = matched.log.call_args.kwargs
        self.assertEqual(details["request_components"], components)
        self.assertEqual(details["historical_listing_call_ids"], list(map(digest, keys[:2])))
        receipts = details["historical_listing_raw"]
        self.assertEqual([r["input_index"] for r in receipts], [1, 3])
        self.assertEqual([r["output_sha256"] for r in receipts], observed_outputs)

        invalid_second = deepcopy(current)
        invalid_second["input"][3]["output"] = invalid_second["input"][3]["output"].replace("staff", "other", 1)
        invalid_status = deepcopy(current)
        invalid_status["input"][-1]["output"] = invalid_status["input"][-1]["output"].replace("code 1", "code 0")
        for body, subset, residual in ((current, {keys[0]: both[keys[0]]}, 3),
                                       (current, {keys[1]: both[keys[1]]}, 1),
                                       (invalid_second, both, 3), (invalid_status, both, 5)):
            with self.subTest(proofs=list(subset), residual=residual):
                rejected, handler = serve(body, subset)
                handler.reply.assert_called_once_with(409)
                handler.replay.assert_not_called()
                self.assertEqual(rejected.count, 5)
                rejected.log.assert_not_called()
                self.assertEqual(rejected.reject.call_args.args, ("request_signature_mismatch",))
                self.assertEqual(rejected.reject.call_args.kwargs["residual_fields"],
                                 [f"input[{residual}]", "tool_results"])

    def test_public_diagnostics_count_only_safe_residual_field_names(self):
        private = "synthetic-private-output"
        journal = [
            {"type": "server_start", "mode": "replay", "source": "tape"},
            {"type": "divergence", "mode": "replay", "reason": "request_signature_mismatch",
             "fields": ["input[1]", "input[3]", "tool_results"],
             "residual_fields": ["input[3]", "tool_results", private, "input[4096]", {"private": private}]},
            {"type": "summary", "mode": "replay", "ok": False, "requests": 0, "errors": 1,
             "outbound_post_attempts": 0},
        ]
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "relay.jsonl"
            path.write_text("".join(json.dumps(row) + "\n" for row in journal))
            report = relay_diagnostics(path)
        self.assertEqual(report["journal_status"], "complete")
        self.assertEqual(report["categories"]["residual_signature_mismatch_fields"], {"input[3]": 1, "tool_results": 1})
        self.assertEqual(report["signature_mismatch_omitted_count"], 3)
        self.assertNotIn(private, json.dumps(report))

    def test_clipped_candidate_requires_identical_visible_bytes_and_predicts_full_cli_digest(self):
        from benchmark_listing_model import model_stdout
        prefix = "source line\n" * 1100
        original = prefix + listing(BEFORE).replace("α", "a")
        replay = prefix + listing(AFTER).replace("α", "a")
        spans = listing_spans(original, replay)
        visible = model_stdout(replay)
        result = _observe(CANONICAL + visible, original, spans)
        self.assertEqual(result, (CANONICAL + model_stdout(original), hashlib.sha256(replay.encode()).hexdigest(),
                                  5, list(AFTER), None))
        self.assertIsNone(_observe(CANONICAL + visible.replace("readme.txt", "header.txt"), original, spans))
        self.assertIsNone(_observe(CANONICAL + visible.replace("chars truncated", "chars omitted"), original, spans))

    def test_returns_character_spans_for_exactly_five_directory_clocks(self):
        for separate in (True, False):
            with self.subTest(separate=separate):
                original, changed = listing(BEFORE, separate=separate), listing(AFTER, separate=separate)
                expected = [(original.index(time), original.index(time) + len(time)) for time in BEFORE]
                self.assertEqual(listing_spans(original, changed), expected)
                self.assertEqual([changed[a:b] for a, b in expected], list(AFTER))

    def test_rejects_different_permissions_ownership_names_sizes_dates_or_output(self):
        original, changed = listing(BEFORE), listing(AFTER)
        for source, replacement in (("drwxr-x---", "drwxrwx---"), ("runner", "tester"), ("staff", "other"),
                                    ("4096", "8192"), ("Dec  6", "Dec  7"), ("readme.txt", "remove.txt"),
                                    ("09:00", "09:12"), ("workspace\n", "source\n"), ("done\n", "done!\n")):
            with self.subTest(change=(source, replacement)), self.assertRaises(ValueError):
                listing_spans(original, changed.replace(source, replacement, 1))
        for names in ((".", "workspace", "..", ".", ".."), (".", "..", "workspace", "..", "."),
                      (".", "..", "output", ".", "..")):
            with self.subTest(names=names), self.assertRaises(ValueError):
                listing_spans(listing(BEFORE, names=names), listing(AFTER, names=names))

    def test_rejects_partial_change_or_disrupted_group(self):
        original = listing(BEFORE)
        for unchanged in range(5):
            mixed = list(AFTER)
            mixed[unchanged] = BEFORE[unchanged]
            with self.subTest(unchanged=unchanged), self.assertRaises(ValueError):
                listing_spans(original, listing(mixed))
        for position in (0, 1, 3):
            before = row(NAMES[position], BEFORE[position])
            after = row(NAMES[position], AFTER[position])
            with self.subTest(slot=position), self.assertRaises(ValueError):
                listing_spans(original.replace(before, before + "#\n"),
                              listing(AFTER).replace(after, after + "#\n"))
        for bad_time in ("24:15", "11:60", "11:2X"):
            with self.subTest(bad_time=bad_time), self.assertRaises(ValueError):
                listing_spans(original, listing(AFTER).replace(AFTER[2], bad_time))
        with self.assertRaises(ValueError):
            listing_spans(original, original)

    def test_historical_projection_preserves_output_shape_and_shell_envelope(self):
        original, replay = listing(BEFORE), listing(AFTER)
        spans = listing_spans(original, replay)
        for head in (NATIVE, CANONICAL):
            with self.subTest(header=head):
                self.assertEqual(historical_output(head + replay, original, spans), head + original)
                content = [{"type": "input_text", "text": head + replay}]
                self.assertEqual(historical_output(content, original, spans),
                                 [{"type": "input_text", "text": head + original}])
                for altered in (head + replay.replace("staff", "changed"), head + replay + "additional data\n",
                                head + replay.replace("11:27", "??:??"), head + replay.replace("readme.txt", "output.txt")):
                    self.assertEqual(historical_output(altered, original, spans), altered)

    def test_historical_request_preserves_all_other_calls_permissions_and_results(self):
        original, replay = listing(BEFORE), listing(AFTER)
        witnessed = "call-known-listing"
        command = "ls -la .. && ls -la ."
        workspace = "/tmp/synthetic-historical-workspace"
        witnesses = {witnessed: Witness(3, original, tuple(listing_spans(original, replay)), command)}

        def call(key):
            return {"type": "function_call", "name": "exec_command", "namespace": "functions",
                    "call_id": key, "arguments": json.dumps({"cmd": command, "sandbox_permissions": "use_default"})}

        def output(key, body):
            return {"type": "function_call_output", "call_id": key, "output": NATIVE + body}

        # Two different calls deliberately returned the same directory listings.
        # Only the result correlated with this recording's fourth model exchange may change.
        source = {"model": "gpt-6.2-sol", "stream": True, "input": [
            {"type": "message", "role": "developer", "content": "Keep tool permissions unchanged."},
            call("call-earlier"), output("call-earlier", replay), call(witnessed), output(witnessed, replay)]}
        expected = deepcopy(source)
        expected["input"][-1] = output(witnessed, original)
        saved = practical_request(expected, workspace)
        self.assertNotEqual(practical_request(source, workspace), saved)
        self.assertIsNone(historical_request(source, workspace, witnesses, 3))
        receipt = {"call_id_sha256": digest(witnessed), "output_sha256": hashlib.sha256(replay.encode()).hexdigest(),
                   "changed_fields": 5, "input_index": 4, "observed_minutes": list(AFTER)}
        self.assertEqual(historical_request(source, workspace, witnesses, 4), (*saved, [receipt]))
        self.assertEqual(source["input"][-1]["output"], NATIVE + replay)
        for change in ("earlier_result", "earlier_argument", "developer_instruction", "approval",
                       "witnessed_argument", "wrong_call_id"):
            with self.subTest(change=change):
                altered = deepcopy(source)
                items = altered["input"]
                if change == "earlier_result":
                    items[2]["output"] = NATIVE + original
                elif change == "earlier_argument":
                    items[1]["arguments"] = json.dumps({"cmd": "ls -al ."})
                elif change == "developer_instruction":
                    items[0]["content"] += " Different policy."
                elif change == "approval":
                    args = json.loads(items[-2]["arguments"])
                    items[-2]["arguments"] = json.dumps(dict(args, sandbox_permissions="require_escalated"))
                elif change == "witnessed_argument":
                    items[-2]["arguments"] = json.dumps({"cmd": "ls -al ."})
                else:
                    items[-2]["call_id"] = items[-1]["call_id"] = "call-unwitnessed"
                candidate = historical_request(altered, workspace, witnesses, 4)
                if change in ("witnessed_argument", "wrong_call_id"):
                    self.assertIsNone(candidate)
                else:
                    self.assertIsNotNone(candidate)
                    self.assertNotEqual(candidate[:2], saved)


if __name__ == "__main__":
    unittest.main()
