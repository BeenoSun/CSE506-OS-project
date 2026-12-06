#!/usr/bin/env python3
"""Verify practical matching on real native requests to an anonymous loopback fixture."""
from contextlib import contextmanager
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile
from threading import Thread

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_client import benchmark_prompt, run_client
from benchmark_practical_match import component_differences, practical_request
from benchmark_protocol import NATIVE_PROFILE
from replay_tape import request_signature, signature_differences
from manual_benchmark_first_request import BINARY


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def env_part(request):
    parts = [part for item in request["input"] if item.get("role") == "user" for part in item["content"]
             if isinstance(part, dict) and part.get("text", "").startswith("<environment_context>")]
    require(len(parts) == 1, "expected one native environment context")
    return parts[0]


def reorder_independent_grants(text):
    """Switch neighboring unrelated explicit path grants, keeping each original access mode."""
    matches = list(re.finditer(r'<entry access="(?:read|write)">\s*<path>([^<>]+)</path>\s*</entry>', text))
    for first, second in zip(matches, matches[1:]):
        p, q = Path(first.group(1)), Path(second.group(1))
        gap = text[first.end():second.start()]
        if (not gap.strip() and p.is_absolute() and q.is_absolute() and p.resolve() == p and q.resolve() == q
                and p != q and p not in q.parents
                and q not in p.parents and not any(c in str(p) + str(q) for c in "*?[]")):
            return text[:first.start()] + second.group() + gap + first.group() + text[second.end():]
    raise ValueError("native profile lacks neighboring independent grants")


def environment_controls(body, workspace):
    baseline = practical_request(body, workspace)
    reordered = deepcopy(body)
    part = env_part(reordered)
    part["text"] = reorder_independent_grants(part["text"])
    require(request_signature(body, workspace, public_api=True) !=
            request_signature(reordered, workspace, public_api=True), "unexercised strict-order difference")
    require(practical_request(reordered, workspace) == baseline, "irrelevant grant order rejected")
    dated = deepcopy(body)
    part = env_part(dated)
    part["text"], count = re.subn(r"<current_date>(\d{4}-\d{2}-\d{2})</current_date>",
                                  "<current_date>2001-02-03</current_date>", part["text"])
    require(count == 1 and practical_request(dated, workspace) == baseline, "irrelevant date rejected")
    protected = deepcopy(body)
    part = env_part(protected)
    part["text"], count = re.subn(r'<entry access="read">(\s*<path>)', r'<entry access="write">\1', part["text"], count=1)
    require(count == 1 and practical_request(protected, workspace) != baseline, "changed path permission accepted")
    labels = sorted({key for env in baseline[1]["environment"] for key in env["fields"]})
    return {"grant_order_equal": True, "date_equal": True,
            "changed_filesystem_policy_rejected": True, "component_labels": labels}


def execution_controls(body, workspace):
    baseline = practical_request(body, workspace)
    changed = {}
    for label in ("argument", "result", "approval"):
        altered = deepcopy(body)
        if label == "result":
            result = next(it for it in altered["input"]
                          if it.get("type") in ("function_call_output", "custom_tool_call_output"))
            result["output"] = "changed synthetic result"
        else:
            call = next(it for it in altered["input"] if it.get("type") == "function_call")
            args = json.loads(call["arguments"])
            if label == "argument":
                args["cmd"] = "printf changed"
            else:
                args["sandbox_permissions"] = "require_escalated"
            call["arguments"] = json.dumps(args, separators=(",", ":"))
        require(practical_request(altered, workspace) != baseline, f"changed {label} accepted")
        changed["changed_" + label + "_rejected"] = True
    return changed


SHELL = ("python3 -c \"from pathlib import Path; "
         "assert Path('direct.txt').read_text().strip() == 'CSE506_DIRECT'; "
         "assert Path('indirect.txt').read_text().strip() == 'CSE506_INDIRECT'; "
         "print('PRACTICAL-REPLAY-PASSED')\"")


