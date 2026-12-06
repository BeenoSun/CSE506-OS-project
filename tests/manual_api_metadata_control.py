"""Compare two fresh native clients as one type of scripted item gains synthetic metadata."""
import argparse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
from unittest.mock import patch

import manual_api_control as control
from manual_api_stub import commands, find_exec, frame, response
from replay_tape import request_signature
from verify_real_demo import read_jsonl


COMMENT = "I will inspect the fixture and run its tests."
MESSAGE_ID = "msg_synthetic_before_first_tool"


def scripted_frames(index, command, tool, metadata_item):
    original = response(index, command, tool).getvalue().split(b"\n\n")[:-1]
    # Move the existing function call to output index 1. Add the same assistant
    # commentary and timing to both arms before any local tool executes.
    item = {"type": "message", "id": MESSAGE_ID, "role": "assistant", "phase": "commentary",
            "content": [{"type": "output_text", "text": COMMENT}]}
    if metadata_item == "message":
        item["metadata"] = {"content_token_count": 13}
    parts = [original[0] + b"\n\n"]
    if index == 0:
        parts.extend([frame("response.output_item.added", output_index=0, item={**item, "content": []}),
                      frame("response.output_text.delta", output_index=0, content_index=0, item_id=MESSAGE_ID, delta=COMMENT),
                      frame("response.output_item.done", output_index=0, item=item)])
    for part in original[1:]:
        event = json.loads(part.split(b"\ndata: ")[1])
        if index == 0 and "output_index" in event:
            event["output_index"] = 1
        if index == 0 and event["type"] == "response.completed":
            event["response"]["output"].insert(0, item)
        if metadata_item == "function_call":
            for output in [event.get("item", {}), *event.get("response", {}).get("output", [])]:
                if output.get("type") == "function_call":
                    output["metadata"] = {"content_token_count": 13}
        kind = event.pop("type")
        parts.append(frame(kind, **event))
    return parts


class ScriptedResponse(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        arm = self.server.arm
        index = len(arm["requests"])
        control.require(self.path == "/v1/responses" and index < 3 and "Authorization" not in self.headers,
                        "unexpected_native_submission")
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        arm["requests"].append(request_signature(request, self.server.project, public_api=True))
        inputs = request["input"]
        comments = [item for item in inputs if item.get("role") == "assistant" and
                    any(part.get("text") == COMMENT for part in item.get("content", []))]
        control.require(len(comments) == int(index > 0), "commentary_missing_from_next_model_request")
        if comments:
            arm["generic_metadata_echoes"] += int("metadata" in comments[0])
        tools = list(request["tools"])
        for item in inputs:
            if item.get("type") == "additional_tools":
                tools.extend(item["tools"])
        tool = find_exec(tools)
        control.require(tool is not None, "missing_native_shell_definition")
        calls = [item for item in inputs if item.get("type") == "function_call"]
        results = [item for item in inputs if item.get("type") == "function_call_output"]
        control.require(len(calls) == len(results) == index, "native_call_or_result_missing")
        for previous, (call, result) in enumerate(zip(calls, results)):
            control.require(call["name"] == tool[1] and json.loads(call["arguments"]) ==
                            {"cmd": self.server.commands[previous]}, "native_shell_name_or_arguments_changed")
            control.require(call["call_id"] == result["call_id"] and result["output"], "orphaned_shell_result")
            arm["generic_metadata_echoes"] += int("metadata" in call)
        command = self.server.commands[index] if index < len(self.server.commands) else None
        chunks = scripted_frames(index, command, tool, arm["metadata_item"])
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for chunk in chunks:
            time.sleep(.01)
            self.wfile.write(chunk)
            self.wfile.flush()
        arm["frames"] += len(chunks)


def run(codex, root, item_type):
    (root / "canary").write_text("synthetic private canary\n")
    arms, local = [], []
    with HTTPServer(("127.0.0.1", 0), ScriptedResponse) as server:
        server.commands = commands(root / "canary")
        server.project = str(root / "project")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            @contextmanager
            def local_server(*args):
                yield f"http://127.0.0.1:{server.server_port}/v1"

            for mode in ("baseline", "metadata"):
                server.arm = {"requests": [], "frames": 0, "generic_metadata_echoes": 0,
                              "metadata_item": item_type if mode == "metadata" else None}
                with patch.object(control, "relay", local_server):
                    outcome = control.phase(root, mode, codex)
                hooks = read_jsonl(root / f"{mode}-hooks.jsonl")
                tool_sequence = [r["command_sha256"] for r in hooks if r["event"] == "PreToolUse"]
                local.append((outcome, tool_sequence))
                arms.append(server.arm)
        finally:
            server.shutdown()
            thread.join()
    control.require(local[0] == local[1], "native_tools_or_accepted_sources_differ")
    control.require(arms[0]["requests"] == arms[1]["requests"], "normalized_model_requests_differ")
    control.require(all((len(a["requests"]), a["frames"], a["generic_metadata_echoes"]) == (3, 18, 0)
                        for a in arms), "unexpected_stream_or_metadata_echo")
    result = {"kind": f"paired_synthetic_{item_type}_metadata_native_client_control", "ok": True,
            "codex_version": subprocess.check_output([str(codex), "--version"], text=True).strip(),
            "external_api_requests": 0, "billed_usd": 0, "scheduler_attached": False,
            "fresh_native_clients": 2, "requests_per_client": 3, "streamed_frames_per_client": 18,
            "synthetic_message_metadata": {"content_token_count": 13},
            "placement": "first exchange assistant commentary before both shell calls",
            "subsequent_requests_per_client_containing_commentary": 2, "generic_metadata_echoes": 0,
            "same_normalized_request_sequences": True, "same_shell_command_hash_sequences": True,
            "shell_exit_codes_per_client": local[0][0][0], "held_out_checks_per_client": local[0][0][1],
            "same_final_source_hashes": True, "tool_guard_violations": 0}
    if item_type == "function_call":
        result["synthetic_function_call_metadata"] = result.pop("synthetic_message_metadata")
        result.update(placement="both shell calls at output item added, done and response completion",
                      tool_names_plaintext_arguments_and_call_result_associations_checked=True,
                      tool_read_private_canary_denied_per_client=True)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", type=Path, required=True)
    parser.add_argument("--item-type", choices=("message", "function_call"), default="message")
    args = parser.parse_args()
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="cse506-metadata-control-") as folder:
        print(json.dumps(run(args.codex.resolve(strict=True), Path(folder), args.item_type), indent=2))
