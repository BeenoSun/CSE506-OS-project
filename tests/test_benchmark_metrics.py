import hashlib
import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import benchmark_metrics as metrics


class MetricsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.run_dir = Path(temporary.name)
        self.scratch = self.run_dir / "tool-usage"
        self.scratch.mkdir()
        self.environment = {**os.environ, "BASH_ENV": str(SCRIPTS / "benchmark_shell_env.sh"),
                            "CSE506_BENCHMARK_USAGE": str(self.scratch)}
        self.trace = []
        self.started = time.monotonic_ns()
        self.counter = 0

    def event(self, event, **fields):
        self.trace.append(dict(entry_ns=time.monotonic_ns(), event=event, **fields))

    def model(self):
        self.event("PreModelRequest", request_key="request")
        self.event("PostModelRequest", request_key="request", status="completed")

    def tool(self, command, *, stdin=None, use_login=False):
        self.counter += 1
        key = str(self.counter).zfill(64)
        digest = hashlib.sha256(command.encode()).hexdigest()
        fields = dict(tool_key=key, command_sha256=digest, tool_name="Bash")
        self.event("PreToolUse", **fields)
        metrics.prepare_tool(self.scratch, key, command)
        result = subprocess.run(["/bin/bash", "--noprofile", "--norc", "-lc" if use_login else "-c",
                                 command, "bash", "one", "two"], input=stdin, capture_output=True,
                                env=self.environment, timeout=10)
        self.event("PostToolUse", tool_response_present=True, **fields)
        metrics.finish_tool(self.scratch, key)
        receipt = json.loads((self.run_dir / metrics.ARCHIVE / (key + ".json")).read_text())
        return result, receipt

    def summary(self):
        (self.run_dir / "hooks.jsonl").write_text("\n".join(map(json.dumps, self.trace)))
        return metrics.summarize(self.run_dir, self.started, time.monotonic_ns())

    def test_empty_and_waited_descendants_and_idle(self):
        self.model()
        _, empty = self.tool(":")
        # Real short-lived grandchildren each spin on *their own CPU clock*.
        burn = "import time\ns=time.process_time_ns()\nwhile time.process_time_ns()-s < 4_000_000: pass"
        command = "for n in 1 2 3 4 5; do /usr/bin/python3 -I -c " + shlex.quote(burn) + '; done'
        first, busy = self.tool(command)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertGreaterEqual(busy["cpu_ns"], 20_000_000)
        self.model()
        _, idle = self.tool("sleep .2")
        self.model()
        self.event("Stop")
        self.assertGreaterEqual(idle["end_ns"] - idle["start_ns"], 190_000_000)
        self.assertLess(idle["cpu_ns"], 80_000_000)
        summary = self.summary()
        self.assertEqual(summary["tool_cpu_ns"], sum(r["cpu_ns"] for r in (empty, idle, busy)))
        # Adjacent tool calls in a single model burst count only one transition.
        self.assertEqual((summary["llm_to_tool"], summary["tool_to_llm"]), (2, 2))
        self.assertEqual(summary["tool_calls"], 3)
        self.assertEqual(summary["F"], 240_000_000_000 / summary["wall_ns"])
        self.assertEqual(summary["C"], summary["tool_cpu_ns"] / summary["wall_ns"])

    def test_unwaited_orphan_reaped_by_meter(self):
        program = """import os, time
if os.fork():
    os._exit(0)
start = time.process_time_ns()
while time.process_time_ns() - start < 25_000_000:
    pass
"""
        result, receipt = self.tool("exec /usr/bin/python3 -I -c " + shlex.quote(program))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(receipt["reaped"], 2)
        self.assertGreaterEqual(receipt["cpu_ns"], 25_000_000)

    def test_preserves_empty_command_arguments_stdio_exit_and_nested_shell(self):
        result, _ = self.tool("")
        self.assertEqual(result.returncode, 0, result.stderr)
        command = """read -r line
printf '%s\n' "$0/$1/$2/$line"
shopt -q login_shell && echo login
/bin/bash -c 'echo nested'
echo diagnostic >&2
exit 17"""
        result, _ = self.tool(command, stdin=b"original input\n", use_login=True)
        self.assertEqual(result.stdout, b"bash/one/two/original input\nlogin\nnested\n")
        self.assertEqual(result.stderr, b"diagnostic\n")
        self.assertEqual(result.returncode, 17)
        result, _ = self.tool("kill -TERM $$")
        self.assertEqual(result.returncode, -signal.SIGTERM)

    def test_unmatched_and_impossibly_timed_receipts_are_excluded(self):
        self.model()
        _, _ = self.tool("true")
        self.model()
        self.event("Stop")
        self.summary()
        path, = (self.run_dir / metrics.ARCHIVE).iterdir()
        record = json.loads(path.read_text())
        record["start_ns"] = 1
        path.write_text(json.dumps(record))
        with self.assertRaisesRegex(ValueError, "outside its hook pair"):
            self.summary()
        path.unlink()
        with self.assertRaisesRegex(ValueError, "missing or invalid"):
            self.summary()

    def test_missing_unsupported_or_concurrent_tool_is_ineligible(self):
        self.model()
        self.event("PreToolUse", tool_name="apply_patch", tool_key="0" * 64)
        with self.assertRaisesRegex(ValueError, "unaccounted"):
            self.summary()
        self.trace.pop()
        self.event("PreModelRequest", request_key="a")
        self.event("PreModelRequest", request_key="b")
        with self.assertRaisesRegex(ValueError, "overlapping"):
            self.summary()

    def test_mismatched_commands_and_stale_slots_fail_closed(self):
        key = "0" * 64
        metrics.prepare_tool(self.scratch, key, "true")
        with self.assertRaisesRegex(ValueError, "overlapping"):
            metrics.prepare_tool(self.scratch, key, "false")
        result = subprocess.run(["/bin/bash", "-c", "printf unexpected"], env=self.environment,
                                capture_output=True)
        self.assertEqual(result.returncode, 125)
        self.assertEqual(result.stdout, b"")
        with self.assertRaisesRegex(ValueError, "missing or invalid"):
            metrics.finish_tool(self.scratch, key)
