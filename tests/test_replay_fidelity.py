"""Check application response bytes and deadlines across independently timed requests."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from replay_fidelity import compare_stream_clocks, verify_stream
from verify_real_demo import EvidenceError


def digest(data):
    return sha256(data).hexdigest()


def capture(mode, starts):
    exchanges = []
    host = {"mode": mode, "pid": 101, "uid": 1000, "start_ticks": 57, "cpu_affinity": [2],
            "scheduler_policy": 0}
    rows = [{"type": "server_start", **host, "process_cpu_ns": 10, "monotonic_ns": starts[0] - 100}]
    for index, start in enumerate(starts):
        request = {"sha256": digest(f"request {index}".encode())}
        text = [f"data: event-{index}\n\n", "data: [DONE]\n\n"]
        targets = [100, 400]
        frames = [{"offset_ns": offset, "data": data} for offset, data in zip(targets, text)]
        exchanges.append({"request": request, "headers_ns": 70, "frames": frames,
                          "response_sha256": digest("".join(text).encode())})
        actual = [t + 5 for t in targets]
        rows.append({"type": "exchange", "mode": mode, "index": index, "request_ns": start,
                     "request_sha256": digest(json.dumps(request, sort_keys=True, separators=(",", ":")).encode()),
                     "headers_ns": 78, "complete_ns": start + actual[-1] + 20,
                     "serving_tid": 101, "cpu_affinity": [2],
                     "frames": [{"target_ns": t, "actual_ns": a, "sha256": digest(d.encode())}
                                for t, a, d in zip(targets, actual, text)]})
    rows.append({"type": "summary", "ok": True, **host, "requests": len(starts),
                 "expected": len(starts), "errors": 0, "monotonic_ns": starts[-1] + 1000,
                 "process_cpu_ns": 100})
    return {"workload": "intervals", "exchanges": exchanges}, rows


class ReplayFidelityTests(unittest.TestCase):
    def test_projected_function_annotation_is_bound_to_the_executable_call_and_position(self):
        from replay_private_controls import item_metadata_frame_digest

        tape, rows = capture('record', [1_000])
        tape.update(version=2, visibility='private_provider_controls')
        rows[0]['source'] = 'openai_responses_api'
        call = {'type': 'function_call', 'id': 'item1', 'call_id': 'call1', 'name': 'exec_command',
                'arguments': '{"cmd":"pwd"}', 'metadata': {'content_token_count': 8}}

        def payload(items):
            event = {'type': 'response.completed', 'response': {'output': items}}
            return ('data: ' + json.dumps(event) + '\n\n').encode()

        saved = payload([call])
        observed = rows[1]['frames'][0]
        observed.update(sha256=digest(saved), wire_sha256=digest(b'live with projected echo'), wire_bytes=len(saved) + 50,
                        private_message_metadata_sha256=item_metadata_frame_digest(saved))
        tape['exchanges'][0]['frames'][0]['data'] = saved.decode()
        self.assertEqual(verify_stream(tape, rows, 'record', private_controls=True)['projected_frame_count'], 1)
        for change in ({'id': 'another'}, {'call_id': 'another'}, {'name': 'other_tool'},
                       {'arguments': '{"cmd":"ls"}'}, {'namespace': 'other'}, {'metadata': {'content_token_count': 7}},
                       'output_index'):
            items = [{'type': 'message'}, call] if change == 'output_index' else [{**call, **change}]
            modified = payload(items)
            tape['exchanges'][0]['frames'][0]['data'] = modified.decode()
            observed['sha256'] = digest(modified)
            with self.subTest(change=change), self.assertRaisesRegex(EvidenceError, 'annotation'):
                verify_stream(tape, rows, 'record', private_controls=True)

    def test_projected_public_api_carrier_binds_its_private_message_metadata(self):
        from replay_private_controls import message_metadata_frame_digest

        tape, rows = capture('record', [1_000])
        tape.update(version=2, visibility='private_provider_controls')
        rows[0]['source'] = 'openai_responses_api'
        item = {'type': 'message', 'role': 'assistant', 'metadata': {'content_token_count': 8}}
        event = {'type': 'response.completed', 'response': {'output': [item]}}
        saved = ('data: ' + json.dumps(event) + '\n\n').encode()
        observed = rows[1]['frames'][0]
        tape['exchanges'][0]['frames'][0]['data'] = saved.decode()
        observed.update(sha256=digest(saved), wire_sha256=digest(b'live with echo'), wire_bytes=len(saved) + 50,
                        private_message_metadata_sha256=message_metadata_frame_digest(saved))
        self.assertEqual(verify_stream(tape, rows, 'record', private_controls=True)['projected_frame_count'], 1)
        for change in ('missing', 'altered', 'wrong_source', 'public', 'replay'):
            bad = deepcopy(rows)
            if change == 'missing':
                del bad[1]['frames'][0]['private_message_metadata_sha256']
            elif change == 'altered':
                bad[1]['frames'][0]['private_message_metadata_sha256'] = '0' * 64
            elif change == 'wrong_source':
                bad[0]['source'] = 'chatgpt_responses'
            elif change == 'replay':
                for row in bad:
                    row['mode'] = 'replay'
            with self.subTest(change=change), self.assertRaises(EvidenceError):
                verify_stream(tape, bad, bad[0]['mode'], private_controls=change != 'public')

    def test_early_second_request_advances_first_and_last_response_frame(self):
        tape, live_log = capture("record", [1_000, 6_000])
        _, replay_log = capture("replay", [20_000, 23_000])
        record = verify_stream(tape, live_log, "record", workload_cpu=0)
        replay = verify_stream(tape, replay_log, "replay", workload_cpu=0)
        shifts = compare_stream_clocks(record, replay)
        self.assertEqual([shifts[1][k] for k in ("submission_shift_ns", "first_frame_shift_ns",
                                                 "last_frame_shift_ns")], [-2000, -2000, -2000])
        self.assertEqual(shifts[1]["last_delay_change_ns"], 0)
        self.assertEqual(replay["frame_abs_error_ns"], {"n": 4, "p50": 5, "p95": 5, "max": 5})
        self.assertEqual(replay["gap_abs_error_ns"]["max"], 0)

    def test_scripted_baseline_verifies_exact_bytes_and_preserves_its_provenance(self):
        tape, baseline_log = capture("scripted", [1_000, 6_000])
        _, replay_log = capture("replay", [20_000, 23_000])
        baseline = verify_stream(tape, baseline_log, "scripted", workload_cpu=0)
        replay = verify_stream(tape, replay_log, "replay", workload_cpu=0)
        self.assertEqual(baseline["mode"], "scripted")
        self.assertEqual(baseline["projected_frame_count"], 0)
        self.assertEqual(baseline["byte_count"], baseline["wire_byte_count"])
        self.assertEqual(compare_stream_clocks(baseline, replay)[1]["last_frame_shift_ns"], -2000)
        with self.assertRaises(EvidenceError):
            verify_stream(tape, baseline_log, "record")
        public = 'data: {"type":"response.created","response":{}}\n\n'
        tape["exchanges"][0]["frames"][0]["data"] = public
        baseline_log[1]["frames"][0].update(sha256=digest(public.encode()),
                                            wire_sha256=digest(b"private"), wire_bytes=30)
        with self.assertRaises(EvidenceError):
            verify_stream(tape, baseline_log, "scripted")

    def test_changed_contents_deadline_association_and_incomplete_session_are_rejected(self):
        tape, rows = capture("replay", [10_000, 30_000])
        changes = (lambda r: r[1]["frames"][0].update(sha256="0" * 64),
                   lambda r: r[1]["frames"][0].update(target_ns=101),
                   lambda r: r[1]["frames"][0].update(actual_ns=99),
                   lambda r: r[1].update(request_sha256=r[2]["request_sha256"]),
                   lambda r: r[1]["frames"].pop(),
                   lambda r: r.pop(1),
                   lambda r: r[-1].update(errors=1),
                   lambda r: r[-1].update(cpu_affinity=[0]),
                   lambda r: r[1].update(cpu_affinity=[0]))
        for mutate in changes:
            damaged = deepcopy(rows)
            mutate(damaged)
            with self.assertRaises(EvidenceError):
                verify_stream(tape, damaged, "replay", workload_cpu=0)

    def test_recorder_discloses_changed_live_cipher_and_public_bytes(self):
        tape, rows = capture("record", [10_000])
        public = ('data: {"type":"response.output_item.done","item":{"type":"reasoning","encrypted_content":'
                  '"cse506-replay-sha256:' + 'e' * 64 + '"}}\n\n')
        tape['exchanges'][0]['frames'][0]['data'] = public
        frame = rows[1]['frames'][0]
        frame.update(sha256=digest(public.encode()), wire_sha256=digest(b"opaque"), wire_bytes=800)
        result = verify_stream(tape, rows, "record")
        self.assertEqual(result["projected_frame_count"], 1)
        self.assertEqual(result["wire_byte_count"] - result["byte_count"], 800 - len(public))
        bad = 'data: {"type":"response.output_text.delta","delta":"changed text"}\n\n'
        tape['exchanges'][0]['frames'][0]['data'] = bad
        frame['sha256'] = digest(bad.encode())
        with self.assertRaises(EvidenceError):
            verify_stream(tape, rows, "record")

    def test_local_diagnostic_rows_bind_to_following_request_only(self):
        from replay_tool_diagnostics import completed_tools
        from replay_tape import frame_bytes

        tape, rows = capture("record", [1000, 6000])
        rows[0]["source"] = "local_responses"
        item = {"type": "function_call", "call_id": "test", "name": "exec_command",
                "arguments": json.dumps({"cmd": "pwd"})}
        event = {"type": "response.completed", "response": {"output": [item]}}
        data = "data: " + json.dumps(event) + "\n\n"
        exchange = tape["exchanges"][0]
        exchange["frames"][0]["data"] = data
        exchange["response_sha256"] = digest(b"".join(b for _, b in frame_bytes(exchange)))
        rows[1]["frames"][0]["sha256"] = digest(data.encode())
        tool_rows, _ = completed_tools(frame_bytes(exchange), None)
        rows[1]["local_tools"] = tool_rows
        rows[2]["local_tools"] = []
        digest_keys = ["native_exec_sha256", "effective_exec_sha256", "native_request_sha256",
                       "effective_request_sha256"]
        rows[1]["local_schema"] = {"profile": "qwen_exec_cmd_only_v1",
                                   **{k: digest(k.encode()) for k in digest_keys}}
        diagnostic = {"type": "local_tool_results", "mode": "record", "index": 1, "results": ["command_succeeded"]}
        rows.insert(2, diagnostic)
        result = verify_stream(tape, rows, "record")
        self.assertEqual(result["request_count"], 2)
        self.assertEqual(result["local_tool_results"], {"command_succeeded": 1})
        self.assertEqual(result["local_schema_profiles"], {"qwen_exec_cmd_only_v1": 1})
        qwen35 = deepcopy(rows)
        new_profile = "qwen35_exec_cmd_only_leading_instructions_v1"
        qwen35[1]["local_schema"]["profile"] = new_profile
        self.assertEqual(verify_stream(tape, qwen35, "record")["local_schema_profiles"], {new_profile: 1})
        del qwen35[1]["local_schema"]["effective_request_sha256"]
        with self.assertRaises(EvidenceError):
            verify_stream(tape, qwen35, "record")
        mutations = (lambda r: r[0].update(source="chatgpt_responses"),
                     lambda r: r[2].update(index=0),
                     lambda r: r[2].update(results=["unexpected output"]),
                     lambda r: r[2].update(results=[]),
                     lambda r: r.insert(3, diagnostic),
                     lambda r: r.append(r.pop(2)),
                     lambda r: r.pop(2),
                     lambda r: r[1]["local_tools"][0].update(shell="unreviewed/path"),
                     lambda r: r[1]["local_tools"][0].update(unknown_arguments=0),
                     lambda r: r[1]["local_schema"].update(native_exec_sha256="raw data"),
                     lambda r: r[1]["local_schema"].update(profile="arbitrary"))
        for change in mutations:
            changed = deepcopy(rows)
            change(changed)
            with self.assertRaises(EvidenceError):
                verify_stream(tape, changed, "record")
        for mode in ("scripted", "replay"):
            changed = deepcopy(rows)
            for row in changed:
                row["mode"] = mode
            with self.assertRaises(EvidenceError):
                verify_stream(tape, changed, mode)

    def test_historical_local_journal_without_diagnostics(self):
        tape, rows = capture("record", [2000])
        rows[0]["source"] = "local_responses"
        result = verify_stream(tape, rows, "record")
        self.assertNotIn("local_tool_results", result)
        self.assertNotIn("local_schema_profiles", result)

    def test_http_treatment_must_match_its_exchange_in_both_journals(self):
        from replay_http_treatment import treatment_digest
        field = "http_safety_treatment_sha256"
        treatment = {"enabled_header_present": True, "faster_model": None}
        for mode in ("record", "replay"):
            with self.subTest(mode=mode):
                tape, rows = capture(mode, [1_000, 5_000])
                tape["exchanges"][0]["http_safety_treatment"] = treatment
                with self.assertRaises(EvidenceError):
                    verify_stream(tape, rows, mode)
                rows[1][field] = treatment_digest(treatment)
                verified = verify_stream(tape, rows, mode)
                self.assertEqual(verified["requests"][0][field], rows[1][field])
                self.assertNotIn(field, verified["requests"][1])
                for unexpected in (None, rows[1][field]):
                    rows[2][field] = unexpected
                    with self.assertRaises(EvidenceError):
                        verify_stream(tape, rows, mode)
                del rows[2][field]
                rows[1][field] = "a" * 64
                with self.assertRaises(EvidenceError):
                    verify_stream(tape, rows, mode)

    def test_private_http_route_requires_private_v2_opt_in_and_matching_journal(self):
        from replay_http_treatment import treatment_digest
        treatment = {"enabled_header_present": True, "faster_model": "fixture-fast-model"}
        for mode in ("record", "replay"):
            with self.subTest(mode=mode):
                tape, rows = capture(mode, [1000])
                tape["exchanges"][0]["http_safety_treatment"] = treatment
                rows[1]["http_safety_treatment_sha256"] = treatment_digest(treatment)
                tape.update(version=2, visibility="private_provider_controls")
                report = verify_stream(tape, rows, mode, private_controls=True)
                self.assertEqual(report["requests"][0]["http_safety_treatment_sha256"], treatment_digest(treatment))
                self.assertNotIn(treatment["faster_model"], json.dumps(report))
                with self.assertRaises(EvidenceError):
                    verify_stream(tape, rows, mode)
                for version, label in ((1, None), (2, "private_archive_only"), (2, None)):
                    wrong_version = {**tape, "version": version, "visibility": label}
                    with self.assertRaises(EvidenceError):
                        verify_stream(wrong_version, rows, mode, private_controls=True)
                rows[1]["http_safety_treatment_sha256"] = digest(b"other")
                with self.assertRaises(EvidenceError):
                    verify_stream(tape, rows, mode, private_controls=True)

    def test_stream_report_reads_treatment_only_tape_from_owner_directory(self):
        from replay_fidelity import stream_report
        from replay_http_treatment import treatment_digest
        from replay_tape import TapeError, make_exchange, request_signature, write_tape

        treatment = {"enabled_header_present": True, "faster_model": "fixture-fast-model"}
        signature = request_signature({"input": "fixed fixture"})
        terminal = b'data: {"type":"response.completed","response":{"id":"resp_test"}}\n\n'
        frames = [(100, terminal), (400, b"data: [DONE]\n\n")]
        exchange = make_exchange(signature, frames, headers_ns=70, http_safety_treatment=treatment,
                                 private_controls=True)
        _, rows = capture("replay", [1000])
        for frame, (_, payload) in zip(rows[1]["frames"], frames, strict=True):
            frame["sha256"] = digest(payload)
        rows[1]["request_sha256"] = digest(json.dumps(signature, sort_keys=True, separators=(",", ":")).encode())
        rows[1]["http_safety_treatment_sha256"] = treatment_digest(treatment)
        with tempfile.TemporaryDirectory() as root:
            path, journal = Path(root) / "tape.json", Path(root) / "journal.jsonl"
            write_tape(path, "intervals", [exchange], private_controls=True)
            journal.write_text("".join(json.dumps(row) + "\n" for row in rows))
            with self.assertRaises(TapeError):
                stream_report(path, journal)
            result = stream_report(path, journal, private_controls=True)
            self.assertEqual(result["requests"][0]["http_safety_treatment_sha256"], treatment_digest(treatment))
            path.chmod(0o644)
            with self.assertRaises(TapeError):
                stream_report(path, journal, private_controls=True)

    def test_clock_comparison_detects_two_distinct_valid_http_treatments(self):
        from replay_http_treatment import treatment_digest
        reports = []
        for mode, model in (("record", None), ("replay", "gpt-5.4")):
            tape, rows = capture(mode, [1_000])
            treatment = {"enabled_header_present": True, "faster_model": model}
            tape["exchanges"][0]["http_safety_treatment"] = treatment
            rows[1]["http_safety_treatment_sha256"] = treatment_digest(treatment)
            reports.append(verify_stream(tape, rows, mode))
        with self.assertRaises(EvidenceError):
            compare_stream_clocks(*reports)

    def test_late_frames_report_numeric_error(self):
        tape, rows = capture("replay", [10_000])
        rows[1]["frames"][1]["actual_ns"] += 200
        rows[1]["complete_ns"] += 200
        metrics = verify_stream(tape, rows, "replay")
        self.assertEqual(metrics["last_abs_error_ns"]["max"], 205)
        self.assertEqual(metrics["gap_abs_error_ns"]["max"], 200)
