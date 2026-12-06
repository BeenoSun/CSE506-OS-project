"""A rejected repair can keep a screened private stream for diagnosis."""
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_replay_trials as batch
from replay_api_budget import DEFAULT_MODEL
from replay_tape import TapeError, load_tape, make_exchange, write_tape
from test_api_usage_proof import fixture
from verify_api_usage import (GRANT_COST_CEILING, GRANT_MAX_REQUESTS, GRANT_OPENING_REQUESTS,
                              GRANT_OPENING_UPPER, completed_response)
from verify_real_demo import EvidenceError


class FailedApiCandidateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name)
        self.private = self.output / "relay"
        self.private.mkdir(mode=0o700)
        self.stage = "record-intervals"
        agent = self.output / self.stage / "agents" / "1"
        agent.mkdir(parents=True)
        self.account = SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid())
        self.task = {"task_id": 1, "workload": "intervals", "task_completed": True,
                     "acceptance_ok": False, "ok": False}
        self.result = {"ok": False, "state_after": "disabled", "task_count": 1,
                       "background_count": 2, "tasks": [self.task]}
        check = {"kind": "acceptance", "ok": False, "timed_out": False, "returncode": 1}
        acceptance = {"name": "intervals", "ok": False, "uid": os.getuid(), "euid": os.geteuid(),
                      "checks": [check]}
        (agent / "acceptance.json").write_text(json.dumps(acceptance))
        tape, self.rows, _ = fixture()
        request = tape["exchanges"][0]["request"]
        response = {**completed_response(tape["exchanges"][0]), "id": "resp_fixture", "output": []}
        data = json.dumps({"type": "response.completed", "response": response}).encode()
        exchange = make_exchange(request, [(2, b"data: " + data + b"\n\n")], private_controls=True)
        self.source = self.private / "tape.json"
        write_tape(self.source, "intervals", [exchange], private_controls=True)
        self.rows[0].update(mode="record", api_origin="https://api.openai.com/v1/responses", private_controls=True)
        self.rows[-1].update(mode="record", ok=True, errors=0, expected=1, requests=1)
        self.journal = self.output / "journal.jsonl"
        self.candidate = self.output / "rejected-intervals.json"

    def retain(self, *, authorized_extension=False):
        (self.output / self.stage / "result.json").write_text(json.dumps(self.result))
        self.journal.write_text("".join(json.dumps(row) + "\n" for row in self.rows))
        self.journal.chmod(0o600)
        return batch.retain_rejected_recording(self.output, self.stage, self.private, self.journal,
                                               self.account, DEFAULT_MODEL, 2,
                                               authorized_extension=authorized_extension)

    def test_complete_rejected_candidate_is_private_and_unusable_as_a_tape(self):
        self.retain()
        saved = json.loads(self.candidate.read_text())
        self.assertEqual(saved["disposition"], "independent_acceptance_failed")
        self.assertEqual(saved["recording"], json.loads(self.source.read_text()))
        self.assertEqual(stat.S_IMODE(self.candidate.stat().st_mode), 0o600)
        self.assertFalse((self.output / "tapes" / "intervals.json").exists())
        with self.assertRaises(TapeError):
            load_tape(self.candidate, private_controls=True)

    def test_successful_or_unfinished_task_is_not_a_rejected_candidate(self):
        for change in ({"acceptance_ok": True}, {"acceptance_ok": False, "task_completed": False}):
            with self.subTest(change=change):
                self.task.update(change)
                self.retain()
                self.assertFalse(self.candidate.exists())

    def test_grant_candidate_requires_the_actual_grant_and_settled_receipts(self):
        self.rows[0]["authorized_extension"] = True
        ledger = self.rows[-1]["api_budget"]
        ledger.update(authorized_extension=True, ledger_request_limit=GRANT_OPENING_REQUESTS + GRANT_MAX_REQUESTS,
                      ledger_ceiling_nanousd=GRANT_COST_CEILING, ledger_opening_upper_nanousd=GRANT_OPENING_UPPER,
                      ledger_reserved_attempts=GRANT_OPENING_REQUESTS + 1,
                      ledger_upper_cost_nanousd=GRANT_OPENING_UPPER + ledger["known_cost_nanousd"])
        with self.assertRaises(EvidenceError):
            self.retain(authorized_extension=False)
        self.assertFalse(self.candidate.exists())
        self.assertTrue(self.retain(authorized_extension=True))
        with self.assertRaises(TapeError):
            load_tape(self.candidate, private_controls=True)

    def test_unfinished_endpoint_cannot_leave_a_private_candidate(self):
        self.rows[-1].update(ok=False, errors=1)
        self.retain()
        self.assertFalse(self.candidate.exists())

    def test_completed_endpoint_with_missing_usage_or_tampered_stream_leaves_no_candidate(self):
        receipt = self.rows[1].pop("api_usage")
        with self.assertRaises(EvidenceError):
            self.retain()
        self.assertFalse(self.candidate.exists())

        self.rows[1]["api_usage"] = receipt
        corrupted = json.loads(self.source.read_text())
        corrupted["exchanges"][0]["response_sha256"] = "0" * 64
        self.source.write_text(json.dumps(corrupted))
        with self.assertRaises(TapeError):
            self.retain()
        self.assertFalse(self.candidate.exists())


if __name__ == "__main__":
    unittest.main()
