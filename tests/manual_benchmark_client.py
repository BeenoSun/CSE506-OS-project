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
        check(index < 2 and self.path == "/control/v1/responses" and "Authorization" not in self.headers,
              "unexpected request to local control")
        length = int(self.headers["Content-Length"])
        check(0 < length <= 2 ** 20, "unexpected request size")
        request = json.loads(self.rfile.read(length))
        check(request.get("model") == MODEL and request.get("reasoning", {}).get("effort") == "medium",
              "unexpected model or effort")
        items = request["input"]
        if index:
            outputs = [it for it in items if it.get("type") == "function_call_output"]
            check(len(outputs) == 1 and MARKER in str(outputs[0]["output"]), "shell missed its assertions")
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
            with patch.object(stub, "MODEL", MODEL):
                payload = stub.response(index, None if index else server.command, tool).getvalue()
            server.exchanges.append((signature, payload))
        server.requests += 1
        return payload


@contextmanager
def endpoint(root, workspace):
    with HTTPServer(("127.0.0.1", 0), Receiver) as server:
        server.workspace = workspace
        server.command = shell_command(root / "canary", server.server_port)
        server.exchanges = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


def run(codex, root):
    workspace, run_dir = root / "project", root / "run"
    (root / "canary").write_text("private read control")
    cpu = max(os.sched_getaffinity(0))
    prompt = benchmark_prompt("Run the local synthetic shell control.")
    pids = []
    outcomes = []
    timings = []
    with endpoint(root, workspace) as server:
        for arm in ("record", "replay"):
            workspace.mkdir(mode=0o700)
            run_dir.mkdir(mode=0o700)
            (workspace / "input.txt").write_text("public synthetic fixture")
            server.replaying = arm == "replay"
            server.requests, server.failed = 0, False
            result = run_client(workspace=workspace, prompt=prompt, codex=codex, cpu=cpu, run_dir=run_dir,
                                endpoint=f"http://127.0.0.1:{server.server_port}/control/v1", timeout=90)
            check(not server.failed and server.requests == 2, "local transport or shell assertions failed")
            check(result["ok"] and result["tool_calls"] == 1 and result["model_requests"] == 2,
                  "native execution failed: " + str(result.get("error", "counts")))
            check((workspace / "result.txt").read_text() == MARKER, "fresh workspace missing shell side effect")
            pids.append(result["pid"])
            outcomes.append((result["command_sha256"], result["outcomes"]))
            metrics = result["metrics"]
            check(0 < metrics["tool_cpu_ns"] <= metrics["wall_ns"] and metrics["llm_to_tool"] ==
                  metrics["tool_to_llm"] == 1, "incorrect CPU service or transition counts")
            timings.append({k: metrics[k] for k in ("tool_cpu_ns", "wall_ns", "llm_to_tool", "tool_to_llm")})
            for path in (workspace, run_dir):
                path.rename(root / f"{arm}-{path.name}")
    check(pids[0] != pids[1], "native clients shared a pid")
    check(outcomes[0] == outcomes[1], "native command or output changed on replay")
    return {"ok": True, "kind": "synthetic_benchmark_native_control", "fresh_native_clients": 2,
            "model_requests_per_native_client": 2, "tool_calls_per_client": 1, "external_api_requests": 0,
            "matched_request_signatures": 2, "matched_shell_results": True, "shell_loopback_denied": True,
            "shell_private_read_denied": True, "shell_key_environment_absent": True, "measurements": timings}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", default=shutil.which("codex"), required=not shutil.which("codex"), type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="cse506-benchmark-control-") as directory:
        print(json.dumps(run(args.codex.resolve(strict=True), Path(directory)), indent=2))
