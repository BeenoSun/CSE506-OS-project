"""Count owned TCP connections registered for epoll reads in a Linux TGID.

Only counts and sample boundaries leave this module. Target FD numbers and inode
numbers join the procfs views in memory. Procfs views can change while sampled.
"""
from collections import Counter
import os
from pathlib import Path
import re
import select
import time


MAX_FDS = 512
MAX_EPOLL_INSTANCES = 16
FDINFO_BYTES = 128 * 1024
TCP_TABLE_BYTES = 2 * 1024 * 1024
SOCKET_LINK = re.compile(r"socket:\[(\d+)\]")
EPOLL_INTEREST = re.compile(rb"^tfd:\s*(\d+)\s+events:\s*([0-9a-fA-F]+)\s+.*?\bino:([0-9a-fA-F]+)\b")


def _bounded_lines(path, limit, errors):
    with path.open('rb') as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        errors['byte_limit'] += 1
        data = data[:limit].rpartition(b'\n')[0]
    return data.splitlines()


def _start_ticks(base):
    return int((base / 'stat').read_text().rsplit(')', 1)[1].split()[19])


def snapshot_sockets(pid, task_id, *, proc=Path('/proc')):
    base = proc / str(pid)
    stamp = time.monotonic_ns()
    errors, sockets, epolls, interests, established = Counter(), {}, [], set(), set()
    start = None
    try:
        start = _start_ticks(base)
        with os.scandir(base / 'fd') as descriptors:
            for i, entry in enumerate(descriptors):
                if i >= MAX_FDS:
                    errors['fd_limit'] += 1
                    break
                try:
                    link = os.readlink(entry.path)
                except OSError:
                    errors['fd_readlink'] += 1
                    continue
                match = SOCKET_LINK.fullmatch(link)
                if match:
                    sockets[int(entry.name)] = int(match[1])
                elif link == 'anon_inode:[eventpoll]':
                    epolls.append(entry.name)
        if len(epolls) > MAX_EPOLL_INSTANCES:
            errors['epoll_limit'] += 1
        for name in epolls[:MAX_EPOLL_INSTANCES]:
            for line in _bounded_lines(base / 'fdinfo' / name, FDINFO_BYTES, errors):
                if not line.startswith(b'tfd:'):
                    continue
                match = EPOLL_INTEREST.match(line)
                if not match:
                    errors['epoll_format'] += 1
                    continue
                fd, flags, inode = int(match[1]), int(match[2], 16), int(match[3], 16)
                if flags & select.EPOLLIN and sockets.get(fd) == inode:
                    interests.add(inode)
        owned = set(sockets.values())
        for family in ('tcp', 'tcp6') if owned else ():
            try:
                rows = _bounded_lines(base / 'net' / family, TCP_TABLE_BYTES, errors)
            except FileNotFoundError:
                if family == 'tcp6' and (base / 'net').exists():
                    continue  # IPv6 may be absent on the host.
                raise
            for line in rows[1:]:
                columns = line.split(None, 10)
                if len(columns) < 10:
                    errors['tcp_format'] += 1
                    continue
                if columns[3] == b'01':  # TCP_ESTABLISHED
                    inode = int(columns[9])
                    if inode in owned:
                        established.add(inode)
        if _start_ticks(base) != start:
            errors['lifetime_changed'] += 1
    except (OSError, ValueError, IndexError) as exc:
        errors[type(exc).__name__] += 1
    return {'type': 'socket_inventory', 'target_pid': pid, 'task_id': task_id,
            'start_ticks': start, 'ts_ns': stamp, 'finished_ns': time.monotonic_ns(),
            'epoll_read_sockets': len(interests), 'established_tcp': len(established),
            'epoll_established_tcp': len(interests & established), 'complete': not errors,
            'error_counts': dict(errors)}


def summarize_inventory(snapshots, windows):
    """Use only complete samples taken wholly inside a published model window."""
    samples = list(snapshots)
    errors = Counter()
    for row in samples:
        keys = ('target_pid', 'task_id', 'ts_ns', 'finished_ns', 'epoll_read_sockets',
                'established_tcp', 'epoll_established_tcp')
        if (row.get('type') != 'socket_inventory' or
                not all(type(row.get(key)) is int and row[key] >= 0 for key in keys) or
                row['finished_ns'] < row['ts_ns'] or type(row.get('complete')) is not bool or
                row['epoll_established_tcp'] > min(row['epoll_read_sockets'], row['established_tcp'])):
            raise ValueError('invalid socket inventory')
        counts = row.get('error_counts')
        if (not isinstance(counts, dict) or row['complete'] == bool(counts) or
                not all(type(value) is int and value > 0 for value in counts.values())):
            raise ValueError('invalid socket inventory coverage')
        errors.update(counts)
    by_window = []
    hist = Counter()
    for window_id, window in windows.items():
        if window['phase'] != 'model':
            continue
        observed = [r for r in samples if r['complete'] and r['target_pid'] == window['pid'] and
                    window['begin_commit_ns'] <= r['ts_ns'] <= r['finished_ns'] <= window['end_publish_ns']]
        counts = [r['epoll_established_tcp'] for r in observed]
        hist.update(counts)
        by_window.append({'window_id': window_id, 'target_pid': window['pid'],
                          'complete_samples': len(observed), 'min_candidates': min(counts, default=None),
                          'max_candidates': max(counts, default=None)})
    return {'samples': len(samples), 'incomplete_samples': sum(not r['complete'] for r in samples),
            'error_counts': dict(errors), 'model_samples_by_candidate_count': dict(sorted(hist.items())),
            'model_windows_with_samples': sum(bool(w['complete_samples']) for w in by_window),
            'model_windows': by_window,
            'sample_elapsed_ns_sum': sum(r['finished_ns'] - r['ts_ns'] for r in samples),
            'interpretation': 'Established TCP sockets owned by the target and registered for EPOLLIN during point samples. Individual wakes lack a socket identifier.'}
