"""Exercise the offline retry gate against a sealed recording and a failed replay."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_listing_sidecar as gate
from benchmark_budget import encode_request
from benchmark_listing_model import model_stdout
from benchmark_practical_match import practical_request
from benchmark_protocol import NATIVE_PROFILE, STABLE_NATIVE_HOME_LAYOUT
from benchmark_tape import save_tape
from benchmark_tool_result_evidence import ToolResultEvidence
from restricted_hook import digest
from test_benchmark_native_fidelity import exchange, shell_call
from test_benchmark_relay import INSTANCE
from test_benchmark_sealed_ls import RUNTIME, runtime_listing


def sha(text):
    return sha256(text.encode()).hexdigest()


def write_private(path, data, *, journal=False):
    text = "".join(json.dumps(row) + "\n" for row in data) if journal else json.dumps(data)
    path.write_text(text)
    path.chmod(0o600)


class SidecarRetryTests(unittest.TestCase):
    def record_fixture(self, *, clipped=False, exit_code=0, command="ls -la ..", real_predicate=False,
                       listing=None):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        task = root / INSTANCE
        work = task / "work"
        task.mkdir(mode=0o711)
        work.mkdir(mode=0o700)
        self.paths = SimpleNamespace(task=task, instance=INSTANCE, work=work, workspace=work / "workspace",
                                     tape=task / "record-relay/tape.json")
        self.rec_journal = self.paths.tape.with_name("journal.jsonl")
        self.rep_journal = task / "replay-relay/journal.jsonl"
        self.native = {mode: work / (mode + "-client/native-tools.jsonl") for mode in ("record", "replay")}
        for directory in (self.paths.workspace, self.rec_journal.parent, self.rep_journal.parent,
                          self.native["record"].parent, self.native["replay"].parent):
            directory.mkdir(parents=True, mode=0o700)
        self.status = dict(instance_id=INSTANCE, stage="done", screening="accepted", independent_grade="accepted",
                           replay="failed", replay_reason="replay_relay_failed")
        write_private(task / "status.json", self.status)
        self.listing = listing if listing is not None else (
            "total 8\ndrwxr-xr-x 2 runner team 4096 Jan  2 09:10 .\n"
            "drwxr-xr-x 2 runner team 4096 Jan  2 09:10 ..\n")
        if clipped:
            self.listing += "an unchanged source line\n" * 600
        self.first, self.last = shell_call("call_greeting", "echo hello"), shell_call("call_listing", command)
        text_prefix = "Chunk ID: f1\nWall time: 0.04 seconds\nProcess exited with code 0\nOutput:\n"
        self.output = text_prefix.replace("code 0", f"code {exit_code}") + model_stdout(self.listing)
        first_output = {"type": "function_call_output", "call_id": self.first["call_id"],
                        "output": text_prefix + "hello\n"}
        last_output = {"type": "function_call_output", "call_id": self.last["call_id"], "output": self.output}
        initial = [{"role": "user", "content": "inspect the fixture"}]
        second = [*initial, self.first, first_output]
        third = [*second, self.last, last_output]
        inputs = [initial, second, third]
        turns = [exchange([self.first], prior=initial), exchange([self.last], prior=second),
                 exchange([], prior=third)]
        evidence = ToolResultEvidence()
        self.earlier = ToolResultEvidence()
        for index, (turn, items) in enumerate(zip(turns, inputs, strict=True)):
            request = {"input": items, "model": "gpt-6.2-sol", "stream": True}
            turn["request"], turn["request_components"] = practical_request(request, str(self.paths.workspace))
            evidence.observe(request, turn, index, self.paths.workspace)
            if index < 2:
                self.earlier.observe(request, turn, index, self.paths.workspace)
        save_tape(self.paths.tape, INSTANCE, turns, workflow_profile=NATIVE_PROFILE)
        self.seal = evidence.save(self.paths.tape, INSTANCE)
        self.verification = dict(ok=True, instance_id=INSTANCE, workflow_profile=NATIVE_PROFILE,
                                 native_home_layout=STABLE_NATIVE_HOME_LAYOUT, model_requests=len(turns),
                                 recording_sha256=sha256(self.paths.tape.read_bytes()).hexdigest())
        write_private(task / "record-verification.json", self.verification)
        owner = self.paths.tape.stat().st_uid
        start = dict(type="server_start", instance=INSTANCE, workflow_profile=NATIVE_PROFILE, uid=owner)
        recorded = [dict(type="exchange", index=i, request_components=turn["request_components"],
                         request_sha256=sha256(encode_request(turn["request"])).hexdigest())
                    for i, turn in enumerate(turns)]
        finish = dict(type="summary", requests=3, errors=0, expected=3, outbound_post_attempts=3, uid=owner,
                      ok=True, tool_result_evidence=self.seal)
        self.rec_rows = [dict(mode="record", **r) for r in
                         [dict(start, source="openai_responses_api"), *recorded, finish]]
        write_private(self.rec_journal, self.rec_rows, journal=True)
        replay_inputs = [*third[:-1], dict(last_output, output=self.output.replace("09:10", "10:40"))]
        _, observed = practical_request({"input": replay_inputs, "model": "gpt-6.2-sol", "stream": True},
                                        str(self.paths.workspace))
        error = dict(type="divergence", index=2, reason="request_signature_mismatch",
                     fields=["input[4]", "tool_results"], request_components=observed)
        self.rep_rows = [dict(mode="replay", **r) for r in
                         [dict(start, source="tape"), *recorded[:2], error,
                          dict(type="summary", ok=False, requests=2, expected=3, errors=1, outbound_post_attempts=0)]]
        write_private(self.rep_journal, self.rep_rows, journal=True)
        self.actions = {}
        for mode, output in (("record", self.listing), ("replay", self.listing.replace("09:10", "10:40"))):
            events = []
            for index, (cmd, body) in enumerate((("echo hello", "hello\n"), (command, output))):
                action = dict(kind="command_execution", item_id=f"item_{index}")
                code = exit_code if index == 1 else 0
                events.append(dict(action, event="item.started", ts_ns=10 * index + 1))
                events.append(dict(action, event="item.completed", ts_ns=10 * index + 2, command_sha256=sha(cmd),
                                   output_sha256=sha(body), exit_code=code, status="failed" if code else "completed"))
            self.actions[mode] = events
            write_private(self.native[mode], events, journal=True)
        if not real_predicate:
            self.candidate = self.enterContext(patch.object(gate, "listing_original_sha256", return_value=sha(self.listing)))
            self.reviewed = self.enterContext(patch.object(gate, "listing_candidate", return_value=False))

    def test_sealed_workspace_listing_passes_the_real_retry_preflight(self):
        self.record_fixture(command="ls -la .", real_predicate=True)
        self.assertEqual(gate.retry_eligibility(self.paths), "eligible")

    def test_clipped_workspace_listing_passes_the_real_retry_preflight(self):
        self.record_fixture(command="ls -la .; cat example.py", clipped=True, real_predicate=True)
        self.assertEqual(gate.retry_eligibility(self.paths), "eligible")

    def test_witness_is_bound_to_the_failed_call_and_survives_independent_rereading(self):
        self.record_fixture(command="ls -la .", real_predicate=True)
        original = self.rec_rows[-2]["request_components"]["tool_results"][-1]
        observed = self.rep_rows[-2]["request_components"]["tool_results"][-1]
        witness = gate.retry_witness(self.paths)
        self.assertIsInstance(witness, dict)
        self.assertEqual(witness["recording_sha256"], self.verification["recording_sha256"])
        self.assertEqual(witness["failed_exchange"], 2)
        self.assertEqual(witness["call_id_sha256"], digest(self.last["call_id"]))
        self.assertEqual(witness["original_result_sha256"], original["output_sha256"])
        self.assertEqual(witness["observed_result_sha256"], observed["output_sha256"])
        self.assertEqual(witness["capability"], "single_directory_exit_zero")
        self.assertRegex(witness["evidence_sha256"], r"^[0-9a-f]{64}$")
        encoded = json.dumps(witness)
        for private in ("Jan  2 09:10", self.last["call_id"], str(self.paths.workspace), "ls -la"):
            self.assertNotIn(private, encoded)
        self.assertEqual(gate.retry_witness(self.paths), witness)
        self.assertFalse(gate.supersedes_retry(witness, dict(witness)))

    def test_nonzero_witness_requires_the_original_source_and_failed_native_action(self):
        self.record_fixture(command="ls -la .; false", exit_code=1, real_predicate=True)
        witness = gate.retry_witness(self.paths)
        self.assertIsInstance(witness, dict)
        self.assertEqual(witness["capability"], "matched_nonzero_exit")
        self.assertFalse(gate.supersedes_retry(witness, dict(witness)))
        for path, rows, change in (
                (self.rec_journal, self.rec_rows, lambda r: r[-1]["tool_result_evidence"].update(complete=False)),
                (self.rep_journal, self.rep_rows, lambda r: r[0].update(workflow_profile="foreground-shell-v2")),
                (self.rep_journal, self.rep_rows, lambda r: r[-1].update(requests=False)),
                (self.native["record"], self.actions["record"], lambda r: r[-1].update(exit_code=0)),
        ):
            with self.subTest(path=path.name):
                altered = deepcopy(rows)
                change(altered)
                write_private(path, altered, journal=True)
                self.assertIsNone(gate.retry_witness(self.paths))
                write_private(path, rows, journal=True)
        self.paths.tape.with_name("tool-results.json").unlink()
        self.assertIsNone(gate.retry_witness(self.paths))

    def test_multiple_runtime_listings_have_an_independently_identified_capability(self):
        source = runtime_listing(RUNTIME, "09:10") + runtime_listing(RUNTIME + "/bin", "09:10")
        self.record_fixture(command=f"ls -la {RUNTIME}; ls -la {RUNTIME}/bin", listing=source,
                            real_predicate=True)
        witness = gate.retry_witness(self.paths)
        self.assertIsInstance(witness, dict)
        self.assertEqual(witness["capability"], "multiple_listings")
        self.assertFalse(gate.supersedes_retry(witness, dict(witness)))

    def archive_replay(self):
        stamp = "prior-1800000000000000000"
        archive, work = self.paths.task / stamp, self.paths.work / stamp
        archive.mkdir(mode=0o700)
        work.mkdir(mode=0o700)
        (archive / "replay-relay").mkdir(mode=0o700)
        (work / "replay-client").mkdir(mode=0o700)
        write_private(archive / "status.json", self.status)
        write_private(archive / "replay-relay/journal.jsonl", self.rep_rows, journal=True)
        write_private(work / "replay-client/native-tools.jsonl", self.actions["replay"], journal=True)
        return archive

    def test_same_observed_failure_requires_evidence_for_a_newly_supported_capability(self):
        self.record_fixture(command="ls -la .; false", exit_code=1, real_predicate=True)
        archive = self.archive_replay()
        previous = gate.retry_witness(self.paths, archive=archive, capabilities="v1")
        current = gate.retry_witness(self.paths)
        self.assertIsInstance(previous, dict)
        self.assertEqual(previous["matcher_policy"], "v1")
        self.assertEqual(current["matcher_policy"], "current")
        self.assertEqual(previous["capability"], current["capability"])
        self.assertEqual(previous["observed_result_sha256"], current["observed_result_sha256"])
        self.assertTrue(gate.supersedes_retry(previous, current))
        self.assertFalse(gate.supersedes_retry(current, current))
        self.assertIsNone(gate.retry_witness(self.paths, archive=archive.parent, capabilities="v1"))
        for field, value in (("recording_sha256", "3" * 64), ("observed_result_sha256", "4" * 64),
                             ("call_id_sha256", "5" * 64), ("capability", "multiple_listings"),
                             ("matcher_policy", "unreviewed"), ("failed_exchange", True),
                             ("evidence_sha256", "6" * 64)):
            with self.subTest(field=field):
                self.assertFalse(gate.supersedes_retry(previous, {**current, field: value}))
        write_private(archive / "status.json", {**self.status, "replay": "passed"})
        self.assertIsNone(gate.retry_witness(self.paths, archive=archive, capabilities="v1"))

    def test_relabelling_unchanged_successful_listing_as_a_new_policy_does_not_allow_retry(self):
        self.record_fixture(command="ls -la .", real_predicate=True)
        previous = gate.retry_witness(self.paths, archive=self.archive_replay(), capabilities="v1")
        current = gate.retry_witness(self.paths)
        self.assertIsInstance(previous, dict)
        self.assertEqual(previous["capability"], current["capability"])
        self.assertFalse(gate.supersedes_retry(previous, current))

    def test_only_authenticated_changed_shell_result_can_start_a_diagnostic_retry(self):
        self.record_fixture()
        self.assertEqual(gate.retry_eligibility(self.paths), "eligible")
        self.assertTrue(gate.eligible_retry(self.paths))
        call, raw, workspace = self.candidate.call_args.args
        self.assertEqual(call["call_id"], self.last["call_id"])
        self.assertEqual(json.loads(call["arguments"]), {"cmd": "ls -la .."})
        self.assertEqual(raw, self.output)
        self.assertEqual(Path(workspace), self.paths.workspace)

    def test_replay_must_be_offline_and_have_exactly_one_changed_result(self):
        self.record_fixture()
        for edit in ("source", "outbound", "field", "wrong position", "earlier result", "wrong prior signature"):
            with self.subTest(edit=edit):
                rows = deepcopy(self.rep_rows)
                if edit == "source":
                    rows[0]["source"] = "openai_responses_api"
                elif edit == "outbound":
                    rows[-1]["outbound_post_attempts"] = 1
                elif edit == "field":
                    rows[-2]["fields"].append("environment.permissions")
                elif edit == "wrong position":
                    rows[-2]["fields"][0] = "input[2]"
                elif edit == "earlier result":
                    rows[-2]["request_components"]["tool_results"][0]["output_sha256"] = "1" * 64
                else:
                    rows[1]["request_sha256"] = "1" * 64
                write_private(self.rep_journal, rows, journal=True)
                self.assertFalse(gate.eligible_retry(self.paths))

    def test_native_receipts_must_bind_the_command_exit_and_full_recorded_output(self):
        self.record_fixture()
        for mode, action_index, key, value in (
                ("record", -1, "output_sha256", sha("other output")),
                ("replay", -1, "command_sha256", sha("different invocation")),
                ("replay", -1, "exit_code", 7),
                ("replay", -1, "output_sha256", sha(self.listing)),
                ("replay", 1, "output_sha256", sha("unrelated earlier action"))):
            with self.subTest(mode=mode, key=key, index=action_index):
                rows = deepcopy(self.actions[mode])
                rows[action_index][key] = value
                write_private(self.native[mode], rows, journal=True)
                self.assertFalse(gate.eligible_retry(self.paths))
                write_private(self.native[mode], self.actions[mode], journal=True)

    def test_inapplicable_shared_predicate_keeps_retry_closed(self):
        self.record_fixture()
        self.candidate.return_value = None
        self.assertFalse(gate.eligible_retry(self.paths))
        self.candidate.assert_called_once()
        self.reviewed.assert_called_once()

    def test_reviewed_clipped_body_can_schedule_retry_with_distinct_full_native_digests(self):
        self.record_fixture(clipped=True)
        self.candidate.return_value = None
        self.reviewed.return_value = True
        self.assertIn("chars truncated", self.output)
        self.assertNotEqual(sha(model_stdout(self.listing)), self.actions["record"][-1]["output_sha256"])
        self.assertEqual(gate.retry_eligibility(self.paths), "eligible")
        self.assertEqual(self.reviewed.call_args.args[1], self.output)
        for key, invalid in (("output_sha256", ""), ("output_sha256", sha(self.listing)),
                             ("command_sha256", sha("different command")), ("exit_code", 2)):
            with self.subTest(field=key, value=invalid):
                rows = deepcopy(self.actions["replay"])
                rows[-1][key] = invalid
                write_private(self.native["replay"], rows, journal=True)
                self.assertFalse(gate.eligible_retry(self.paths))

    def test_nonzero_shell_exit_must_agree_in_model_output_and_both_native_receipts(self):
        self.record_fixture(exit_code=1)
        self.assertIn("Process exited with code 1", self.output)
        self.assertEqual(self.rep_rows[-2]["request_components"]["tool_results"][-1]["status"], "executed_failure")
        self.assertEqual(gate.retry_eligibility(self.paths), "eligible")
        for mode in ("record", "replay"):
            with self.subTest(mode=mode):
                rows = deepcopy(self.actions[mode])
                rows[-1]["exit_code"] = 0
                rows[-1]["status"] = "completed"
                write_private(self.native[mode], rows, journal=True)
                self.assertFalse(gate.eligible_retry(self.paths))
                write_private(self.native[mode], self.actions[mode], journal=True)

    def test_eligible_recording_and_source_bound_sidecar_are_both_required(self):
        self.record_fixture()
        for path, data, key, value in (
                (self.paths.task / "status.json", self.status, "screening", "rejected"),
                (self.paths.task / "record-verification.json", self.verification, "recording_sha256", "0" * 64)):
            with self.subTest(key=key):
                write_private(path, {**data, key: value})
                self.assertFalse(gate.eligible_retry(self.paths))
                write_private(path, data)
        rows = deepcopy(self.rec_rows)
        rows[-1]["tool_result_evidence"]["sidecar_sha256"] = "0" * 64
        write_private(self.rec_journal, rows, journal=True)
        self.assertFalse(gate.eligible_retry(self.paths))

    def test_retained_earlier_result_cannot_substitute_for_the_missing_divergent_result(self):
        self.record_fixture()
        self.paths.tape.with_name("tool-results.json").unlink()
        summary = self.earlier.save(self.paths.tape, INSTANCE)
        self.assertEqual(summary["retained_results"], 1)
        self.assertEqual(summary["eligible_results"], 2)
        rows = deepcopy(self.rec_rows)
        rows[-1]["tool_result_evidence"] = summary
        write_private(self.rec_journal, rows, journal=True)
        self.assertFalse(gate.eligible_retry(self.paths))


class ProjectedPrefixWitnessTests(unittest.TestCase):
    def setUp(self):
        import io
        import os
        from benchmark_relay import BenchmarkSession
        from test_benchmark_directory_fidelity import HEADER, RECORD_BODY, REPLAY_BODY
        from test_benchmark_relay import post, rows

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        task = root / INSTANCE
        task.mkdir(mode=0o711)
        work = task / "work"
        work.mkdir(mode=0o700)
        self.paths = SimpleNamespace(task=task, instance=INSTANCE, work=work, workspace=work / "workspace",
                                     tape=task / "record-relay/tape.json")
        journal_path = self.paths.tape.with_name("journal.jsonl")
        self.replay_path = task / "replay-relay/journal.jsonl"
        for directory in (self.paths.workspace, journal_path.parent, self.replay_path.parent):
            directory.mkdir(mode=0o700)
        commands = ["ls -la .", "ls -la /opt/cse506-offline/bin; false"]
        self.calls = [shell_call(f"call_directory_{i}", cmd) for i, cmd in enumerate(commands)]
        native = {"record": [RECORD_BODY, RECORD_BODY],
                  "replay": [REPLAY_BODY, REPLAY_BODY.replace("1000", "1001")]}
        histories = {}
        self.actions = {}
        for mode, bodies in native.items():
            histories[mode] = [[{"role": "user", "content": "inspect both directories"}]]
            events = []
            for i, (call, body, cmd) in enumerate(zip(self.calls, bodies, commands, strict=True)):
                output = HEADER.replace("code 0", f"code {i}") + body
                result = {"type": "function_call_output", "call_id": call["call_id"], "output": output}
                histories[mode].append([*histories[mode][-1], call, result])
                events.extend([dict(event="item.started", item_id=f"item_{i}", kind="command_execution", ts_ns=i * 10 + 1),
                               dict(event="item.completed", item_id=f"item_{i}", kind="command_execution",
                                    ts_ns=i * 10 + 2, status="failed" if i else "completed", exit_code=i,
                                    command_sha256=sha(cmd), output_sha256=sha(body))])
            self.actions[mode] = events
            (work / (mode + "-client")).mkdir(mode=0o700)
            write_private(work / (mode + "-client/native-tools.jsonl"), events, journal=True)
        evidence, turns, records = ToolResultEvidence(), [], []
        for i, items in enumerate(histories["record"]):
            turn = exchange(self.calls[i:i + 1], prior=items)
            request = dict(input=items, model="gpt-6.2-sol", stream=True)
            turn["request"], turn["request_components"] = practical_request(request, self.paths.workspace)
            evidence.observe(request, turn, i, self.paths.workspace)
            turns.append(turn)
            records.append(dict(mode="record", type="exchange", index=i, request_components=turn["request_components"],
                                request_sha256=sha256(encode_request(turn["request"])).hexdigest()))
        save_tape(self.paths.tape, INSTANCE, turns, workflow_profile=NATIVE_PROFILE)
        seal = evidence.save(self.paths.tape, INSTANCE)
        start = dict(type="server_start", instance=INSTANCE, workflow_profile=NATIVE_PROFILE, uid=os.geteuid())
        write_private(journal_path, [dict(start, mode="record", source="openai_responses_api"), *records,
                                     dict(type="summary", mode="record", uid=os.geteuid(), requests=3, expected=3,
                                          errors=0, ok=True, outbound_post_attempts=3, tool_result_evidence=seal)],
                      journal=True)
        write_private(task / "status.json", dict(instance_id=INSTANCE, stage="done", screening="accepted",
                      independent_grade="accepted", replay="failed", replay_reason="replay_relay_failed"))
        write_private(task / "record-verification.json", dict(instance_id=INSTANCE, ok=True,
                      recording_sha256=sha256(self.paths.tape.read_bytes()).hexdigest(), model_requests=len(turns),
                      workflow_profile=NATIVE_PROFILE, native_home_layout=STABLE_NATIVE_HOME_LAYOUT))
        self.journals = []
        for enabled, expected_status in ((False, [200, 409]), (True, [200, 200, 409])):
            with self.paths.tape.with_name("tool-results.json").open("rb") as sidecar, journal_path.open("rb") as record:
                args = SimpleNamespace(mode="replay", workflow_profile=NATIVE_PROFILE, max_requests=3, instance=INSTANCE,
                                       workspace=self.paths.workspace, tape=self.paths.tape, compare_retained_directories=enabled,
                                       tool_results_fd=sidecar.fileno(), record_journal_fd=record.fileno())
                replay = BenchmarkSession(args, io.StringIO())
                replay.log("server_start", source="tape", instance=INSTANCE, workflow_profile=NATIVE_PROFILE,
                           uid=os.geteuid(), **({"sealed_directory_comparison": True} if enabled else {}))
                for i, expected in enumerate(expected_status):
                    request = dict(input=histories["replay"][i], model="gpt-6.2-sol", stream=True)
                    self.assertEqual(post(replay, request)[0], expected)
                self.assertFalse(replay.finish())
                self.journals.append(rows(replay))
        self.projected = self.journals[1]
        self.assertEqual(self.projected[-1]["outbound_post_attempts"], 0)
        self.assertEqual(self.projected[-1]["sealed_directory_projected_exchanges"], 1)
        self.assertEqual(self.projected[-2]["residual_fields"], ["input[4]", "tool_results"])

    def test_later_divergence_advances_after_a_real_verified_listing_projection(self):
        from restricted_hook import digest
        archive = self.paths.task / "prior-1780000000000000000"
        work_archive = self.paths.work / archive.name
        for directory in (archive, archive / "replay-relay", work_archive, work_archive / "replay-client"):
            directory.mkdir(mode=0o700)
        write_private(archive / "status.json", json.loads((self.paths.task / "status.json").read_bytes()))
        write_private(work_archive / "replay-client/native-tools.jsonl", self.actions["replay"][:2], journal=True)
        write_private(archive / "replay-relay/journal.jsonl", self.journals[0], journal=True)
        first = gate.retry_witness(self.paths, archive=archive, capabilities="v1")
        self.assertIsNotNone(first)
        write_private(self.replay_path, self.projected, journal=True)
        later = gate.retry_witness(self.paths)
        self.assertIsNotNone(later)
        self.assertEqual(later["failed_exchange"], 2)
        self.assertEqual(later["call_id_sha256"], digest(self.calls[1]["call_id"]))
        self.assertEqual(later["capability"], "matched_nonzero_exit")
        self.assertEqual(first["matcher_policy"], "v1")
        self.assertEqual(later["recording_sha256"], first["recording_sha256"])
        self.assertTrue(gate.supersedes_retry(first, later))
        self.assertFalse(gate.supersedes_retry(later, first))
        self.assertFalse(gate.supersedes_retry(later, later))
        altered = deepcopy(self.actions["replay"])
        altered[1]["output_sha256"] = sha("a different actual first command output")
        write_private(self.paths.work / "replay-client/native-tools.jsonl", altered, journal=True)
        self.assertIsNone(gate.retry_witness(self.paths))

    def test_edited_prefix_count_minute_digest_or_residual_position_cannot_advance(self):
        for edit in ("count", "changed fields", "minute", "native digest", "residual"):
            with self.subTest(edit=edit):
                rows = deepcopy(self.projected)
                detail, = rows[2]["sealed_directory_observations"]
                if edit == "count":
                    rows[-1]["sealed_directory_projected_exchanges"] = 2
                elif edit == "changed fields":
                    detail["changed_fields"] += 1
                elif edit == "minute":
                    detail["observed_minutes"][0] = "23:59"
                elif edit == "native digest":
                    detail["current_raw_sha256"] = "0" * 64
                else:
                    rows[-2]["residual_fields"][0] = "input[2]"
                write_private(self.replay_path, rows, journal=True)
                self.assertIsNone(gate.retry_witness(self.paths))

    def test_a_projected_prefix_requires_the_observed_native_outcome(self):
        write_private(self.replay_path, self.projected, journal=True)
        path = self.paths.work / "replay-client/native-tools.jsonl"
        for mode in ("missing", "altered"):
            with self.subTest(mode=mode):
                events = deepcopy(self.actions["replay"])
                if mode == "missing":
                    del events[:2]
                else:
                    events[1]["output_sha256"] = sha("different native prefix output")
                write_private(path, events, journal=True)
                self.assertIsNone(gate.retry_witness(self.paths))


if __name__ == "__main__":
    unittest.main()
