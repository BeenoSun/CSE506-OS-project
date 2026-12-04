from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from wake_publications import verify_publications


class WakePublicationTests(unittest.TestCase):
    def setUp(self):
        # Ring delivery order need not be numeric sequence or timestamp order.
        self.enqueues = [
            {'type': 'runtime_trace', 'kind': 'enqueue', 'seq': seq, 'ts_ns': ts, 'wake_stack_id': sid}
            for seq, ts, sid in [(13, 102, 0), (12, 95, 0), (14, 104, 6)]]
        self.pairs = [{'enqueue': e} for e in self.enqueues]
        self.stacks = {0: {}, 6: {}}
        self.update = {'type': 'wake_class_publication', 'class_id': 1, 'stack_id': 0,
                       'first_seq': 13, 'update_begin_ns': 105, 'update_end_ns': 108}
        self.summary = {'tcp_stacks': 1, 'exit_pipe_stacks': 0, 'other_stacks': 1,
                        'lookup_failures': 0, 'update_failures': 0}

    def verify(self, *updates):
        return verify_publications(self.enqueues + list(updates), self.pairs, self.stacks, self.summary)

    def test_valid_update_is_tied_to_first_consumed_enqueue(self):
        self.assertEqual(self.verify(self.update), {0: self.update})
        with self.assertRaises(ValueError):
            self.verify(dict(self.update, first_seq=12))

    def test_invalid_or_duplicate_publication_rejected(self):
        for fields in ({'stack_id': 7}, {'class_id': True}, {'class_id': 0}, {'first_seq': 14},
                       {'update_begin_ns': 101}, {'update_end_ns': 99}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.verify(dict(self.update, **fields))
        with self.assertRaises(ValueError):
            self.verify(self.update, self.update)

    def test_accounting_includes_unrecognized_and_failed_ids(self):
        self.summary.update(other_stacks=0, update_failures=1)
        self.assertIn(0, self.verify(self.update))
        self.summary['other_stacks'] = 1
        with self.assertRaises(ValueError):
            self.verify(self.update)
        self.summary.update(other_stacks=0, tcp_stacks=0, exit_pipe_stacks=1)
        with self.assertRaises(ValueError):
            self.verify(self.update)


if __name__ == '__main__':
    unittest.main()
