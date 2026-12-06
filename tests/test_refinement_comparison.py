"""Check the post-model policy gap and isolation of refinement batches."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from compare_process_preference import compare
from refinement_comparison import post_model_service


class RefinementComparisonTests(unittest.TestCase):
    def test_post_model_service_excludes_races_and_other_phases(self):
        marker = {'type': 'policy_marker', 'boundary': 'model_ok', 'prior_generation': 5, 'target_pid': 21,
                  'published_ns': 95, 'committed_ns': 100}
        admissions = [{'candidate': 1, 'window_id': 5, 'tid': 23, 'ts_ns': t}
                      for t in (90, 95, 100, 120, 130, 135)]
        admissions += [{'candidate': 2, 'window_id': 9, 'tid': 25, 'ts_ns': 105}]
        lifecycle = {5: {'candidate': 1, 'pid': 21, 'end_begin_ns': 130, 'end_ns': 136, 'termination': 'pre_tool'}}
        row, = post_model_service([marker], {'admissions': admissions, 'lifecycle': lifecycle})
        self.assertEqual((row['gap_ns'], row['admits'], row['boundary_races'], row['first_admit_tid']),
                         (30, 2, 3, 23))

    def test_missing_queue_probe_on_refinement_batch_fails(self):
        with tempfile.TemporaryDirectory() as temporary:
            batch = Path(temporary)
            modes = ['off', 'process', 'refined']
            for index, mode in enumerate(modes, 1):
                (batch / f'trial-{index}-{mode}').mkdir()
            (batch / 'batch.json').write_text(json.dumps({'comparison': 'refinement', 'trial_order': modes}))
            with patch('compare_process_preference.read_trial') as reader:
                with self.assertRaisesRegex(ValueError, 'queue|DSQ'):
                    compare(batch)
                reader.assert_not_called()


if __name__ == '__main__':
    unittest.main()
