"""A fully received, clipped shell result can precede a separate, witnessed listing failure."""
from copy import deepcopy
from hashlib import sha256
import io
import os
from pathlib import Path
import shlex
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_directory_result_fidelity import render_clipped
from benchmark_listing_sidecar import retry_witness
from benchmark_native_actions import action_row
from benchmark_protocol import NATIVE_PROFILE, STABLE_NATIVE_HOME_LAYOUT
from benchmark_relay import BenchmarkSession
from restricted_hook import digest
from test_benchmark_listing_sidecar import write_private
from test_benchmark_ls_clocks import SECOND, hook
from test_benchmark_native_fidelity import shell_call
from test_benchmark_relay import REASONING, REQUEST, SNAPSHOT, post, rows
from test_replay_api_transport import Response, frame, terminal


INSTANCE = "fixture__scheduler-231"
HEADER = "Process exited with code 0\nOutput:\n"
LISTING = ("total 4\ndrwxr-xr-x 2 user group 4096 Jan  2 09:10 .\n"
           "drwxr-xr-x 2 user group 4096 Jan  2 09:10 ..\n")


class ClippedPrefixRetryTests(unittest.TestCase):
    def capture(self, *, clipped=True):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        task = root / INSTANCE
        task.mkdir(mode=0o700)
        work = task / "work"
        work.mkdir(mode=0o700)
        self.paths = SimpleNamespace(instance=INSTANCE, task=task, work=work, workspace=work / "workspace",
                                     tape=task / "record-relay/tape.json")
        self.paths.workspace.mkdir(mode=0o700)
        for mode in ("record", "replay"):
            (task / (mode + "-relay")).mkdir(mode=0o700)
            (work / (mode + "-client")).mkdir(mode=0o700)
        commands = ["cat report.txt", "ls -la ."]
        self.calls = [shell_call("call_prefix_fixture", commands[0]), shell_call("call_listing_fixture", commands[1])]
        self.hooks, self.native, self.journals = {}, {}, {}
        statuses = {"record": [200, 200, 200], "replay": [200, 200, 409]}
        prefix = "X" * 5100 + "AAA" + "Y" * 5100
        for mode in ("record", "replay"):
            observed = [prefix if mode == "record" else prefix.replace("AAA", "BBB"),
                        LISTING if mode == "record" else LISTING.replace("09:10", "10:40")]
            first_visible = render_clipped(observed[0]) if clipped else "unclipped output from the tool\n"
            values = [HEADER + first_visible, HEADER + observed[1]]
            hooks, native = [], []
            for index, (cmd, call, stdout) in enumerate(zip(commands, self.calls, observed, strict=True)):
                second = 12 + 10 * index
                model_key = digest("request" + str(index))
                tool = dict(tool_name="Bash", tool_use_id=digest(call["call_id"]), tool_key=digest("tool" + str(index)),
                            command_sha256=sha256(cmd.encode()).hexdigest(), request_key=model_key)
                hooks.extend([hook("PreModelRequest", second - 4, request_key=model_key),
                              hook("PostModelRequest", second - 3, status="completed", error_present=False,
                                   request_key=model_key),
                              hook("PreToolUse", second - 2, **tool),
                              hook("PostToolUse", second + 2, **tool, tool_response_present=True)])
                item = dict(id=f"item_{index}", type="command_execution", status="in_progress")
                native.append(action_row({"type": "item.started", "item": item}, self.paths.workspace, second * SECOND))
                item.update(command=shlex.join(["/bin/bash", "-c", cmd]), exit_code=0,
                            status="completed", aggregated_output=stdout)
                native.append(action_row({"type": "item.completed", "item": item}, self.paths.workspace,
                                         (second + 1) * SECOND))
            hooks.append(hook("PreModelRequest", 29, request_key=digest("request2")))
            pid = 3201 if mode == "record" else 3202
            uid = os.getuid()
            lifetime = dict(exe="codex", uid=uid, pid=pid, start_ticks=800 + pid)
            for row in hooks:
                row.update(nearest_codex_ancestor=lifetime, uid=uid, euid=uid, policy=0, affinity=[2],
                           session_id="fixture-session")
            for row in [*hooks, *native]:
                observed_ns = row.get("entry_ns", row.get("ts_ns"))
                row["native_cpu"] = dict(root_pid=pid, root_start_ticks=lifetime["start_ticks"], processes=2,
                                         quantum_ns=10_000_000, sample_ns=observed_ns, cpu_ns=observed_ns // 4,
                                         observer_cpu_ns=10_000)
            self.native[mode], self.hooks[mode] = native, hooks
            self.write_native(mode)
            args = SimpleNamespace(mode=mode, workflow_profile=NATIVE_PROFILE, instance=INSTANCE, tape=self.paths.tape,
                                   workspace=self.paths.workspace, max_requests=3, phase="feasibility",
                                   retain_tool_results=mode == "record")
            if mode == "record":
                args.api_key_fd, writer = os.pipe()
                with os.fdopen(writer, "wb") as stream:
                    stream.write(b"fixture-key-for-benchmark")
                args.api_budget_ledger_fd = os.open(root / "ledger.jsonl", os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
                self.addCleanup(os.close, args.api_budget_ledger_fd)
            session = BenchmarkSession(args, io.StringIO())
            session.log("server_start", instance=INSTANCE, workflow_profile=NATIVE_PROFILE, uid=os.geteuid(),
                        source="tape" if mode == "replay" else "openai_responses_api")
            history = [{"role": "user", "content": "inspect the fixture"}]
            with patch("benchmark_stream.http.client.HTTPSConnection") as provider:
                for i, expected in enumerate(statuses[mode]):
                    decisions = self.calls[i:i + 1]
                    emitted = b"".join(frame("response.output_item.done", output_index=0, item=c) for c in decisions)
                    payload = emitted + terminal(model=SNAPSHOT, reasoning=REASONING, output=decisions)
                    provider.return_value.getresponse.return_value = Response(payload)
                    self.assertEqual(post(session, dict(REQUEST, input=history))[0], expected)
                    if decisions:
                        history.extend([self.calls[i], dict(type="function_call_output",
                                        call_id=self.calls[i]["call_id"], output=values[i])])
                self.assertEqual(session.finish(), mode == "record", rows(session))
                if mode == "replay":
                    provider.assert_not_called()
            self.journals[mode] = rows(session)
            self.write_journal(mode)
        write_private(task / "status.json", dict(instance_id=INSTANCE, stage="done", screening="accepted", client_cpu=2,
                      independent_grade="accepted", replay="failed", replay_reason="replay_relay_failed"))
        write_private(task / "record-verification.json", dict(ok=True, instance_id=INSTANCE,
                      workflow_profile=NATIVE_PROFILE, native_home_layout=STABLE_NATIVE_HOME_LAYOUT, model_requests=3,
                      recording_sha256=sha256(self.paths.tape.read_bytes()).hexdigest()))

    def write_journal(self, mode):
        write_private(self.paths.task / (mode + "-relay/journal.jsonl"), self.journals[mode], journal=True)

    def write_native(self, mode):
        directory = self.paths.work / (mode + "-client")
        write_private(directory / "native-tools.jsonl", self.native[mode], journal=True)
        write_private(directory / "hooks.jsonl", self.hooks[mode], journal=True)

    def test_strictly_received_equal_clipped_prefix_allows_only_the_later_witness(self):
        self.capture()
        recorded, replayed = self.journals["record"][2], self.journals["replay"][2]
        self.assertEqual(recorded["request_sha256"], replayed["request_sha256"])
        self.assertEqual(recorded["request_components"], replayed["request_components"])
        self.assertNotIn("sealed_directory_observations", replayed)
        self.assertNotEqual(self.native["record"][1]["output_sha256"], self.native["replay"][1]["output_sha256"])
        result = retry_witness(self.paths)
        self.assertIsNotNone(result)
        self.assertEqual(result["failed_exchange"], 2)
        self.assertEqual(result["call_id_sha256"], digest(self.calls[1]["call_id"]))
        self.assertEqual(result["strict_clipped_prefix_actions"], 1)
        self.assertRegex(result["strict_clipped_prefix_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(self.journals["replay"][-1]["outbound_post_attempts"], 0)

    def test_unclipped_equal_model_text_cannot_explain_different_native_output(self):
        self.capture(clipped=False)
        self.assertIsNone(retry_witness(self.paths))

    def test_each_stage_must_receive_the_exact_signed_clipped_result(self):
        self.capture()
        for mode in ("record", "replay"):
            original = deepcopy(self.journals[mode])
            for change in ("missing receiving request", "changed received result"):
                with self.subTest(mode=mode, change=change):
                    self.journals[mode] = deepcopy(original)
                    if change == "missing receiving request":
                        del self.journals[mode][2]
                    else:
                        self.journals[mode][2]["request_components"]["tool_results"][0]["output_sha256"] = "0" * 64
                    self.write_journal(mode)
                    self.assertIsNone(retry_witness(self.paths))
            self.journals[mode] = original
            self.write_journal(mode)

    def test_the_receiving_request_must_be_strict_and_preserve_the_result_in_later_history(self):
        self.capture()
        original = deepcopy(self.journals["replay"])
        for edit in ("projected receive", "later receipt"):
            with self.subTest(edit=edit):
                self.journals["replay"] = deepcopy(original)
                if edit == "projected receive":
                    self.journals["replay"][2]["historical_listing_observations"] = 1
                else:
                    previous = self.journals["replay"][-2]["request_components"]["tool_results"][0]
                    previous["output_sha256"] = "c" * 64
                self.write_journal("replay")
                self.assertIsNone(retry_witness(self.paths))

    def test_both_stages_require_the_matching_hook_and_native_exit(self):
        self.capture()
        for mode in ("record", "replay"):
            for bad in ("hook_id", "hook command", "native exit", "native root", "cpu sample", "hook affinity"):
                hooks = deepcopy(self.hooks[mode])
                native = deepcopy(self.native[mode])
                with self.subTest(mode=mode, incorrect=bad):
                    if bad == "hook_id":
                        self.hooks[mode][2]["tool_use_id"] = digest("different private failure")
                    elif bad == "hook command":
                        self.hooks[mode][3]["command_sha256"] = "4" * 64
                    elif bad == "native exit":
                        self.native[mode][1].update(exit_code=1, status="failed")
                    elif bad == "native root":
                        self.native[mode][1]["native_cpu"]["root_pid"] += 1
                    elif bad == "cpu sample":
                        del self.native[mode][1]["native_cpu"]["sample_ns"]
                    else:
                        self.hooks[mode][2]["affinity"] = [3]
                    self.write_native(mode)
                    self.assertIsNone(retry_witness(self.paths))
                self.hooks[mode], self.native[mode] = hooks, native
                self.write_native(mode)


if __name__ == "__main__":
    unittest.main()
