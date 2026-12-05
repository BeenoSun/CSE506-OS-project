"""Check policy accounting and compatibility with the historical observer trials."""
import unittest

from test_real_verification import first, fixtures, verify_real
from test_restricted_verification import evidence, verifier


POLICY_COUNTERS = ('policy_activations', 'policy_admissions', 'policy_budget',
                   'policy_expired', 'policy_exit', 'policy_dropped')


def policy_fixture(mode):
    scheduler, workers, agents, run, result = evidence()
    first(scheduler, 'attached').update(real_policy=mode, classify_wakes=True, wake_paths=True)
    first(scheduler, 'stats')['stats'].update(dict.fromkeys(POLICY_COUNTERS, 0))
    for metadata in (run, result, first(workers, 'run_start'), first(workers, 'run_result')):
        metadata.update(real_policy=mode, observer_only=mode == 'off')
    run.update(classify_wakes=True, wake_paths=True)
    scheduler.insert(-1, {'type': 'policy_accounting', 'enqueues': 200, 'accounted_enqueues': 200,
                          'policy_admissions': 0, 'traced_admissions': 0, 'complete': True})
    # The fixture's first tool overlaps the model and invalidates that pending transition.
    boundaries = ('pre_model', 'abandon', 'abandon', 'abandon', 'pre_tool',
                  'tool_ok', 'pre_model', 'model_ok', 'stop')
    for agent in agents:
        for sequence, (hook, boundary) in enumerate(zip(agent['hooks'], boundaries, strict=True), 1):
            key = hook.get('tool_key', hook['request_key'])
            timestamp = hook['parsed_ns']
            hook['policy_bridge'] = {'action': 'POLICY', 'target_pid': agent['tasks'][0]['pid'],
                'request_key': key, 'boundary': boundary, 'status': 'ok', 'sequence': sequence,
                'send_ns': timestamp, 'published_ns': timestamp, 'committed_ns': timestamp,
                'ack_ns': timestamp}
    return scheduler, workers, agents, run, result


