"""Check policy accounting and compatibility with the historical observer trials."""
import unittest

from test_queue_depths import row as queue_depth_fixture
from test_real_verification import first, fixtures, verify_real
from test_restricted_verification import evidence, verifier


POLICY_COUNTERS = ('policy_activations', 'policy_admissions', 'policy_budget',
                   'policy_expired', 'policy_exit', 'policy_dropped')


def policy_fixture(mode):
    scheduler, workers, agents, run, result = evidence()
    attached = first(scheduler, 'attached')
    stats = first(scheduler, 'stats')['stats']
    attached.update(real_policy=mode, classify_wakes=True, wake_paths=True)
    stats.update(dict.fromkeys(POLICY_COUNTERS, 0))
    if mode == 'refined':
        attached.update(policy_response_budget=4, policy_request_budget=None, policy_expiry_ns=1_000_000_000)
        stats.update(policy_refreshes=0, policy_conflicts=0)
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


def sampled_fixture():
    records = policy_fixture('off')
    scheduler, workers, _, run, result = records
    for source in (first(scheduler, 'attached'), run, result, first(workers, 'run_start'), first(workers, 'run_result')):
        source['queue_depths'] = True
    run['cpu'] = first(workers, 'run_start')['cpu']
    stats = first(scheduler, 'stats')['stats']
    stats.update(policy_refreshes=0, policy_conflicts=0)
    # One complete timing stride on the target keeps the global timing sample count
    # equal to the sum of the independently rounded per-CPU counts.
    target = [(1, 0)] * 64
    other = [(1, 0), (2, 0)] + [(3, 0)] * (stats['dispatch'] - len(target) - 2)
    scheduler[-1:-1] = [queue_depth_fixture(target + other),
                         {**queue_depth_fixture(target), 'type': 'queue_depth_cpu', 'cpu': run['cpu']},
                         {**queue_depth_fixture(other), 'type': 'queue_depth_cpu', 'cpu': run['cpu'] + 1}]
    return records


