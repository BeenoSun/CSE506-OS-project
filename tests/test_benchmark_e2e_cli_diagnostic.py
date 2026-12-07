from contextlib import redirect_stderr
import hashlib
import io
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_client
import benchmark_native_session as native
import benchmark_trial as trial
from benchmark_e2e_cli_diagnostic import parse_commands
from benchmark_protocol import NATIVE_PROFILE, STABLE_NATIVE_HOME_LAYOUT


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def completed(command, output, code=0):
    return {"type": "item.completed", "item": {"type": "command_execution", "id": "item_1",
            "status": "completed" if code == 0 else "failed", "exit_code": code,
            "command": shlex.join(["/bin/bash", "-c", command]), "aggregated_output": output}}


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.workspace = self.root / "workspace"
        self.run = self.root / "run"
        self.workspace.mkdir(mode=0o700)
        self.run.mkdir(mode=0o700)
        self.prompt = self.root / "prompt"
        self.prompt.write_text("fixed fixture")
        self.cmd = "echo fixture"
        self.key = sha(self.cmd)

    def observe(self, events, *, targets=None, evaluate=True, run_dir=None):
        stream = io.BytesIO(b"".join(json.dumps(event).encode() + b"\n" for event in events))
        opts = {"diagnose_shell_commands": targets} if targets is not None else {}
        with patch.object(native, "sample_tree", return_value={"root_pid": 123}):
            native.observe_output(stream, run_dir or self.run, self.workspace, 123, {}, evaluation=evaluate, **opts)

    def test_observer_captures_one_actual_completion_per_selected_digest(self):
        second = "echo second"
        content = "public line one\npublic line two\n"
        start = {"type": "item.started", "item": {"type": "command_execution", "id": "item_1", "status": "in_progress"}}
        self.observe([start, completed("echo unrelated", "discard this output"), completed(self.cmd, content, 2),
                      completed(self.cmd, "second result cannot replace first"), completed(second, "selected")],
                     targets=(self.key, sha(second)))
        files = sorted(self.run.glob("diagnostic-shell-*.json"))
        self.assertEqual(len(files), 2)
        path = self.run / ("diagnostic-shell-" + self.key + ".json")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.stat().st_nlink, 1)
        self.assertEqual(json.loads(path.read_bytes()), {"output": content, "command_sha256": self.key,
                         "output_sha256": sha(content), "exit_code": 2})
        all_files = b"".join(f.read_bytes() for f in self.run.iterdir())
        self.assertNotIn(b"discard this output", all_files)
        self.assertNotIn(b"second result cannot replace first", all_files)

    def test_non_diagnostic_or_unsafe_results_leave_no_raw_bytes(self):
        self.observe([completed(self.cmd, "no capture by default")])
        self.observe([completed(self.cmd, "not an evaluation")], targets=(self.key,), evaluate=False)
        self.observe([completed(self.cmd, "authorization: Bearer sensitive-placeholder"),
                      completed(self.cmd, "<permissions_instructions>private</permissions_instructions>"),
                      completed(self.cmd, "x" * 32769)], targets=(self.key,))
        self.assertEqual(list(self.run.glob("diagnostic-shell-*.json")), [])
        self.assertNotIn(b"sensitive-placeholder", (self.run / "native-tools.jsonl").read_bytes())

    def test_refuses_symlink_target_and_nonprivate_output_directory(self):
        outside = self.root / "unrelated"
        outside.write_text("unchanged")
        (self.run / ("diagnostic-shell-" + self.key + ".json")).symlink_to(outside)
        self.observe([completed(self.cmd, "captured")], targets=(self.key,))
        self.assertEqual(outside.read_text(), "unchanged")
        self.run.chmod(0o755)
        self.observe([completed(self.cmd, "must stay private")], targets=(self.key,))
        self.assertTrue((self.run / "measurement-error").exists())
        self.assertEqual(outside.read_text(), "unchanged")

    def test_measure_requires_b1_native_admission_and_bounded_target_list(self):
        base = ["measure","--workspace",str(self.workspace),"--prompt-file",str(self.prompt),"--endpoint","local",
                "--codex","/unused","--cpu","0","--run-dir",str(self.run)]
        for value in ("", self.key.upper(), self.key + "," + self.key, ",".join(map(sha, ["a","b","c"]))):
            with self.subTest(value=value), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                trial.parser().parse_args(base + ["--diagnose-shell-commands",value])
        for policy in (None, "B1", "B2"):
            options = ["--diagnose-shell-commands", self.key]
            if policy:
                options += ["--profile", NATIVE_PROFILE, "--native-home-layout", STABLE_NATIVE_HOME_LAYOUT,
                            "--evaluation-policy", policy, "--evaluation-cpus", "0", "--evaluation-fd", "9"]
            args = trial.parser().parse_args(base + options)
            placement = SimpleNamespace(policy=policy, cpus=(0,))
            with (patch.object(benchmark_client, "EvaluationPlacement", return_value=placement),
                  patch.object(benchmark_client, "run_client", side_effect=InterruptedError) as launch,
                  self.assertRaises(InterruptedError if policy == "B1" else ValueError)):
                trial.measure(args)
            if policy == "B1":
                self.assertEqual(launch.call_args.kwargs["diagnose_shell_commands"], (self.key,))
            else:
                launch.assert_not_called()
        self.assertEqual(parse_commands(self.key + "," + sha("other")), (self.key, sha("other")))


if __name__ == "__main__":
    unittest.main()
