import base64
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from collections import Counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from audit_replay_artifacts import audit_archive, collect_fields
from replay_tape import make_exchange, request_signature, write_tape


def frame(kind, **fields):
    return ("data: " + json.dumps({"type": kind, **fields}, ensure_ascii=False) + "\n\n").encode()


class ReplayArtifactAuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "tapes").mkdir()

    def tape(self, *optional):
        frames = [frame("response.created", response={"id": "resp_test"}), *optional,
                  frame("response.completed", response={"id": "resp_test", "output": []})]
        ex = make_exchange(request_signature({"model": "m", "input": "public fixture"}), enumerate(frames))
        tape = self.root / "tapes/intervals.json"
        write_tape(tape, "intervals", [ex])
        return tape

    def test_clean_archive_retains_tape_digest_and_scope(self):
        tape = self.tape(frame("response.output_text.delta", delta="Testing the interval fix"))
        (self.root / "batch.json").write_text('{"ok":true}')
        result = audit_archive(self.root)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["tapes"]["intervals"]["sha256"], hashlib.sha256(tape.read_bytes()).hexdigest())
        self.assertEqual(result["tapes"]["intervals"]["requests"], 1)

    def test_encoded_split_tokens_and_opaque_fields_cannot_hide_content(self):
        tape = self.tape(frame("response.output_text.delta", item_id="a", delta="Bearer "),
                  frame("response.output_text.delta", item_id="a", delta="dummy-test-credential"))
        # A text scanner run directly on this JSON file sees neither half of the value.
        payload = json.loads(tape.read_text())
        for part in payload["exchanges"][0]["frames"]:
            part["base64"] = base64.b64encode(part.pop("data").encode()).decode()
        tape.write_text(json.dumps(payload))
        result = audit_archive(self.root)
        self.assertFalse(result["ok"])
        self.assertIn("credential", result["findings"][0]["issues"])
        self.assertNotIn("dummy-test-credential", json.dumps(result))
        issues = set()
        collect_fields({"encrypted_content": "provider-generated-opaque-data"}, issues, Counter(), stream=True)
        self.assertEqual(issues, {"unprojected_reasoning_field"})

    def test_private_name_symlink_and_raw_request(self):
        self.tape()
        (self.root / "auth.json").write_text("do not read")
        (self.root / "bad-symlink").symlink_to(self.root / "auth.json")
        (self.root / "surprise.json").write_text("should not be opened")
        (self.root / "record-intervals").mkdir()
        (self.root / "record-intervals/run.json").write_text('{"model":"mock","input":[{"text":"private-sentinel"}]}')
        result = audit_archive(self.root)
        issues = {x for item in result["findings"] for x in item["issues"]}
        self.assertEqual(issues, {"nonregular_file", "private_file", "raw_model_request_or_echo", "unexpected_archive_file"})
        self.assertNotIn("private-sentinel", json.dumps(result))

    def test_escaped_argument_is_scanned_and_public_projection_recognized(self):
        issues = set()
        counts = Counter()
        collect_fields({"arguments": json.dumps({"user_id": "id"}),
                        "encrypted_content": "cse506-replay-sha256:" + "0"*64}, issues, counts, stream=True)
        self.assertEqual(issues, {"sensitive_field"})
        self.assertEqual(counts["projected_reasoning_fields"], 1)

    def test_batch_hash_cannot_attest_different_tape(self):
        self.tape()
        (self.root / "batch.json").write_text(json.dumps({"tapes": {"intervals": "0"*64}}))
        result = audit_archive(self.root)
        self.assertIn({"issues": ["batch_tape_digests_mismatch"]}, result["findings"])
