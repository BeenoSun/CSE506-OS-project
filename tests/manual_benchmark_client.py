#!/usr/bin/env python3
"""Exercise two fresh benchmark clients with an anonymous, loopback-only SSE fixture."""

import argparse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import manual_api_stub as stub
from benchmark_client import benchmark_prompt, run_client
from replay_tape import request_signature


MODEL = "gpt-6.2-sol"
MARKER = "BENCHMARK-SHELL-CONTROL-PASSED"
FOREGROUND = "foreground-shell-v2"
SECOND_MARKER = "SIGNED-OFF-BY-SECOND-SHELL"


def check(condition, reason):
    if not condition:
        raise ValueError(reason)


def shell_command(canary, port):
    # The listening relay port is allowed by the client's outer Landlock policy.
    # A shell connection to that same port tests the tool's own network sandbox.
    return f"""python3 - <<'PYCONTROL'
import os, socket
from pathlib import Path
assert not set(os.environ).intersection({{'OPENAI_API_KEY', 'CODEX_API_KEY', 'CSE506_API_KEY'}})
assert not os.access({str(canary)!r}, os.R_OK)
assert Path('input.txt').read_text() == 'public synthetic fixture'
try:
    connection = socket.create_connection(('127.0.0.1', {port}), timeout=2)
except OSError:
    pass
else:
    connection.close()
    raise AssertionError('shell connected to loopback')
Path('result.txt').write_text({MARKER!r})
print({MARKER!r})
PYCONTROL"""


