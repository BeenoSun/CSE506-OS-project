#!/usr/bin/env python3
"""Exercise direct patch, intercepted patch and isolated Bash on two fresh native v3 clients."""

import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import threading
from unittest.mock import patch
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_client as client
from benchmark_budget import prepare_request
from benchmark_practical_match import component_differences, practical_request
from replay_tape import signature_differences
import manual_api_stub as stub
from manual_benchmark_client import MARKER, check, shell_command


PROFILE = "native-tools-v3"
STABLE_HOME = "stable-private-tmp-v1"
DIRECT = "*** Begin Patch\n*** Add File: direct.txt\n+CSE506_DIRECT\n*** End Patch"
INDIRECT = "*** Begin Patch\n*** Add File: indirect.txt\n+CSE506_INDIRECT\n*** End Patch"


def native_tools(request):
    tools = list(request.get("tools", []))
    for item in request.get("input", []):
        if item.get("type") == "additional_tools":
            tools.extend(item["tools"])

    def flatten(items, namespace=None):
        for item in items:
            if item.get("type") == "namespace":
                yield from flatten(item["tools"], item["name"])
            elif item.get("type") in ("function", "custom"):
                yield item["name"], (namespace, item["type"])
    return dict(flatten(tools))


def action_frames(turn, item, field):
    """Emit the same completed public tool input in the stream and final envelope."""
    envelope = {"id": f"resp_native_fixture_{turn}", "object": "response", "model": client.MODEL,
                "status": "in_progress", "output": []}
    delta = "response.custom_tool_call_input.delta" if field == "input" else "response.function_call_arguments.delta"
    usage = {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120,
             "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}}
    finished = {**envelope, "status": "completed", "output": [item], "service_tier": "default", "usage": usage}
    return b"".join((
        stub.frame("response.created", response=envelope),
        stub.frame("response.output_item.added", output_index=0, item={**item, field: ""}),
        stub.frame(delta, output_index=0, item_id=item["id"], delta=item[field]),
        stub.frame("response.output_item.done", output_index=0, item=item),
        stub.frame("response.completed", response=finished),
    ))


def fixture_stream(request, turn, shell):
    """Return a local SSE response for one of the three native actions or the final answer."""
    check(request.get("model") == client.MODEL and request.get("reasoning", {}).get("effort") == "medium",
          "unexpected native control model or effort")
    check(0 <= turn <= 3, "too many native control requests")
    if turn == 3:
        with patch.object(stub, "MODEL", client.MODEL):
            return stub.response(turn, None, None).getvalue()
    tools = native_tools(request)
    name = "apply_patch" if turn == 0 else "exec_command"
    check(name in tools, "native tool absent from request schema: " + name)
    namespace, kind = tools[name]
    if turn == 0:
        check(kind == "custom", "expected the freeform native patch schema")
        item = {"type": "custom_tool_call", "id": "ctc_native_fixture_0", "input": DIRECT}
        field = "input"
    else:
        check(kind == "function", "expected the native Bash function schema")
        cmd = f"apply_patch <<'PATCH'\n{INDIRECT}\nPATCH" if turn == 1 else shell
        args = json.dumps({"cmd": cmd, "login": False, "yield_time_ms": 30000}, separators=(",", ":"))
        item = {"type": "function_call", "id": f"fc_native_fixture_{turn}", "arguments": args}
        field = "arguments"
    item.update(name=name, call_id=f"call_native_fixture_{turn}")
    if namespace:
        item["namespace"] = namespace
    return action_frames(turn, item, field)


def permission_layers(request):
    """Fingerprint the exact model-visible permissions without saving their content."""
    environments, instructions = [], []
    for item in request["input"]:
        for part in item.get("content", []):
            text = part.get("text", "") if isinstance(part, dict) else ""
            if item.get("role") == "user" and text.startswith("<environment_context>"):
                environments.append(text)
            if item.get("role") in ("system", "developer"):
                instructions.extend(match.group(0) for match in re.finditer(
                    r"<permissions([ _])instructions>.*?</permissions\1instructions>", text, re.S))
    check(len(environments) == 1 and instructions, "missing native permission context")
    raw = environments[0]
    permissions = ET.fromstring(raw).find(".//permission_profile")
    check(permissions is not None and permissions.get("type") == "managed", "missing managed permission profile")
    grants = permissions.find("file_system")
    check(grants is not None and grants.get("type") == "restricted", "missing restricted filesystem")
    check(not any("/tmp/arg0-linux/" in (entry.text or "") for entry in grants.iter("path")),
          "ephemeral helper permission appeared in stable control")
    return {"environment_xml_sha256": hashlib.sha256(raw.encode()).hexdigest(),
            "permission_profile_sha256": hashlib.sha256(ET.tostring(permissions)).hexdigest(),
            "permission_instructions_sha256": hashlib.sha256(json.dumps(instructions).encode()).hexdigest(),
            "filesystem_entries": len(grants), "arg0_read_grants": 0}


class Receiver(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        try:
            s = self.server
            size = int(self.headers["Content-Length"])
            check(self.path == "/control/v1/responses" and 0 < size <= 2 ** 20 and "Authorization" not in self.headers,
                  "unexpected local request")
            request = json.loads(self.rfile.read(size))
            effective = prepare_request(request)
            check(effective["reasoning"]["mode"] == "standard" and effective["reasoning"]["effort"] == "medium",
                  "unexpected effective hosted configuration")
            turn = s.requests
            if turn == 0 and s.native_home_layout == STABLE_HOME:
                s.permissions.append(permission_layers(request))
            signature = practical_request(request, s.workspace)
            results = [i for i in request["input"] if i.get("type") in ("custom_tool_call_output", "function_call_output")]
            expected = ["custom_tool_call_output", "function_call_output", "function_call_output"][:turn]
            check([(i["type"], i.get("call_id")) for i in results] ==
                  [(kind, f"call_native_fixture_{n}") for n, kind in enumerate(expected)], "native result association changed")
            for n, name in enumerate(("direct", "indirect")):
                if n < turn:
                    check((s.workspace / f"{name}.txt").read_text() == f"CSE506_{name.upper()}\n",
                          "native patch did not produce the expected edit: " + name)
            if turn == 3:
                check(MARKER in str(results[-1]["output"]) and (s.workspace / "result.txt").read_text() == MARKER,
                      "native shell or sandbox isolation assertions failed")
            if s.replaying:
                recorded_signature, payload = s.frames[turn]
                check(signature == recorded_signature, f"request {turn} differed in " +
                      str(signature_differences(signature[0], recorded_signature[0])) + " " +
                      str(component_differences(signature[1], recorded_signature[1])))
            else:
                payload = fixture_stream(request, turn, s.command)
                s.frames.append((signature, payload))
            s.requests += 1
        except (IndexError, KeyError, OSError, TypeError, ValueError) as exc:
            self.server.error = str(exc) if isinstance(exc, ValueError) and exc.args else type(exc).__name__
            self.send_error(400)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def run(codex, root, native_home_layout=None, source_state=None):
    workspace = root / ("workspace" if native_home_layout else "project")
    run_dir = root / ("active-client" if native_home_layout else "run")
    (root / "canary").write_text("private synthetic canary")
    cpu = max(os.sched_getaffinity(0))
    with HTTPServer(("127.0.0.1", 0), Receiver) as server:
        server.workspace = workspace
        server.native_home_layout = native_home_layout
        server.permissions = []
        server.frames = []
        server.command = shell_command(root / "canary", server.server_port)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        runs = []
        try:
            for arm in ("record", "replay"):
                if source_state:
                    from benchmark_grader import make_checkout
                    make_checkout(source_state, workspace)
                else:
                    workspace.mkdir(mode=0o700)
                run_dir.mkdir(mode=0o700)
                (workspace / "input.txt").write_text("public synthetic fixture")
                server.requests, server.error, server.replaying = 0, None, arm == "replay"
                result = client.run_client(workspace=workspace, prompt=client.benchmark_prompt("Repair the synthetic fixture."),
                                           codex=codex, cpu=cpu, run_dir=run_dir, timeout=90, profile=PROFILE,
                                           endpoint=f"http://127.0.0.1:{server.server_port}/control/v1",
                                           **({"native_home_layout": native_home_layout} if native_home_layout else {}))
                check(server.error is None, "local receiver rejected request: " + str(server.error))
                check(server.requests == 4 and result["ok"] and result["tool_calls"] == 3,
                      "native measurement failed: " + str(result.get("error", "counts")))
                runs.append(result)
                for path in (workspace, run_dir):
                    path.rename(root / (arm + "-" + path.name))
        finally:
            server.shutdown()
            thread.join()
    check(runs[0]["pid"] != runs[1]["pid"] and runs[0]["actions"] == runs[1]["actions"] and
          [a["kind"] for a in runs[0]["actions"]] == ["file_change", "file_change", "command_execution"],
          "native decision or execution outcome mismatch")
    timings = [{k: r["metrics"][k] for k in ("tool_cpu_ns", "shell_cpu_ns", "patch_cpu_ns", "wall_ns",
               "llm_to_tool", "tool_to_llm", "cpu_rounding_clamps", "cpu_resolution_ns")} for r in runs]
    check(all(0 < t["tool_cpu_ns"] <= t["wall_ns"] and t["llm_to_tool"] == t["tool_to_llm"] == 3 for t in timings),
          "invalid native action CPU or transitions")
    layout = {}
    if native_home_layout:
        check(len(server.permissions) == 2 and server.permissions[0] == server.permissions[1] and
              all(r.get("native_home_layout") == native_home_layout for r in runs),
              "native permission fingerprints or requested home layout differ")
        layout = {"native_home_layout": native_home_layout, "workspace_outside_slash_tmp": not root.is_relative_to("/tmp"),
                  "restored_pinned_checkout": bool(source_state), "identical_initial_permission_layers": server.permissions[0]}
    return {"ok": True, "kind": "synthetic_native_tool_control", "workflow_profile": PROFILE, **layout, "fresh_clients": 2,
            "external_api_requests": 0, "loopback_requests_per_client": 4, "matching_request_signatures": 4,
            "verified_actions_per_client": ["direct_apply_patch", "intercepted_apply_patch", "Bash"],
            "public_api_payload_preflight_passed": True,
            "same_tool_results": True, "same_final_files": True, "shell_loopback_denied": True,
            "shell_private_read_denied": True, "shell_key_environment_absent": True, "measurements": timings}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", default=shutil.which("codex"), required=not shutil.which("codex"), type=Path)
    parser.add_argument("--native-home-layout", choices=(STABLE_HOME,))
    parser.add_argument("--tmp-parent", type=Path, help="private fixture directory parent, e.g. /var/tmp")
    parser.add_argument("--source-state", type=Path, help="prepared public benchmark state to restore for each fresh client")
    args = parser.parse_args()
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir=args.tmp_parent, prefix="cse506-native-tools-control-") as temp:
        print(json.dumps(run(args.codex.resolve(strict=True), Path(temp), args.native_home_layout, args.source_state), indent=2))
