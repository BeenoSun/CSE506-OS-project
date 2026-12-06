import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_tape
from benchmark_tape import MODEL, TapeError, read_tape, save_tape
from replay_tape import make_exchange, request_signature


INSTANCE = "pallets__Flask-4045"


def event(kind, **fields):
    return b"data: " + json.dumps({"type": kind, **fields}).encode() + b"\n\n"


def exchange(*, annotation=None, public_api=True, requested=MODEL, returned=MODEL, effort="medium"):
    request = {"model": requested, "reasoning": {"effort": "medium"}, "input": "public fixture", "stream": True}
    frames = [event("response.created", response={"id": "resp_test"})]
    if annotation:
        frames.append(event("response.output_item.done", output_index=0, item={
            "type": "message", "role": "assistant", "id": "msg_test", "content": [], "metadata": annotation}))
    frames.append(event("response.completed", response={"id": "resp_test", "model": returned,
                                                        "reasoning": {"effort": effort, "mode": "standard"}}))
    return make_exchange(request_signature(request, public_api=public_api), enumerate(frames, 1),
                         private_controls=True,
                         http_safety_treatment={"enabled_header_present": True, "faster_model": MODEL})


class BenchmarkTapeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "tape.json"

    def test_binds_exact_task_configuration_and_native_timing(self):
        turns = [exchange(), exchange(returned="gpt-6.2-sol-2026-12-01")]
        save_tape(self.path, INSTANCE, turns)
        self.assertEqual(turns, read_tape(self.path, INSTANCE))
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        with self.assertRaises(TapeError):
            read_tape(self.path, INSTANCE.lower())
        with self.assertRaises(FileExistsError):
            save_tape(self.path, INSTANCE, turns[:1])
        tape = json.loads(self.path.read_text())
        tape["reasoning"]["effort"] = "high"
        self.path.write_text(json.dumps(tape))
        with self.assertRaises(TapeError):
            read_tape(self.path, INSTANCE)

    def test_revalidates_every_exchange_and_honors_response_controls(self):
        save_tape(self.path, INSTANCE, [exchange(annotation={"sequence_estimate": 4})])
        tape = json.loads(self.path.read_text())
        self.assertEqual(tape["visibility"], "private_archive_only")
        with self.assertRaises(TapeError):
            read_tape(self.path, INSTANCE)
        tape["visibility"] = "private"
        self.path.write_text(json.dumps(tape))
        with self.assertRaises(TapeError):
            read_tape(self.path, INSTANCE)

    def test_rejects_wrong_model_configuration_origin_and_frame_digest(self):
        for bad in (exchange(requested="gpt-5.4-mini"), exchange(returned="gpt-5.4-mini"),
                    exchange(effort="high"), exchange(public_api=False)):
            with self.subTest(), self.assertRaises(TapeError):
                save_tape(self.path, INSTANCE, [bad])
        value = exchange()
        save_tape(self.path, INSTANCE, [value])
        tape = json.loads(self.path.read_text())
        tape["exchanges"][0]["response_sha256"] = "a" * 64
        self.path.write_text(json.dumps(tape))
        with self.assertRaises(TapeError):
            read_tape(self.path, INSTANCE)

    def test_private_location_and_bounded_write_even_for_control_free_data(self):
        value = exchange()
        with patch.object(benchmark_tape, "MAX_TAPE_BYTES", 8), self.assertRaises(TapeError):
            save_tape(self.path, INSTANCE, [value])
        self.assertEqual(list(self.path.parent.iterdir()), [])
        with self.assertRaises(TapeError):
            save_tape(self.path, "../other", [value])
        self.path.parent.chmod(0o755)
        with self.assertRaises(TapeError):
            save_tape(self.path, INSTANCE, [value])
        self.path.parent.chmod(0o700)
        save_tape(self.path, INSTANCE, [value])
        self.path.chmod(0o644)
        with self.assertRaises(TapeError):
            read_tape(self.path, INSTANCE)
        self.path.chmod(0o600)
        os.link(self.path, self.path.with_suffix(".linked"))
        with self.assertRaises(TapeError):
            read_tape(self.path, INSTANCE)


if __name__ == "__main__":
    unittest.main()
