from hashlib import sha256
import json
import shutil
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import verify_hosted_replay as hosted
from replay_tape import make_exchange, request_signature, write_tape
from verify_real_demo import EvidenceError


def tape_exchange(requested="gpt-example", returned="gpt-example-2026", completed=None):
    def event(kind, name):
        envelope = {"model": name} if name is not None else {}
        return b"data: " + json.dumps({"type": kind, "response": envelope}).encode() + b"\n\n"

    return make_exchange(request_signature({"model": requested, "input": "public fixture", "stream": True}),
                         [(2, event("response.created", returned)),
                          (3, event("response.completed", completed or returned))], headers_ns=1)


def manifest(stages=hosted.STAGES, imported=False):
    return {"ok": True, "response_source": "imported_tapes" if imported else "authenticated_model",
            "imported_tapes": imported, "tapes": {"intervals": "a" * 64},
            "model": "gpt-example", "driver_sha256": "0" * 64, "state_before": {"state": "disabled"},
            "state_after": {"state": "disabled"}, "acquisition_sha256": dict.fromkeys(hosted.TRANSPORT_SOURCES, "0" * 64),
            "runs": [{"name": name, "mode": mode, "workloads": list(workloads), "ok": True}
                     for name, mode, workloads in stages]}


class HostedVerificationTests(unittest.TestCase):
    def test_cannot_relabel_local_or_scripted_data(self):
        good = manifest()
        hosted.check_hosted_manifest(good)
        for change in ({"response_source": "local_model"}, {"scripted_local_control": True},
                       {"local_upstream_port": 4444}, {"imported_tapes": True}, {"driver_sha256": "x" * 64},
                       {"state_after": {"state": "enabled"}}, {"acquisition_sha256": {}}):
            with self.subTest(change=change), self.assertRaises(EvidenceError):
                hosted.check_hosted_manifest({**good, **change})
        with self.assertRaises(EvidenceError):
            hosted.verify_hosted(Path(__file__).resolve().parents[1] / "docs/evidence/followup04")

    def test_binds_real_request_hash_and_keeps_returned_identifier_separate(self):
        tape = {"exchanges": [tape_exchange(), tape_exchange(returned=None)]}
        result = hosted.model_evidence(tape, "gpt-example")
        self.assertEqual(result["returned_by_exchange"], ["gpt-example-2026", None])
        self.assertEqual(result["response_model_headers_by_exchange"], [[], []])
        exchange = tape_exchange(returned=None)
        delta = b'data: {"type":"response.metadata","headers":{"OpenAI-Model":["gpt-snapshot"]}}\n\n'
        exchange["frames"].insert(1, {"offset_ns": 2, "data": delta.decode()})
        identity = hosted.model_evidence({"exchanges": [exchange]}, "gpt-example")
        self.assertEqual(identity["returned_by_exchange"], [None])
        self.assertEqual(identity["response_model_headers_by_exchange"], [["gpt-snapshot"]])
        with self.assertRaisesRegex(EvidenceError, "requested model"):
            hosted.model_evidence(tape, "gpt-other")
        for exchange in (tape_exchange(completed="gpt-different"), tape_exchange(returned="private text here")):
            with self.assertRaises(EvidenceError):
                hosted.model_evidence({"exchanges": [exchange]}, "gpt-example")

    def test_replay_only_requires_one_stage_and_matching_reference(self):
        good = manifest(hosted.STAGES[1:], imported=True)
        hosted.check_hosted_manifest(good, imported=True)
        with self.assertRaises(EvidenceError):
            hosted.check_hosted_manifest(good)
        with self.assertRaises(EvidenceError):
            hosted.check_hosted_manifest(manifest(), imported=True)

    def test_request_cap_must_cover_every_exchange_and_agree_with_cli_and_relay(self):
        manifest_cap = {"max_model_attempts_per_agent": 3}
        hosted.check_request_limit(manifest_cap, manifest_cap, {"max_requests": 3}, 3)
        hosted.check_request_limit({}, {"max_model_attempts_per_agent": 16}, {}, 4)
        for declared, configured, relay, calls in (
                (3, 2, 3, 3), (3, 3, 2, 3), (2, 2, 2, 3), (17, 17, 17, 3), (3, 3, None, 3)):
            with self.subTest(declared=declared, configured=configured, relay=relay, calls=calls):
                with self.assertRaises(EvidenceError):
                    hosted.check_request_limit({"max_model_attempts_per_agent": declared},
                                               {"max_model_attempts_per_agent": configured},
                                               {"max_requests": relay}, calls)

    def test_withheld_source_cannot_be_mistaken_for_publishable_archive(self):
        recorded = manifest()
        hashes = {**recorded["acquisition_sha256"], **dict.fromkeys(
            ("scripts/replay_private_controls.py", "scripts/replay_private_screen.py", "scripts/replay_http_treatment.py"),
            "0" * 64)}
        private = {**recorded, "private_controls": True, "publication_status": "withheld", "acquisition_sha256": hashes}
        with self.assertRaisesRegex(EvidenceError, "explicit private"):
            hosted.check_hosted_manifest(private)
        with self.assertRaisesRegex(EvidenceError, "explicit private"):
            hosted.check_hosted_manifest(recorded, private_controls=True)
        hosted.check_hosted_manifest(private, private_controls=True)

    def test_withheld_control_must_match_the_actual_recorded_wire_frame(self):
        event = {"type": "response.metadata", "metadata": {
            "openai_chatgpt_moderation_metadata": {"presentation": "inline"}}}
        wire = ("data: " + json.dumps(event) + "\n\n").encode()
        tape = {"exchanges": [{"frames": [{"offset_ns": 10, "data": wire.decode()}]}]}
        observation = {"target_ns": 10, "actual_ns": 15, "sha256": sha256(wire).hexdigest()}
        rows = [{"type": "exchange", "frames": [observation]}]
        hosted.check_control_frames(tape, rows)
        from replay_private_controls import moderation_frame_digest
        projected = {**observation, "wire_sha256": "2" * 64, "wire_bytes": len(wire) + 5,
                     "private_moderation_sha256": moderation_frame_digest(wire)}
        native = {"type": "exchange", "mode": "record", "frames": [projected]}
        hosted.check_control_frames({**tape, "version": 2}, [native])
        for change in ({"mode": "replay"}, {"frames": [{**projected, "private_moderation_sha256": "0" * 64}]}):
            with self.assertRaises(EvidenceError):
                hosted.check_control_frames({**tape, "version": 2}, [{**native, **change}])
        for change in ({"wire_sha256": "0" * 64}, {"target_ns": 9}, {"sha256": "1" * 64}):
            with self.subTest(change=change), self.assertRaisesRegex(EvidenceError, "original delivered frame"):
                hosted.check_control_frames(tape, [{"type": "exchange", "frames": [{**observation, **change}]}])

    def test_private_report_exports_only_aggregate_values(self):
        data = Path(__file__).resolve().parents[1] / "docs/evidence/followup04-verification.json"
        archived = json.loads(data.read_text())
        sentinel = "PRIVATE-CONTROL-SENTINEL"
        aud = {"runs": archived["runs"][:2], "model_identity": {"requested": "gpt-example", "private_data": sentinel},
               "tape_version": 2, "archive_screening": {"counts": {"private_control_frames": 3}, "raw": sentinel},
               "local_comparison": {"same_model_requests": 4, "same_tool_calls": 3}}
        aud["runs"][0]["kernel"]["agents"][0]["example"] = sentinel
        with patch.object(hosted, "_verify_hosted", return_value=aud):
            report = hosted.verify_hosted("unused", private_controls=True)
        self.assertEqual(report["tape_version"], 2)
        self.assertEqual(report["archive_publication"], "withheld")
        self.assertEqual(report["private_control_frames_in_tape"], 3)
        serialized = json.dumps(report)
        for forbidden in (sentinel, "call_id", "command_sha256", "server_pid", "prompt_sha256", "final_workspace"):
            self.assertNotIn(forbidden, serialized)

    def test_two_real_stage_sources_are_bound_in_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "capture"
            (root / "tapes").mkdir(parents=True)
            path = root / "tapes/intervals.json"
            write_tape(path, "intervals", [tape_exchange()])
            scenario = manifest()
            scenario["tapes"]["intervals"] = sha256(path.read_bytes()).hexdigest()
            (root / "batch.json").write_text(json.dumps(scenario))
            for name, mode, _ in hosted.STAGES:
                implementation = root / name / "agents/1/implementation"
                implementation.mkdir(parents=True)
                (implementation / "intervals.py").write_text("# test fixture\n")
                (root / name / "run.json").write_text('{"hosted_tool_scope":"native-fixture-v1"}')
                (root / name / "result.json").write_text('{"state_after":"disabled"}')
                folder = root / "streams" / name
                folder.mkdir(parents=True)
                (folder / "intervals.jsonl").write_text(json.dumps({"type": "server_start",
                    "source": "chatgpt_responses" if mode == "record" else "tape"}) + "\n")
            def stage(directory, name, mode, workloads, tapes, *, authenticated_record, private_controls=False):
                self.assertEqual(authenticated_record, mode == "record")
                agent = {"model_to_tool": [{"shell_command_digest_checked": True}],
                         "local": {"started_ns": 20 if mode == "replay" else 1, "finished_ns": 10,
                                   "fixture_profile": None},
                         "stream": {"server_pid": 101, "server_start_ticks": 17 if mode == "replay" else 3},
                         "tcp_during_exchange": {"between_request_and_last_flush": 5}}
                return {"workloads": {"intervals": agent}, "kernel": {"agents": [{"both_signals_observed": True}]},
                        "loader_sha256": "a" * 64, "codex_version": "test-version"}
            with patch.object(hosted, "verify_run", side_effect=stage), patch.object(hosted, "bind_manifest"), \
                 patch.object(hosted, "check_acquisition"), patch.object(hosted, "compare_local", return_value={}), \
                 patch.object(hosted, "compare_stream_clocks", return_value=[]):
                self.assertTrue(hosted.verify_hosted(root)["ok"])
                imported = root.parent / "second-replay"
                shutil.copytree(root, imported, ignore=shutil.ignore_patterns("record-intervals"))
                ref_digest = sha256((root / "batch.json").read_bytes()).hexdigest()
                replay_manifest = {**manifest(hosted.STAGES[1:], imported=True), "tapes": scenario["tapes"],
                                   "reference_manifest_sha256": ref_digest}
                (imported / "batch.json").write_text(json.dumps(replay_manifest))
                self.assertTrue(hosted.verify_hosted(imported, root)["ok"])
                replay_manifest["reference_manifest_sha256"] = "f" * 64
                (imported / "batch.json").write_text(json.dumps(replay_manifest))
                with self.assertRaisesRegex(EvidenceError, "original hosted manifest"):
                    hosted.verify_hosted(imported, root)
                (root / "streams/replay-intervals-1/intervals.jsonl").write_text(
                    '{"type":"server_start","source":"local_responses"}\n')
                with self.assertRaisesRegex(EvidenceError, "wrong upstream"):
                    hosted.verify_hosted(root)
