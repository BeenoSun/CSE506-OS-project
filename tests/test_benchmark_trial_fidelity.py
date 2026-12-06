"""A private synthetic tape exercises the public benchmark fidelity verifier offline."""
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_grader import candidate_row, grading_pins
from benchmark_tape import MODEL, REASONING, save_tape
from benchmark_trial_fidelity import verify_pair, verify_record
from replay_tape import frame_bytes, make_exchange, request_signature
from restricted_hook import digest


INSTANCE = "astropy__astropy-7746"
COMMAND = "printf private_test_output"
COMMAND_SHA = sha256(COMMAND.encode()).hexdigest()
TOKEN_COUNTS = {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}


def exchanges():
    call = {"type": "function_call", "id": "fc_example", "call_id": "call_example", "name": "exec_command",
            "arguments": json.dumps({"cmd": COMMAND})}
    result = []
    for index, output in enumerate(([call], [])):
        signature = request_signature({"input": str(index), "model": MODEL, "stream": True}, public_api=True)
        response = {"model": MODEL, "id": "resp_fixture", "usage": TOKEN_COUNTS, "reasoning": REASONING,
                    "output": output, "status": "completed"}
        event = ("data: " + json.dumps({"type": "response.completed", "response": response}) + "\n\n").encode()
        result.append(make_exchange(signature, [(10, event)], headers_ns=5, private_controls=True))
    return result


