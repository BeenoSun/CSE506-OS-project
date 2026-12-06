import copy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from replay_api_budget import API_BUDGET_NANOUSD, DEFAULT_MODEL, INPUT_TOKEN_LIMIT, MAX_OUTPUT_TOKENS
from replay_tape import request_signature
from verify_api_usage import digest, verify_record_usage, verify_usage
from verify_real_demo import EvidenceError


def fixture():
    snapshot = "gpt-5.4-mini-2026-03-17"
    receipt = {"model": snapshot, "input_tokens": 1000, "cached_input_tokens": 250, "output_tokens": 90,
               "reasoning_tokens": 30, "total_tokens": 1090, "cost_nanousd": 986250}
    response = {"model": snapshot, "status": "completed", "service_tier": "default", "max_output_tokens": MAX_OUTPUT_TOKENS,
                "usage": {"input_tokens": 1000, "input_tokens_details": {"cached_tokens": 250}, "output_tokens": 90,
                          "output_tokens_details": {"reasoning_tokens": 30}, "total_tokens": 1090}}
    body = {"model": DEFAULT_MODEL, "input": "public fixture", "stream": True}
    native = request_signature(body, public_api=True)
    provider = {**body, "store": False, "max_output_tokens": MAX_OUTPUT_TOKENS, "service_tier": "default"}
    dispatch = {"model": DEFAULT_MODEL, "store": False, "max_output_tokens": MAX_OUTPUT_TOKENS, "service_tier": "default",
                "native_sha256": digest(body), "effective_sha256": digest(provider),
                "effective_signature_sha256": request_signature(provider, public_api=True)["sha256"]}
    wire = "event: response.completed\r\ndata: " + json.dumps({"type": "response.completed", "response": response}) + "\r\n\r\n"
    tape = {"exchanges": [{"request": native, "frames": [{"offset_ns": 1, "data": wire[:40]},
                                                           {"offset_ns": 2, "data": wire[40:]}]}]}
    accounting = {"model": DEFAULT_MODEL, "request_limit": 2, "input_token_limit": INPUT_TOKEN_LIMIT,
                  "output_token_limit": MAX_OUTPUT_TOKENS, "budget_nanousd": API_BUDGET_NANOUSD, "reserved_attempts": 1,
                  "completed_requests": 1, "unsettled_attempts": 0, "known_cost_nanousd": 986250,
                  "upper_cost_nanousd": 986250, "ledger_reserved_attempts": 1, "ledger_upper_cost_nanousd": 986250,
                  **{k: v for k, v in receipt.items() if k.endswith("_tokens")}}
    record = [{"type": "server_start", "source": "openai_responses_api"},
              {"type": "exchange", "index": 0, "api_request": dispatch, "api_usage": receipt},
              {"type": "summary", "outbound_post_attempts": 1, "api_budget": accounting}]
    replay = [{"type": "server_start", "source": "tape"}, {"type": "exchange", "index": 0}, {"type": "summary"}]
    return tape, record, replay


