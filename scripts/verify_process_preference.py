#!/usr/bin/env python3
"""Verify real-agent policy lifetimes, activation sources, admissions and bounded service."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys

from verify_restricted_demo import EvidenceError, integer, only, read_jsonl, require, verify_records


POLICY_COUNTER = {'activate': 'policy_activations', 'admit': 'policy_admissions',
                  'budget': 'policy_budget', 'expire': 'policy_expired', 'exit': 'policy_exit'}
LIMIT = {'off': 0, 'single': 1, 'process': 16}
EXPIRY_NS = 5_000_000_000
REFINED_RESPONSE_BUDGET = 4
REFINED_EXPIRY_NS = 1_000_000_000


def expected_boundary(hook, previous):
    event = hook['event']
    key = hook['request_key']
    if event in ('PreToolUse', 'PostToolUse'):
        key = hook.get('tool_key') or key
    guard = hook['guard']
    clean = (not guard['violations'] and guard['decision'] != 'deny' and
             not guard['phase_overlap'] and not guard['tool_overlap'])
    if event == 'Stop' and hook.get('valid_json') is True:
        return 'stop', key
    if clean:
        if event == 'PreModelRequest':
            return 'pre_model', key
        if event == 'PreToolUse':
            return 'pre_tool', key
        if (event == 'PostModelRequest' and previous == ('pre_model', key) and
                hook['status'] == 'completed' and hook.get('error_present') is False):
            return 'model_ok', key
        if event == 'PostToolUse' and previous == ('pre_tool', key) and hook['tool_response_present']:
            return 'tool_ok', key
    return 'abandon', key


def verify_lifecycle(rows, agents, targets):
    """Replay authenticated hook transactions with their kernel map update brackets."""
    boundaries, beginnings, exits = {}, {}, {}
    for row in rows:
        kind = row['type']
        if kind == 'policy_marker':
            identity = (row.get('target_pid'), row.get('sequence'))
            require(identity not in boundaries and row.get('result') == 'OK', 'duplicate or rejected policy boundary')
            boundaries[identity] = row
        elif kind == 'runtime_marker' and row.get('action') == 'BEGIN':
            wid = row['window_id']
            require(wid not in beginnings, 'duplicate policy epoch source window')
            beginnings[wid] = row
        elif kind == 'policy_exit':
            pid = row['target_pid']
            require(pid in targets and row.get('start_ticks') == targets[pid] and pid not in exits,
                    'foreign or duplicate controller exit cleanup')
            exits[pid] = row

    epochs, checked, used = {}, set(), set()
    for agent in agents:
        start = only(agent['tasks'], 'task_start')
        pid, ticks = start['pid'], start['start_ticks']
        previous, generation, last_commit = None, 0, 0
        for seq, hook in enumerate(agent['hooks'], 1):
            expected, key = expected_boundary(hook, previous)
            previous = (expected, key) if expected in ('pre_model', 'pre_tool') else None
            bridge = hook['policy_bridge']
            identity = (pid, seq)
            require(identity in boundaries, 'hook lacks a matching policy boundary')
            checked.add(identity)
            marker = boundaries[identity]
            helper = hook['ancestors'][0]
            require(all(integer(marker.get(k)) for k in ('sequence', 'generation', 'prior_generation')) and
                    bridge.get('action') == marker.get('action') == 'POLICY' and bridge['status'] == 'ok' and
                    bridge.get('sequence') == seq and bridge['target_pid'] == pid and
                    marker.get('boundary') == bridge['boundary'] == expected and
                    marker.get('request_key') == bridge['request_key'] == key and
                    marker.get('sender_pid') == helper['pid'] == hook['pid'] and
                    marker.get('sender_start_ticks') == helper['start_ticks'] and
                    marker.get('sender_uid') == hook['uid'] and marker.get('start_ticks') == ticks and
                    marker.get('hook_entry_ns') == hook['entry_ns'], 'policy boundary provenance mismatch')
            begin, commit = marker['published_ns'], marker['committed_ns']
            require(bridge['published_ns'] == begin and bridge['committed_ns'] == commit and
                    last_commit <= begin <= commit and bridge['send_ns'] <= begin <= commit <= bridge['ack_ns'],
                    'policy boundary update interval mismatch')
            require(marker.get('prior_generation') == generation, 'policy epoch was silently replaced')
            if generation and expected != 'model_ok':
                epochs[generation].update(end_ns=commit, end_begin_ns=begin, termination=expected)
                generation = 0
            require(marker.get('generation') == generation, 'policy boundary retained or cleared wrong epoch')
            last_commit = commit
            for phase_bridge in hook['bridges']:
                if phase_bridge['action'] != 'BEGIN':
                    continue
                wid = phase_bridge['window_id']
                row = beginnings[wid]
                used.add(wid)
                phase = phase_bridge['phase']
                candidate = 1 if (phase, expected) == ('model', 'pre_model') else (
                            2 if (phase, expected) == ('continuation', 'tool_ok') else 0)
                require(integer(row.get('preference_epoch')) and row['preference_epoch'] == (wid if candidate else 0),
                        'wrong eligibility for policy epoch installation')
                if candidate:
                    require(not generation and wid not in epochs, 'replacement of an unclosed policy epoch')
                    require(row['target_pid'] == pid and row['start_ticks'] == ticks and
                            row.get('opener_pid') == helper['pid'] and row.get('opener_start_ticks') == helper['start_ticks'] and
                            row.get('phase') == (1 if candidate == 1 else 3) and
                            last_commit <= row['published_ns'] <= row['committed_ns'],
                            'invalid policy epoch installation')
                    generation = wid
                    epochs[wid] = {'pid': pid, 'start_ticks': ticks, 'candidate': candidate,
                                   'begin_ns': row['published_ns'], 'begin_commit_ns': row['committed_ns']}
                    last_commit = row['committed_ns']
        if pid in exits:
            cleanup = exits[pid]
            begin, commit = cleanup['published_ns'], cleanup['committed_ns']
            require(cleanup.get('prior_generation') == generation and last_commit <= begin <= commit,
                    'controller exit cleanup disagrees with surviving policy state')
            if generation:
                epochs[generation].update(end_ns=commit, end_begin_ns=begin, termination='process_exit')
                generation = 0
        require(generation == 0, 'agent finished with an unterminated policy epoch')
    require(checked == set(boundaries) and used == set(beginnings), 'policy lifecycle lacks complete authenticated hook coverage')
    return epochs


def verify_policy_events(rows, mode, targets, epochs, stats, limit, expiry_ns):
    """Join each kernel activation to its exact classified wake and replay epoch consumption."""
    events = [r for r in rows if r['type'] == 'policy_event']
    counts = Counter(r.get('kind') for r in events)
    require(mode in LIMIT and set(counts) <= set(POLICY_COUNTER) and (mode != 'off' or not events),
            'unexpected policy mode or event kind')
    require(stats['policy_dropped'] == 0 and all(stats[k] == counts[kind] for kind, k in POLICY_COUNTER.items()),
            'policy counters disagree with events or contain loss')
    observed_enqueues = [r for r in rows if r['type'] == 'runtime_trace' and r['kind'] == 'enqueue']
    wakes = {}
    for row in observed_enqueues:
        if row['wake_candidate'] > 0:
            key = (row['pid'], row['tid'], row['window_id'], row['waking_ns'])
            require(key not in wakes, 'duplicate classified activating wake identity')
            wakes[key] = row
    activations, charges, terminal, triggers, active_epochs = {}, defaultdict(list), defaultdict(list), {}, {}
    exits = {}
    for row in events:
        kind, wid, pid = row['kind'], row.get('window_id'), row.get('pid')
        epoch = epochs.get(wid)
        require(all(integer(row.get(k), 1) for k in ('window_id', 'pid', 'start_ticks', 'candidate')) and
                epoch and pid in targets and epoch['pid'] == pid and
                epoch['start_ticks'] == targets[pid] == row.get('start_ticks') and epoch['candidate'] == row.get('candidate'),
                'policy event does not identify an eligible process lifetime and phase')
        fields = ('tid', 'ts_ns', 'activation_ns', 'waking_ns', 'ordinal', 'enq_flags')
        require(all(integer(row.get(k)) for k in fields) and row['tid'] > 0,
                'invalid policy event metadata')
        ts, stamp = row['ts_ns'], row['activation_ns']
        require(epoch['begin_ns'] <= ts <= epoch['end_ns'], 'policy event outside active controller epoch')
        if kind == 'exit':
            require(wid not in exits and not row['waking_ns'] and not row['enq_flags'], 'invalid group exit cleanup')
            exits[wid] = row
            if not stamp:
                require(row['ordinal'] == 0, 'unactivated exit used admissions')
                continue
        require(epoch['begin_ns'] <= stamp <= ts, 'invalid activation timestamp')
        identity = (pid, wid, stamp)
        if kind == 'activate':
            key = (pid, row['tid'], wid, row['waking_ns'])
            wake = wakes.get(key)
            require(identity not in activations and key not in triggers and wake and
                    wake['wake_candidate'] == row['candidate'] and row['waking_ns'] <= stamp == ts <=
                    wake['wake_stack_done_ns'] <= wake['ts_ns'] and not row['enq_flags'],
                    'activation lacks its exact pre-enqueue classified wake')
            require(row['ordinal'] == 0 and (mode != 'process' or wid not in active_epochs),
                    'activation refilled an existing process budget')
            activations[identity] = row
            triggers[key] = row
            active_epochs[wid] = row
        elif kind == 'admit':
            require(ts - stamp < expiry_ns and 1 <= row['ordinal'] <= limit, 'admission exceeds expiry or limit')
            charges[identity].append(row)
        else:
            terminal[identity].append(row)
    require(set(charges) | set(terminal) <= set(activations), 'admission or termination lacks activation')
    for identity, activation in activations.items():
        admissions = charges[identity]
        require(sorted(r['ordinal'] for r in admissions) == list(range(1, len(admissions) + 1)),
                'noncontiguous policy admission ordinals')
        if mode == 'single':
            require(len(admissions) <= 1 and not terminal[identity], 'single signal spent more than once')
            for row in admissions:
                wake = wakes[(row['pid'], activation['tid'], row['window_id'], activation['waking_ns'])]
                require(row['tid'] == activation['tid'] and row['waking_ns'] == activation['waking_ns']
                        and row['enq_flags'] == wake['enq_flags'] and row['enq_flags'] & 1 and wake['boosted']
                        and wake['wake_stack_done_ns'] <= row['ts_ns'] <= wake['ts_ns'],
                        'single signal admitted a different wakeup or thread')
        outcomes = terminal[identity]
        for row in outcomes:
            kind = row['kind']
            if kind == 'budget':
                require(len(admissions) == limit == row['ordinal'], 'budget terminal without a full budget')
                last = next(r for r in admissions if r['ordinal'] == limit)
                require(all(row[k] == last[k] for k in ('tid', 'ts_ns', 'waking_ns', 'enq_flags')),
                        'budget completion differs from final admission')
            if kind == 'expire':
                require(row['ts_ns'] - row['activation_ns'] >= expiry_ns and row['ordinal'] == len(admissions),
                        'wrong expiry time or admission count')
            if kind == 'exit':
                require(row['ordinal'] == len(admissions), 'group exit count disagrees with admissions')
            if kind in ('expire', 'exit'):
                require(all(r['ts_ns'] <= row['ts_ns'] for r in admissions),
                        'admission survived policy termination')
        endings = [r['kind'] for r in outcomes]
        require(len(endings) == len(set(endings)) and not {'budget', 'expire'} <= set(endings),
                'duplicate or incompatible terminal events')
        if mode == 'process':
            require(('budget' in endings) == (len(admissions) == limit), 'missing or extraneous budget terminal')
    for wid, event in exits.items():
        require(all(r['ts_ns'] <= event['ts_ns'] for r in events if r['window_id'] == wid),
                'policy activity after final process exit')
        if mode == 'process':
            activation = active_epochs.get(wid)
            require(event['activation_ns'] == (activation['activation_ns'] if activation else 0),
                    'group exit lost the process activation')
    eligible = {k for k, r in wakes.items() if r['window_id'] in epochs and
                epochs[r['window_id']]['begin_ns'] <= r['waking_ns'] <= epochs[r['window_id']]['end_ns']}
    # The map update/deletion happens somewhere inside the controller's userspace syscall
    # bracket. A verdict overlapping that bracket can legitimately see either generation.
    certain = {k for k in eligible if
               epochs[k[2]].get('begin_commit_ns', epochs[k[2]]['begin_ns']) <= wakes[k]['waking_ns'] and
               wakes[k]['wake_stack_done_ns'] <= epochs[k[2]].get('end_begin_ns', epochs[k[2]]['end_ns'])}
    if mode == 'single':
        require(certain <= set(triggers) <= eligible, 'single mode omitted an eligible classified wake')
    elif mode == 'process':
        for key in certain:
            wid = key[2]
            require(wid in active_epochs, 'process mode omitted an eligible transition')
            activation = active_epochs[wid]
            # Concurrent wake callbacks may overlap. A winning CAS may belong to
            # the later wake, but must precede the first completed eligible enqueue.
            require(activation['activation_ns'] <= wakes[key]['wake_stack_done_ns'],
                    'later signal rearmed an earlier missed wake')
    # Only retained wake enqueues have a full negative denominator. Other enqueues
    # are recorded here only when admitted. Keep concurrent close/expiry/budget
    # transitions outside the interval of guaranteed eligibility.
    guaranteed = 0
    for wake in observed_enqueues:
        wid = wake['window_id']
        key = (wake['pid'], wake['tid'], wid, wake['waking_ns'])
        trigger = triggers.get(key)
        activation = active_epochs.get(wid) if mode == 'process' else trigger
        if activation is None:
            continue
        begin = activation['activation_ns']
        trigger_key = (activation['pid'], activation['tid'], wid, activation['waking_ns'])
        if not trigger and wake['waking_ns'] < wakes[trigger_key]['wake_stack_done_ns']:
            continue
        epoch = epochs[wid]
        end = min(begin + expiry_ns, epoch.get('end_begin_ns', epoch['end_ns']))
        for event in terminal[(activation['pid'], wid, begin)]:
            end = min(end, event['ts_ns'])
        if wake['ts_ns'] < end:
            require(wake['boosted'] is True, 'eligible observed enqueue did not receive its available admission')
            guaranteed += 1
    return {'activations': [r for r in events if r['kind'] == 'activate'],
            'admissions': [r for r in events if r['kind'] == 'admit'],
            'kernel_terminations': [r for r in events if r['kind'] in ('budget', 'expire', 'exit')],
            'classified_pairs': len(wakes), 'eligible_classified_pairs': len(eligible),
            'verified_eligible_wake_admissions': guaranteed,
            'controller_race_classified_pairs': len(eligible - certain)}


def verify_trial(directory):
    from analyze_signal_timing import verify_signal_source
    directory = Path(directory)
    run = json.loads((directory / 'run.json').read_text())
    result = json.loads((directory / 'result.json').read_text())
    scheduler = read_jsonl(directory / 'scheduler.jsonl')
    workers = read_jsonl(directory / 'workers.jsonl')
    agents = [{'tasks': read_jsonl(p / 'tasks.jsonl'), 'hooks': read_jsonl(p / 'hooks.jsonl'),
               'acceptance': json.loads((p / 'acceptance.json').read_text()),
               'fixture': json.loads((p / 'fixture.json').read_text())}
              for p in sorted((directory / 'agents').iterdir()) if p.is_dir()]
    mode = run.get('real_policy')
    require(mode in (*LIMIT, 'refined'), 'missing explicit evaluation mode')
    baseline = verify_records(scheduler, workers, agents, run, result)
    attached, accounting = only(scheduler, 'attached'), only(scheduler, 'policy_accounting')
    stats = baseline['stats']
    require(attached.get('real_policy') == mode and attached.get('slice_ns') == 2_000_000,
            'attachment differs from the selected real policy')
    targets = {r['pid']: r['start_ticks'] for a in agents for r in a['tasks'] if r['type'] == 'task_start'}
    epochs = verify_lifecycle(scheduler, agents, targets)
    signals = verify_signal_source(directory, scheduler, agents)
    if mode == 'refined':
        from verify_refined_events import verify_refined_events
        require(attached.get('policy_response_budget') == REFINED_RESPONSE_BUDGET and
                'policy_request_budget' in attached and attached['policy_request_budget'] is None and
                'policy_admission_limit' not in attached and attached.get('policy_expiry_ns') == REFINED_EXPIRY_NS,
                'attachment limits differ from the refined policy')
        verified = verify_refined_events(scheduler, targets, epochs, stats, REFINED_RESPONSE_BUDGET, REFINED_EXPIRY_NS)
        verified.update(response_budget=REFINED_RESPONSE_BUDGET, request_budget=None)
    else:
        require(attached.get('policy_admission_limit') == LIMIT[mode] and attached.get('policy_expiry_ns') == EXPIRY_NS,
                'attachment limits differ from the selected policy')
        verified = verify_policy_events(scheduler, mode, targets, epochs, stats, LIMIT[mode], EXPIRY_NS)
    if 'queue_depths' in baseline:
        verified['queue_depths'] = baseline['queue_depths']
        verified['queue_depth_cpus'] = baseline['queue_depth_cpus']
    admissions = verified['admissions']
    for worker in (r for r in workers if r['type'] == 'background'):
        require(not any(a['tid'] == worker['pid'] and worker['measured_loop_start_ns'] <= a['ts_ns'] <=
                        worker['measured_loop_end_ns'] for a in admissions),
                'a measured competing worker was admitted as a coordinator thread')
    return {'ok': True, 'mode': mode, 'target_count': len(targets), 'registered_targets': targets,
            'admission_limit': LIMIT.get(mode), 'expiry_ns': attached['policy_expiry_ns'], 'slice_ns': attached['slice_ns'],
            'lifecycle': epochs, 'stats': stats, 'signal_verification': signals,
            'queue_accounting': {'preferred_dispatches': stats['boost_dispatch'],
                                 'normal_dispatches': stats['normal_dispatch'], **accounting},
            'ordinary_workers': baseline['ordinary_workers'], 'ordinary_worker_cpu_ns': baseline['ordinary_worker_cpu_ns'],
            'admitted_tids': sorted({r['tid'] for r in admissions}),
            'nonwake_admissions': sum(not r['enq_flags'] & 1 for r in admissions),
            'real_boosts_applied': bool(admissions), **verified}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    args = parser.parse_args()
    try:
        result = verify_trial(args.directory)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        result = {'ok': False, 'error': str(exc) if isinstance(exc, EvidenceError) else type(exc).__name__,
                  **getattr(exc, 'details', {})}
    print(json.dumps(result, sort_keys=True, indent=2))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