class Peer(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        from manual_native_tools_control import fixture_stream

        server = self.server
        try:
            n = int(self.headers.get("Content-Length", -1))
            require(self.path == server.route + "/responses" and 0 < n < 2 ** 20
                    and self.headers.get("Authorization") is None, "unexpected local request")
            raw = json.loads(self.rfile.read(n))
            index = len(server.signatures)
            require(index < 4, "unexpected model exchange")
            signature = practical_request(raw, server.workspace)
            if server.replaying:
                recorded, payload = server.tape[index]
                if signature != recorded:
                    server.differences = [index, signature_differences(signature[0], recorded[0]),
                                          component_differences(signature[1], recorded[1])]
                require(signature == recorded, "fresh native request diverged from local tape")
            else:
                payload = fixture_stream(raw, index, SHELL)
                server.tape.append((signature, payload))
            if index == 0:
                server.controls.update(environment_controls(raw, server.workspace))
            if index == 3:
                outputs = [it.get("output") for it in raw["input"] if it.get("type") == "function_call_output"]
                require(any("PRACTICAL-REPLAY-PASSED" in str(s) for s in outputs), "native shell assertions failed")
                server.controls.update(execution_controls(raw, server.workspace))
            server.signatures.append(signature)
        except Exception as error:
            # Only locally authored diagnoses may appear in this control's public receipt.
            server.failure = "native_match_control_failure"
            if isinstance(error, ValueError) and str(error) in {
                    "expected one native environment context", "native profile lacks neighboring independent grants",
                    "unexercised strict-order difference", "irrelevant grant order rejected", "irrelevant date rejected",
                    "changed path permission accepted", "unexpected local request", "unexpected model exchange",
                    "fresh native request diverged from local tape", "native shell assertions failed",
                    "changed argument accepted", "changed result accepted", "changed approval accepted"}:
                server.failure = str(error)
            self.send_error(409)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


@contextmanager
def endpoint(tape, workspace, *, replaying):
    with HTTPServer(("127.0.0.1", 0), Peer) as server:
        server.tape, server.workspace = tape, str(workspace)
        server.replaying, server.failure, server.differences = replaying, None, []
        server.signatures, server.controls = [], {}
        server.route = "/" + secrets.token_hex(16) + "/v1"
        server.url = f"http://127.0.0.1:{server.server_port}{server.route}"
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


def main():
    os.umask(0o077)
    prompt = benchmark_prompt("Apply both public fixture edits, then run the provided verification command.")
    tape, pids, controls, snapshots = [], set(), [], []
    with tempfile.TemporaryDirectory(prefix="cse506-native-practical-") as directory:
        root = Path(directory)
        workspace, client = root / "workspace", root / "active-client"
        for arm in ("record", "replay"):
            workspace.mkdir(mode=0o700)
            client.mkdir(mode=0o700)
            with endpoint(tape, workspace, replaying=arm == "replay") as server:
                native = run_client(workspace=workspace, run_dir=client, endpoint=server.url, prompt=prompt,
                                    codex=BINARY, cpu=max(os.sched_getaffinity(0)), timeout=60, profile=NATIVE_PROFILE)
                require(server.failure is None, f"{server.failure}: {server.differences}")
                require(len(server.signatures) == 4 and native["ok"] and native["model_requests"] == 4,
                        "native trajectory incomplete")
                pids.add(native["pid"])
                controls.append(server.controls)
            snapshots.append([(workspace / name).read_bytes() for name in ("direct.txt", "indirect.txt")])
            workspace.rename(root / (arm + "-workspace"))
            client.rename(root / (arm + "-client"))
    require(len(pids) == 2 and controls[0] == controls[1] and snapshots[0] == snapshots[1],
            "native controls or resulting edits diverged")
    return {"ok": True, "kind": "native_practical_request_matching_control", "workflow_profile": NATIVE_PROFILE,
            "fresh_native_clients": len(pids), "local_exchanges_per_arm": len(tape), "external_api_requests": 0,
            "local_synthetic_streams_saved_in_memory": len(tape), "independent_file_checks": 2,
            "matching_controls": controls[0]}


if __name__ == "__main__":
    print(json.dumps(main(), sort_keys=True))
