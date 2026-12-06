"""Verify tape visibility and file permissions for recorded native routing metadata."""
import json
from pathlib import Path
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from replay_tape import (TapeError, load_tape, load_tape_for_private_audit, make_exchange,
                         request_signature, write_tape)


SIGNATURE = request_signature({"input": "public intervals fixture"}, hosted=True)
TERMINAL = b'data: {"type":"response.completed","response":{"id":"resp_fixture"}}\n\n'
PRIVATE_MODEL = "gpt-6.2-fixture"


def exchange(model, *, private_controls=False, frames=None):
    treatment = {"enabled_header_present": True, "faster_model": model}
    return make_exchange(SIGNATURE, frames or [(1, TERMINAL)],
                         private_controls=private_controls, http_safety_treatment=treatment)


class PrivateTreatmentTapeTests(unittest.TestCase):
    def test_private_routing_value_alone_requires_explicit_opt_in_and_private_tape(self):
        with self.assertRaises(TapeError):
            exchange(PRIVATE_MODEL)
        record = exchange(PRIVATE_MODEL, private_controls=True)
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "intervals.json"
            with self.assertRaises(TapeError):
                write_tape(path, "intervals", [record])
            self.assertFalse(path.exists())
            write_tape(path, "intervals", [record], private_controls=True)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
            with self.assertRaises(TapeError):
                load_tape(path)
            tape = load_tape(path, private_controls=True)
            self.assertEqual((tape["version"], tape["visibility"]), (2, "private_provider_controls"))
            self.assertEqual(tape["exchanges"], [record])

    def test_public_relabel_does_not_change_private_content_disposition(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "intervals.json"
            record = exchange(PRIVATE_MODEL, private_controls=True)
            write_tape(path, "intervals", [record], private_controls=True)
            tampered = json.loads(path.read_text())
            del tampered["visibility"]
            tampered["version"] = 1
            path.write_text(json.dumps(tampered))
            for reader in (load_tape, lambda p: load_tape(p, private_controls=True),
                           load_tape_for_private_audit):
                with self.subTest(reader=reader), self.assertRaises(TapeError):
                    reader(path)

    def test_private_permissions_are_required_for_header_only_tapes(self):
        with tempfile.TemporaryDirectory() as temporary:
            parent = Path(temporary)
            path = parent / "intervals.json"
            record = exchange(PRIVATE_MODEL, private_controls=True)
            parent.chmod(0o750)
            with self.assertRaises(TapeError):
                write_tape(path, "intervals", [record], private_controls=True)
            self.assertFalse(path.exists())
            parent.chmod(0o700)
            write_tape(path, "intervals", [record], private_controls=True)
            path.chmod(0o640)
            with self.assertRaises(TapeError):
                load_tape(path, private_controls=True)
            path.chmod(0o600)
            parent.chmod(0o750)
            with self.assertRaises(TapeError):
                load_tape(path, private_controls=True)

    def test_public_allowlisted_and_empty_fallback_retain_wire_semantics_in_v1(self):
        for model in ("gpt-6.2-sol", ""):
            with self.subTest(model=model), tempfile.TemporaryDirectory() as temporary:
                path = Path(temporary) / "intervals.json"
                record = exchange(model, private_controls=True)
                write_tape(path, "intervals", [record], private_controls=True)
                loaded = load_tape(path)
                self.assertEqual(loaded["version"], 1)
                self.assertNotIn("visibility", loaded)
                self.assertEqual(loaded["exchanges"][0]["http_safety_treatment"],
                                 {"enabled_header_present": True, "faster_model": model})

    def test_private_mode_rejects_nonmodel_header_values(self):
        values = ("/tmp/fixture", "https://example.invalid/fixture", "Bearer dummy-credential",
                  "x_token=synthetic", "gpt-6.2-fixture\r\nx-routing: fixture")
        for value in values:
            with self.subTest(value=value), self.assertRaises(TapeError):
                exchange(value, private_controls=True)

    def test_archive_only_control_takes_precedence_over_private_routing_value(self):
        event = {"type": "response.metadata", "response_id": "resp_fixture",
                 "metadata": {"openai_chatgpt_moderation_metadata": {"safety_recourse": {"status": "review"}}}}
        control = b"data: " + json.dumps(event).encode() + b"\n\n"
        record = exchange(PRIVATE_MODEL, private_controls=True, frames=[(1, control), (2, TERMINAL)])
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "intervals.json"
            write_tape(path, "intervals", [record], private_controls=True)
            tape = load_tape_for_private_audit(path)
            self.assertEqual(tape["visibility"], "private_archive_only")
            with self.assertRaises(TapeError):
                load_tape(path, private_controls=True)


if __name__ == "__main__":
    unittest.main()
