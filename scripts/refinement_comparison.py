"""Pooled measurements for matched transition-specific preference trials."""
from collections import Counter, defaultdict

from verify_restricted_demo import require


def post_model_service(scheduler, report):
    """Count admissions after model_ok commits and before terminating updates begin."""
    admissions = defaultdict(list)
    for row in report['admissions']:
        if row['candidate'] == 1:
            admissions[row['window_id']].append(row)
    rows = []
    for marker in scheduler:
        if marker['type'] != 'policy_marker' or marker['boundary'] != 'model_ok':
            continue
        wid = marker['prior_generation']
        if not wid:
            continue
        epoch = report['lifecycle'][wid]
        require(epoch['pid'] == marker['target_pid'] and epoch['candidate'] == 1,
                'successful model boundary has the wrong policy epoch')
        first = marker['committed_ns']
        end = epoch['end_begin_ns']
        require(first <= end, 'model continuation has reversed policy boundaries')
        after = [r for r in admissions[wid] if first <= r['ts_ns'] < end]
        rows.append({'window_id': wid, 'target_pid': epoch['pid'], 'termination': epoch['termination'],
                     'gap_ns': end - first, 'admits': len(after),
                     'first_admit_tid': after[0]['tid'] if after else None,
                     'boundary_races': sum(marker['published_ns'] <= r['ts_ns'] < first or
                         end <= r['ts_ns'] <= epoch['end_ns'] for r in admissions[wid])})
    return rows


def collect_refinement(trial_name, scheduler, report, windows, cpu):
    from refinement_admissions import admission_windows
    from stream_opportunities import stream_samples, unlabelled_tcp_samples

    depth_rows = [r for r in scheduler if r['type'] == 'queue_depths']
    require(len(depth_rows) == 1, 'expected one measured queue-depth report')
    stats = report['stats']
    capture = defaultdict(list)
    for row in scheduler:
        if row['type'] == 'runtime_trace' and row['kind'] == 'enqueue' and row['wake_stack_done_ns']:
            elapsed = row['wake_stack_done_ns'] - row['waking_ns']
            capture['all'].append(elapsed)
            name = {1: 'tcp', 2: 'helper_exit'}.get(row['wake_candidate'])
            if name:
                capture[name].append(elapsed)
    cpu_rows = [r for r in scheduler if r['type'] == 'queue_depth_cpu']
    cpu_summary = report['queue_depth_cpus']
    require(cpu_summary['target_cpu'] == cpu, 'verification used a different target CPU')
    budgets = admission_windows(report)
    for window in budgets:
        window['trial'] = trial_name
    streams = stream_samples(scheduler, windows, trial_name)
    missed = unlabelled_tcp_samples(scheduler, windows, trial_name)
    require(len(missed) == report['signal_verification']['rules']['model_tcp_readable_epoll']['missed_pairs'],
            'replayed unlabelled TCP wake count differs from the verified detector misses')
    for wake in streams:
        epoch = report['lifecycle'].get(wake['window_id'])
        wake['inside_policy_epoch'] = bool(epoch and epoch['candidate'] == 1
            and epoch['begin_ns'] <= wake['waking_ns'] <= epoch['end_ns'])
    post = post_model_service(scheduler, report)
    for row in post:
        row['trial'] = trial_name
    return {'streams': streams, 'missed': missed, 'admissions': budgets,
            'post': post, 'depth_row': depth_rows[0], 'statistics': stats, 'capture': capture,
            'cpu': cpu, 'cpu_rows': cpu_rows, 'target_depths': cpu_summary['target'],
            'queue_depths': report['queue_depths'],
            'detector': report['signal_verification']['rules']}


def summarize_refinement(trials):
    from compare_process_preference import duration_stats
    from queue_depths import summarize_queue_depths, summarize_cpu_queue_depths
    from refinement_admissions import summarize_admission_windows
    from stream_opportunities import summarize_stream_samples

    def pooled(key):
        return [item for trial in trials for item in trial[key]]

    totals, detection, misses = Counter(), Counter(), Counter()
    for trial in trials:
        totals.update(trial['statistics'])
        tcp = trial['detector']['model_tcp_readable_epoll']
        detection.update({key: tcp[key] for key in ('offline_path_pairs', 'flagged_pairs', 'matching_pairs',
            'unexpected_flags', 'missed_pairs')})
        misses.update(tcp['miss_publication_states'])
    streams = pooled('streams')
    eligible = [wake for wake in streams if wake['inside_policy_epoch']]
    missed = pooled('missed')
    post = pooled('post')
    continuation = {
        'successful_model_epochs': len(post), 'epochs_with_admissions': sum(bool(r['admits']) for r in post),
        'admissions': sum(r['admits'] for r in post), 'boundary_race_admissions': sum(r['boundary_races'] for r in post),
        'epoch_end_reasons': dict(Counter(r['termination'] for r in post)),
        'model_ok_commit_to_terminating_update_ms': duration_stats(r['gap_ns'] for r in post),
        'first_example_with_admission': next((r for r in post if r['admits']), None)}
    captures = {}
    for kind in ('all', 'tcp', 'helper_exit'):
        values = [v for trial in trials for v in trial['capture'].get(kind, ())]
        captures[kind] = {'samples': len(values), 'elapsed_us': duration_stats(values, 1000),
                          'sum_elapsed_ms': round(sum(values) / 1e6, 3)}
    return {
        'classified_tcp': summarize_stream_samples(streams),
        'tcp_path_coverage': {**detection, 'misses_by_publication_state': dict(misses),
                             'unlabelled_path_wakes_preferred': sum(w['preferred'] for w in missed),
                             'unlabelled_path_wakes_normal': sum(not w['preferred'] for w in missed),
                             'unlabelled_path_queue_ms': duration_stats(w['queue_ns'] for w in missed),
                             'flags_inside_eligible_epoch': len(eligible),
                             'flags_outside_eligible_epoch': len(streams) - len(eligible),
                             'eligible_flags_preferred': sum(w['preferred'] for w in eligible),
                             'eligible_flags_normal': sum(not w['preferred'] for w in eligible),
                             'eligible_flags_with_new_grant': sum(w['grant_ns'] is not None for w in eligible)},
        'admissions_by_transition': summarize_admission_windows(pooled('admissions')),
        'after_successful_post_model': continuation,
        'dispatch_queue_depths': summarize_queue_depths([t['depth_row'] for t in trials], totals['dispatch']),
        'pinned_cpu_dispatch_queue_depths': summarize_cpu_queue_depths(pooled('cpu_rows'), trials[0]['cpu']),
        'queue_service': {key: totals[key] for key in ('enqueue', 'normal_enqueue', 'policy_admissions',
            'dispatch', 'normal_dispatch', 'boost_dispatch', 'fairness_turn')},
        'wake_instrumentation': captures,
    }
