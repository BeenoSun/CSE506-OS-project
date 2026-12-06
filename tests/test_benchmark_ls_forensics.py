"""Exercise offline timestamp recovery using only synthetic directory listings."""
import hashlib
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_listing_model import model_stdout
from benchmark_ls_forensics import recover_minutes
from benchmark_result_match import canonical_tool_output, tool_result_evidence


WORKSPACE = "/tmp/synthetic-ls-forensics/workspace"
CALL = {"type": "function_call", "name": "exec_command", "call_id": "call-synthetic",
        "arguments": json.dumps({"cmd": "ls -la ."})}
CANONICAL = "Process exited with code 0\nOutput:\n"
NATIVE = "Chunk ID: 3a\nWall time: 0.0012 seconds\nProcess exited with code 0\nOutput:\n"
NAMES = (".", "..", "workspace", "unpublished-folder")


def listing(times):
    rows = [f"drwxr-xr-x 2 runner staff 4096 Dec  6 {stamp} {name}\n"
            for name, stamp in zip(NAMES, times, strict=True)]
    return "total 24\n" + "".join(rows) + "-rw-r--r-- 1 runner staff 19 Dec  6 07:02 fixture.txt\nshell end\n"


def receipt(output, call=CALL):
    result = {"type": "function_call_output", "call_id": call["call_id"], "output": output}
    projected = canonical_tool_output(result, call, WORKSPACE)
    return tool_result_evidence(projected, call)["output_sha256"]


def native_sha(body):
    return hashlib.sha256(body.encode()).hexdigest()


class TimestampRecoveryTests(unittest.TestCase):
    def test_ls_must_start_a_shell_command(self):
        original = CANONICAL + listing(["08:20"] * 4)
        replay = CANONICAL + listing(["13:22"] * 4)
        for command, expected in (("echo ls -la", False), ("true && /bin/ls -la", True),
                                  ("true\nls -la", True)):
            with self.subTest(command=command):
                call = {**CALL, "arguments": json.dumps({"cmd": command})}
                report = recover_minutes(original, receipt(replay, call), call, WORKSPACE, ["13:22"])
                self.assertEqual(report["status"], "matched" if expected else "invalid_input")
                self.assertIs(report["model_digest_verified"], expected)

    def test_finds_directory_minutes_across_native_result_encodings(self):
        original = listing(["08:20"] * 4)
        replay = listing(["13:22"] * 4)
        for header, structured in ((CANONICAL, False), (NATIVE, False), (NATIVE, True)):
            with self.subTest(header=header.splitlines()[0], structured=structured):
                def wrap(body):
                    text = header + body
                    return [{"type": "input_text", "text": text}] if structured else text

                result = recover_minutes(wrap(original), receipt(wrap(replay)), CALL, WORKSPACE,
                                         ["13:22"], native_sha(original), native_sha(replay))
                self.assertEqual(result["status"], "matched")
                for key in ("model_digest_verified", "native_record_verified", "native_replay_verified"):
                    self.assertIs(result[key], True)
                self.assertEqual(result["changed_cells"], 4)
                self.assertEqual(result["roles"], {"current_directory": 1, "parent_directory": 1,
                                                  "workspace_directory": 1, "other_directory": 1})
                public = json.dumps(result)
                for private in ("13:22", "08:20", "unpublished-folder", native_sha(original),
                                native_sha(replay), "runner", WORKSPACE):
                    self.assertNotIn(private, public)

    def test_only_observed_minutes_can_replace_directory_timestamps(self):
        original = listing(["08:20"] * 4)
        changed = listing(["08:20", "13:22", "13:23", "08:20"])
        matched = recover_minutes(CANONICAL + original, receipt(CANONICAL + changed), CALL, WORKSPACE,
                                  ["13:23", "13:22"])
        self.assertTrue(matched["model_digest_verified"])
        self.assertEqual(matched["changed_cells"], 2)
        changes = {"regular_file_time": ("07:02", "13:22"), "day": ("Dec  6", "Dec  7"),
                   "ownership": ("staff", "other"), "additional_output": ("shell end", "output end"),
                   "unobserved_minute": ("13:23", "13:24")}
        for label, (old, new) in changes.items():
            with self.subTest(change=label):
                candidate = changed.replace(old, new, 1)
                result = recover_minutes(CANONICAL + original, receipt(CANONICAL + candidate), CALL, WORKSPACE,
                                         ["13:23", "13:22"])
                self.assertNotEqual(result["status"], "matched")
                self.assertFalse(result["model_digest_verified"])

    def test_caps_evidence_minutes_before_search(self):
        original = CANONICAL + listing(["08:20"] * 4)
        expected = receipt(CANONICAL + listing(["13:22"] * 4))

        def excessive_candidates():
            yield from ["13:22"] * 17
            self.fail("enumerated past the candidate limit")

        for values in (excessive_candidates(), ["24:01"], ["19:60"], ["13:22", "path/to/private"]):
            with self.subTest(input_type=type(values).__name__):
                result = recover_minutes(original, expected, CALL, WORKSPACE, values)
                self.assertEqual(result["status"], "invalid_input")
                self.assertFalse(result["model_digest_verified"])

    def test_clipped_model_receipt_does_not_verify_complete_native_stdout(self):
        prefix = "synthetic prefix\n" * 900
        record = prefix + listing(["08:20"] * 4)
        replay = prefix + listing(["13:22"] * 4)
        # Private sidecar holds model-visible output. Byte 6200 remains absent
        # from both views even when the complete native transcript differs there.
        modified = replay[:6200] + "!" + replay[6201:]
        self.assertEqual(model_stdout(modified), model_stdout(replay))
        result = recover_minutes(CANONICAL + model_stdout(record), receipt(CANONICAL + model_stdout(replay)),
                                 CALL, WORKSPACE, ["13:22"], native_sha(record), native_sha(modified))
        self.assertTrue(result["model_digest_verified"])
        self.assertFalse(result["native_record_verified"])
        self.assertFalse(result["native_replay_verified"])

    def test_full_native_receipts_are_verified_independently(self):
        original, replay = (listing([stamp] * 4) for stamp in ("08:20", "13:22"))
        expected = receipt(CANONICAL + replay)
        for record_sha, replay_sha, first_ok, second_ok in (
                (native_sha(original), native_sha(replay + "!"), True, False),
                (native_sha(original + "!"), native_sha(replay), False, True),
                (None, None, None, None)):
            with self.subTest(record_verified=first_ok, replay_verified=second_ok):
                result = recover_minutes(CANONICAL + original, expected, CALL, WORKSPACE, ["13:22"],
                                         record_sha, replay_sha)
                self.assertTrue(result["model_digest_verified"])
                self.assertIs(result["native_record_verified"], first_ok)
                self.assertIs(result["native_replay_verified"], second_ok)


if __name__ == "__main__":
    unittest.main()
