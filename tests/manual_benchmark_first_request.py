#!/usr/bin/env python3
"""Compare first native requests across fresh anonymous loopback endpoints and client homes."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
from threading import Thread
from unittest.mock import patch
from xml.etree import ElementTree

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_client import MODEL, benchmark_prompt, run_client
import manual_api_stub as stub
from replay_tape import request_signature, signature_differences


BINARY = Path("/opt/cse506-offline/bin/codex")


class FirstRequest(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", -1))
        if (self.path != self.server.route + "/responses" or not 0 < n <= 2**20
                or self.headers.get("Authorization") is not None or self.server.body is not None):
            self.send_error(400)
            return
        self.server.body = json.loads(self.rfile.read(n))
        with patch.object(stub, "MODEL", MODEL):
            final = stub.response(0, None, None).getvalue()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(final)))
        self.end_headers()
        self.wfile.write(final)


def capture(workspace, client_dir, git_case=None):
    workspace.mkdir(mode=0o700)
    client_dir.mkdir(mode=0o700)
    if git_case:
        # No inherited Git configuration, plugins, signing configuration or credentials.
        env = {"PATH": "/usr/bin:/bin", "HOME": str(client_dir), "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_AUTHOR_NAME": "Control", "GIT_COMMITTER_NAME": "Control",
               "GIT_AUTHOR_EMAIL": "fixture@example.invalid", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
               "GIT_AUTHOR_DATE": f"2026-01-0{git_case}T00:00:00Z",
               "GIT_COMMITTER_DATE": f"2026-01-0{git_case}T00:00:00Z"}
        for args in (["init", "-q", "-b", f"control-{git_case}"], ["commit", "-q", "--allow-empty", "-m", "control"]):
            subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], env=env, cwd=workspace, check=True)
        if git_case == 2:
            (workspace / "irrelevant-folder").mkdir()
    with HTTPServer(("127.0.0.1", 0), FirstRequest) as server:
        server.body = None
        server.route = "/" + secrets.token_hex(16) + "/v1"
        url = f"http://127.0.0.1:{server.server_port}{server.route}"
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.03}, daemon=True)
        thread.start()
        try:
            result = run_client(workspace=workspace, run_dir=client_dir, codex=BINARY,
                                prompt=benchmark_prompt("Respond to this public synthetic test."),
                                endpoint=url, cpu=max(os.sched_getaffinity(0)), timeout=25)
        finally:
            server.shutdown()
            thread.join()
        if (server.body is None or server.body.get("model") != MODEL or result["model_requests"] != 1
                or result["returncode"] != 0 or result["tool_calls"] != 0):
            raise ValueError("missing clean native first request")
        return server.body, url


def input_shape(body, index, directory):
    item = body["input"][index]
    role = item.get("role")
    role = role if role in ("developer", "system", "user") else "other"
    content = item.get("content", [])
    texts = [content] if isinstance(content, str) else [part.get("text", "") for part in content if isinstance(part, dict)]
    sections = set()
    path_fields = set()
    xml = []
    for text in texts:
        if not isinstance(text, str):
            continue
        for token, kind in (("<environment_context>", "environment_context"), ("<permissions", "permissions"),
                            ("<filesystem>", "filesystem"), ("<workspace_roots>", "workspace_roots"),
                            ("<cwd>", "cwd"), ("<skills", "skills"), ("AGENTS.md", "repository_instructions"),
                            ("<user_instructions>", "user_instructions")):
            if token in text:
                sections.add(kind)
        if "<environment_context>" in text:
            try:
                root = ElementTree.fromstring(text)
            except ElementTree.ParseError:
                xml.append({"parse": "nonstandalone"})
            else:
                known = {"environment_context", "cwd", "shell", "current_date", "current_time", "timezone",
                         "filesystem", "workspace_roots", "root", "permission_profile", "file_system", "entry",
                         "special", "path", "network", "repository", "git", "branch", "model", "home", "sandboxes",
                         "sandbox", "writable_roots", "reader", "read", "write", "environment", "network_access"}
                fields = []
                for node in root.iter():
                    value = (node.text or "").strip()
                    kind = ("empty" if not value else "absolute_path" if os.path.isabs(value) else
                            "date" if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) else "text")
                    attrs = {key if key in ("access", "type", "name", "kind") else "other": "text"
                             for key in node.attrib}
                    fields.append({"tag": node.tag if node.tag in known else "unknown_tag",
                                   "value": kind, "attrs": attrs})
                xml.append({"fields_in_order": fields})
        for match in re.finditer(re.escape(str(directory)), text):
            tail = text[match.end():]
            label = ("tool_usage_directory" if tail.startswith("/tool-usage") else "client_home"
                     if tail.startswith("/home") else "client_directory")
            prefix = text[:match.start()]
            parent = next((tag for tag in ("path", "root", "cwd", "home")
                           if prefix.endswith("<" + tag + ">")), "other_context")
            path_fields.add((parent, label))
    shape = {"role": role, "sections": sorted(sections), "client_path_fields": sorted(path_fields),
             "content_parts": len(texts)}
    if xml:
        shape["xml"] = xml
    return shape


def compare(before, after, workspace, directories, endpoints):
    def delta(bodies):
        signatures = [request_signature(body, str(workspace), public_api=True) for body in bodies]
        return signature_differences(*signatures)

    observed = delta((before, after))
    # Substitutions below are diagnostic counterfactuals applied only to the two
    # synthetic requests in memory. The real request matcher remains exact.
    causes = {}
    for label, values in (("client_directory", directories), ("loopback_endpoint", endpoints)):
        bodies = [json.loads(json.dumps(body).replace(str(value), "<fixture>"))
                  for body, value in zip((before, after), values)]
        remaining = delta(bodies)
        causes[label] = [name for name in observed if name not in remaining]
    return {"signature_differences": observed, "explained_differences": causes}


def main():
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="benchmark-first-request-") as temporary:
        work = Path(temporary) / "work"
        work.mkdir(mode=0o700)
        workspace = work / "workspace"
        client = work / "active-client"
        baseline, first_url = capture(workspace, client)
        workspace.rename(work / "record-workspace")
        client.rename(work / "record-client")
        same, second_url = capture(workspace, client)
        workspace.rename(work / "repeat-workspace")
        client.rename(work / "replay-client")
        other_dir = work / "diagnostic-client"
        alternate, third_url = capture(workspace, other_dir)
        workspace.rename(work / "alternate-workspace")
        first_git, git_url = capture(workspace, client, git_case=1)
        workspace.rename(work / "first-git-workspace")
        client.rename(work / "first-git-client")
        second_git, changed_git_url = capture(workspace, client, git_case=2)
        return {"fresh_native_clients": 5, "external_requests": 0,
                "input_shape": {str(i): input_shape(baseline, i, client) for i in (1, 2)},
                "stable_client_path": compare(baseline, same, workspace, (client, client), (first_url, second_url)),
                "changed_client_path": compare(baseline, alternate, workspace,
                                               (client, other_dir), (first_url, third_url)),
                "git_checkout_present": compare(baseline, first_git, workspace,
                                                (client, client), (first_url, git_url)),
                "git_branch_commit_date_and_untracked_directory_changed": compare(first_git, second_git, workspace,
                                                                                 (client, client), (git_url, changed_git_url))}


if __name__ == "__main__":
    print(json.dumps(main(), sort_keys=True))
