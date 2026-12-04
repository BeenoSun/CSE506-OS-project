from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from replay_wake_ids import known_stack_sequences


class ReplayWakeIdsTests(unittest.TestCase):
    @staticmethod
    def pair(seq, stack, wake, timestamp):
        return {'enqueue': {'seq': seq, 'wake_stack_id': stack,
                            'waking_ns': wake, 'ts_ns': timestamp}}

    def test_requires_strict_time_order_across_overlapping_wakes(self):
        # The earliest wake enqueues second. A simultaneous publication offers
        # no proven ordering. Valid ID zero behaves like every other ID.
        pairs = [self.pair(4, 0, 20, 30), self.pair(1, 0, 10, 13),
                 self.pair(2, 0, 5, 15), self.pair(3, 0, 13, 18)]
        self.assertEqual(known_stack_sequences(pairs), {4})

    def test_ids_are_local_to_each_attachment_and_errors_stay_unknown(self):
        self.assertEqual(known_stack_sequences([self.pair(1, 4, 1, 2),
                                                self.pair(2, 4, 3, 4)]), {2})
        self.assertEqual(known_stack_sequences([self.pair(3, 4, 5, 6),
                                                self.pair(4, -17, 7, 8),
                                                self.pair(5, -17, 9, 10)]), set())