class PreferenceVerifierTests(unittest.TestCase):
    def test_historical_observers_still_validate(self):
        self.assertFalse(verifier.verify_records(*evidence())['real_boosts_applied'])
        self.assertFalse(verify_real.verify(*fixtures())['real_boosts_applied'])

    def test_old_observers_require_zero_explicit_policy_counters(self):
        for build, verify in [(evidence, verifier.verify_records), (fixtures, verify_real.verify)]:
            with self.subTest(verifier=verify.__name__):
                records = build()
                first(records[0], 'stats')['stats'].update(dict.fromkeys(POLICY_COUNTERS, 0))
                first(records[0], 'stats')['stats']['policy_admissions'] = 1
                with self.assertRaises(ValueError):
                    verify(*records)

    def test_run_and_kernel_mode_must_agree(self):
        for kernel_mode, run_mode in [('off', 'single'), ('single', 'process'), ('process', None),
                                      (None, 'process'), ('invented', 'invented')]:
            with self.subTest(kernel=kernel_mode, run=run_mode):
                records = policy_fixture('process')
                attached, run = first(records[0], 'attached'), records[3]
                for metadata, mode in [(attached, kernel_mode), (run, run_mode)]:
                    if mode is None:
                        del metadata['real_policy']
                    else:
                        metadata['real_policy'] = mode
                with self.assertRaisesRegex(ValueError, 'policy|mode|observer'):
                    verifier.verify_records(*records)

    def test_enabled_policies_account_for_real_admissions_once(self):
        for mode in ('single', 'process'):
            with self.subTest(mode=mode):
                scheduler = policy_fixture(mode)[0]
                stats = first(scheduler, 'stats')['stats']
                stats.update(policy_activations=1, policy_admissions=1, boost_dispatch=1)
                stats['normal_enqueue'] -= 1
                first(scheduler, 'policy_accounting').update(policy_admissions=1, traced_admissions=1)
                for kind in ('activate', 'admit'):
                    scheduler.insert(-2, {'type': 'policy_event', 'kind': kind})
                self.assertEqual(verifier.verify_kernel(scheduler, mode)['policy_admissions'], 1)
                stats['normal_enqueue'] += 1
                with self.assertRaises(ValueError):
                    verifier.verify_kernel(scheduler, mode)

    def test_boosted_runtime_pair_needs_matching_thread_wake_and_enqueue(self):
        for mutation in ('matched', 'wrong tid', 'late admission', 'different wake', 'changed running flag'):
            with self.subTest(mutation=mutation):
                scheduler, _, agents, _, _ = policy_fixture('process')
                targets = {agent['tasks'][0]['pid']: agent['tasks'][0] for agent in agents}
                windows = verifier.verify_markers(scheduler, targets, 1000)
                enq = first(scheduler, 'runtime_trace', kind='enqueue')
                running = first(scheduler, 'runtime_trace', seq=enq['seq'], kind='running')
                enq['boosted'] = True
                running['boosted'] = mutation != 'changed running flag'
                admitted = {'type': 'policy_event', 'kind': 'admit', 'pid': enq['pid'], 'tid': enq['tid'],
                            'enq_flags': enq['enq_flags'], 'waking_ns': enq['waking_ns'],
                            'ts_ns': enq['ts_ns'] - 1, 'window_id': enq['window_id'],
                            'candidate': 1, 'ordinal': 1, 'start_ticks': 555,
                            'activation_ns': enq['waking_ns']}
                if mutation == 'wrong tid':
                    admitted['tid'] += 1
                elif mutation == 'late admission':
                    admitted['ts_ns'] += 2
                elif mutation == 'different wake':
                    admitted['waking_ns'] -= 1
                scheduler.append(admitted)
                stats = first(scheduler, 'stats')['stats']
                if mutation == 'matched':
                    pairs, _ = verifier.verify_pairs(scheduler, windows, stats, 'process')
                    self.assertTrue(pairs[enq['window_id']][0]['running']['boosted'])
                else:
                    with self.assertRaises(ValueError):
                        verifier.verify_pairs(scheduler, windows, stats, 'process')

    def test_process_mode_accounts_for_both_traced_wakeup_and_slice_readmission(self):
        records = policy_fixture('process')
        scheduler = records[0]
        enq = first(scheduler, 'runtime_trace', kind='enqueue')
        run = first(scheduler, 'runtime_trace', kind='running', seq=enq['seq'])
        enq['boosted'] = run['boosted'] = True
        base = {'type': 'policy_event', 'pid': enq['pid'], 'tid': enq['tid'], 'start_ticks': 555,
                'window_id': enq['window_id'], 'activation_ns': enq['waking_ns'] + 1,
                'waking_ns': enq['waking_ns'], 'candidate': 1, 'enq_flags': 1}
        after_wakeup = scheduler.index(run) + 1
        scheduler[after_wakeup:after_wakeup] = [
            {**base, 'kind': 'activate', 'ordinal': 0, 'ts_ns': base['activation_ns']},
            {**base, 'kind': 'admit', 'ordinal': 1, 'ts_ns': enq['ts_ns'] - 1},
            {**base, 'kind': 'admit', 'ordinal': 2, 'ts_ns': run['ts_ns'] + 20,
             'enq_flags': 0, 'waking_ns': 0}]
        stats = first(scheduler, 'stats')['stats']
        stats.update(policy_activations=1, policy_admissions=2, boost_dispatch=2)
        stats['normal_enqueue'] -= 2
        first(scheduler, 'policy_accounting').update(policy_admissions=2, traced_admissions=2)
        report = verifier.verify_records(*records)
        self.assertTrue(report['real_boosts_applied'])
        self.assertEqual(report['real_policy'], 'process')
        self.assertEqual(report['stats']['policy_admissions'], 2)

    def test_explicit_mode_requires_ordered_policy_boundaries_for_each_target(self):
        for mutation in ('missing', 'skip sequence', 'wrong target', 'late publish'):
            with self.subTest(mutation=mutation):
                records = policy_fixture('process')
                hook = records[2][0]['hooks'][0]
                bridge = hook['policy_bridge']
                if mutation == 'missing':
                    del hook['policy_bridge']
                elif mutation == 'skip sequence':
                    bridge['sequence'] += 1
                elif mutation == 'wrong target':
                    bridge['target_pid'] = records[2][1]['tasks'][0]['pid']
                else:
                    bridge['published_ns'] = hook['write_ns'] + 1
                with self.assertRaises(ValueError):
                    verifier.verify_records(*records)

    def test_explicit_off_rejects_an_admission_even_when_event_and_counters_match(self):
        records = policy_fixture('off')
        self.assertFalse(verifier.verify_records(*records)['real_boosts_applied'])
        scheduler = records[0]
        self.assertEqual(verifier.verify_kernel(scheduler, 'off')['policy_admissions'], 0)
        stats = first(scheduler, 'stats')['stats']
        stats.update(policy_admissions=1, boost_dispatch=1)
        stats['normal_enqueue'] -= 1
        first(scheduler, 'policy_accounting').update(policy_admissions=1, traced_admissions=1)
        scheduler.insert(-2, {'type': 'policy_event', 'kind': 'admit'})
        with self.assertRaises(ValueError):
            verifier.verify_kernel(scheduler, 'off')

    def test_policy_counters_must_be_complete_monotone_and_lossless(self):
        for mutation in ('missing', 'decreasing', 'dropped', 'synthetic', 'forged drain', 'absent drain'):
            with self.subTest(mutation=mutation):
                scheduler = policy_fixture('process')[0]
                snapshot = first(scheduler, 'stats')
                stats = snapshot['stats']
                if mutation == 'missing':
                    del stats['policy_admissions']
                elif mutation == 'decreasing':
                    scheduler.insert(scheduler.index(snapshot), {'type': 'stats',
                                     'stats': {**stats, 'policy_activations': 1}})
                elif mutation == 'dropped':
                    stats['policy_dropped'] = 1
                elif mutation == 'synthetic':
                    stats['boost_response_ready'] = 1
                elif mutation == 'forged drain':
                    first(scheduler, 'policy_accounting')['traced_admissions'] = 1
                else:
                    scheduler.remove(first(scheduler, 'policy_accounting'))
                with self.assertRaises(ValueError):
                    verifier.verify_kernel(scheduler, 'process')


if __name__ == '__main__':
    unittest.main()
