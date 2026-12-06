"""Exercise burst- and window-scoped admission counts on small coordinator traces."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from refinement_admissions import admission_windows, summarize_admission_windows


def epoch(pid, candidate):
    return {'pid': pid, 'start_ticks': pid + 10, 'candidate': candidate,
            'begin_ns': 1, 'end_ns': 1000,
            'termination': 'pre_tool' if candidate == 1 else 'pre_model'}


def recorded(wid, subject, tid, kind, signal_ns, ordinal=0, flags=1, *, revision=1, balance=None, ts_ns=None):
    capacity = 4 if subject['candidate'] == 1 else 0xffffffff
    if balance is None:
        balance = (5 - ordinal, 4 - ordinal) if kind == 'admit' and capacity == 4 else (capacity, capacity)
        if kind == 'activate':
            balance = (0, capacity)
    return {'window_id': wid, 'pid': subject['pid'], 'start_ticks': subject['start_ticks'],
            'candidate': subject['candidate'], 'tid': tid, 'kind': kind,
            'activation_ns': signal_ns, 'ts_ns': ts_ns if ts_ns is not None else signal_ns + ordinal,
            'revision': revision, 'remaining_before': balance[0], 'remaining_after': balance[1],
            'signal_ns': signal_ns if kind in ('activate', 'refresh') else 0,
            'waking_ns': signal_ns - 1 if flags else 0, 'ordinal': ordinal, 'enq_flags': flags}


def report(windows):
    return {'mode': 'refined', 'slice_ns': 2_000_000, 'expiry_ns': 100, 'admission_limit': 4,
            'lifecycle': windows, 'activations': [], 'refreshes': [], 'admissions': [],
            'kernel_terminations': []}


class AdmissionCohortsTests(unittest.TestCase):
    def test_unsignaled_model_and_continuation_are_in_denominators(self):
        trial = report({'1': epoch(100, 1), '2': epoch(100, 2), '3': epoch(200, 1)})
        summaries = summarize_admission_windows(admission_windows(trial))
        for phase, expected_windows in (('model', 2), ('continuation', 1)):
            with self.subTest(phase=phase):
                phase_summary = summaries[phase]
                self.assertEqual(phase_summary['windows'], expected_windows)
                self.assertEqual(phase_summary['windows_with_admissions'], 0)
                self.assertEqual(phase_summary['admissions'], 0)
                self.assertEqual(phase_summary['requested_slice_ms'], 0)

    def test_refresh_changes_trigger_tid_and_restarts_only_the_burst_counts(self):
        agent = epoch(100, 1)
        trial = report({1: agent})
        trial['activations'].append(recorded(1, agent, 101, 'activate', 100))
        for revision, (signal_ns, tid, before) in enumerate(((150, 102, 1), (180, 103, 0),
                                                             (290, 101, 0)), 2):
            trial['refreshes'].append(recorded(1, agent, tid, 'refresh', signal_ns,
                                               revision=revision, balance=(before, 4)))
        for revision, (signal_ns, admissions) in enumerate(((100, [(101, 1), (101, 0), (103, 1)]),
                                                            (150, [(103, 1), (102, 0), (102, 1), (101, 0)])), 1):
            for ordinal, (tid, flags) in enumerate(admissions, 1):
                trial['admissions'].append(recorded(1, agent, tid, 'admit', signal_ns,
                                                    ordinal, flags, revision=revision))
        trial['kernel_terminations'] = [recorded(1, agent, 101, 'budget', 150, 4, 0,
                                                 revision=2, balance=(1, 0)),
                                        recorded(1, agent, 103, 'expire', 180, revision=3,
                                                 balance=(4, 0), ts_ns=280)]
        model = summarize_admission_windows(admission_windows(trial))['model']
        for field, expected in {'admissions': 7, 'sibling_of_first_signal': 4,
                                'sibling_of_latest_signal': 3, 'repeat_tid_within_burst': 2,
                                'repeat_tid_within_window': 4, 'nonwake_admissions': 3,
                                'refreshes': 3, 'refreshes_after_budget': 1, 'refreshes_after_expire': 1,
                                'refreshes_replacing_positive_balance': 1, 'stored_credits_replaced': 1,
                                'refreshes_past_previous_deadline': 1, 'max_burst_admissions': 4,
                                'requested_slice_ms': 14}.items():
            with self.subTest(field=field):
                self.assertEqual(model[field], expected)

    def test_beyond_sixteen_counts_charge_and_tid_in_its_own_transition(self):
        first, second = epoch(100, 2), epoch(200, 2)
        trial = report({1: first, 2: second})
        for wid, subject, tids in ((1, first, [101] * 12 + [102] * 4 + [101, 102, 103]),
                                   (2, second, [201] * 16)):
            # Shared timestamps make an accidental cross-process grouping visible.
            trial['activations'].append(recorded(wid, subject, tids[0], 'activate', 100))
            for ordinal, tid in enumerate(tids, 1):
                trial['admissions'].append(recorded(wid, subject, tid, 'admit', 100, ordinal))
        continuation = summarize_admission_windows(admission_windows(trial))['continuation']
        for field, expected in {'windows': 2, 'admissions': 35, 'admissions_after_first_16': 3,
                                'repeat_tid_after_first_16': 2, 'sibling_after_first_16': 2,
                                'windows_exceeding_16': 1, 'windows_serving_multiple_tids': 1,
                                'requested_slice_ms': 70}.items():
            with self.subTest(field=field):
                self.assertEqual(continuation[field], expected)
        example = continuation['first_excess_example']
        self.assertEqual((example['pid'], example['tid'], example['window_ordinal']), (100, 101, 17))


if __name__ == '__main__':
    unittest.main()
