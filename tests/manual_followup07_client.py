#!/usr/bin/env python3
"""Observe native request settings for Follow-up 07, using a loopback error response."""

import json
import os
import pwd
import shutil
import subprocess
import sys
import tempfile
import time
from functools import partial
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from restricted_config import (config_arguments, hosted_tool_settings,
                               public_client_environment, restrict_client_tcp_port)
from run_restricted_demo import provider_arguments

MODEL = "gpt-6.2-sol"


class Receiver(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        size = int(self.headers["Content-Length"])
        if self.path != "/v1/responses" or size > 2 ** 20 or "Authorization" in self.headers:
            raise ValueError("unexpected request to disposable receiver")
        body = json.loads(self.rfile.read(size))
        reasoning = body.get("reasoning") or {}
        self.server.requests.append({
            "model": body.get("model"), "reasoning_present": "reasoning" in body,
            "effort": reasoning.get("effort"), "mode_present": "mode" in reasoning,
            "mode": reasoning.get("mode"),
            "top_level_fields": sorted(body), "reasoning_fields": sorted(reasoning),
            "content_encoding": self.headers.get("Content-Encoding", "identity"),
        })
        error = b'{"error":{"type":"invalid_request_error","message":"loopback probe complete"}}'
        self.send_response(400)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(error)))
        self.end_headers()
        self.wfile.write(error)


def observe(codex, settings):
    with tempfile.TemporaryDirectory() as folder, HTTPServer(("127.0.0.1", 0), Receiver) as server:
        root = Path(folder)
        home, project = root / "home", root / "project"
        (home / ".codex").mkdir(parents=True)
        project.mkdir()
        env = public_client_environment(pwd.getpwuid(os.getuid()))
        env.update(HOME=str(home), CODEX_HOME=str(home / ".codex"))
        port = server.server_port
        server.requests = []
        server.timeout = 0.1
        command = [str(codex), "--no-daemon", "-a", "never", "exec", "--ignore-user-config",
                   "--ephemeral", "--skip-git-repo-check", "--json", "-C", str(project),
                   *config_arguments(hosted_settings=hosted_tool_settings(codex, project)),
                   *provider_arguments(f"http://127.0.0.1:{port}/v1", False, MODEL),
                   "-c", 'model_reasoning_effort="medium"']
        for setting in settings:
            command += ["-c", setting]
        command.append("Reply with OK.")
        with tempfile.TemporaryFile() as log, subprocess.Popen(
                command, env=env, cwd=project, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                preexec_fn=partial(restrict_client_tcp_port, port)) as process:
            deadline = time.monotonic() + 20
            try:
                while process.poll() is None:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("native loopback request timed out")
                    server.handle_request()
            finally:
                if process.poll() is None:
                    process.kill()
            log.seek(0)
            diagnostics = log.read()
        return {"native_exit": process.returncode, "requests": server.requests,
                "unknown_mode_key": b"unknown" in diagnostics and b"model_reasoning_mode" in diagnostics,
                "observed_loopback_error": b"loopback probe complete" in diagnostics}


def main():
    codex = Path(shutil.which("codex")).resolve(strict=True)
    cases = {"explicit_standard_mode": ['model_reasoning_mode="standard"'],
             "medium_without_mode_override": []}
    results = {name: observe(codex, settings) for name, settings in cases.items()}
    print(json.dumps({"codex": subprocess.check_output([str(codex), "--version"], text=True).strip(),
                      "transport": "anonymous loopback HTTP 400, no model inference",
                      "cases": results}, indent=2))
    if not all((len(case["requests"]) == 1 and case["observed_loopback_error"]
                and case["requests"][0]["model"] == MODEL)
               or (case["unknown_mode_key"] and not case["requests"]) for case in results.values()):
        raise SystemExit("inconclusive native-client preflight")


if __name__ == "__main__":
    main()
