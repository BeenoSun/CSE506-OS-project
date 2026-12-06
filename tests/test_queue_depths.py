"""Dispatch queue occupancy verification, tail censoring and sample-weighted pooling."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from queue_depths import LAST_BIN, summarize_cpu_queue_depths, summarize_queue_depths, verify_queue_cpus


def row(pairs):
    both = [(a, b) for a, b in pairs if a and b]
    timed = (len(pairs) + 63) // 64
    result = {'type': 'queue_depths', 'samples': len(pairs), 'both_nonempty': len(both),
              'read_errors': 0, 'last_bin': LAST_BIN, 'max': {},
              'timing': {'stride': 64, 'samples': timed, 'expected_samples': timed,
                         'total_ns': timed * 120, 'max_ns': 120 if timed else 0}}
    for cohort, values in (('all', pairs), ('both', both)):
        result[cohort], result['max'][cohort] = {}, {}
        for i, name in enumerate(('normal', 'preferred')):
            hist = [0] * (LAST_BIN + 1)
            for pair in values:
                hist[min(LAST_BIN, pair[i])] += 1
            result[cohort][name] = hist
            result['max'][cohort][name] = max((p[i] for p in values), default=0)
    return result


class QueueDepthTests(unittest.TestCase):
    def test_reconcile_cpu_rows_and_pool_pinned_cpu_across_attachments(self):
        local, remote = [(1, 3), (5, 1)], [(0, 0)] * 128
        cpus = [dict(row(local), type='queue_depth_cpu', cpu=0),
                dict(row(remote), type='queue_depth_cpu', cpu=5)]
        combined = row(local + remote)
        checked = verify_queue_cpus(cpus, combined, 0)
        self.assertEqual(checked['cpus'], [0, 5])
        self.assertEqual(checked['target']['samples'], 2)
        self.assertEqual(checked['target']['all']['normal']['p50'], 1)
        self.assertEqual(checked['target']['both']['preferred']['max'], 3)
        self.assertEqual(summarize_cpu_queue_depths(cpus + cpus, 0)['samples'], 4)
        self.assertEqual(verify_queue_cpus(cpus, combined, 4)['target']['samples'], 0)
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            verify_queue_cpus([cpus[0], dict(cpus[1], cpu=0)], combined, 0)
        with self.assertRaises(ValueError):
            verify_queue_cpus(cpus[:1], combined, 0)

    def test_reject_cpu_bin_changes_that_preserve_quantiles_counts_and_max(self):
        pairs = [(depth, 0) for depth in [0, 0, 1, 2, 3, 4, 7]]
        combined, local = row(pairs), dict(row(pairs), type='queue_depth_cpu', cpu=0)
        local['all']['normal'][1] -= 1
        local['all']['normal'][2] += 1
        self.assertEqual(summarize_queue_depths([combined], 7), summarize_cpu_queue_depths([local], 0))
        with self.assertRaisesRegex(ValueError, 'disagree'):
            verify_queue_cpus([local], combined, 0)

    def test_all_and_both_empty_and_nonempty(self):
        summary = summarize_queue_depths([row([(2, 0), (0, 0), (1, 3), (4, 1)])], 4)
        self.assertEqual(summary['both_nonempty'], 2)
        self.assertEqual(summary['both_empty'], 1)
        self.assertEqual(summary['both_nonempty_fraction'], 0.5)
        self.assertEqual(summary['all']['normal']['p50'], 1)
        self.assertEqual(summary['all']['preferred']['p95'], 3)
        self.assertEqual(summary['both']['normal']['max'], 4)

    def test_empty_conditional_cohort(self):
        summary = summarize_queue_depths([row([(0, 0), (1, 0)])], 2)
        self.assertEqual(summary['all']['preferred']['max'], 0)
        self.assertIsNone(summary['both']['normal']['max'])
        self.assertIsNone(summary['both']['normal']['p95'])
        self.assertIsNone(summarize_queue_depths([row([])], 0)['both_nonempty_fraction'])

    def test_report_bounds_for_clipped_quantile_and_exact_maximum(self):
        values = [(70, 0)] * 18 + [(100, 0)] * 2
        distribution = summarize_queue_depths([row(values)], 20)['all']['normal']
        self.assertEqual(distribution['max'], 100)
        self.assertIsNone(distribution['p95'])
        self.assertEqual(distribution['p95_bounds'], [64, 100])
        self.assertEqual(summarize_queue_depths([row([(99, 0)])], 1)['all']['normal']['p95'], 99)
        self.assertEqual(summarize_queue_depths([row([(64, 0)] * 2)], 2)['all']['normal']['p50'], 64)

    def test_pool_by_observed_dispatch_rather_than_trial(self):
        rows = [row([(0, 0)] * 99), row([(8, 11)])]
        summary = summarize_queue_depths(rows, 100)
        self.assertEqual(summary['all']['normal']['p95'], 0)
        self.assertEqual(summary['both']['normal']['p50'], 8)
        self.assertEqual(summary['both_nonempty_fraction'], .01)
        self.assertEqual(summary['timing']['samples'], 3)
        self.assertEqual(summary['timing']['mean_ns'], 120)

    def test_validate_timing_against_per_cpu_attachment_sampling(self):
        for bad_timing in ({'stride': 32}, {'samples': 0}, {'expected_samples': 10},
                           {'max_ns': 200}, {'total_ns': 0}):
            data = row([(1, 1)])
            data['timing'].update(bad_timing)
            with self.subTest(bad_timing=bad_timing), self.assertRaises(ValueError):
                summarize_queue_depths([data], 1)

    def test_reject_corrupt_counts_maxima_and_missing_dispatches(self):
        def wrong_joint(r):
            r['both_nonempty'] = 0
            r['both'] = row([])['both']
            r['max']['both'] = {'normal': 0, 'preferred': 0}
        def invalid_subset(r):
            r['both']['normal'][1], r['both']['normal'][2] = 0, 1
            r['max']['both']['normal'] = 2
        for corrupt in (lambda r: r.update(read_errors=1), lambda r: r.update(samples=2.0),
                        lambda r: r['all']['normal'].__setitem__(1, -1),
                        lambda r: r['max']['all'].update(normal=9), invalid_subset, wrong_joint):
            data = row([(1, 3), (2, 1)] if corrupt is wrong_joint else [(1, 3)])
            corrupt(data)
            with self.subTest(corrupt=corrupt), self.assertRaises(ValueError):
                summarize_queue_depths([data], data['samples'])
        with self.assertRaises(ValueError):
            summarize_queue_depths([row([(1, 1)])], 4)
        with self.assertRaises(ValueError):
            summarize_queue_depths([], 0)
