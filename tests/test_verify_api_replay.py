from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import verify_api_replay as api
from verify_real_demo import EvidenceError


def manifest(imported=False):
    stages = api.STAGES[1:] if imported else api.STAGES
    return {'ok': True, 'public_api': True, 'response_source': 'imported_tapes' if imported else api.API_SOURCE,
            'api_origin': api.API_ORIGIN, 'imported_tapes': imported, 'tapes': {'intervals': 'a' * 64},
            'model': 'gpt-5.4-mini', 'max_model_attempts_per_agent': 5, 'private_controls': True,
            'cpu': 0, 'server_cpu': 10,
            'publication_status': 'withheld', 'driver_sha256': 'b' * 64,
            'state_before': {'state': 'disabled'}, 'state_after': {'state': 'disabled'},
            'acquisition_sha256': dict.fromkeys(api.SOURCES, 'b' * 64),
            'runs': [{'name': name, 'mode': mode, 'workloads': list(workloads), 'ok': True}
                     for name, mode, workloads in stages]}


def journal(mode):
    start = {'type': 'server_start', 'mode': mode, 'source': 'tape', 'max_requests': 5, 'private_controls': True}
    if mode == 'record':
        start.update(source=api.API_SOURCE, api_origin=api.API_ORIGIN, api_model='gpt-5.4-mini')
    return [start, {'type': 'summary', 'mode': mode}]


def native_run():
    return {'public_api': True, 'record_model': False, 'hosted_tool_scope': 'native-fixture-v1',
            'codex_version': '0.169.0', 'model_transport': 'local-responses-http', 'max_model_attempts_per_agent': 5,
            'codex_executable_sha256': 'a' * 64, 'model_server_ports': [8888], 'api_client_tcp_port': 8888}


