"""Summarize verified preferred enqueues by the signal that granted service.

The latest granting signal is the original activation in process mode and the
current revision in refined mode. TCP wakes ignored by the old process policy
cannot change the granting TID. An admission counts a requested scheduling
slice regardless of how long its thread subsequently ran.
"""
from collections import Counter, defaultdict
from statistics import median


PHASE = {1: 'model', 2: 'continuation'}
PREVIOUS_CAP = 16
COUNTS = (
    'activations', 'refreshes', 'admissions', 'readmissions_in_window',
    'sibling_of_latest_signal', 'sibling_of_first_signal', 'repeat_tid_within_burst',
    'repeat_tid_within_window', 'nonwake_admissions', 'admissions_after_first_16',
    'sibling_after_first_16', 'repeat_tid_after_first_16', 'nonwake_after_first_16',
    'refreshes_replacing_positive_balance', 'stored_credits_replaced', 'refreshes_after_budget',
    'refreshes_after_expire', 'refreshes_past_previous_deadline',
    'budget_events', 'expire_events', 'exit_events',
)


def admission_windows(report):
    """Count enqueues by epoch and burst. Include eligible epochs with no service."""
    refined = report['mode'] == 'refined'
    burst_key = 'revision' if refined else 'activation_ns'
    grants, admits, endings = defaultdict(list), defaultdict(list), defaultdict(list)
    for row in (*report['activations'], *report.get('refreshes', ())):
        grants[row['window_id']].append(row)
    for row in report['admissions']:
        admits[row['window_id'], row[burst_key]].append(row)
    for row in report['kernel_terminations']:
        endings[row['window_id']].append(row)

    records = []
    for key, epoch in report['lifecycle'].items():
        wid = int(key)
        starts = sorted(grants[wid], key=lambda r: r[burst_key])
        counts = Counter()
        terminal_by_burst = defaultdict(set)
        for event in endings[wid]:
            counts[event['kind'] + '_events'] += 1
            terminal_by_burst[event[burst_key]].add(event['kind'])
        seen_window = set()
        max_burst_admissions = 0
        first_excess = None
        previous = None
        for grant in starts:
            burst = grant[burst_key]
            if grant['kind'] == 'refresh':
                counts['refreshes'] += 1
                counts['stored_credits_replaced'] += grant['remaining_before']
                counts['refreshes_replacing_positive_balance'] += grant['remaining_before'] > 0
                prior_endings = terminal_by_burst[previous[burst_key]]
                counts['refreshes_after_budget'] += 'budget' in prior_endings
                counts['refreshes_after_expire'] += 'expire' in prior_endings
                counts['refreshes_past_previous_deadline'] += (
                    grant['signal_ns'] >= previous['activation_ns'] + report['expiry_ns'])
            else:
                counts['activations'] += 1
            previous = grant
            charges = sorted(admits[wid, burst], key=lambda row: row['ordinal'])
            max_burst_admissions = max(max_burst_admissions, len(charges))
            seen_burst = set()
            for row in charges:
                tid = row['tid']
                sibling = tid != grant['tid']
                repeat = tid in seen_window
                nonwake = not (row['enq_flags'] & 1)
                counts['admissions'] += 1
                counts['sibling_of_latest_signal'] += sibling
                counts['sibling_of_first_signal'] += tid != starts[0]['tid']
                counts['repeat_tid_within_burst'] += tid in seen_burst
                counts['repeat_tid_within_window'] += repeat
                counts['nonwake_admissions'] += nonwake
                if counts['admissions'] > PREVIOUS_CAP:
                    counts['admissions_after_first_16'] += 1
                    counts['sibling_after_first_16'] += sibling
                    counts['repeat_tid_after_first_16'] += repeat
                    counts['nonwake_after_first_16'] += nonwake
                    if first_excess is None:
                        first_excess = {'window_id': wid, 'pid': epoch['pid'], 'tid': tid,
                                        'granting_tid': grant['tid'], 'ts_ns': row['ts_ns'],
                                        'window_ordinal': counts['admissions'], 'burst_ordinal': row['ordinal']}
                seen_window.add(tid)
                seen_burst.add(tid)
        counts['readmissions_in_window'] = max(0, counts['admissions'] - 1)
        records.append({'window_id': wid, 'pid': epoch['pid'], 'phase': PHASE[epoch['candidate']],
                        'termination': epoch['termination'], 'distinct_tids': len(seen_window),
                        'max_burst_admissions': max_burst_admissions, 'first_excess': first_excess,
                        'requested_slice_ns': counts['admissions'] * report['slice_ns'],
                        **{name: counts[name] for name in COUNTS}})
    return records


def summarize_admission_windows(records):
    """Pool verified per-window counts, retaining zeros in the pressure distribution."""
    records = list(records)
    result = {}
    for phase in PHASE.values():
        windows = [w for w in records if w['phase'] == phase]
        loads = sorted(w['admissions'] for w in windows)
        totals = {name: sum(w[name] for w in windows) for name in COUNTS}
        sample = next((w for w in windows if w['first_excess']), None)
        result[phase] = {
            'windows': len(windows), 'windows_activated': sum(w['activations'] > 0 for w in windows),
            'windows_with_admissions': sum(n > 0 for n in loads),
            'windows_serving_multiple_tids': sum(w['distinct_tids'] > 1 for w in windows),
            'windows_exceeding_16': sum(n > PREVIOUS_CAP for n in loads),
            'admissions_per_window': {'p50': median(loads), 'p95': loads[(95 * len(loads) + 99) // 100 - 1],
                                      'max': loads[-1]} if loads else None,
            'max_burst_admissions': max((w['max_burst_admissions'] for w in windows), default=0),
            'requested_slice_ms': round(sum(w['requested_slice_ns'] for w in windows) / 1e6, 3),
            'epoch_termination': dict(Counter(w['termination'] for w in windows)),
            'first_excess_example': ({'trial': sample.get('trial'), **sample['first_excess']} if sample else None),
            **totals,
        }
    return result