class ApiUsageProofTests(unittest.TestCase):
    def verify(self, *evidence):
        return verify_usage(*evidence, model=DEFAULT_MODEL, max_requests=2)

    def test_reconciles_split_terminal_sse_and_counts_cached_and_reasoning_tokens_once(self):
        report = self.verify(*fixture())
        self.assertEqual(report["recorded_cost_nanousd"], 986250)
        self.assertEqual(report["returned_models"], ["gpt-5.4-mini-2026-03-17"])
        self.assertEqual(report["total_tokens"], 1090)
        self.assertEqual(report["replay_api_requests"], 0)

    def test_dedicated_recording_proves_the_charge_without_claiming_a_replay(self):
        tape, record, _ = fixture()
        report = verify_record_usage(tape, record, model=DEFAULT_MODEL, max_requests=2)
        self.assertEqual(report['recorded_cost_nanousd'], 986250)
        self.assertFalse(any(k.startswith('replay_') for k in report))
        record[1].pop('api_usage')
        with self.assertRaises(EvidenceError):
            verify_record_usage(tape, record, model=DEFAULT_MODEL, max_requests=2)

    def test_extension_binds_preexisting_debt_and_only_prices_one_new_run(self):
        tape, record, replay = fixture()
        record[0]['authorized_extension'] = True
        baseline = 1_294_307_250
        accounting = record[-1]['api_budget']
        accounting.update(authorized_extension=True, ledger_request_limit=20,
                          ledger_ceiling_nanousd=3_821_184_000, ledger_opening_upper_nanousd=baseline,
                          ledger_reserved_attempts=13, ledger_upper_cost_nanousd=baseline + 986250)
        def verify():
            return verify_usage(tape, record, replay, model=DEFAULT_MODEL, max_requests=2, authorized_extension=True)
        self.assertEqual(verify()['ledger_upper_cost_nanousd'], baseline + 986250)
        for field, wrong in (('ledger_request_limit', 21), ('ledger_reserved_attempts', 14),
                             ('ledger_upper_cost_nanousd', 986250), ('ledger_opening_upper_nanousd', 0),
                             ('ledger_ceiling_nanousd', API_BUDGET_NANOUSD), ('authorized_extension', 1)):
            value = accounting[field]
            accounting[field] = wrong
            with self.subTest(field=field), self.assertRaises(EvidenceError):
                verify()
            accounting[field] = value
        del record[0]['authorized_extension']
        with self.assertRaises(EvidenceError):
            verify()
        with self.assertRaises(EvidenceError):
            self.verify(tape, record, replay)
        record[0]['authorized_extension'] = True
        replay[0]['authorized_extension'] = True
        with self.assertRaises(EvidenceError):
            verify()

    def test_extension_must_fit_full_reservation_even_when_last_actual_charge_would_fit(self):
        tape, record, _ = fixture()
        template = tape['exchanges'][0]
        response = json.loads(''.join(f['data'] for f in template['frames']).split('data: ')[1])['response']
        capacity = {'input_tokens': INPUT_TOKEN_LIMIT, 'output_tokens': MAX_OUTPUT_TOKENS,
                    'total_tokens': INPUT_TOKEN_LIMIT + MAX_OUTPUT_TOKENS}
        response['usage'] = capacity
        expensive = {**template, 'frames': [{'offset_ns': 1, 'data': 'data: ' + json.dumps(
            {'type': 'response.completed', 'response': response}) + '\n\n'}]}
        full_receipt = {**record[1]['api_usage'], **capacity, 'cached_input_tokens': 0, 'reasoning_tokens': 0,
                        'cost_nanousd': 318_432_000}
        rows = [{**record[0], 'authorized_extension': True}]
        for i in range(7):
            rows.append({**record[1], 'index': i, 'api_usage': full_receipt})
        rows.append({**record[1], 'index': 7})
        counts = {k: sum(row['api_usage'][k] for row in rows[1:])
                  for k in ('input_tokens', 'output_tokens', 'cached_input_tokens', 'reasoning_tokens', 'total_tokens')}
        cost = 7 * 318_432_000 + 986250
        ledger = {**record[-1]['api_budget'], **counts, 'request_limit': 8, 'reserved_attempts': 8,
                  'completed_requests': 8, 'known_cost_nanousd': cost, 'upper_cost_nanousd': cost,
                  'ledger_upper_cost_nanousd': 1_294_307_250 + cost, 'ledger_reserved_attempts': 20,
                  'authorized_extension': True, 'ledger_request_limit': 20, 'ledger_ceiling_nanousd': 3_821_184_000,
                  'ledger_opening_upper_nanousd': 1_294_307_250}
        rows.append({**record[-1], 'outbound_post_attempts': 8, 'api_budget': ledger})
        with self.assertRaisesRegex(EvidenceError, 'full pre-dispatch reservation'):
            verify_record_usage({'exchanges': [expensive] * 7 + [template]}, rows, model=DEFAULT_MODEL,
                                max_requests=8, authorized_extension=True)

    def test_cannot_replace_receipt_or_ledger_numbers_or_invent_prior_spending(self):
        mutations = [(1, "api_usage", "input_tokens", 1001), (1, "api_usage", "model", DEFAULT_MODEL),
                     (2, "api_budget", "unsettled_attempts", False), (2, "api_budget", "known_cost_nanousd", 3),
                     (2, "api_budget", "ledger_reserved_attempts", 13), (2, "api_budget", "ledger_upper_cost_nanousd", 986251)]
        for index, key, field, value in mutations:
            tape, record, replay = fixture()
            record[index][key][field] = value
            with self.subTest(field=field), self.assertRaises(EvidenceError):
                self.verify(tape, record, replay)

    def test_checks_actual_model_tier_tokens_cap_and_exactly_one_completed_response(self):
        replacements = [('"service_tier": "default"', '"service_tier": "priority"'),
                        ('"gpt-5.4-mini-2026-03-17"', '"other-model"'), ('"reasoning_tokens": 30', '"reasoning_tokens": true'),
                        ('"total_tokens": 1090', '"total_tokens": 9'), ('"max_output_tokens": 4096', '"max_output_tokens": 4095')]
        for old, new in replacements:
            tape, record, replay = fixture()
            frame = tape["exchanges"][0]["frames"][1]
            self.assertIn(old, frame["data"])
            frame["data"] = frame["data"].replace(old, new)
            with self.subTest(value=old), self.assertRaises(EvidenceError):
                self.verify(tape, record, replay)
        tape, record, replay = fixture()
        frames = tape["exchanges"][0]["frames"]
        frames.extend(copy.deepcopy(frames))
        with self.assertRaises(EvidenceError):
            self.verify(tape, record, replay)

    def test_uncertain_previous_request_is_still_charged_at_most_its_full_reservation(self):
        tape, record, replay = fixture()
        ledger = record[-1]["api_budget"]
        ledger.update(ledger_reserved_attempts=2, ledger_upper_cost_nanousd=986250 + 318432000)
        self.assertEqual(self.verify(tape, record, replay)["ledger_upper_cost_nanousd"], 319418250)
        ledger["ledger_upper_cost_nanousd"] += 1
        with self.assertRaises(EvidenceError):
            self.verify(tape, record, replay)

    def test_dispatch_cannot_change_native_semantics_or_raise_a_smaller_native_limit(self):
        tape, record, replay = fixture()
        record[1]["api_request"]["effective_signature_sha256"] = "f" * 64
        with self.assertRaisesRegex(EvidenceError, "other native request"):
            self.verify(tape, record, replay)
        tape, record, replay = fixture()
        native = {"model": DEFAULT_MODEL, "input": "public fixture", "stream": True, "max_output_tokens": 512}
        tape["exchanges"][0]["request"] = request_signature(native, public_api=True)
        with self.assertRaisesRegex(EvidenceError, "output limit"):
            self.verify(tape, record, replay)

    def test_replay_with_any_upstream_dispatch_or_billing_is_rejected(self):
        for index, fields in ((2, {"outbound_post_attempts": 1}), (2, {"outbound_post_attempts": False}),
                              (2, {"api_budget": {}}), (1, {"api_usage": {}}), (0, {"source": "openai_responses_api"})):
            tape, record, replay = fixture()
            replay[index].update(fields)
            with self.subTest(fields=fields), self.assertRaises(EvidenceError):
                self.verify(tape, record, replay)