class ApiEvidenceTests(unittest.TestCase):
    def test_local_or_chatgpt_source_and_borrowed_stages_cannot_pass(self):
        good = manifest()
        api.check_manifest(good, False)
        for change in ({'response_source': 'authenticated_model'}, {'response_source': 'local_model'},
                       {'api_origin': 'https://chatgpt.com/backend-api/codex/responses'}, {'public_api': False},
                       {'publication_status': 'public'}, {'private_controls': False}, {'prefix_origins': {}},
                       {'scripted_local_control': True}, {'imported_tapes': True}, {'max_model_attempts_per_agent': True},
                       {'max_model_attempts_per_agent': 13}, {'acquisition_sha256': {}}, {'state_after': {'state': 'enabled'}}):
            with self.subTest(change=change), self.assertRaises(EvidenceError):
                api.check_manifest({**good, **change}, False)
        archive = Path(__file__).resolve().parents[1] / 'docs/evidence/followup04'
        with self.assertRaises(EvidenceError):
            api.verify_api(archive)

    def test_source_hashes_include_transport_charge_guards_and_native_tool_scope(self):
        good = manifest()
        for source in ('scripts/replay_api_budget.py', 'scripts/api_replay_fds.py', 'scripts/replay_record.py',
                       'scripts/restricted_config.py', 'scripts/replay_private_controls.py'):
            hashes = dict(good['acquisition_sha256'])
            del hashes[source]
            with self.subTest(source=source), self.assertRaises(EvidenceError):
                api.check_manifest({**good, 'acquisition_sha256': hashes}, False)

    def test_native_cli_uses_anonymous_loopback_on_both_phases(self):
        for mode in ('record', 'replay'):
            rows = journal(mode)
            api.check_endpoint(manifest(), native_run(), rows, mode)
            for change in ({'record_model': True}, {'public_api': False}, {'hosted_tool_scope': None},
                           {'codex_version': '0.168.0'}, {'max_model_attempts_per_agent': 4},
                           {'codex_executable_sha256': None}, {'api_client_tcp_port': 8889}):
                with self.subTest(mode=mode, change=change), self.assertRaises(EvidenceError):
                    api.check_endpoint(manifest(), {**native_run(), **change}, rows, mode)
        for change in ({'source': 'chatgpt_responses'}, {'api_origin': 'http://localhost/v1/responses'},
                       {'api_model': 'different-model'}, {'private_controls': False}):
            rows = journal('record')
            rows[0].update(change)
            with self.subTest(change=change), self.assertRaises(EvidenceError):
                api.check_endpoint(manifest(), native_run(), rows, 'record')

    def test_replay_cannot_contain_any_upstream_inference_evidence(self):
        for i, change in ((0, {'source': api.API_SOURCE}), (0, {'api_model': 'gpt-5.4-mini'}),
                          (1, {'outbound_post_attempts': 1}), (1, {'api_budget': {}}), (1, {'api_usage': {}})):
            rows = journal('replay')
            rows[i].update(change)
            with self.subTest(change=change), self.assertRaises(EvidenceError):
                api.check_endpoint(manifest(), native_run(), rows, 'replay')

    def test_standalone_verifies_original_pair_and_binds_manifest_tape_and_code(self):
        original = api.Batch(manifest(), 'c' * 64, {}, {'replay': {}}, {}, 0)
        imported = api.Batch({**manifest(True), 'reference_manifest_sha256': 'c' * 64}, 'd' * 64,
                             {}, {'replay': {}}, {}, 0)
        api.check_manifest(imported.manifest, True)
        with patch.object(api, 'read_batch', side_effect=[original, imported]), \
                patch.object(api, 'compare_pair') as compare, patch.object(api, 'compare_repeats') as repeat:
            api.verify_api('/new', '/original')
            self.assertEqual(compare.call_args_list[0].args, (original, original))
            self.assertEqual(compare.call_args_list[1].args, (original, imported))
            repeat.assert_called_once_with(original.stages['replay'], imported.stages['replay'])
        for change in ({'reference_manifest_sha256': '1' * 64}, {'tapes': {'intervals': '1' * 64}},
                       {'acquisition_sha256': dict.fromkeys(api.SOURCES, 'f' * 64)}, {'max_model_attempts_per_agent': 7},
                       {'server_cpu': 5}):
            wrong = api.Batch({**imported.manifest, **change}, '', {}, {}, {}, 0)
            with self.subTest(change=change), patch.object(api, 'read_batch', side_effect=[original, wrong]), \
                    patch.object(api, 'compare_pair') as compare, self.assertRaises(EvidenceError):
                api.verify_api('/new', '/original')
            self.assertEqual(compare.call_count, 1)

    def test_record_only_requires_an_accepted_original_and_a_pinned_annotation_reader(self):
        good = manifest()
        good.update(record_only=True, runs=good['runs'][:1])
        good['acquisition_sha256']['scripts/replay_api_annotations.py'] = 'a' * 64
        self.assertEqual(api.check_manifest(good, False), api.STAGES[:1])
        weak_sources = {k: v for k, v in good['acquisition_sha256'].items() if 'annotations' not in k}
        for changes in ({'record_only': False}, {'record_only': 1}, {'ok': False},
                        {'runs': manifest()['runs']}, {'acquisition_sha256': weak_sources}):
            with self.subTest(changes=changes), self.assertRaises(EvidenceError):
                api.check_manifest({**good, **changes}, False)
        with self.assertRaises(EvidenceError):
            api.check_manifest({**manifest(True), 'record_only': True}, True)

    def test_one_time_recording_grant_is_bound_to_the_clarified_fixture_and_never_to_replay(self):
        profile = 'api-intervals-closed-endpoints-v1'
        good = manifest()
        good.update(record_only=True, runs=good['runs'][:1], fixture_profile=profile, authorized_extension=True)
        good['acquisition_sha256']['scripts/replay_api_annotations.py'] = 'a' * 64
        self.assertEqual(api.check_manifest(good, False), api.STAGES[:1])
        for changes in ({'record_only': False}, {'authorized_extension': False}, {'max_model_attempts_per_agent': 9},
                        {'fixture_profile': None}):
            with self.subTest(changes=changes), self.assertRaises(EvidenceError):
                api.check_manifest({**good, **changes}, False)
        self.assertEqual(api.check_manifest({**manifest(True), 'fixture_profile': profile}, True), api.STAGES[1:])
        with self.assertRaises(EvidenceError):
            api.check_manifest({**manifest(True), 'fixture_profile': profile, 'authorized_extension': True}, True)
        rows = journal('record')
        with self.assertRaises(EvidenceError):
            api.check_endpoint(good, native_run(), rows, 'record')
        rows[0]['authorized_extension'] = True
        api.check_endpoint(good, native_run(), rows, 'record')
        rows = journal('replay')
        rows[0]['authorized_extension'] = True
        with self.assertRaises(EvidenceError):
            api.check_endpoint(manifest(True), native_run(), rows, 'replay')

    def test_repeat_proof_requires_two_client_and_endpoint_lifetimes(self):
        prior = Path(__file__).resolve().parents[1] / 'docs/evidence/followup04-verification.json'
        first, second = json.loads(prior.read_text())['runs'][1:3]
        result = api.compare_repeats(first, second)
        self.assertEqual(result['distinct_replays'], 2)
        self.assertEqual(result['first_frame_abs_delay_change_ns']['n'], result['matching_requests'])
        for field, names in (('stream', ('server_pid', 'server_start_ticks')), ('local', ('pid', 'started_ns'))):
            copy = deepcopy(second)
            new, old = (run['workloads']['intervals'][field] for run in (copy, first))
            new.update({k: old[k] for k in names})
            with self.subTest(field=field), self.assertRaises(EvidenceError):
                api.compare_repeats(first, copy)

    def test_two_separate_replays_are_bound_to_the_same_dedicated_recording(self):
        record_manifest = manifest()
        record_manifest.update(record_only=True, runs=record_manifest['runs'][:1])
        original = api.Batch(record_manifest, 'c' * 64, {}, {'record': {}}, {}, 0)
        standalone = {**manifest(True), 'reference_manifest_sha256': 'c' * 64}
        first, second = (api.Batch(standalone, token * 64, {}, {'replay': {'order': order}}, {}, 0)
                         for order, token in enumerate(('d', 'e')))
        with patch.object(api, 'read_batch', side_effect=[original, second, first]), \
                patch.object(api, 'compare_pair', return_value={}) as pairs, \
                patch.object(api, 'compare_repeats', return_value={'distinct_replays': 2}) as repeats:
            report = api.verify_api('/replay2', '/original', '/replay1')
            self.assertEqual(pairs.call_count, 2)
            repeats.assert_called_once_with(first.stages['replay'], second.stages['replay'])
            self.assertEqual(report['repeatability']['distinct_replays'], 2)
        with patch.object(api, 'read_batch', return_value=original), self.assertRaises(EvidenceError):
            api.verify_api('/original')

    def test_comparison_rechecks_streams_tools_kernel_and_only_returns_aggregates(self):
        # Exercise the pure paired-comparison step with previously published scheduler observations.
        # The explicit mock keeps this separate from the public API origin and usage proof tests.
        prior = Path(__file__).resolve().parents[1] / 'docs/evidence/followup04-verification.json'
        first, second = json.loads(prior.read_text())['runs'][:2]
        first['codex_executable_sha256'] = second['codex_executable_sha256'] = 'a' * 64
        original = api.Batch(manifest(), '', {}, {'record': first, 'replay': second}, {'record': [], 'replay': []}, 0)
        with patch('verify_api_usage.verify_usage', return_value={'replay_cost_nanousd': 0}):
            report = api.compare_pair(original, original, same_batch=True)
            self.assertGreater(report['matching_tools'], 0)
            self.assertGreater(report['runs'][1]['tcp_wakes_during_requests'], 0)
            self.assertGreater(report['first_frame_abs_delay_change_ns']['n'], 0)
            self.assertTrue(all(s not in json.dumps(report) for s in ('sha256', 'server_pid', 'tool_calls', 'example')))
            for field in ('tcp', 'post_tool', 'response', 'tool', 'binary'):
                candidate = deepcopy(original)
                changed = candidate.stages['replay']
                agent = changed['workloads']['intervals']
                if field == 'tcp':
                    agent['tcp_during_exchange']['between_request_and_last_flush'] = 0
                elif field == 'post_tool':
                    changed['kernel']['agents'][0]['both_signals_observed'] = False
                elif field == 'response':
                    agent['stream']['requests'][0]['response_sha256'] = 'b' * 64
                elif field == 'tool':
                    agent['local']['tool_calls'].pop()
                else:
                    changed['codex_executable_sha256'] = 'c' * 64
                with self.subTest(field=field), self.assertRaises(EvidenceError):
                    api.compare_pair(original, candidate, same_batch=True)


if __name__ == '__main__':
    unittest.main()