class PreferenceVerifierTests(unittest.TestCase):
    def test_queue_sampling_requires_consistent_boolean_requests_and_kernel_evidence(self):
        for mutation in ('valid', 'missing attachment', 'missing result', 'numeric flags', 'missing samples'):
            with self.subTest(mutation=mutation):
                records = sampled_fixture()
                scheduler, workers, _, run, result = records
                attached = first(scheduler, 'attached')
                count = first(scheduler, 'stats')['stats']['dispatch']
                if mutation == 'missing attachment':
                    del attached['queue_depths']
                if mutation == 'missing result':
                    del result['queue_depths']
                if mutation == 'numeric flags':
                    for source in (attached, run, result, first(workers, 'run_start'), first(workers, 'run_result')):
                        source['queue_depths'] = 1
                if mutation == 'missing samples':
                    scheduler.remove(first(scheduler, 'queue_depths'))
                if mutation == 'valid':
                    self.assertEqual(verifier.verify_records(*records)['queue_depths']['samples'], count)
                else:
                    with self.assertRaises(ValueError):
                        verifier.verify_records(*records)

    def test_queue_histograms_report_only_the_pinned_cpu_as_target(self):
        records = sampled_fixture()
        scheduler, _, _, run, _ = records
        result = verifier.verify_records(*records)['queue_depth_cpus']
        self.assertEqual(result['target_cpu'], run['cpu'])
        self.assertEqual(result['cpus'], [run['cpu'], run['cpu'] + 1])
        self.assertEqual(result['target']['samples'], 64)
        self.assertEqual(result['target']['all']['normal']['max'], 1)
        first(scheduler, 'queue_depth_cpu', cpu=run['cpu'])['cpu'] = run['cpu'] + 2
        absent = verifier.verify_records(*records)['queue_depth_cpus']['target']
        self.assertEqual(absent['samples'], 0)
        self.assertIsNone(absent['all']['normal']['p95'])

    def test_per_cpu_queue_rows_require_sampling_correct_pin_and_matching_bins(self):
        for mutation in ('sampling off', 'wrong run cpu', 'equal totals but different bins', 'aggregate only'):
            with self.subTest(mutation=mutation):
                records = sampled_fixture()
                scheduler, workers, _, run, result = records
                if mutation == 'sampling off':
                    scheduler.remove(first(scheduler, 'queue_depths'))
                    for source in (first(scheduler, 'attached'), run, result,
                                   first(workers, 'run_start'), first(workers, 'run_result')):
                        del source['queue_depths']
                elif mutation == 'wrong run cpu':
                    run['cpu'] += 1
                elif mutation == 'equal totals but different bins':
                    other = first(scheduler, 'queue_depth_cpu', cpu=run['cpu'] + 1)
                    other['all']['normal'][1] -= 1
                    other['all']['normal'][2] += 1
                else:
                    scheduler[:] = [row for row in scheduler if row['type'] != 'queue_depth_cpu']
                with self.assertRaises(ValueError):
                    verifier.verify_records(*records)

    def test_refined_refresh_counts_agree_with_events_and_report_conflicts(self):
        for mutation in ('valid', 'unreported refresh', 'untraced refresh', 'missing conflicts', 'lost update',
                         'unknown event kind', 'missing revision', 'numeric boolean'):
            with self.subTest(mutation=mutation):
                scheduler = policy_fixture('refined')[0]
                stats = first(scheduler, 'stats')['stats']
                stats.update(policy_activations=1, policy_refreshes=1)
                base = {'type': 'policy_event', 'pid': 5000, 'tid': 5001, 'candidate': 1,
                        'window_id': 1, 'start_ticks': 555, 'activation_ns': 1500,
                        'enq_flags': 1, 'ordinal': 0, 'remaining_after': 4}
                activation = {**base, 'kind': 'activate', 'ts_ns': 1500, 'waking_ns': 1499,
                              'signal_ns': 1499, 'revision': 1, 'remaining_before': 0}
                refresh = {**base, 'kind': 'refresh', 'ts_ns': 1520, 'waking_ns': 1519,
                           'signal_ns': 1519, 'revision': 2, 'remaining_before': 4}
                scheduler[1:1] = [activation, refresh]
                if mutation == 'unreported refresh':
                    stats['policy_refreshes'] = 0
                elif mutation == 'untraced refresh':
                    scheduler.remove(refresh)
                elif mutation == 'missing conflicts':
                    del stats['policy_conflicts']
                elif mutation == 'lost update':
                    stats['policy_conflicts'] = 1
                elif mutation == 'unknown event kind':
                    refresh['kind'] = 'unknown'
                elif mutation == 'missing revision':
                    del refresh['revision']
                elif mutation == 'numeric boolean':
                    refresh['remaining_after'] = True
                if mutation == 'valid':
                    self.assertEqual(verifier.verify_kernel(scheduler, 'refined')['policy_refreshes'], 1)
                else:
                    with self.assertRaises(ValueError):
                        verifier.verify_kernel(scheduler, 'refined')

    def test_refined_counters_remain_optional_and_inactive_for_earlier_modes(self):
        for mode in (None, 'off', 'single', 'process'):
            with self.subTest(mode=mode):
                scheduler = (policy_fixture(mode) if mode else evidence())[0]
                verifier.verify_kernel(scheduler, mode)
                stats = first(scheduler, 'stats')['stats']
                stats.update(policy_refreshes=0, policy_conflicts=0)
                verifier.verify_kernel(scheduler, mode)
                stats['policy_refreshes'] = 1
                with self.assertRaises(ValueError):
                    verifier.verify_kernel(scheduler, mode)
                scheduler.insert(-1, {'type': 'policy_event', 'kind': 'refresh'})
                with self.assertRaises(ValueError):
                    verifier.verify_kernel(scheduler, mode)

    def test_refined_mode_records_separate_budgets_and_a_safety_expiry(self):
        for field, value in [('policy_response_budget', 16), ('policy_request_budget', 4),
                             ('policy_expiry_ns', True), ('policy_admission_limit', 4)]:
            with self.subTest(field=field):
                scheduler = policy_fixture('refined')[0]
                first(scheduler, 'attached')[field] = value
                with self.assertRaises(ValueError):
                    verifier.verify_kernel(scheduler, 'refined')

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

    def check_traced_wakeup_and_slice_readmission(self, mode):
        records = policy_fixture(mode)
        scheduler = records[0]
        enq = first(scheduler, 'runtime_trace', kind='enqueue')
        run = first(scheduler, 'runtime_trace', kind='running', seq=enq['seq'])
        enq['boosted'] = run['boosted'] = True
        base = {'type': 'policy_event', 'pid': enq['pid'], 'tid': enq['tid'], 'start_ticks': 555,
                'window_id': enq['window_id'], 'activation_ns': enq['waking_ns'] + 1,
                'waking_ns': enq['waking_ns'], 'candidate': 1, 'enq_flags': 1}
        after_wakeup = scheduler.index(run) + 1
        events = [
            {**base, 'kind': 'activate', 'ordinal': 0, 'ts_ns': base['activation_ns']},
            {**base, 'kind': 'admit', 'ordinal': 1, 'ts_ns': enq['ts_ns'] - 1},
            {**base, 'kind': 'admit', 'ordinal': 2, 'ts_ns': run['ts_ns'] + 20,
             'enq_flags': 0, 'waking_ns': 0}]
        if mode == 'refined':
            for event, (before, after) in zip(events, ((0, 4), (4, 3), (3, 2)), strict=True):
                event.update(revision=1, remaining_before=before, remaining_after=after, signal_ns=enq['waking_ns'])
        scheduler[after_wakeup:after_wakeup] = events
        stats = first(scheduler, 'stats')['stats']
        stats.update(policy_activations=1, policy_admissions=2, boost_dispatch=2)
        stats['normal_enqueue'] -= 2
        first(scheduler, 'policy_accounting').update(policy_admissions=2, traced_admissions=2)
        report = verifier.verify_records(*records)
        self.assertTrue(report['real_boosts_applied'])
        self.assertEqual(report['real_policy'], mode)
        self.assertEqual(report['stats']['policy_admissions'], 2)

    def test_process_and_refined_modes_account_for_traced_wakeup_and_slice_readmission(self):
        for mode in ('process', 'refined'):
            with self.subTest(mode=mode):
                self.check_traced_wakeup_and_slice_readmission(mode)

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