def write_rows(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    return path


def journal(mode, turns, delay):
    record = mode == "record"
    pid = 2 if record else 3
    host = dict(pid=pid, uid=65534, start_ticks=pid, scheduler_policy=0, cpu_affinity=[4], mode=mode)
    rows = [dict(host, type="server_start", instance=INSTANCE, model=MODEL, effort="medium", reasoning_mode="standard",
                 source="openai_responses_api" if record else "tape", process_cpu_ns=1, monotonic_ns=1)]
    for i, exchange in enumerate(turns):
        start = 200_000_000 + 400_000_000*i
        signature = json.dumps(exchange["request"], sort_keys=True, separators=(",", ":")).encode()
        frames = [dict(target_ns=t, actual_ns=t+delay, sha256=sha256(data).hexdigest())
                  for t, data in frame_bytes(exchange)]
        row = dict(type="exchange", mode=mode, serving_tid=pid, cpu_affinity=[4], index=i, request_ns=start,
                   complete_ns=start + delay + 20, request_sha256=sha256(signature).hexdigest(),
                   headers_ns=6, frames=frames)
        if record:
            row.update(api_request=dict(model=MODEL, reasoning=REASONING, store=False, max_output_tokens=100,
                                        service_tier="default"),
                       api_usage=dict(model=MODEL, input_tokens=10, output_tokens=5,
                                      lower_cost_nanousd=51000, upper_cost_nanousd=100000))
        rows.append(row)
    return rows + [dict(host, type="summary", ok=True, errors=0, requests=2, expected=2,
                        outbound_post_attempts=2 if record else 0, process_cpu_ns=500, monotonic_ns=900_000_000)]


def native(mode):
    record = mode == "record"
    pid = 12 if record else 13
    events = ["PreModelRequest", "PostModelRequest", "PreToolUse", "PostToolUse",
              "PreModelRequest", "PostModelRequest", "Stop"]
    rows = []
    for i, event in enumerate(events, 1):
        row = dict(uid=1000, euid=1000, nearest_codex_ancestor={"pid": pid}, affinity=[2], policy=0,
                   event=event, guard={"violations": [], "decision": "allow"}, entry_ns=i*110_000_000)
        if "Model" in event:
            row.update(request_key=str(i > 2), error_present=False, status="completed")
        if "Tool" in event:
            row.update(tool_name="Bash", tool_use_id=digest("call_example"),
                       command_sha256=COMMAND_SHA, tool_response_present=True)
        rows.append(row)
    return rows, dict(ok=True, model=MODEL, effort="medium", mode="standard", returncode=0, timed_out=False,
                      uid=1000, pid=pid, cpu=2, policy=0, started_ns=1, finished_ns=900_000_000,
                      command_sha256=[COMMAND_SHA], codex_sha256="c"*64, events=events, tool_calls=1,
                      model_requests=2, outcomes=[{"exit_code": 0, "output_sha256": ("a" if record else "b")*64}])


class BenchmarkFidelityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.path = self.folder / "private.json"
        self.turns = exchanges()
        save_tape(self.path, INSTANCE, self.turns)
        inventory, row = candidate_row(INSTANCE)
        image, grader = grading_pins(inventory, row)
        self.args = {}
        for mode in ("record", "replay"):
            hooks, client = native(mode)
            self.args[mode+"_client"] = client
            self.args[mode+"_hooks"] = write_rows(self.folder / (mode+"-hooks"), hooks)
            self.args[mode+"_journal"] = write_rows(self.folder / (mode+"-journal"), journal(mode,self.turns,30))
            self.args[mode+"_grade"] = dict(instance_id=INSTANCE, status="accepted", base_commit=row["base_commit"],
                grader_commit=grader["commit"], dataset_revision=inventory["revision"],
                image_manifest=image["platform_manifest_digest"], official_run_id="pilot-"+mode[2]*32,
                patch_bytes=100, patch_sha256="0"*64,
                tests={k: {"passed": 1, "expected": 1, "failed": 0} for k in ("FAIL_TO_PASS", "PASS_TO_PASS")})
        self.args["replay_grade"]["official_run_id"] = "pilot-"+"f"*32

    def verify(self):
        return verify_pair(INSTANCE, self.path, **self.args)

    def test_verified_pair_discloses_only_screened_totals(self):
        report = self.verify()
        self.assertTrue(report["ok"])
        self.assertEqual(report["matching_raw_output_digests"], 0)
        self.assertEqual(report["matching_tool_calls"], 1)
        self.assertEqual(report["frames"], 2)
        self.assertEqual(report["replay_outbound_requests"], 0)
        self.assertNotIn(COMMAND, json.dumps(report))
        report = verify_record(INSTANCE, self.path, **{k:v for k,v in self.args.items() if k.startswith("record_")})
        self.assertEqual(report["usage"]["input_tokens"],20)

    def test_rejects_different_final_patch_or_grader_reuse(self):
        grade = self.args["replay_grade"]
        grade["official_run_id"] = self.args["record_grade"]["official_run_id"]
        with self.assertRaises(ValueError):
            self.verify()
        grade["official_run_id"] = "pilot-"+"0"*32
        grade["patch_sha256"] = "f"*64
        with self.assertRaises(ValueError):
            self.verify()

    def test_recording_digest_identifies_the_exact_private_bytes(self):
        record_args = {k: v for k, v in self.args.items() if k.startswith("record_")}
        original = self.path.read_bytes()
        for content in (original, original + b"\n"):
            self.path.write_bytes(content)
            expected = sha256(content).hexdigest()
            recording = verify_record(INSTANCE, self.path, **record_args)
            self.assertEqual(recording["recording_sha256"], expected)
            self.assertEqual(self.verify()["recording_sha256"], expected)

    def test_rejects_a_different_executed_command(self):
        self.args["replay_client"]["command_sha256"] = ["0"*64]
        with self.assertRaises(ValueError):
            self.verify()

    def test_runtime_and_workflow_profile_must_be_equivalent(self):
        from benchmark_python import pin
        for key, valid in (("runtime_image", pin(INSTANCE)), ("workflow_profile", "foreground-shell-v2")):
            with self.subTest(key=key):
                self.args["replay_client"][key] = valid
                with self.assertRaisesRegex(ValueError, "profile changed"):
                    self.verify()
                self.args["record_client"][key] = valid
                self.assertTrue(self.verify()["ok"])
                self.args["record_client"][key] = self.args["replay_client"][key] = "unknown"
                with self.assertRaises(ValueError):
                    self.verify()
                del self.args["replay_client"][key]
                del self.args["record_client"][key]

    def test_rejects_cost_inconsistent_with_terminal_usage(self):
        rows = journal("record", self.turns, 30)
        rows[1]["api_usage"]["upper_cost_nanousd"] = 999_999
        write_rows(self.args["record_journal"], rows)
        with self.assertRaisesRegex(ValueError, "cost"):
            self.verify()

    def test_rejects_timing_distortion_or_offline_provider_dispatch(self):
        rows = journal("replay", self.turns, 20_000_000)
        write_rows(self.args["replay_journal"], rows)
        with self.assertRaisesRegex(ValueError,"lateness"):
            self.verify()
        rows = journal("replay", self.turns, 30)
        rows[-1]["outbound_post_attempts"] = 1
        write_rows(self.args["replay_journal"], rows)
        with self.assertRaisesRegex(ValueError,"outbound"):
            self.verify()
