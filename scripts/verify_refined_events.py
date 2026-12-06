"""Independently replay the classified streaming and continuation admissions."""
from collections import Counter, defaultdict

from verify_restricted_demo import integer, require

UNCAPPED = (1 << 32) - 1
COUNTERS = {'activate': 'policy_activations', 'refresh': 'policy_refreshes', 'admit': 'policy_admissions',
            'expire': 'policy_expired', 'budget': 'policy_budget', 'exit': 'policy_exit'}


def wake_key(row):
    return (row['pid'], row['tid'], row['window_id'], row['waking_ns'])


def check_row(row, targets, epochs):
    numeric = ('pid', 'tid', 'window_id', 'start_ticks', 'activation_ns', 'ts_ns', 'waking_ns',
               'enq_flags', 'candidate', 'ordinal', 'revision', 'remaining_before', 'remaining_after', 'signal_ns')
    require(all(integer(row.get(k)) for k in numeric), 'invalid refined policy metadata')
    epoch = epochs.get(row['window_id'])
    require(epoch and row['tid'] > 0 and row['pid'] == epoch['pid'] and
            targets.get(row['pid']) == row['start_ticks'] == epoch['start_ticks'] and
            row['candidate'] == epoch['candidate'] and row['candidate'] in (1, 2),
            'refined decision has the wrong lifetime or source epoch')
    require(epoch['begin_ns'] <= row['ts_ns'] <= epoch['end_ns'], 'refined decision outside controller epoch')
    if row['kind'] in ('activate', 'refresh'):
        require(row['signal_ns'] > 0 and row['ordinal'] == 0 and row['enq_flags'] == 0,
                'invalid refined signal fields')
    else:
        require(row['signal_ns'] == 0, 'admission or termination contains an extra signal')
        require(not row['waking_ns'] or row['enq_flags'] & 1 and row['waking_ns'] <= row['ts_ns'],
                'nonwake or early decision includes an impossible wake timestamp')


def check_revision(seed, events, previous_remaining, previous_stamp, latest_bound, limit, expiry_ns):
    """The CAS revision and ordinal establish order even when CPUs log out of order."""
    response = seed['candidate'] == 1
    cap = limit if response else UNCAPPED
    stamp = seed['activation_ns']
    require(seed['remaining_before'] == previous_remaining and seed['remaining_after'] == cap and
            stamp == max(previous_stamp, seed['signal_ns']) and stamp <= seed['ts_ns'],
            'refined reset accumulated credits or failed to refresh its deadline')
    admissions = sorted((r for r in events if r['kind'] == 'admit'), key=lambda r: r['ordinal'])
    endings = [r for r in events if r['kind'] in ('budget', 'expire', 'exit')]
    by_kind = {r['kind']: r for r in endings}
    require(len(endings) == len(by_kind) and not {'budget', 'expire'} <= set(by_kind),
            'duplicate or incompatible refined termination')
    require(all(r['activation_ns'] == stamp and stamp <= r['ts_ns'] <= latest_bound
                for r in admissions + endings), 'refined decision used a stale revision or deadline')
    for ordinal, admission in enumerate(admissions, 1):
        require(admission['ordinal'] == ordinal and admission['ts_ns'] - stamp < expiry_ns,
                'refined admission has a gap, duplicate, or expired time')
        before, after = (cap - ordinal + 1, cap - ordinal) if response else (UNCAPPED, UNCAPPED)
        require((not response or ordinal <= cap) and admission['remaining_before'] == before and
                admission['remaining_after'] == after, 'refined debit differs from shared budget')
    remaining = cap - len(admissions) if response else UNCAPPED
    require(('budget' in by_kind) == (response and remaining == 0),
            'refined exhaustion marker disagrees with actual admissions')
    if 'budget' in by_kind:
        budget = by_kind['budget']
        last = admissions[-1]
        require(all(budget[k] == last[k] for k in ('tid', 'ts_ns', 'waking_ns', 'enq_flags', 'ordinal',
                                                     'remaining_before', 'remaining_after')),
                'refined suspension differs from final admission')
    if 'expire' in by_kind:
        expired = by_kind['expire']
        require(expired['ts_ns'] - stamp >= expiry_ns and expired['remaining_before'] == remaining and
                remaining > 0 and expired['remaining_after'] == 0 and expired['ordinal'] == len(admissions),
                'refined expiry inconsistent with deadline or remaining budget')
        remaining = 0
    if 'exit' in by_kind:
        exit_row = by_kind['exit']
        require(exit_row['ordinal'] == 0 and exit_row['waking_ns'] == exit_row['enq_flags'] == 0 and
                exit_row['remaining_before'] == exit_row['remaining_after'] == remaining and
                all(r['ts_ns'] <= exit_row['ts_ns'] for r in admissions + endings),
                'refined exit inconsistent with remaining budget or final service')
    service_end = min([stamp + expiry_ns, latest_bound] + [r['ts_ns'] for r in endings])
    return remaining, service_end


