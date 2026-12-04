"""Validate the live loader's per-attachment stack classification publications."""
from collections import Counter

from verify_real_demo import integer, require


def verify_publications(rows, pairs, stacks, diagnostics):
    """Return successful map updates keyed by stack ID, with monotonic syscall bounds."""
    first_consumed = {}
    for row in rows:
        if row['type'] == 'runtime_trace' and row['kind'] == 'enqueue':
            first_consumed.setdefault(row['wake_stack_id'], row['seq'])
    enqueues = {pair['enqueue']['seq']: pair['enqueue'] for pair in pairs}
    published = {}
    classes = Counter()
    for row in rows:
        if row['type'] != 'wake_class_publication':
            continue
        sid, kind, seq = (row.get(k) for k in ('stack_id', 'class_id', 'first_seq'))
        require(integer(sid) and sid in stacks and sid not in published and
                integer(kind, 1) and kind in (1, 2), 'invalid wake-class publication')
        require(integer(seq, 1) and seq in enqueues and enqueues[seq]['wake_stack_id'] == sid and
                first_consumed.get(sid) == seq, 'publication has the wrong triggering enqueue')
        begin, end = row.get('update_begin_ns'), row.get('update_end_ns')
        require(integer(begin, 1) and integer(end, 1) and enqueues[seq]['ts_ns'] <= begin <= end,
                'invalid class map update bounds')
        published[sid] = row
        classes[kind] += 1
    counts = ('tcp_stacks', 'exit_pipe_stacks', 'other_stacks', 'lookup_failures', 'update_failures')
    require(all(integer(diagnostics.get(k)) for k in counts) and
            diagnostics['tcp_stacks'] == classes[1] and diagnostics['exit_pipe_stacks'] == classes[2] and
            sum(diagnostics[k] for k in counts) == len(stacks),
            'publication counts disagree with the referenced stacks')
    return published
