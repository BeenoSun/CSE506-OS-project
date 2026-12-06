"""Exercise the public API pilot's spending policy without contacting a provider."""
import copy
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from replay_api_budget import (API_BUDGET_NANOUSD, DEFAULT_MODEL, EXTENSION_REQUESTS, INPUT_TOKEN_LIMIT,
                               MAX_OUTPUT_TOKENS, MAX_POST_COST, MAX_REQUESTS, PILOT_CEILING_NANOUSD, ApiBudget, BudgetError,
                               normalize_usage, prepare_api_request, usage_cost_nanousd)


def request():
    return {
        "model": DEFAULT_MODEL,
        "stream": True,
        "input": [{"role": "user", "content": [{"type": "input_text", "text": "Repair intervals."}]}],
        "tools": [{"type": "function", "name": "exec_command", "parameters": {"type": "object"}}],
    }


def completed():
    return {
        "model": "gpt-5.4-mini-2026-03-17",
        "usage": {
            "input_tokens": 1_000,
            "input_tokens_details": {"cached_tokens": 250},
            "output_tokens": 90,
            "output_tokens_details": {"reasoning_tokens": 30},
            "total_tokens": 1_090,
        },
    }


class ApiBudgetTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.ledger = Path(directory.name) / "ledger.jsonl"

    def budget(self, max_requests=MAX_REQUESTS):
        return ApiBudget(model=DEFAULT_MODEL, max_requests=max_requests, ledger=self.ledger)

    def test_standard_pricing_and_absolute_pilot_ceiling(self):
        self.assertEqual(DEFAULT_MODEL, "gpt-5.4-mini")
        self.assertEqual(usage_cost_nanousd(1_000_000, 0, 0), 750_000_000)
        self.assertEqual(usage_cost_nanousd(1_000_000, 1_000_000, 0), 75_000_000)
        self.assertEqual(usage_cost_nanousd(0, 0, 1_000_000), 4_500_000_000)
        worst_post = usage_cost_nanousd(INPUT_TOKEN_LIMIT, 0, MAX_OUTPUT_TOKENS)
        self.assertEqual(worst_post * MAX_REQUESTS, 3_821_184_000)
        self.assertLess(worst_post * MAX_REQUESTS, API_BUDGET_NANOUSD)

    def test_provider_body_is_limited_without_mutating_native_request(self):
        native = dict(request(), service_tier="auto", max_output_tokens=100_000)
        native["tools"] = [
            {"type": "namespace", "name": "fixture", "description": "Local tools", "tools": native["tools"]},
            {"type": "tool_search", "execution": "client", "description": "Local lookup", "parameters": {}},
        ]
        native["input"].extend([
            {"type": "function_call_output", "call_id": "fixture-result", "output": "successful test"},
            {"type": "additional_tools", "tools": [{"type": "custom", "name": "apply_patch"}]},
        ])
        before = copy.deepcopy(native)
        outbound = prepare_api_request(native)
        self.assertEqual(native, before)
        self.assertEqual(outbound["input"], native["input"])
        self.assertEqual(outbound["tools"], native["tools"])
        self.assertEqual(outbound["service_tier"], "default")
        self.assertIs(outbound["store"], False)
        self.assertEqual(outbound["max_output_tokens"], MAX_OUTPUT_TOKENS)
        native["max_output_tokens"] = 256
        self.assertEqual(prepare_api_request(native)["max_output_tokens"], 256)

    def test_provider_tools_and_nonstandard_pricing_are_blocked_before_reservation(self):
        bad_fields = [
            {"tools": [{"type": "web_search"}]},
            {"tools": [{"type": "namespace", "name": "fixture", "tools": [{"type": "web_search"}]}]},
            {"tools": [{"type": "tool_search", "execution": "server"}]},
            {"tools": [{"type": "code_interpreter", "container": {"type": "auto"}}]},
            {"tools": [{"type": "shell", "environment": {"type": "container_auto"}}]},
            {"input": [{"role": "user", "content": [{"type": "input_image", "image_url": "fixture"}]}]},
            {"input": [{"type": "additional_tools", "tools": [{"type": "file_search"}]}]},
            {"input": [{"type": "item_reference", "id": "fixture"}]},
            {"previous_response_id": "fixture"},
            {"service_tier": "priority"},
            {"model": "gpt-5.4"},
            {"max_output_tokens": True},
            {"instructions": "x" * (256 * 1024 + 1)},
        ]
        budget = self.budget()
        for fields in bad_fields:
            with self.subTest(fields=tuple(fields)), self.assertRaises(BudgetError):
                budget.reserve(dict(request(), **fields))
        self.assertEqual(budget.summary()["ledger_reserved_attempts"], 0)

    def test_completed_response_replaces_its_own_reservation_only(self):
        interrupted = self.budget()
        interrupted.reserve(request())
        session = self.budget(max_requests=1)
        session.reserve(request())
        receipt = session.complete(completed())
        self.assertEqual(receipt["model"], "gpt-5.4-mini-2026-03-17")
        self.assertEqual(receipt["cost_nanousd"], 986_250)
        self.assertEqual(receipt["reasoning_tokens"], 30)
        summary = session.summary()
        self.assertEqual(summary["reserved_attempts"], 1)
        self.assertEqual(summary["completed_requests"], 1)
        self.assertEqual(summary["unsettled_attempts"], 0)
        self.assertEqual(summary["total_tokens"], 1_090)
        self.assertEqual(summary["known_cost_nanousd"], receipt["cost_nanousd"])
        self.assertEqual(summary["upper_cost_nanousd"], receipt["cost_nanousd"])
        self.assertEqual(summary["ledger_reserved_attempts"], 2)
        self.assertEqual(summary["ledger_upper_cost_nanousd"], 318_432_000 + receipt["cost_nanousd"])
        for action in (lambda: session.complete(completed()), lambda: session.reserve(request())):
            with self.assertRaises(BudgetError):
                action()
        self.assertEqual(stat.S_IMODE(self.ledger.stat().st_mode), 0o600)
        self.assertNotIn("Repair intervals", self.ledger.read_text())

    def test_invalid_usage_cannot_release_dispatch_reservation(self):
        budget = self.budget()
        budget.reserve(request())
        invalid_usage = [
            {"total_tokens": 999},
            {"output_tokens": True},
            {"input_tokens_details": {"cached_tokens": 1001}},
            {"output_tokens_details": {"reasoning_tokens": 91}},
            {"output_tokens": MAX_OUTPUT_TOKENS + 1, "total_tokens": 1000 + MAX_OUTPUT_TOKENS + 1},
        ]
        for replacement in invalid_usage:
            response = completed()
            response["usage"].update(replacement)
            with self.subTest(fields=tuple(replacement)), self.assertRaises(BudgetError):
                budget.complete(response)
        with self.assertRaises(BudgetError):
            normalize_usage(dict(completed(), model="another-billing-model"))
        summary = self.budget().summary()
        self.assertEqual(summary["ledger_reserved_attempts"], 1)
        self.assertEqual(summary["ledger_upper_cost_nanousd"], 318_432_000)

    def test_insecure_or_redirected_ledger_cannot_authorize_a_request(self):
        self.ledger.write_text("")
        self.ledger.chmod(0o644)
        with self.assertRaises((BudgetError, OSError)):
            self.budget().reserve(request())
        self.ledger.unlink()
        target = self.ledger.parent / "target"
        target.touch(mode=0o600)
        self.ledger.symlink_to(target)
        with self.assertRaises((BudgetError, OSError)):
            self.budget().reserve(request())
        self.assertEqual(target.read_bytes(), b"")

    def test_inherited_fd_shares_persistent_budget_and_stays_open_for_the_relay(self):
        fd = os.open(self.ledger, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        relay = ApiBudget(ledger=fd)
        relay.reserve(request())
        self.assertEqual(self.budget().summary()["ledger_reserved_attempts"], 1)
        receipt = relay.complete(completed())
        self.assertEqual(self.budget().summary()["ledger_upper_cost_nanousd"], receipt["cost_nanousd"])
        self.assertGreater(os.fstat(fd).st_size, 0)

    def test_fd_without_required_open_flags_cannot_write_a_reservation(self):
        self.ledger.touch(mode=0o600)
        for mode in (os.O_RDONLY, os.O_WRONLY | os.O_APPEND):
            with self.subTest(mode=mode):
                fd = os.open(self.ledger, mode)
                try:
                    with self.assertRaises((BudgetError, OSError)):
                        ApiBudget(ledger=fd).reserve(request())
                finally:
                    os.close(fd)
                self.assertEqual(self.ledger.read_bytes(), b"")

    def test_truncated_or_conflicting_ledger_prevents_new_dispatch(self):
        self.ledger.touch(mode=0o600)
        for corrupt in (b'{"attempt":1}', b'{"attempt":2}\n',
                        b'{"attempt":1}\n{"attempt":1}\n', b'{"attempt":1,"cost_nanousd":-1}\n'):
            with self.subTest(corrupt=corrupt):
                self.ledger.write_bytes(corrupt)
                with self.assertRaises(BudgetError):
                    self.budget().reserve(request())
                self.assertEqual(self.ledger.read_bytes(), corrupt)

    def test_racing_processes_cannot_reopen_the_dispatch_budget(self):
        worker = """
import json
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from replay_api_budget import ApiBudget, BudgetError, DEFAULT_MODEL, MAX_REQUESTS
request = json.loads(sys.argv[3])
sys.stdin.buffer.read(1)
accepted = 0
for _ in range(5):
    try:
        ApiBudget(model=DEFAULT_MODEL, max_requests=MAX_REQUESTS, ledger=Path(sys.argv[2])).reserve(request)
        accepted += 1
    except BudgetError:
        pass
print(accepted)
"""
        command = [sys.executable, "-c", worker, str(SCRIPTS), str(self.ledger), json.dumps(request())]
        children = []
        try:
            for _ in range(4):
                children.append(subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE))
            for child in children:
                child.stdin.write(b"\n")
                child.stdin.flush()
            accepted = sum(int(child.communicate(timeout=15)[0]) for child in children)
            self.assertTrue(all(child.returncode == 0 for child in children))
        finally:
            for child in children:
                if child.poll() is None:
                    child.kill()
                    child.communicate()
        self.assertEqual(accepted, MAX_REQUESTS)
        self.assertEqual(self.budget().summary()["ledger_reserved_attempts"], MAX_REQUESTS)
        with self.assertRaises(BudgetError):
            self.budget().reserve(request())

    def seed_full_ledger(self, unresolved=0):
        for index in range(MAX_REQUESTS):
            run = self.budget()
            run.reserve(request())
            if index >= unresolved:
                run.complete(completed())

    def extension(self):
        return ApiBudget(max_requests=EXTENSION_REQUESTS, ledger=self.ledger, authorized_extension=True)

    def test_single_extension_preserves_prior_spend_and_closes_on_process_restart(self):
        with self.assertRaisesRegex(BudgetError, "api_extension_unavailable"):
            self.extension()
        self.seed_full_ledger(unresolved=4)
        original = self.ledger.read_bytes()
        extension = self.extension()
        # Reopening a recording cannot reuse a grant, even before the first POST.
        with self.assertRaisesRegex(BudgetError, "api_extension_unavailable"):
            self.extension()
        with self.assertRaises(BudgetError):
            self.budget().reserve(request())
        for _ in range(EXTENSION_REQUESTS):
            extension.reserve(request())
            extension.complete(completed())
        with self.assertRaisesRegex(BudgetError, "api_request_limit"):
            extension.reserve(request())
        summary = extension.summary()
        self.assertTrue(self.ledger.read_bytes().startswith(original))
        self.assertTrue(summary["authorized_extension"])
        self.assertEqual(summary["ledger_request_limit"], 20)
        self.assertEqual(summary["ledger_reserved_attempts"], 20)
        self.assertEqual(summary["ledger_ceiling_nanousd"], 3_821_184_000)
        self.assertEqual(summary["ledger_opening_upper_nanousd"], 4 * MAX_POST_COST + 8 * 986_250)
        self.assertEqual(summary["ledger_upper_cost_nanousd"],
                         summary["ledger_opening_upper_nanousd"] + summary["known_cost_nanousd"])

    def test_extension_checks_tighter_dollar_ceiling_for_every_dispatch(self):
        self.seed_full_ledger(unresolved=10)
        run = self.extension()
        run.reserve(request())
        run.complete({"model": DEFAULT_MODEL, "usage": {"input_tokens": INPUT_TOKEN_LIMIT,
                      "output_tokens": MAX_OUTPUT_TOKENS, "total_tokens": INPUT_TOKEN_LIMIT + MAX_OUTPUT_TOKENS}})
        with self.assertRaisesRegex(BudgetError, "api_pilot_budget_exhausted"):
            run.reserve(request())
        self.assertLessEqual(run.summary()["ledger_upper_cost_nanousd"], PILOT_CEILING_NANOUSD)
        self.assertEqual(run.summary()["ledger_reserved_attempts"], 13)

    def test_extension_claim_is_exclusive_across_concurrent_recorders(self):
        self.seed_full_ledger()
        code = """
import sys
sys.path.insert(0, sys.argv[1])
from replay_api_budget import ApiBudget, BudgetError
sys.stdin.buffer.read(1)
try:
    ApiBudget(ledger=sys.argv[2], max_requests=8, authorized_extension=True)
except BudgetError:
    sys.exit(1)
"""
        cmd = [sys.executable, "-c", code, str(SCRIPTS), str(self.ledger)]
        with subprocess.Popen(cmd, stdin=subprocess.PIPE) as a, subprocess.Popen(cmd, stdin=subprocess.PIPE) as b:
            for child in (a, b):
                child.stdin.write(b"x")
                child.stdin.flush()
            self.assertEqual(sorted(c.wait(timeout=10) for c in (a, b)), [0, 1])


if __name__ == "__main__":
    unittest.main()
