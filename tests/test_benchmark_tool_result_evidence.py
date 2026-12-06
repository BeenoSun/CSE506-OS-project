"""The optional native-result sidecar stays private and must verify against a separately sealed tape."""
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_tool_result_evidence as sidecars
from benchmark_tape import read_tape, save_tape
from benchmark_tool_result_evidence import ToolResultEvidence, read_sealed_tool_results, verify_sidecar
from restricted_hook import digest
from test_benchmark_native_fidelity import direct_call, exchange, shell_call
from test_benchmark_relay import INSTANCE


WORKSPACE = "/tmp/example-workspace"  # Same private-signature workspace as the native tape fixture.
PROFILE = "native-tools-v3"
SHELL_RESULT = "Chunk ID: fda7\nWall time: 0.71 seconds\nProcess exited with code 0\nOutput:\nexample stdout α\n"
PATCH_RESULT = json.dumps({"metadata": {"exit_code": 0, "duration_seconds": 0.23},
                           "output": "M example.py\n"})
PROMPT = "UNRELATED_USER_PROMPT_MARKER"
INSTRUCTIONS = "UNRELATED_DEVELOPER_INSTRUCTIONS_MARKER"
COMMAND = "cat tool-arguments-must-not-leak.py"
PATCH = "*** Begin Patch\n*** Update File: example.py\n@@\n-old\n+patch-operand-marker\n*** End Patch"


class ToolResultEvidenceTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.tape = root / "tape.json"
        self.sidecar = root / "tool-results.json"

    def capture(self, shell_output=SHELL_RESULT, *, api_key=None):
        shell = shell_call("call_private_shell_identifier", COMMAND)
        patch = direct_call("call_private_patch_identifier", PATCH)
        shell_result = {"type": "function_call_output", "call_id": shell["call_id"], "output": shell_output}
        patch_result = {"type": "custom_tool_call_output", "call_id": patch["call_id"], "output": PATCH_RESULT}
        initial = [{"role": "developer", "content": INSTRUCTIONS}, {"role": "user", "content": PROMPT}]
        after_shell = [*initial, shell, shell_result]
        after_patch = [*after_shell, patch, patch_result]
        inputs = [initial, after_shell, after_patch]
        turns = [exchange([shell], prior=initial), exchange([patch], prior=after_shell),
                 exchange([], prior=after_patch)]
        evidence = ToolResultEvidence()
        for index, (items, turn) in enumerate(zip(inputs, turns, strict=True)):
            request = {"input": items, "model": "gpt-6.2-sol", "stream": True}
            evidence.observe(request, turn, index, WORKSPACE, api_key=api_key)
        save_tape(self.tape, INSTANCE, turns, workflow_profile=PROFILE)
        tape_bytes = self.tape.read_bytes()
        saved = evidence.save(self.tape, INSTANCE)
        self.assertEqual(self.tape.read_bytes(), tape_bytes)
        return saved

    def verify(self, **kwargs):
        return verify_sidecar(self.tape, INSTANCE, WORKSPACE, **kwargs)

    def test_private_accessor_binds_exact_envelopes_to_issuing_and_receiving_turns(self):
        shell_output = [{"type": "input_text", "text": SHELL_RESULT}]
        seal = self.capture(shell_output)["sidecar_sha256"]
        values = read_sealed_tool_results(self.tape, INSTANCE, WORKSPACE, expected_sha256=seal)
        turns = read_tape(self.tape, INSTANCE, workflow_profile=PROFILE)
        shell = shell_call("call_private_shell_identifier", COMMAND)
        patch = direct_call("call_private_patch_identifier", PATCH)
        self.assertEqual(set(values), {digest(shell["call_id"]), digest(patch["call_id"])})
        for call, output, issued, received in ((shell, shell_output, 0, 1), (patch, PATCH_RESULT, 1, 2)):
            with self.subTest(tool=call["name"]):
                result = values[digest(call["call_id"])]
                self.assertEqual(result.model_index, issued)
                self.assertEqual(result.exchange_index, received)
                self.assertEqual(result.request_sha256, turns[received]["request"]["sha256"])
                self.assertEqual(result.raw_sha256, digest(output))
                self.assertEqual(result.output, output)
                self.assertEqual(result.call, {k: v for k, v in call.items() if k != "id"})
        for private in ("example stdout", "M example.py", "0.71 seconds", COMMAND,
                        "patch-operand-marker", shell["call_id"], patch["call_id"]):
            self.assertNotIn(private, repr(values))

    def test_private_accessor_rejects_missing_wrong_and_stale_journal_seals(self):
        seal = self.capture()["sidecar_sha256"]
        args = (self.tape, INSTANCE, WORKSPACE)
        with self.assertRaises(TypeError):
            read_sealed_tool_results(*args)
        for unexpected in (None, "", "0" * 63, "X" * 64, "0" * 64):
            with self.subTest(seal=unexpected), self.assertRaises(ValueError):
                read_sealed_tool_results(*args, expected_sha256=unexpected)
        content = self.sidecar.read_bytes()
        self.sidecar.write_bytes(content + b"\n")
        with self.assertRaises(ValueError):
            read_sealed_tool_results(*args, expected_sha256=seal)
        data = json.loads(content)
        row = next(row for row in data["entries"] if row["output"] == SHELL_RESULT)
        row["output"] = SHELL_RESULT.replace("example stdout", "changed stdout")
        row["raw_sha256"] = digest(row["output"])
        altered = json.dumps(data).encode()
        self.sidecar.write_bytes(altered)
        with self.assertRaises(ValueError):
            read_sealed_tool_results(*args, expected_sha256=sha256(altered).hexdigest())

    def test_private_accessor_returns_only_retained_calls_under_partial_coverage(self):
        summary = self.capture(SHELL_RESULT + "\n" + INSTRUCTIONS)
        self.assertEqual(summary["eligible_results"], 2)
        self.assertIs(summary["complete"], False)
        values = read_sealed_tool_results(self.tape, INSTANCE, WORKSPACE,
                                          expected_sha256=summary["sidecar_sha256"])
        patch_id = digest("call_private_patch_identifier")
        self.assertEqual(set(values), {patch_id})
        self.assertEqual(values[patch_id].output, PATCH_RESULT)

    def test_results_retain_original_envelopes_without_request_or_response_contents(self):
        saved = self.capture()
        raw = self.sidecar.read_bytes()
        self.assertEqual(stat.S_IMODE(self.sidecar.stat().st_mode), 0o600)
        text = raw.decode()
        self.assertIn("example stdout", text)
        self.assertIn("0.71 seconds", text)
        self.assertIn("M example.py", text)
        for excluded in (COMMAND, "patch-operand-marker", "call_private_shell_identifier",
                         "call_private_patch_identifier", PROMPT, INSTRUCTIONS):
            self.assertNotIn(excluded, text)
        report = self.verify(expected_sha256=sha256(raw).hexdigest())
        for summary in (saved, report):
            self.assertIs(summary["ok"], True)
            self.assertIs(summary["complete"], True)
            self.assertEqual(summary["eligible_results"], 2)
            self.assertEqual(summary["retained_results"], 2)
            content = json.dumps(summary)
            for private_text in ("example stdout", "M example.py", COMMAND, PROMPT, INSTRUCTIONS):
                self.assertNotIn(private_text, content)

    def test_rehashing_modified_raw_tool_text_cannot_bypass_the_tape(self):
        self.capture()
        data = json.loads(self.sidecar.read_bytes())
        entry = next(row for row in data["entries"] if row["output"] == SHELL_RESULT)
        entry["output"] = SHELL_RESULT.replace("example stdout", "unrelated body")
        entry["raw_sha256"] = digest(entry["output"])
        altered = json.dumps(data).encode()
        self.sidecar.write_bytes(altered)
        with self.assertRaises(ValueError):
            self.verify(expected_sha256=sha256(altered).hexdigest())
        self.assertEqual(self.sidecar.read_bytes(), altered)

    def test_duplicate_entries_and_wrong_exchange_or_request_anchor_are_rejected(self):
        self.capture()
        original = self.sidecar.read_bytes()
        for edit in ("duplicate", "other turn", "wrong request"):
            data = json.loads(original)
            entry = data["entries"][0]
            if edit == "duplicate":
                data["entries"].append(entry.copy())
            elif edit == "other turn":
                entry["exchange_index"] = 0
            else:
                entry["request_sha256"] = "4" * 64
            self.sidecar.write_text(json.dumps(data))
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                self.verify()

    def test_overlarge_output_is_omitted_in_full_and_coverage_is_partial(self):
        output = SHELL_RESULT + "size-marker" * (sidecars.MAX_VALUE_BYTES // 10)
        saved = self.capture(output)
        self.assertEqual(saved["eligible_results"], 2)
        self.assertEqual(saved["retained_results"], 1)
        self.assertIs(saved["complete"], False)
        self.assertNotIn(b"size-marker", self.sidecar.read_bytes())
        self.assertIs(self.verify()["complete"], False)

    def test_maximum_entries_preserves_a_verifiable_subset(self):
        with patch.object(sidecars, "MAX_ENTRIES", 1):
            self.capture()
            self.assertEqual(len(json.loads(self.sidecar.read_bytes())["entries"]), 1)
            self.assertIs(self.verify()["complete"], False)

    def test_aggregate_file_quota_preserves_the_tape_and_reports_partial_coverage(self):
        with patch.object(sidecars, "MAX_FILE_BYTES", 1100):
            self.capture()
            self.assertLessEqual(self.sidecar.stat().st_size, sidecars.MAX_FILE_BYTES)
            verified = self.verify()
            self.assertEqual(verified["eligible_results"], 2)
            self.assertEqual(verified["retained_results"], 1)
            self.assertIs(verified["complete"], False)

    def test_single_text_part_remains_an_array_in_the_raw_commitment(self):
        original = [{"type": "input_text", "text": SHELL_RESULT}]
        self.capture(original)
        stored = json.loads(self.sidecar.read_bytes())["entries"]
        self.assertTrue(any(entry["output"] == original for entry in stored))
        self.assertIs(self.verify()["complete"], True)

    def test_stdout_echoing_actual_developer_instruction_is_excluded_in_full(self):
        self.capture(SHELL_RESULT + "\n" + INSTRUCTIONS)
        self.assertEqual(self.verify()["retained_results"], 1)
        self.assertNotIn(INSTRUCTIONS.encode(), self.sidecar.read_bytes())
        self.assertNotIn(b"example stdout", self.sidecar.read_bytes())

    def test_saving_again_cannot_replace_the_existing_private_sidecar(self):
        self.capture()
        original = self.sidecar.read_bytes()
        with self.assertRaises((OSError, ValueError)):
            ToolResultEvidence().save(self.tape, INSTANCE, WORKSPACE)
        self.assertEqual(self.sidecar.read_bytes(), original)

    def test_explicit_key_and_sensitive_credential_output_are_never_retained(self):
        key = "not-a-service-key-synthetic-quota-test"
        self.capture(SHELL_RESULT + "\n" + key, api_key=key)
        self.assertNotIn(key.encode(), self.sidecar.read_bytes())
        self.assertEqual(self.verify()["retained_results"], 1)
        self.sidecar.unlink()
        self.tape.unlink()
        sensitive = "Authorization: Bearer not-a-real-credential"
        self.capture(SHELL_RESULT + "\n" + sensitive)
        self.assertNotIn(sensitive.encode(), self.sidecar.read_bytes())
        self.assertEqual(self.verify()["retained_results"], 1)

    def test_verification_refuses_wrong_digest_wrong_instance_and_missing_file(self):
        self.capture()
        with self.assertRaises(ValueError):
            self.verify(expected_sha256="0" * 64)
        with self.assertRaises(ValueError):
            verify_sidecar(self.tape, "pallets__Flask-4046", WORKSPACE)
        self.sidecar.unlink()
        with self.assertRaises((OSError, ValueError)):
            self.verify()

    def test_verification_requires_private_file_directory_and_no_links(self):
        self.capture()
        self.sidecar.chmod(0o644)
        with self.assertRaises((ValueError, OSError)):
            self.verify()
        self.sidecar.chmod(0o600)
        duplicate = self.sidecar.with_name("duplicate.json")
        os.link(self.sidecar, duplicate)
        with self.assertRaises((ValueError, OSError)):
            self.verify()
        self.sidecar.unlink()
        self.sidecar.symlink_to(duplicate)
        with self.assertRaises((ValueError, OSError)):
            self.verify()
        self.sidecar.unlink()
        duplicate.rename(self.sidecar)
        self.tape.parent.chmod(0o750)
        self.addCleanup(self.tape.parent.chmod, 0o700)
        with self.assertRaises((ValueError, OSError)):
            self.verify()
