#!/usr/bin/env python3
"""Compare verified, matched restricted-agent trials in batch execution order."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re
from statistics import median

from analyze_signal_timing import index_windows
from verify_restricted_demo import only, read_jsonl, require


MODES = ('off', 'single', 'process')
REFINEMENT_MODES = ('off', 'process', 'refined')
PHASES = {1: 'model', 2: 'continuation'}
TRIAL = re.compile(r'trial-([1-9][0-9]*)-(off|single|process|refined)\Z')


def worker_progress(rows):
    start = only(rows, 'run_start')['ts_ns']
    workers = [r for r in rows if r['type'] == 'background']
    require(len(workers) == 2, 'expected two competing workers')
    interval = max(r['ts_ns'] for r in workers) - start
    require(interval > 0, 'invalid competing-worker observation interval')
    cpu = sum(r['cpu_ns'] for r in workers)
    rounds = sum(r['rounds'] for r in workers)
    result = {'observation_ns': interval, 'combined_cpu_ns': cpu,
              'combined_cpu_fraction': round(cpu / interval, 6),
              'combined_rounds_per_second': round(rounds * 1e9 / interval, 3),
              'workers': [{'pid': r['pid'], 'cpu_ns': r['cpu_ns'], 'rounds': r['rounds']}
                          for r in workers]}
    if all('measured_loop_start_ns' in r and 'measured_loop_end_ns' in r for r in workers):
        for raw, worker in zip(workers, result['workers']):
            duration = raw['measured_loop_end_ns'] - raw['measured_loop_start_ns']
            require(duration > 0, 'invalid competing-worker loop duration')
            worker.update(loop_wall_ns=duration, loop_cpu_fraction=round(raw['cpu_ns'] / duration, 9))
        interval = max(r['measured_loop_end_ns'] for r in workers) - min(r['measured_loop_start_ns'] for r in workers)
        result.update(loop_envelope_ns=interval, loop_cpu_fraction=round(cpu / interval, 6),
                      loop_rounds_per_second=round(rounds * 1e9 / interval, 3))
    return result


def transition_samples(windows, scheduler):
    """One endpoint per observed model or continuation window, including misses."""
    flagged, running = defaultdict(list), {}
    for row in scheduler:
        if row['type'] != 'runtime_trace':
            continue
        if row['kind'] == 'running':
            running[row['seq']] = row
        elif row['wake_candidate']:
            flagged[row['window_id']].append(row)
    results = []
    for wid, window in windows.items():
        phase = window['phase']
        if phase not in PHASES.values():
            continue
        endpoint = window.get('next')
        outcome = endpoint['event'] if endpoint else 'unobserved'
        before = []
        late = 0
        for enq in sorted(flagged[wid], key=lambda r: (r['wake_stack_done_ns'], r['seq'])):
            require(PHASES[enq['wake_candidate']] == phase, 'classifier phase mismatch')
            if endpoint and enq['wake_stack_done_ns'] > endpoint['entry_ns']:
                late += 1
                continue
            before.append(enq)
        queue = [running[r['seq']]['ts_ns'] - r['ts_ns'] for r in before]
        require(all(delay >= 0 for delay in queue), 'running precedes enqueue')
        first, last = (before[0], before[-1]) if before else (None, None)
        end_ns = endpoint['entry_ns'] if endpoint else None
        results.append({'window_id': wid, 'phase': phase, 'outcome': outcome,
                        'flags': len(before), 'late_flags': late, 'queue_ns': queue,
                        'first_queue_ns': queue[0] if before else None,
                        'sum_queue_ns': sum(queue) if before else None,
                        'first_to_boundary_ns': end_ns - first['wake_stack_done_ns'] if endpoint and before else None,
                        'last_to_boundary_ns': end_ns - last['wake_stack_done_ns'] if endpoint and before else None,
                        'first_seq': first['seq'] if before else None})
    return results


def duration_stats(values, ns_per_unit=1_000_000):
    """Summarize the supplied cohort with nearest-rank p95, in milliseconds by default."""
    values = sorted(v for v in values if v is not None)
    if not values:
        return None
    return {key: round(ns / ns_per_unit, 3) for key, ns in (
        ('p50', median(values)), ('p95', values[(len(values) * 95 + 99) // 100 - 1]),
        ('max', values[-1]))}


def summarize_transitions(samples):
    groups = defaultdict(list)
    for row in samples:
        groups[(row['phase'], row['outcome'])].append(row)
    summary = {}
    for (phase, outcome), rows in sorted(groups.items()):
        signals = [r for r in rows if r['flags']]
        completed = [r for r in signals if r['first_to_boundary_ns'] is not None]
        worst = max(completed, key=lambda r: r['first_to_boundary_ns'], default=None)
        summary[f'{phase}/{outcome}'] = {
            'windows': len(rows), 'signalled_windows': len(signals),
            'flags': sum(r['flags'] for r in rows), 'late_flags': sum(r['late_flags'] for r in rows),
            'first_verdict_to_boundary_ms': duration_stats(r['first_to_boundary_ns'] for r in completed),
            'last_verdict_to_boundary_ms': duration_stats(r['last_to_boundary_ns'] for r in completed),
            'first_flag_enqueue_to_running_ms': duration_stats(r['first_queue_ns'] for r in signals),
            'all_flag_enqueue_to_running_ms': duration_stats(n for r in signals for n in r['queue_ns']),
            'sum_flag_queue_per_window_ms': duration_stats(r['sum_queue_ns'] for r in signals),
            'longest_first_to_boundary': ({'trial': worst['trial'], 'window_id': worst['window_id'],
                                           'first_seq': worst['first_seq']} if worst else None)}
    return summary


def summarize_policy(report, windows):
    activations = report['activations']
    admits = report['admissions']
    groups = defaultdict(list)
    for row in admits:
        generation = row['window_id'] if report.get('mode') == 'refined' else row['activation_ns']
        groups[(row['pid'], generation)].append(row)
    tids = {(row['pid'], row['tid']) for row in admits}
    per_window = Counter(r['window_id'] for r in admits)
    details = {}
    for code, phase in PHASES.items():
        wids = [wid for wid, w in windows.items() if w['phase'] == phase]
        counts = [per_window[wid] for wid in wids]
        details[phase] = {'windows': len(wids), 'activations': sum(r['candidate'] == code for r in activations),
                          'admissions': sum(counts), 'windows_with_admissions': sum(n > 0 for n in counts),
                          'per_window_max': max(counts, default=0),
                          'per_window_mean': round(sum(counts) / len(wids), 3) if wids else None}
    return {'activations': len(activations), 'admissions': len(admits),
            'readmissions_within_activation': sum(max(0, len(group) - 1) for group in groups.values()),
            'admissions_repeating_a_tid_in_same_activation': sum(
                len(group) - len({r['tid'] for r in group}) for group in groups.values()),
            'nonwake_admissions': sum(not (r['enq_flags'] & 1) for r in admits),
            'distinct_admitted_tids': len(tids),
            'activations_admitting_multiple_tids': sum(len({r['tid'] for r in group}) > 1 for group in groups.values()),
            'admissions_by_source_phase': details}


def read_trial(directory, *, refinement=False):
    from verify_process_preference import verify_trial
    report = verify_trial(directory)
    require(report['ok'] is True, 'trial verification failed')
    run = json.loads((directory / 'run.json').read_text())
    scheduler = read_jsonl(directory / 'scheduler.jsonl')
    workers = read_jsonl(directory / 'workers.jsonl')
    agents, tasks, fixtures, pid_to_name = [], {}, {}, {}
    for folder in sorted((directory / 'agents').iterdir()):
        hooks = read_jsonl(folder / 'hooks.jsonl')
        records = read_jsonl(folder / 'tasks.jsonl')
        task = only(records, 'task_result')
        fixture = json.loads((folder / 'fixture.json').read_text())
        name = fixture['name']
        pid_to_name[task['pid']] = name
        agents.append({'hooks': hooks})
        tasks[name] = {'started_ns': task['started_ns'], 'finished_ns': task['finished_ns'],
                       'wall_s': round((task['finished_ns'] - task['started_ns']) / 1e9, 3),
                       'model_attempts': sum(h['event'] == 'PreModelRequest' for h in hooks),
                       'accepted_tools': sum(h['event'] == 'PreToolUse' and h['guard']['decision'] == 'allow'
                                             for h in hooks)}
        usage = [r['usage'] for r in records if r['type'] == 'codex_event'
                 and r.get('event_type') == 'turn.completed' and r.get('usage')]
        if usage:
            tasks[name]['turn_usage_tokens'] = dict(sum((Counter(record) for record in usage), Counter()))
        fixtures[name] = (fixture['prompt_sha256'], fixture['source_sha256'])
    windows = index_windows(agents)
    covered = Counter()
    for w in windows.values():
        covered[pid_to_name[w['pid']]] += w['end_publish_ns'] - w['begin_commit_ns']
    for name, task in tasks.items():
        task['outside_published_windows_s'] = round((task['finished_ns'] - task['started_ns'] - covered[name]) / 1e9, 3)
    samples = transition_samples(windows, scheduler)
    for r in samples:
        r['trial'] = directory.name
    pair = max(r['finished_ns'] for r in tasks.values()) - min(r['started_ns'] for r in tasks.values())
    tasks = {k: {key: v for key, v in task.items() if key not in ('started_ns', 'finished_ns')}
             for k, task in tasks.items()}
    hashes = json.loads((directory / 'source-sha256.json').read_text())
    common = {k: run[k] for k in ('codex_version', 'cpu', 'uid', 'workloads', 'config_arguments',
              'task_timeout_seconds', 'max_model_attempts_per_agent', 'sandbox', 'classify_wakes', 'wake_paths')}
    sources = dict(report['signal_verification']['runtime_source_sha256'])
    for filename in ('scripts/run_preference_trials.py', 'scripts/preflight.py'):
        sources[filename] = hashes[filename]
    common.update(fixtures=fixtures, binary_sha256=hashes['build/scx_agent'],
                  measured_runtime_source_sha256=sources)
    trial = {'trial': directory.name, 'mode': report['mode'], 'tasks': tasks, 'pair_wall_s': round(pair / 1e9, 3),
             'competing_workers': worker_progress(workers), 'policy': summarize_policy(report, windows)}
    policy = trial['policy']
    policy['classified_pairs'] = report['classified_pairs']
    policy['eligible_classified_pairs'] = report['eligible_classified_pairs']
    policy['kernel_terminations'] = dict(Counter(r['kind'] for r in report['kernel_terminations']))
    policy['epoch_end_boundaries'] = dict(Counter(r['termination'] for r in report['lifecycle'].values()))
    end_commits = {b['window_id']: b['committed_ns'] for a in agents for h in a['hooks']
                   for b in h['bridges'] if b['action'] == 'END'}
    policy['admissions_after_model_window_closed'] = sum(r['candidate'] == 1 and
        r['ts_ns'] > end_commits[r['window_id']] for r in report['admissions'])
    policy['cap_exhaustion_ms'] = duration_stats(r['ts_ns'] - r['activation_ns'] for r in report['kernel_terminations']
                                         if r['kind'] == 'budget')
    policy['all_sched_ext_enqueues'] = report['stats']['enqueue']
    policy['share_of_all_sched_ext_enqueues'] = round(policy['admissions'] / max(1, report['stats']['enqueue']), 6)
    policy['admitted_tids'] = report['admitted_tids']
    timed = [r for r in scheduler if r['type'] == 'runtime_trace' and r['kind'] == 'enqueue'
             and r['wake_stack_done_ns']]
    trial['wake_instrumentation_us'] = {
        label: duration_stats((r['wake_stack_done_ns'] - r['waking_ns'] for r in timed
                               if candidate is None or r['wake_candidate'] == candidate), ns_per_unit=1000)
        for label, candidate in (('all', None), ('tcp', 1), ('helper_exit', 2))}
    trial['detector'] = {rule: {key: details[key] for key in ('offline_path_pairs', 'flagged_pairs',
        'matching_pairs', 'unexpected_flags', 'missed_pairs')} for rule, details in report['signal_verification']['rules'].items()}
    if refinement:
        from refinement_comparison import collect_refinement
        require(run.get('queue_depths') is True, 'refinement trial lacks the common DSQ depth probe')
        trial['_refinement'] = collect_refinement(directory.name, scheduler, report, windows, run['cpu'])
    return trial, samples, common, hashes


def compare(batch):
    trials = sorted(((int(m[1]), m[2], p) for p in batch.iterdir() if p.is_dir()
                     and (m := TRIAL.fullmatch(p.name))), key=lambda row: row[0])
    require(trials and [i for i, _, _ in trials] == list(range(1, len(trials) + 1)),
            'expected consecutive trial numbers')
    batch_metadata = json.loads((batch / 'batch.json').read_text())
    require(batch_metadata.get('trial_order') == [mode for _, mode, _ in trials],
            'incomplete batch or unexpected trial order')
    refinement = batch_metadata.get('comparison') == 'refinement'
    modes = REFINEMENT_MODES if refinement else MODES
    if refinement:
        require(batch_metadata.get('queue_depths') is True, 'refinement batch lacks the common DSQ depth probe')
    require(len(trials) % len(modes) == 0, 'expected complete blocks of three modes')
    for offset in range(0, len(trials), 3):
        require({mode for _, mode, _ in trials[offset:offset + 3]} == set(modes),
                'each matched block must contain the three declared policy modes')
    by_mode, mode_samples, results, manifests = defaultdict(list), defaultdict(list), [], []
    reference = None
    refinement_runs = defaultdict(list)
    for _, mode, directory in trials:
        trial, samples, common, manifest = read_trial(directory, refinement=True) if refinement else read_trial(directory)
        if refinement:
            measurements = trial.pop('_refinement')
            trial['dispatch_queue_depths'] = measurements['queue_depths']
            trial['pinned_cpu_dispatch_queue_depths'] = measurements['target_depths']
            refinement_runs[mode].append(measurements)
        manifests.append(manifest)
        require(trial['mode'] == mode, 'mode differs from directory name')
        if reference is None:
            reference = common
        require(reference == common, 'trials differ in workload fixtures, scheduler build or run settings')
        trial['transitions'] = {}
        for key, value in summarize_transitions(samples).items():
            trial['transitions'][key] = {k: value[k] for k in ('windows', 'signalled_windows', 'flags', 'late_flags')}
            for metric in ('first_verdict_to_boundary_ms', 'first_flag_enqueue_to_running_ms'):
                trial['transitions'][key][metric + '_p50'] = value[metric]['p50'] if value[metric] else None
        mode_samples[mode].extend(samples)
        by_mode[mode].append(trial)
        results.append(trial)
    require(batch_metadata['loader_sha256'] == reference['binary_sha256'] and batch_metadata['uid'] == reference['uid']
            and batch_metadata['cpu'] == reference['cpu'] and batch_metadata['workloads'] == reference['workloads'],
            'batch and real trials disagree on the loader, UID, CPU or workloads')
    real_status = [(r['name'], r['real_policy'], r['ok']) for r in batch_metadata['runs'] if r['real_policy']]
    require(real_status == [(p.name, mode, True) for _, mode, p in trials], 'incomplete real-trial status in batch')
    if refinement:
        recorded = batch_metadata['acquisition_sha256']
        require(isinstance(recorded, dict) and recorded and all(m.get(key) == value
                for m in manifests for key, value in recorded.items()), 'batch and trial acquisition digests disagree')
    summary = {}
    for mode in modes:
        rounds = by_mode[mode]
        summary[mode] = {'trials': len(rounds), 'transitions': summarize_transitions(mode_samples[mode]),
                         'pair_wall_s': [r['pair_wall_s'] for r in rounds],
                         'combined_worker_cpu_fraction': [r['competing_workers']['combined_cpu_fraction'] for r in rounds],
                         'worker_loop_cpu_fraction': [r['competing_workers'].get('loop_cpu_fraction') for r in rounds],
                         'activations': sum(r['policy']['activations'] for r in rounds),
                         'admissions': sum(r['policy']['admissions'] for r in rounds),
                         'readmissions_within_activation': sum(r['policy']['readmissions_within_activation'] for r in rounds)}
        if refinement:
            from refinement_comparison import summarize_refinement
            summary[mode]['refinement'] = summarize_refinement(refinement_runs[mode])
    blocks = []
    for offset in range(0, len(results), len(modes)):
        group = {r['mode']: r for r in results[offset:offset + 3]}
        differences = {}
        for mode in modes[1:]:
            observed, control = group[mode], group['off']
            differences[mode] = {'pair_wall_s': round(observed['pair_wall_s'] - control['pair_wall_s'], 3),
                'worker_loop_cpu_percentage_points': round(100 * (observed['competing_workers']['loop_cpu_fraction']
                    - control['competing_workers']['loop_cpu_fraction']), 3)}
        block = {'order': [r['mode'] for r in results[offset:offset + 3]], 'observed_minus_off': differences}
        if refinement:
            updated, previous = group['refined'], group['process']
            block['refined_minus_previous_process'] = {
                'pair_wall_s': round(updated['pair_wall_s'] - previous['pair_wall_s'], 3),
                'worker_loop_cpu_percentage_points': round(100 * (updated['competing_workers']['loop_cpu_fraction']
                    - previous['competing_workers']['loop_cpu_fraction']), 3),
                'preferred_admissions': updated['policy']['admissions'] - previous['policy']['admissions']}
        blocks.append(block)
    manifest_paths = set().union(*(m.keys() for m in manifests))
    varied_files = sorted(name for name in manifest_paths if len({m.get(name) for m in manifests}) > 1)
    result = {'verified': True, 'matched_blocks': blocks, 'varying_non_runtime_manifest_paths': varied_files, 'cpu': reference['cpu'], 'codex_version': reference['codex_version'],
            'scheduler_sha256': reference['binary_sha256'], 'trials': results, 'by_mode': summary,
            'definitions': {
                'phase_endpoint': 'Model and continuation windows grouped by the next accepted PreToolUse, PreModelRequest or Stop hook entry. Classifier completion is the verdict timestamp. Late flags at the trailing boundary are counted separately. Hook entry follows resumed execution and does not establish a particular useful handler.',
                'coverage': 'Rows without a flag contribute to coverage and have no signal-to-boundary estimate. Outside-published-window time is task wall less the sum of BEGIN commit to END publication. It includes startup, gaps between windows and shutdown.',
                'queue': 'First-flag queue delay gives each observed window one vote. The all-flag queue delay weights individual wake enqueues. The per-window sum can include overlapping threads. Last-flag timing uses hindsight and is a proxy for late stream activity.',
                'tails': 'Times are milliseconds. P95 uses nearest rank. The longest-window reference joins directly to the raw scheduler log and hook window.',
                'pressure': 'Admissions group by the activation source window, including work after PostModelRequest. Admissions after model-window closure use the END commit timestamp. Kernel terminations and later authenticated epoch-end boundaries are counted separately. Re-admissions count every admission after the first in one activation. Repeating-TID admissions require that the same TID was served earlier in that activation. Nonwake admissions include eligible re-enqueues. An admission requests a 2 ms slice. Actual service may be shorter.',
                'workers': 'Both competing workers share one CPU. Combined fraction is their summed measured loop CPU time divided by elapsed time from run_start to the last worker finish. The same denominator normalizes loop rounds, each targeting 10 ms of CPU. The interval includes agent setup and independent acceptance checks. Loop-envelope fraction instead uses earliest measured worker-loop start to latest loop end, with individual loop-wall shares provided for each worker.',
                'sources': 'All trials use identical measured runtime sources, harness, fixtures, restrictions and loader binary. Per-trial source-sha256.json also includes offline scripts and tests. Varying paths outside the measurement inputs are listed.',
                'wake_instrumentation': 'Elapsed from the filtered sched_waking timestamp to completion of identity checks, stack capture, class lookup and any activation attempt. Units are microseconds. Queue admission and dispatch occur afterward. These intervals do not isolate the marginal CPU cost of preference.',
                'wall': 'Per-task wall time covers spawn through runner cleanup. Pair wall spans earliest task start through latest finish. Independent real model executions may choose different tools, request counts and streaming patterns. Descriptive differences do not isolate scheduler effects.'}}


    if refinement:
        result['definitions'].update({
            'dispatch_depths': 'The dispatch-entry probe counts global FIFO queue depths before selection. The marginal histograms include empty samples. The conditional histograms use entries with both queues nonempty. Sampling weights dispatch callbacks. Concurrent queue observations may differ from their lengths at the later move.',
            'after_successful_post_model': 'Strict interval from model_ok policy commit through the start of the next terminating map update. Admissions inside either update bracket are shown separately. Ordinary coordinator enqueues in gaps between runtime windows are not fully traced.',
            'refined_admissions': 'Refined readmissions in the trial policy summary use the entire transition epoch. Per-transition measurements separately identify TCP budget refreshes. Queue admission counts and nominal requested slices do not establish actual CPU consumed.',
            'tcp_scope': 'TCP queue delays include every classified wake, whichever queue it entered. A recovered opportunity identifies observed service following a refresh. Each policy mode ran independent agents.',
        })
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('batch', type=Path)
    parser.add_argument('--output', type=Path)
    opts = parser.parse_args()
    try:
        results = compare(opts.batch)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f'comparison failed: {exc}\n')
    output = json.dumps(results, indent=2, sort_keys=True) + '\n'
    if opts.output:
        opts.output.write_text(output)
    else:
        print(output, end='')


if __name__ == '__main__':
    main()
