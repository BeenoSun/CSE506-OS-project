import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from socket_inventory import snapshot_sockets, summarize_inventory


class SocketInventoryTests(unittest.TestCase):
    def test_fd_alias_stale_fd_write_only_and_foreign_tcp_are_excluded(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp)
            base = proc / '42'
            for subdir in ('fd', 'fdinfo', 'net'):
                (base / subdir).mkdir(parents=True)
            (base / 'stat').write_text('42 (codex) S ' + '0 ' * 18 + '123\n')
            for fd, inode in ((3, 111), (4, 222), (5, 333), (6, 111)):
                os.symlink(f'socket:[{inode}]', base / 'fd' / str(fd))
            os.symlink('anon_inode:[eventpoll]', base / 'fd/7')
            (base / 'fdinfo/7').write_text(
                'tfd: 3 events: 19 data: 1234 pos:0 ino:6f sdev:a\n'
                'tfd: 6 events: 19 data: 1234 pos:0 ino:6f sdev:a\n'
                'tfd: 4 events: 19 data: 1234 pos:0 ino:dead sdev:a\n'
                'tfd: 5 events: 1c data: 1234 pos:0 ino:14d sdev:a\n')
            (base / 'net/tcp').write_text('header\n' + ''.join(
                f'0: REDACTED REDACTED 01 - - - - - {inode}\n' for inode in (111, 222, 333, 444)))
            result = snapshot_sockets(42, 1, proc=proc)
            self.assertTrue(result['complete'])
            self.assertEqual((result['established_tcp'], result['epoll_established_tcp']), (3, 1))
            self.assertNotIn('REDACTED', str(result))

    def test_summary_requires_full_temporal_containment_and_matching_target(self):
        row = {'type': 'socket_inventory', 'target_pid': 42, 'task_id': 1, 'ts_ns': 10,
               'finished_ns': 20, 'complete': True, 'error_counts': {}, 'epoll_established_tcp': 1,
               'epoll_read_sockets': 2, 'established_tcp': 1}
        snapshots = [row, dict(row, target_pid=41), dict(row, ts_ns=9), dict(row, finished_ns=21),
                     dict(row, complete=False, error_counts={'fd_limit': 1})]
        windows = {3: {'phase': 'model', 'pid': 42, 'begin_commit_ns': 10, 'end_publish_ns': 20}}
        result = summarize_inventory(snapshots, windows)
        self.assertEqual(result['model_samples_by_candidate_count'], {1: 1})
        self.assertEqual(result['incomplete_samples'], 1)
        self.assertEqual(result['model_windows_with_samples'], 1)
        with self.assertRaises(ValueError):
            summarize_inventory([dict(row, epoll_established_tcp=3)], windows)