def verify_refined_events(rows, targets, epochs, stats, burst_limit, expiry_ns):
    events = [r for r in rows if r['type'] == 'policy_event']
    counts = Counter(r.get('kind') for r in events)
    require(stats['policy_dropped'] == stats['policy_conflicts'] == 0 and set(counts) <= set(COUNTERS)
            and all(counts[k] == stats[stat] for k, stat in COUNTERS.items()),
            'refined events differ from counters or policy updates were lost')
    observed = [r for r in rows if r['type'] == 'runtime_trace' and r['kind'] == 'enqueue']
    classified = {wake_key(r): r for r in observed if r['wake_candidate'] > 0}
    require(len(classified) == sum(r['wake_candidate'] > 0 for r in observed), 'duplicate refined source wake')
    triggers = {}
    groups = defaultdict(lambda: defaultdict(list))
    for row in events:
        check_row(row, targets, epochs)
        kind, wid, rev = row['kind'], row['window_id'], row['revision']
        if kind in ('activate', 'refresh'):
            key = wake_key(row)
            wake = classified.get(key)
            require(key not in triggers and wake and wake['wake_candidate'] == row['candidate'] and
                    wake['waking_ns'] <= row['signal_ns'] <= row['ts_ns'] <= wake['wake_stack_done_ns'] <= wake['ts_ns'],
                    'refined signal lacks its exact before-enqueue classified wake')
            triggers[key] = row
        groups[wid][rev].append(row)

    intervals = defaultdict(list)
    first_signal_ns = {}
    for wid, revisions in groups.items():
        epoch = epochs[wid]
        if 0 in revisions:
            cold = revisions[0]
            require(len(revisions) == len(cold) == 1 and cold[0]['kind'] == 'exit' and
                    all(cold[0][k] == 0 for k in ('ordinal', 'remaining_before', 'remaining_after', 'activation_ns',
                                                   'waking_ns', 'enq_flags')),
                    'invalid cold refined epoch exit')
            continue
        require(sorted(revisions) == list(range(1, len(revisions) + 1)), 'missing refined signal revision')
        require(epoch['candidate'] == 1 or len(revisions) == 1, 'helper signal rearmed an active continuation')
        seeds = {}
        for rev, group in revisions.items():
            signals = [r for r in group if r['kind'] in ('activate', 'refresh')]
            require(len(signals) == 1 and signals[0]['kind'] == ('activate' if rev == 1 else 'refresh'),
                    'revision missing unique activation or refresh')
            seeds[rev] = signals[0]
        first_signal_ns[wid] = seeds[1]['signal_ns']
        previous_remaining = previous_stamp = 0
        for rev in range(1, len(seeds) + 1):
            seed = seeds[rev]
            following = seeds.get(rev + 1)
            latest_bound = following['ts_ns'] if following else epoch['end_ns']
            group = revisions[rev]
            require(not following or not any(r['kind'] == 'exit' for r in group), 'refresh after process exit')
            if following and any(r['kind'] == 'expire' for r in group):
                require(following['signal_ns'] >= seed['activation_ns'] + expiry_ns,
                        'stale signal reopened a revision after confirmed expiry')
            remaining, end = check_revision(seed, group, previous_remaining, previous_stamp, latest_bound,
                                            burst_limit, expiry_ns)
            start = classified[wake_key(seed)]['wake_stack_done_ns']
            # Following signal's pre-CAS timestamp is a conservative lower bound on replacement.
            if following:
                end = min(end, following['signal_ns'])
            end = min(end, epoch.get('end_begin_ns', epoch['end_ns']))
            intervals[wid].append((wake_key(seed), start, end))
            previous_stamp, previous_remaining = seed['activation_ns'], remaining

    eligible, certain = set(), set()
    for key, wake in classified.items():
        epoch = epochs.get(wake['window_id'])
        if epoch and epoch['begin_ns'] <= wake['waking_ns'] <= epoch['end_ns']:
            eligible.add(key)
            if (epoch.get('begin_commit_ns', epoch['begin_ns']) <= wake['waking_ns'] and
                    wake['wake_stack_done_ns'] <= epoch.get('end_begin_ns', epoch['end_ns'])):
                certain.add(key)
    require(set(triggers) <= eligible, 'refined activation outside eligibility')
    for key in certain:
        wake = classified[key]
        if wake['wake_candidate'] == 1:
            require(key in triggers, 'eligible TCP wake did not refresh the budget')
        else:
            require(wake['window_id'] in first_signal_ns and first_signal_ns[wake['window_id']] <= wake['wake_stack_done_ns'],
                    'helper wake did not activate the continuation')
    guaranteed = 0
    for wake in observed:
        key = wake_key(wake)
        if any((key == source or wake['waking_ns'] >= start) and wake['ts_ns'] < end
               for source, start, end in intervals[wake['window_id']]):
            require(wake['boosted'] is True, 'eligible refined wake enqueue omitted preferred service')
            guaranteed += 1
    return {'activations': [r for r in events if r['kind'] == 'activate'],
            'refreshes': [r for r in events if r['kind'] == 'refresh'],
            'admissions': [r for r in events if r['kind'] == 'admit'],
            'kernel_terminations': [r for r in events if r['kind'] in ('budget', 'expire', 'exit')],
            'classified_pairs': len(classified), 'eligible_classified_pairs': len(eligible),
            'controller_race_classified_pairs': len(eligible - certain),
            'verified_eligible_wake_admissions': guaranteed}
