"""Child process for manual_api_control.py. Only the relay's TLS peer is simulated."""
from email.message import Message
import io
import json
from pathlib import Path
import socket
import sys
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import replay_record
import replay_server
from restricted_hook import command_guard

MODEL = "gpt-5.4-mini"
SYNTHETIC_KEY = "sk-proj-" + "LOCALCONTROLWITHOUTAUTHORITY" * 2
REPAIR = ROOT / "docs/evidence/followup03/trial-1-off/agents/1/implementation/intervals.py"


def block_outbound(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.gethostbyaddr", "socket.gethostbyname",
                 "socket.getnameinfo", "socket.sendto", "socket.sendmsg"}:
        raise RuntimeError("outbound socket operation forbidden by the control")


def loopback_name(host):
    if host != "127.0.0.1":
        raise ValueError("unexpected listener address")
    return "localhost"


def commands(canary):
    if not canary.is_file():
        raise ValueError("missing sandbox canary")
    probe = f"""import os
from pathlib import Path
assert not set(os.environ).intersection({{'OPENAI_API_KEY', 'CODEX_API_KEY', 'CSE506_API_KEY'}})
assert not os.access({str(canary)!r}, os.R_OK)
assert Path('README.md').is_file()
Path('probe-ok').write_text('ok')"""
    regression = """import unittest
from intervals import merge_intervals

class Nested(unittest.TestCase):
    def test_nested(self):
        self.assertEqual(merge_intervals([(1, 8), (3, 5)]), [(1, 8)])"""
    # Give the timing normalizer a distinct shell segment after the heredocs.
    run_tests = "true; python3 -m unittest -v"
    script = (f"set -e\npython3 - <<'PYCONTROL'\n{probe}\nPYCONTROL\n{run_tests}",
            f"set -e\ntest -f probe-ok\ncat >intervals.py <<'PYCONTROL'\n{REPAIR.read_text().rstrip()}\nPYCONTROL\n"
            f"cat >test_regression.py <<'PYCONTROL'\n{regression}\nPYCONTROL\n{run_tests}")
    for command in script:
        if command_guard({"tool_input": {"command": command}}, "Bash"):
            raise ValueError("fixture command denied by the production hook")
    return script


def find_exec(tools, namespace=None):
    for tool in tools:
        if tool.get("type") == "function" and tool.get("name") in ("exec_command", "functions.exec_command"):
            return namespace, tool["name"]
        if tool.get("type") == "namespace":
            nested = find_exec(tool["tools"], tool["name"])
            if nested:
                return nested


def frame(kind, **fields):
    data = json.dumps({"type": kind, **fields}, separators=(",", ":")).encode()
    return b"event: " + kind.encode() + b"\ndata: " + data + b"\n\n"


class EventStream(io.BytesIO):
    status = 200

    def __init__(self, data):
        super().__init__(data)
        self.headers = Message()
        self.headers["Content-Type"] = "text/event-stream"

    def getheader(self, name, default=None):
        return self.headers.get(name, default)

    def readline(self, *args):
        line = super().readline(*args)
        if line.startswith(b"event:"):
            time.sleep(0.01)
        return line


def response(index, command, tool):
    envelope = {"id": f"resp_offline06_{index}", "object": "response", "model": MODEL,
                "status": "in_progress", "output": []}
    frames = [frame("response.created", response=envelope)]
    if command is not None:
        namespace, name = tool
        arguments = json.dumps({"cmd": command}, separators=(",", ":"))
        item = {"type": "function_call", "id": f"fc_offline06_{index}", "call_id": f"call_offline06_{index}",
                "name": name, "arguments": arguments}
        if namespace:
            item["namespace"] = namespace
        frames.extend([frame("response.output_item.added", output_index=0, item={**item, "arguments": ""}),
                       frame("response.function_call_arguments.delta", output_index=0, item_id=item["id"], delta=arguments)])
    else:
        text = "The example repair and its tests passed."
        item = {"type": "message", "role": "assistant", "id": "msg_offline06_final",
                "content": [{"type": "output_text", "text": text}]}
        frames.extend([frame("response.output_item.added", output_index=0, item={**item, "content": []}),
                       frame("response.output_text.delta", output_index=0, content_index=0, item_id=item["id"], delta=text)])
    usage = {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120,
             "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}}
    completed = {**envelope, "status": "completed", "output": [item], "service_tier": "default", "usage": usage}
    frames.extend([frame("response.output_item.done", output_index=0, item=item),
                   frame("response.completed", response=completed)])
    return EventStream(b"".join(frames))


class ScriptedPeer:
    def __init__(self, canary, receipt, *, recording):
        self.recording = recording
        self.unexpected_connection = False
        self.stream = None
        self.commands = commands(canary)
        self.receipt = receipt
        self.posts = []

    def connect(self, host, port=443, **kwargs):
        if not self.recording or host != "api.openai.com" or port != 443:
            self.unexpected_connection = True
            raise ValueError("unexpected destination or dial during replay")
        return self

    def request(self, method, path, body, headers):
        if (method, path, headers.get("Authorization")) != ("POST", "/v1/responses", "Bearer " + SYNTHETIC_KEY):
            raise ValueError("unexpected API request")
        if {"cookie", "chatgpt-account-id", "openai-organization", "openai-project", "x-codex-turn-state"} & set(map(str.lower, headers)):
            raise ValueError("unexpected forwarded client header")
        request = json.loads(body)
        index = len(self.posts)
        if index >= 3 or request.get("stream") is not True or request.get("model") != MODEL or not 0 < request["max_output_tokens"] <= 4096:
            raise ValueError("unexpected request count, model or token cap")
        tools = list(request.get("tools", []))
        for item in request.get("input", []):
            if isinstance(item, dict) and item.get("type") == "additional_tools":
                tools.extend(item["tools"])
        tool = find_exec(tools)
        if not tool:
            raise ValueError("missing native shell tool")
        self.posts.append({"index": index, "shell_schema": True, "output_cap": request["max_output_tokens"]})
        self.receipt.write_text(json.dumps(self.posts))
        self.stream = response(index, self.commands[index] if index < len(self.commands) else None, tool)

    def getresponse(self):
        return self.stream

    def close(self):
        if self.stream is not None:
            self.stream.close()


if __name__ == "__main__":
    canary, receipt, *args = sys.argv[1:]
    sys.addaudithook(block_outbound)
    peer = ScriptedPeer(Path(canary), Path(receipt), recording=args[args.index("--mode") + 1] == "record")
    with patch.object(replay_record.http.client, "HTTPSConnection", peer.connect), \
         patch.object(socket, "getfqdn", loopback_name):
        status = replay_server.main(args)
    sys.exit(status or int(peer.unexpected_connection))
