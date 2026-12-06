"""Bind recorded model choices to actual native actions, without network or subprocesses."""
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_native_catalog
import test_benchmark_native_metrics as cpu_fixture
import test_benchmark_trial_fidelity as stream_fixture
from benchmark_native_fidelity import bind_native_actions, model_tool_groups, verify_pair, verify_record
from benchmark_practical_match import practical_request
from benchmark_tape import save_tape
from replay_tape import make_exchange, request_signature
from restricted_hook import digest


PATCH = "*** Begin Patch\n*** Update File: example.py\n@@\n-old\n+new\n*** End Patch"
COMMAND = "cat example.py"


def sha(text):
    return sha256(text.encode()).hexdigest()


def shell_call(ident, command):
    return {"type": "function_call", "name": "exec_command", "id": "fc_" + ident,
            "call_id": ident, "arguments": json.dumps({"cmd": command})}


def direct_call(ident, patch=PATCH):
    return {"type": "custom_tool_call", "name": "apply_patch", "id": "ct_" + ident,
            "call_id": ident, "input": patch}


def exchange(calls, *, prior=None):
    request = {"input": prior if prior is not None else "fix the example", "model": "gpt-6.2-sol", "stream": True}
    events = [{"type": "response.output_item.done", "output_index": i, "item": call}
              for i, call in enumerate(calls)]
    events.append({"type": "response.completed", "response": {
        "id": "resp_fixture", "model": request["model"], "status": "completed", "output": calls,
        "usage": stream_fixture.TOKEN_COUNTS, "reasoning": stream_fixture.REASONING}})
    frames = [(i + 1, ("data: " + json.dumps(event) + "\n\n").encode()) for i, event in enumerate(events)]
    if prior is None:
        return make_exchange(request_signature(request, public_api=True), frames, private_controls=True)
    signature, components = practical_request(request, "/tmp/example-workspace")
    value = make_exchange(signature, frames, private_controls=True)
    value["request_components"] = components
    return value


def patch_action(path="example.py"):
    return {"kind": "file_change", "status": "completed", "change_count": 1,
            "changes_sha256": sha(json.dumps([[path, "update"]], separators=(",", ":")))}


def command_action(command=COMMAND, *, status="completed", code=0):
    return {"kind": "command_execution", "status": status, "exit_code": code,
            "command_sha256": sha(command), "output_sha256": sha("command output")}


def bind(rounds, observed, *, hooks=None, outcomes=None):
    groups = model_tool_groups([exchange(calls) for calls in rounds])
    if hooks is None:
        hooks = [[] for _ in rounds]
    if outcomes is None:
        outcomes = [{} for _ in rounds]
    return bind_native_actions(groups, observed, hooks, outcomes)


class NativeFidelityTests(unittest.TestCase):
    def test_direct_patch_effect_without_tool_hook(self):
        counts, sequence = bind([[direct_call("call_direct")]], [[patch_action()]])
        self.assertEqual(counts["tool_calls"], 1)
        self.assertEqual(counts["direct_patch_actions"], 1)
        self.assertEqual(counts["intercepted_patch_actions"], 0)
        self.assertEqual(len(sequence), 1)

    def test_intercepted_shell_patch_counts_only_actual_file_change(self):
        command = "apply_patch <<'PATCH'\n" + PATCH + "\nPATCH"
        counts, sequence = bind(
            [[shell_call("call_read", COMMAND)], [shell_call("call_edit", command)]],
            [[command_action()], [patch_action()]],
        )
        self.assertEqual(counts["shell_actions"], 1)
        self.assertEqual(counts["patch_actions"], 1)
        self.assertEqual(counts["intercepted_patch_actions"], 1)
        self.assertEqual(counts["direct_patch_actions"], 0)
        self.assertEqual(len(sequence), 2)

    def test_bound_pre_execution_denial_is_not_a_completed_action(self):
        calls = [shell_call("call_denied", "command-not-allowed"), shell_call("call_read", COMMAND)]
        counts, sequence = bind([calls], [[command_action()]],
                                outcomes=[{digest("call_denied"): "pre_execution_denied"}])
        self.assertEqual(counts["nonexecuted_decisions"], 1)
        self.assertEqual(counts["tool_calls"], 1)
        self.assertEqual(len(sequence), 1)

    def test_unknown_outcome_or_wrong_call_id_cannot_explain_an_absent_action(self):
        calls = [shell_call("call_missing", "first"), shell_call("call_done", COMMAND)]
        for receipts in ({}, {digest("call_missing"): "unknown"},
                         {digest("call_missing"): "executed_failure"},
                         {digest("other"): "pre_execution_denied"}):
            with self.subTest(receipts=receipts), self.assertRaises(ValueError):
                bind([calls], [[command_action()]], outcomes=[receipts])

    def test_command_or_patch_effect_drift_is_rejected(self):
        for call, observed in ((shell_call("call_read", COMMAND), command_action("different")),
                               (direct_call("call_edit"), patch_action("other.py")),
                               (shell_call("call_read", COMMAND), patch_action())):
            with self.subTest(call=call["call_id"], observed=observed), self.assertRaises(ValueError):
                bind([[call]], [[observed]])

    def test_actions_cannot_be_borrowed_from_adjacent_model_turns(self):
        with self.assertRaises(ValueError):
            bind([[shell_call("call_read", COMMAND)], [direct_call("call_edit")]],
                 [[patch_action()], [command_action()]])

    def test_tool_hook_digest_cannot_contradict_model_and_actual_action(self):
        hook = {"call_id_sha256": digest("call_read"), "decision": "allow", "decision_sha256": sha("other")}
        with self.assertRaises(ValueError):
            bind([[shell_call("call_read", COMMAND)]], [[command_action()]], hooks=[[hook]])

    def test_real_failed_shell_remains_an_executed_action(self):
        counts, sequence = bind([[shell_call("call_read", COMMAND)]],
                                [[command_action(status="failed", code=1)]])
        self.assertEqual(counts["shell_actions"], 1)
        self.assertEqual(counts["nonexecuted_decisions"], 0)
        self.assertEqual(len(sequence), 1)

    def test_reported_tool_result_cannot_contradict_real_shell_exit_or_patch_status(self):
        examples = (
            (shell_call("call_read", COMMAND), command_action(status="failed", code=9), "executed_success"),
            (direct_call("call_edit"), patch_action(), "executed_failure"),
        )
        for call, action, status in examples:
            with self.subTest(kind=action["kind"]), self.assertRaises(ValueError):
                bind([[call]], [[action]], outcomes=[{digest(call["call_id"]): status}])


class NativePairFidelityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.tape = root / "tape.json"
        catalog_bytes = b'{"models":[{"slug":"offline-fixture","apply_patch_tool_type":"freeform"}]}'
        catalog_sha256 = sha256(catalog_bytes).hexdigest()
        catalog_pin = patch.object(benchmark_native_catalog, "CATALOG_SHA256", catalog_sha256)
        catalog_pin.start()
        self.addCleanup(catalog_pin.stop)
        opening = direct_call("call_patch")
        returned = {"type": "custom_tool_call_output", "call_id": "call_patch", "output": "Success"}
        turns = [exchange([opening], prior=[]), exchange([], prior=[opening, returned])]
        instance = stream_fixture.INSTANCE
        inventory, row = stream_fixture.candidate_row(instance)
        image, grader = stream_fixture.grading_pins(inventory, row)
        save_tape(self.tape, instance, turns, workflow_profile="native-tools-v3")
        self.args = {}
        for mode in ("record", "replay"):
            work = root / mode
            work.mkdir()
            (work / "native-catalog.json").write_bytes(catalog_bytes)
            hooks, items = cpu_fixture.patch_trace()
            pid = 212 if mode == "record" else 213
            for item in items:
                item["native_cpu"]["root_pid"] = pid
                if item["event"] == "item.completed":
                    item.update(patch_action())
            for h in hooks:
                h["native_cpu"]["root_pid"] = pid
                h.update(uid=1000, euid=1000, policy=0, affinity=[2], model=stream_fixture.MODEL,
                         nearest_codex_ancestor={"pid": pid, "uid": 1000, "exe": "codex", "start_ticks": 9601})
            begin, end = cpu_fixture.START, cpu_fixture.END
            metrics = cpu_fixture.metrics.summarize_rows(hooks, items, begin, end)
            client = dict(ok=True, model=stream_fixture.MODEL, effort="medium", mode="standard", timed_out=False,
                          returncode=0, pid=pid, uid=1000, policy=0, cpu=2, codex_sha256="a" * 64,
                          started_ns=begin, finished_ns=end, workflow_profile="native-tools-v3",
                          catalog_sha256=catalog_sha256,
                          model_requests=len(turns), actions=[patch_action()], events=[h["event"] for h in hooks],
                          **metrics)
            self.args[mode + "_client"] = client
            self.args[mode + "_hooks"] = stream_fixture.write_rows(work / "hooks.jsonl", hooks)
            stream_fixture.write_rows(work / "native-tools.jsonl", items)
            rows = stream_fixture.journal(mode, turns, delay=30)
            rows[0]["workflow_profile"] = "native-tools-v3"
            for i, start_ms in enumerate((50, 300)):
                rows[i + 1].update(request_ns=start_ms * cpu_fixture.MS, complete_ns=start_ms * cpu_fixture.MS + 60,
                                   request_components=turns[i]["request_components"])
            self.args[mode + "_journal"] = stream_fixture.write_rows(work / "journal.jsonl", rows)
            self.args[mode + "_grade"] = dict(instance_id=instance, status="accepted", base_commit=row["base_commit"],
                grader_commit=grader["commit"], dataset_revision=inventory["revision"],
                image_manifest=image["platform_manifest_digest"],
                official_run_id="pilot-" + ("c" if mode == "record" else "d") * 32,
                patch_sha256="e" * 64, patch_bytes=22,
                tests={k: {"expected": 1, "passed": 1, "failed": 0} for k in ("FAIL_TO_PASS", "PASS_TO_PASS")})

    def verify(self):
        return verify_pair(stream_fixture.INSTANCE, self.tape, **self.args)

    def test_patch_only_pair_has_real_transitions_and_no_shell_exits(self):
        report = self.verify()
        self.assertTrue(report["ok"])
        self.assertEqual(report["matching_tool_calls"], 1)
        self.assertEqual(report["matching_direct_patch_actions"], 1)
        self.assertEqual(report["matching_exit_codes"], 0)
        self.assertEqual(report["replay_outbound_requests"], 0)
        recording = verify_record(stream_fixture.INSTANCE, self.tape,
                                  **{k: v for k, v in self.args.items() if k.startswith("record_")})
        self.assertEqual(recording["recording_sha256"], report["recording_sha256"])
        self.assertEqual(recording["direct_patch_actions"], 1)
        self.assertEqual(recording["shell_actions"], 0)

    def test_rejects_overstated_cpu_coverage(self):
        self.args["record_client"]["tool_cpu_ns"] += 1
        with self.assertRaises(ValueError):
            self.verify()

    def test_native_home_layout_is_validated_for_records_and_pairs(self):
        fields = {k: v for k, v in self.args.items() if k.startswith("record_")}
        def recording():
            return verify_record(stream_fixture.INSTANCE, self.tape, **fields)

        self.assertNotIn("native_home_layout", self.verify())
        for side in ("record_client", "replay_client"):
            self.args[side]["native_home_layout"] = "stable-private-tmp-v1"
            with self.assertRaisesRegex(ValueError, "layout changed"):
                self.verify()
            del self.args[side]["native_home_layout"]
        for side in ("record_client", "replay_client"):
            self.args[side]["native_home_layout"] = "stable-private-tmp-v1"
        self.assertEqual(recording()["native_home_layout"], "stable-private-tmp-v1")
        self.assertEqual(self.verify()["native_home_layout"], "stable-private-tmp-v1")
        for unknown in ("other", None):
            self.args["record_client"]["native_home_layout"] = unknown
            with self.assertRaisesRegex(ValueError, "unknown native home layout"):
                recording()

    def test_original_summary_may_omit_digest_only_when_archived_catalog_matches_pin(self):
        client = self.args["record_client"]
        del client["catalog_sha256"]
        record_args = {k: v for k, v in self.args.items() if k.startswith("record_")}

        def recording():
            return verify_record(stream_fixture.INSTANCE, self.tape, **record_args)

        checks = (recording, self.verify)
        for check in checks:
            with self.subTest(entry=check.__name__):
                self.assertTrue(check()["ok"])
        client["catalog_sha256"] = "0" * 64
        for check in checks:
            with self.subTest(entry=check.__name__, mismatch="summary"), self.assertRaisesRegex(ValueError, "catalog"):
                check()
        del client["catalog_sha256"]
        (self.args["record_hooks"].parent / "native-catalog.json").write_bytes(b'{"models":[]}')
        for check in checks:
            with self.subTest(entry=check.__name__, mismatch="archive"), self.assertRaisesRegex(ValueError, "catalog"):
                check()

    def test_rejects_substituted_catalog_despite_matching_client_receipt(self):
        archive = self.args["replay_hooks"].parent / "native-catalog.json"
        changed = b'{"models":[]}'
        archive.write_bytes(changed)
        for digest in (self.args["record_client"]["catalog_sha256"], sha256(changed).hexdigest()):
            self.args["replay_client"]["catalog_sha256"] = digest
            with self.subTest(receipt=digest), self.assertRaisesRegex(ValueError, "catalog"):
                self.verify()

    def test_rejects_unmatched_signed_replay_component(self):
        journal_path = self.args["replay_journal"]
        rows = [json.loads(line) for line in journal_path.read_text().splitlines()]
        rows[2]["request_components"]["tool_results"][0]["output_sha256"] = "f" * 64
        stream_fixture.write_rows(journal_path, rows)
        with self.assertRaises(ValueError):
            self.verify()
