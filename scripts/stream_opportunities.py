"""Describe TCP classifier coverage and queue delay across verified model streams."""
from bisect import bisect_left
from collections import defaultdict

from verify_restricted_demo import only, require


def stream_samples(scheduler, windows, trial_name):
    """Keep every classified TCP enqueue, including enqueues assigned to the normal queue."""
    mode = only(scheduler, 'attached')['real_policy']
    flags, admissions, cap_times = defaultdict(list), defaultdict(list), defaultdict(list)
    running, grants, wake_charges, revision_caps = {}, {}, {}, {}
    for row in scheduler:
        if row['type'] == 'runtime_trace' and row['wake_candidate'] == 1:
            if row['kind'] == 'running':
                running[row['seq']] = row
            elif row['kind'] == 'enqueue':
                flags[(row['pid'], row['window_id'])].append(row)
        if row['type'] != 'policy_event' or row['candidate'] != 1:
            continue
        epoch = (row['pid'], row['window_id'])
        if row['kind'] == 'admit':
            admissions[epoch].append(row['ts_ns'])
            if row['waking_ns']:
                wake_charges[(*epoch, row['tid'], row['waking_ns'])] = row
        elif row['kind'] == 'budget':
            cap_times[epoch].append(row['ts_ns'])
            if mode == 'refined':
                revision_caps[(*epoch, row['revision'])] = row
        elif row['kind'] in ('activate', 'refresh'):
            grants[(*epoch, row['tid'], row['waking_ns'])] = row

    samples = []
    for epoch, wakes in flags.items():
        pid, wid = epoch
        window = windows[wid]
        require(window['phase'] == 'model' and window['pid'] == pid, 'TCP label outside its target model window')
        next_hook = window.get('next')
        ordered = sorted(wakes, key=lambda r: (r['wake_stack_done_ns'], r['seq']))
        admitted = sorted(admissions[epoch])
        first_cap = min(cap_times[epoch], default=None) if mode == 'process' else None
        for ordinal, enq in enumerate(ordered, 1):
            run = running[enq['seq']]
            require((run['pid'], run['tid'], run['window_id'], run['boosted']) ==
                    (pid, enq['tid'], wid, enq['boosted']) and run['ts_ns'] >= enq['ts_ns'],
                    'inconsistent classified TCP wake pair')
            waking = enq['waking_ns']
            wake_key = (*epoch, enq['tid'], waking)
            grant, charge = grants.get(wake_key), wake_charges.get(wake_key)
            reactivated = None
            if mode == 'refined' and grant and grant['kind'] == 'refresh' and grant['remaining_before'] == 0:
                # An earlier budget hit in the same stream is insufficient. The immediately
                # preceding grant must actually have exhausted before this exact wake's reset.
                cap = revision_caps.get((*epoch, grant['revision'] - 1))
                if cap and cap['ts_ns'] <= grant['ts_ns']:
                    reactivated = cap['ts_ns']
            samples.append({
                'trial': trial_name, 'mode': mode, 'pid': pid, 'tid': enq['tid'], 'window_id': wid,
                'seq': enq['seq'], 'ordinal': ordinal, 'total_flags': len(ordered),
                'outcome': next_hook['event'] if next_hook else 'unobserved',
                'after_next_hook': bool(next_hook and enq['wake_stack_done_ns'] > next_hook['entry_ns']),
                'waking_ns': waking, 'enqueue_ns': enq['ts_ns'], 'running_ns': run['ts_ns'],
                'queue_ns': run['ts_ns'] - enq['ts_ns'], 'preferred': enq['boosted'],
                'later_half': ordinal > (len(ordered) + 1) // 2,
                'prior_admissions': bisect_left(admitted, waking),
                'previous_process_cap_ns': first_cap if first_cap is not None and first_cap < waking else None,
                'reactivated_from_budget_ns': reactivated, 'grant_ns': grant['ts_ns'] if grant else None,
                'revision': grant.get('revision') if grant else None,
                'charged_revision': charge.get('revision') if charge else None,
            })
    return samples


def unlabelled_tcp_samples(scheduler, windows, trial_name):
    """Queue outcomes for symbolized TCP source wakes that lacked the online label."""
    from analyze_signal_timing import publication_class
    tcp = {r['stack_id'] for r in scheduler if r['type'] == 'wake_stack' and publication_class(r['frames']) == 1}
    publications = {r['stack_id']: r['update_begin_ns'] for r in scheduler if r['type'] == 'wake_class_publication'}
    runs = {r['seq']: r for r in scheduler if r['type'] == 'runtime_trace' and r['kind'] == 'running'}
    missed = []
    for enq in scheduler:
        if enq['type'] != 'runtime_trace' or enq['kind'] != 'enqueue' or enq['wake_candidate'] == 1:
            continue
        sid, wid = enq['wake_stack_id'], enq['window_id']
        if sid not in tcp or windows[wid]['phase'] != 'model':
            continue
        run = runs[enq['seq']]
        missed.append({'trial': trial_name, 'pid': enq['pid'], 'tid': enq['tid'], 'window_id': wid,
                       'seq': enq['seq'], 'stack_id': sid, 'preferred': enq['boosted'],
                       'queue_ns': run['ts_ns'] - enq['ts_ns'], 'waking_ns': enq['waking_ns'],
                       'enqueue_ns': enq['ts_ns'], 'running_ns': run['ts_ns'],
                       'decision_done_ns': enq['wake_stack_done_ns'], 'publication_begin_ns': publications.get(sid)})
    return missed


def cohort(rows):
    from compare_process_preference import duration_stats
    preferred = sum(r['preferred'] for r in rows)
    return {'n': len(rows), 'preferred': preferred, 'normal': len(rows) - preferred,
            'queue_ms': duration_stats(r['queue_ns'] for r in rows),
            'preferred_queue_ms': duration_stats(r['queue_ns'] for r in rows if r['preferred']),
            'normal_queue_ms': duration_stats(r['queue_ns'] for r in rows if not r['preferred'])}


def summarize_stream_samples(samples):
    """Pool raw wake pairs across trials. Percentiles include flagged wakes from both queues."""
    samples = list(samples)
    capped = [r for r in samples if r['previous_process_cap_ns'] is not None]
    restored = [r for r in samples if r['reactivated_from_budget_ns'] is not None]
    beyond = [r for r in samples if r['prior_admissions'] >= 16]
    result = {
        'all': cohort(samples),
        'first_per_window': cohort([r for r in samples if r['ordinal'] == 1]),
        'subsequent': cohort([r for r in samples if r['ordinal'] > 1]),
        'later_half': cohort([r for r in samples if r['later_half']]),
        'after_process_cap': cohort(capped),
        'reactivation_after_exhaustion': cohort(restored),
        'after_16_prior_admissions': cohort(beyond),
        'after_next_hook_entry': sum(r['after_next_hook'] for r in samples),
    }
    own_restored_grant = [r for r in restored if r['preferred'] and r['revision'] == r['charged_revision']]
    result['reactivation_after_exhaustion']['preferred_via_same_revision'] = len(own_restored_grant)
    examples = {
        'normal_wake_after_process_cap': next((r for r in capped if not r['preferred']), None),
        'preferred_wake_after_refined_reactivation': next(iter(own_restored_grant), None),
        'normal_wake_after_refined_reactivation': next((r for r in restored if not r['preferred']), None),
        'preferred_wake_beyond_16_admissions': next((r for r in beyond if r['preferred']), None),
    }
    result['examples'] = {reason: row for reason, row in examples.items() if row is not None}
    return result
