"""Exercise Follow-up 07's separate round-wide ledger without a provider."""
from concurrent.futures import ProcessPoolExecutor
import json
import multiprocessing
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_budget import (BenchmarkBudget, BudgetError, CAPABILITY_COST, MAX_REQUEST_BYTES, MODEL, ROUND_LIMIT,
                              encode_request, prepare_request, supported_model)


def native():
    return {"model": MODEL, "input": "run tests", "reasoning": {"effort": "medium", "summary": "auto"},
            "stream": True}


def receipt(details):
    return {"model": MODEL, "status": "completed", "service_tier": "default",
            "usage": {"input_tokens": 12000, "output_tokens": 200, "total_tokens": 12200,
                      "input_tokens_details": details}}


def try_reserve(fd):
    try:
        attempt, _ = BenchmarkBudget(fd).reserve(native(), phase="screening")
        return attempt
    except BudgetError as exc:
        if str(exc) != "benchmark_phase_budget_exhausted":
            raise
        return None


class BenchmarkBudgetTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.file = Path(directory.name) / "benchmark-ledger.jsonl"
        self.budget = BenchmarkBudget(self.file)

    def test_charges_disjoint_reads_and_each_cache_write_lifetime(self):
        number, body = self.budget.reserve(native())
        self.assertEqual(body["reasoning"], {"effort": "medium", "mode": "standard", "summary": "auto"})
        billed = self.budget.settle(number, receipt({
            "cached_tokens": 4000, "cache_write_tokens": 7000,
            "cache_write_tokens_details": {"ttl_30m_tokens": 3000, "ttl_12h_tokens": 4000}}))
        expected = 1000 * 2000 + 4000 * 100 + 3000 * 2500 + 4000 * 5000 + 200 * 10000
        self.assertEqual(billed["lower_cost_nanousd"], expected)
        self.assertEqual(billed["upper_cost_nanousd"], expected)
        self.assertEqual(BenchmarkBudget(self.file).summary()["upper_cost_nanousd"], CAPABILITY_COST + expected)
        with self.assertRaisesRegex(BudgetError, "settled"):
            self.budget.settle(number, receipt({}))

    def test_missing_details_bound_both_unknown_write_tiers(self):
        cases = [({}, 12000 * 100, 12000 * 5000),
                 ({"cached_tokens": 2000}, 2000 * 100 + 10000 * 2000, 2000 * 100 + 10000 * 5000),
                 ({"cached_tokens": 0, "cache_write_tokens": 12000}, 12000 * 2500, 12000 * 5000),
                 ({"cache_write_tokens": 2000}, 2000 * 2500 + 10000 * 100, 2000 * 5000 + 10000 * 2000)]
        for details, lower, upper in cases:
            with self.subTest(details=details):
                number, _ = self.budget.reserve(native())
                billed = self.budget.settle(number, receipt(details))
                self.assertEqual((billed["lower_cost_nanousd"], billed["upper_cost_nanousd"]),
                                 (lower + 2000000, upper + 2000000))

    def test_ambiguous_or_out_of_bounds_response_keeps_absolute_model_reservation(self):
        number, _ = self.budget.reserve(dict(native(), max_output_tokens=200))
        malformed = [receipt({"cached_tokens": 1, "cache_write_tokens": 12000}),
                     receipt({"cache_write_tokens": 0, "cache_write_tokens_details":
                              {"ttl_30m_tokens": 1, "ttl_12h_tokens": 0}}),
                     receipt({"cache_write_tokens_details": None}), dict(receipt({}), model="gpt-6.2-astra"),
                     dict(receipt({}), reasoning={"mode": "pro"}), dict(receipt({}), service_tier="priority"),
                     dict(receipt({}), usage={"input_tokens": 272001, "output_tokens": 1, "total_tokens": 272002}),
                     dict(receipt({}), usage={"input_tokens": 1, "output_tokens": 201, "total_tokens": 202})]
        for response in malformed:
            with self.assertRaises(BudgetError):
                self.budget.settle(number, response)
        summary = BenchmarkBudget(self.file).summary()
        self.assertEqual(summary["upper_cost_nanousd"], CAPABILITY_COST + 922000 * 10000 + 200 * 15000)
        self.assertEqual(summary["unsettled_attempts"], 1)
        with self.assertRaisesRegex(BudgetError, "exhausted"):
            self.budget.reserve(native())

    def test_short_utf8_wire_limit_exact_model_and_effective_cap(self):
        body = prepare_request(dict(native(), input="", max_output_tokens=20000))
        self.assertEqual(body["max_output_tokens"], 16384)
        budget = MAX_REQUEST_BYTES - len(encode_request(body))
        body["input"] = "é" * (budget // 2) + "x" * (budget % 2)
        self.assertEqual(len(encode_request(prepare_request(body))), MAX_REQUEST_BYTES)
        with self.assertRaisesRegex(BudgetError, "size_limit"):
            prepare_request(dict(body, input=body["input"] + "x"))
        for change in ({"max_output_tokens": True}, {"reasoning": {"effort": "low"}},
                       {"reasoning": {"effort": "medium", "mode": "pro"}}, {"service_tier": "priority"},
                       {"previous_response_id": "x"}, {"tools": [{"type": "web_search"}]},
                       {"input": [{"type": "item_reference", "id": "x"}]}, {"unrecognized": "new"}):
            with self.subTest(change=change), self.assertRaises(BudgetError):
                prepare_request(dict(native(), **change))
        self.assertTrue(supported_model(MODEL + "-2026-12-06"))
        self.assertFalse(supported_model(MODEL + "-2026-19-55"))

    def test_independent_processes_on_same_inherited_fd_observe_one_round_ceiling(self):
        with self.file.open("xb+") as handle:
            os.fchmod(handle.fileno(), 0o600)
            with ProcessPoolExecutor(max_workers=4, mp_context=multiprocessing.get_context("fork")) as pool:
                attempts = list(pool.map(try_reserve, [handle.fileno()] * 12))
        self.assertEqual(sorted(x for x in attempts if x), list(range(1, 7)))
        self.assertEqual(self.budget.summary()["upper_cost_nanousd"], CAPABILITY_COST + 6 * 9465760000)
        with self.assertRaisesRegex(BudgetError, "round_limit"):
            BenchmarkBudget(self.file, screening_limit=ROUND_LIMIT + 1)

    def test_refuses_other_ledger_and_partial_write(self):
        for raw in (b'{"attempt":1}\n', b'{"ledger":"followup07-sol-standard-v1"}\n{'):
            self.file.write_bytes(raw)
            self.file.chmod(0o600)
            with self.assertRaisesRegex(BudgetError, "invalid_benchmark_ledger"):
                self.budget.reserve(native())
            self.assertEqual(self.file.read_bytes(), raw)

    def test_probe_imported_once_and_flattened_into_phase_limit(self):
        report_file = Path(__file__).resolve().parents[1] / "docs/evidence/followup07-api-preflight.json"
        probe = json.loads(report_file.read_text())["responses"]
        counts = probe["usage"]
        self.assertEqual(probe["responses_post_attempts"], 1)
        self.assertEqual(probe["response_model"], MODEL)
        self.assertEqual([counts["input_tokens"], counts["output_tokens"]], [10, 5])
        self.assertEqual(counts["input_tokens_details"], {"cached_tokens": 0, "cache_write_tokens": 0})
        summary = self.budget.summary()
        self.assertEqual(summary["total_provider_attempts"], 1)
        self.assertEqual(summary["reserved_attempts"], 0)
        self.assertEqual(summary["lower_cost_nanousd"], 70000)
        self.assertEqual(summary["upper_cost_nanousd"], 70000)
        reopened = BenchmarkBudget(self.file, screening_limit=9465760000)
        with self.assertRaisesRegex(BudgetError, "exhausted"):
            reopened.reserve(native())
        self.assertEqual(reopened.summary()["upper_cost_nanousd"], 70000)
        self.assertEqual(self.file.read_bytes().count(b'"external_post":'), 1)


if __name__ == "__main__":
    unittest.main()