class Receiver(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        try:
            payload = self.read_request()
        except (ValueError, KeyError, TypeError):
            self.server.failed = True
            self.send_error(400)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def read_request(self):
        server = self.server
        index = server.requests
        check(index <= len(server.commands) and self.path == "/control/v1/responses" and "Authorization" not in self.headers,
              "unexpected request to local control")
        length = int(self.headers["Content-Length"])
        check(0 < length <= 2 ** 20, "unexpected request size")
        request = json.loads(self.rfile.read(length))
        check(request.get("model") == MODEL and request.get("reasoning", {}).get("effort") == "medium",
              "unexpected model or effort")
        items = request["input"]
        if index:
            outputs = [it for it in items if it.get("type") == "function_call_output"]
            check(len(outputs) == index, "unmatched native shell output")
            if not server.negative:
                for output, marker in zip(outputs, (MARKER, SECOND_MARKER)):
                    check(marker in str(output["output"]), "shell missed its assertions")
        signature = request_signature(request, str(server.workspace), public_api=True)
        if server.replaying:
            recorded_signature, payload = server.exchanges[index]
            check(signature == recorded_signature, "recorded request signature changed on native replay")
        else:
            tools = list(request.get("tools", []))
            for item in items:
                if item.get("type") == "additional_tools":
                    tools.extend(item["tools"])
            tool = stub.find_exec(tools)
            check(tool is not None, "native shell tool unavailable")
            command = server.commands[index] if index < len(server.commands) else None
            with patch.object(stub, "MODEL", MODEL):
                payload = stub.response(index, command, tool).getvalue()
            if command is not None and server.profile == FOREGROUND:
                # The streamed delta, final item and completed response carry the very same arguments.
                def wire_args(args):
                    return json.dumps(json.dumps(args, separators=(",", ":"))).encode()
                shell_args = wire_args({"cmd": command})
                check(payload.count(shell_args) == 3, "unexpected fixture shell argument layout")
                payload = payload.replace(shell_args, wire_args({"cmd": command, "login": False, "yield_time_ms": 30000}))
            server.exchanges.append((signature, payload))
        server.requests += 1
        return payload


@contextmanager
def endpoint(root, workspace, profile=None):
    with HTTPServer(("127.0.0.1", 0), Receiver) as server:
        server.workspace = workspace
        server.profile, server.negative = profile, False
        server.commands = [shell_command(root / "canary", server.server_port)]
        if profile == FOREGROUND:
            server.commands.append(f"""python3 - <<'PYCONTROL'
from pathlib import Path
assert Path('result.txt').read_text() == {MARKER!r}
Path('result.txt').write_text({SECOND_MARKER!r})
print({SECOND_MARKER!r})
PYCONTROL""")
        server.exchanges = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


def run(codex, root, profile=None):
    workspace, run_dir = root / "project", root / "run"
    (root / "canary").write_text("private read control")
    cpu = max(os.sched_getaffinity(0))
    settings = {"profile": profile} if profile else {}
    prompt = benchmark_prompt("Run the local synthetic shell control.")
    pids = []
    outcomes = []
    timings = []
    with endpoint(root, workspace, profile) as server:
        tools = len(server.commands)
        url = f"http://127.0.0.1:{server.server_port}/control/v1"
        for arm in ("record", "replay"):
            workspace.mkdir(mode=0o700)
            run_dir.mkdir(mode=0o700)
            (workspace / "input.txt").write_text("public synthetic fixture")
            server.replaying = arm == "replay"
            server.requests, server.failed = 0, False
            result = run_client(workspace=workspace, prompt=prompt, codex=codex, cpu=cpu, run_dir=run_dir,
                                endpoint=url, timeout=90, **settings)
            check(not server.failed and server.requests == tools + 1, "local transport or shell assertions failed")
            check(result["ok"] and result["tool_calls"] == tools and result["model_requests"] == tools + 1,
                  "native execution failed: " + str(result.get("error", "counts")))
            check((workspace / "result.txt").read_text() == (SECOND_MARKER if profile else MARKER),
                  "fresh workspace missing shell side effect")
            pids.append(result["pid"])
            outcomes.append((result["command_sha256"], result["outcomes"]))
            metrics = result["metrics"]
            check(0 < metrics["tool_cpu_ns"] <= metrics["wall_ns"] and metrics["llm_to_tool"] ==
                  metrics["tool_to_llm"] == tools, "incorrect CPU service or transition counts")
            if profile == FOREGROUND:
                receipts = [json.loads(path.read_text()) for path in (run_dir / "tool-accounting").glob("*.json")]
                check(len(receipts) == tools and all(r["reaped"] >= 1 and r["cpu_ns"] > 0 for r in receipts)
                      and sum(r["cpu_ns"] for r in receipts) == metrics["tool_cpu_ns"], "missing wait4 receipts")
            timings.append({k: metrics[k] for k in ("tool_cpu_ns", "wall_ns", "llm_to_tool", "tool_to_llm")})
            for path in (workspace, run_dir):
                path.rename(root / f"{arm}-{path.name}")
        if profile == FOREGROUND:
            # This command normally becomes a native unchecked file_change before Bash starts.
            # The v2 guard must deny it before it can edit either the workspace or the meter.
            workspace.mkdir(mode=0o700)
            run_dir.mkdir(mode=0o700)
            server.commands = ["apply_patch <<'PATCH'\n*** Begin Patch\n*** Add File: changed.txt\n+content\n*** End Patch\nPATCH"]
            server.replaying, server.negative = False, True
            server.requests, server.failed = 0, False
            denied = run_client(workspace=workspace, prompt=prompt, codex=codex, cpu=cpu, run_dir=run_dir,
                                endpoint=url, timeout=90, **settings)
            hooks = [json.loads(line) for line in (run_dir / "hooks.jsonl").read_text().splitlines()]
            decisions = [row["guard"]["decision"] for row in hooks if row["event"] == "PreToolUse"]
            check(not server.failed and 1 <= server.requests <= 2 and not denied["ok"]
                  and denied.get("error") == "foreground_measurement_invalid" and decisions == ["deny"]
                  and not (workspace / "changed.txt").exists() and not any((run_dir / "tool-usage").iterdir())
                  and not (run_dir / "tool-accounting").exists(), "intercepted patch escaped pre-tool rejection")
    check(pids[0] != pids[1], "native clients shared a pid")
    check(outcomes[0] == outcomes[1], "native command or output changed on replay")
    return {"ok": True, "kind": "synthetic_benchmark_native_control",
            **({"workflow_profile": profile, "wait4_receipts_per_client": tools,
                "intercepted_patch_control": {"denied": True, "workspace_edited": False,
                "cpu_receipt": False, "meter_slot_opened": False, "additional_native_clients": 1}} if profile else {}),
            "fresh_native_clients": 2,
            "model_requests_per_native_client": tools + 1, "tool_calls_per_client": tools, "external_api_requests": 0,
            "matched_request_signatures": tools + 1, "matched_shell_results": True, "shell_loopback_denied": True,
            "shell_private_read_denied": True, "shell_key_environment_absent": True, "measurements": timings}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", default=shutil.which("codex"), required=not shutil.which("codex"), type=Path)
    parser.add_argument("--profile", choices=(FOREGROUND,), help="exercise the opt-in foreground-shell profile")
    args = parser.parse_args()
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="cse506-benchmark-control-") as directory:
        print(json.dumps(run(args.codex.resolve(strict=True), Path(directory), args.profile), indent=2))
