#!/usr/bin/env python3
"""Join verified sched_ext wake/enqueue/running pairs with kernel paths and real hooks."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re
from statistics import median
import sys

from verify_restricted_demo import EvidenceError, SHA256, integer, only, read_jsonl, require, verify_records


# Kernel stacks are leaf first. Ignore the interrupted execution context beyond
# an interrupt/softirq entry, which can otherwise make a timer look like an exit.
INTERRUPT_ROOTS = {'handle_softirqs', '__do_softirq', 'do_softirq_own_stack',
                   'common_interrupt', '__common_interrupt', '__irq_exit_rcu', 'irq_exit_rcu'}
TCP_INPUT = {'tcp_data_queue', 'tcp_rcv_established', 'tcp_rcv_state_process',
             'tcp_v4_rcv', 'tcp_v4_do_rcv', 'tcp_v6_rcv', 'tcp_v6_do_rcv', 'tcp_data_ready'}
NOTIFY = {'do_notify_parent', 'do_notify_pidfd', '__wake_up_parent', 'pidfd_wake_up_poll'}
EXIT = {'do_exit', 'exit_notify', 'do_group_exit'}
RELEASE = {'pipe_release', 'pty_close', 'tty_release'}
EXIT_PATHS = {'exit_fd_release', 'child_exit_notify'}
CHILD_ROLES = {'direct_descendant', 'nested_descendant'}


def causal_frames(frames):
    names = []
    for frame in frames:
        if frame is None:
            if names:
                break  # An unresolved intervening frame could be an interrupt entry.
            continue
        name = frame.split('.', 1)[0]
        if name in INTERRUPT_ROOTS or name.startswith(('asm_sysvec_', 'asm_common_interrupt', 'asm_exc_')):
            break
        names.append(name)
    return names


def ordered_frames(names, *groups):
    following = iter(names)
    return all(any(name in group for name in following) for group in groups)


def classify_stack(frames):
    """Use ordered, specific kernel symbols; a missing symbol cannot imply a match."""
    names = causal_frames(frames)
    if not names:
        return 'unresolved'
    def ordered(*groups):
        return ordered_frames(names, *groups)
    poll = {'ep_poll_callback'}
    readable = {'sock_def_readable', 'tcp_data_ready'}
    if ordered(poll, readable, TCP_INPUT):
        return 'tcp_readable_epoll'
    if ordered(poll, {'tcp_data_ready'}):
        return 'tcp_readable_epoll'
    if ordered(NOTIFY, EXIT):
        return 'child_exit_notify'
    if ordered(RELEASE, EXIT):
        return 'exit_fd_release'
    if ordered({'pipe_release'}):
        return 'pipe_release'
    if ordered({'pty_close', 'tty_release'}):
        return 'pty_release'
    if ordered({'pipe_write', 'anon_pipe_write', 'pty_write', 'tty_write'}):
        return 'pipe_write'
    if ordered({'eventfd_signal_mask', 'eventfd_signal', 'eventfd_write'}):
        return 'eventfd'
    if ordered(poll, {'sk_stream_write_space', 'sock_def_write_space', 'tcp_check_space', 'unix_write_space'}):
        return 'socket_writable_epoll'
    if ordered(poll, {'unix_stream_sendmsg', 'unix_dgram_sendmsg'}):
        return 'unix_socket_epoll'
    if ordered(poll, readable):
        return 'socket_readable_epoll'
    if ordered(poll, TCP_INPUT):
        return 'tcp_receive_epoll'
    if ordered(poll, {'fsnotify_insert_event'}, {'inotify_handle_inode_event'}):
        return 'inotify_epoll'
    if ordered(poll, {'splice_file_to_pipe'}):
        return 'splice_to_pipe_epoll'
    if ordered(poll):
        return 'epoll_generic'
    if ordered({'futex_wake', 'futex_wake_mark', 'futex_wake_op', 'futex_requeue'}):
        return 'futex'
    if ordered({'hrtimer_wakeup', 'timerfd_tmrproc', 'hrtimer_interrupt',
                'hrtimer_run_queues', '__hrtimer_run_queues', 'tick_sched_timer'}):
        return 'timer'
    if ordered({'ksys_write', 'vfs_write', '__x64_sys_write', 'vfs_writev'}):
        return 'syscall_write'
    if ordered({'complete'}, {'mm_release'}, {'exec_mm_release'}):
        return 'exec_mm_release'
    return 'other'


def verify_paths(rows):
    require(only(rows, 'attached').get('wake_paths') is True, 'wake-path capture was disabled')
    summary = only(rows, 'wake_path_summary')
    depth, capacity = summary.get('stack_depth'), summary.get('stack_capacity')
    require(integer(depth, 1) and integer(capacity, 1), 'invalid stack map dimensions')
    symbol_status = summary.get('symbol_status')
    require(isinstance(symbol_status, str) and symbol_status, 'missing kernel symbol status')
    stacks, pairs = {}, defaultdict(dict)
    for row in rows:
        if row['type'] == 'wake_stack':
            sid, frames = row['stack_id'], row['frames']
            require(integer(sid) and sid < capacity and sid not in stacks, 'invalid or duplicate stack ID')
            require(isinstance(frames, list) and len(frames) <= depth and
                    row.get('depth_limited') is (len(frames) == depth), 'invalid stack depth')
            require(integer(row.get('lookup_errno')) and (not row['lookup_errno'] or not frames),
                    'invalid stack map lookup result')
            require(all(f is None or (isinstance(f, str) and symbol_status == 'ok' and
                        not f.startswith('bpf_prog_') and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.$]{0,254}', f))
                        for f in frames), 'invalid stack symbol')
            require(integer(row.get('unresolved_frames')) and frames.count(None) == row['unresolved_frames'],
                    'invalid unresolved frame count')
            stacks[sid] = row
        elif row['type'] == 'runtime_trace':
            pair, kind = pairs[row['seq']], row['kind']
            require(kind in ('enqueue', 'running') and kind not in pair, 'duplicated trace pair')
            pair[kind] = row
    referenced, errors = set(), Counter()
    missing = captured = 0
    for pair in pairs.values():
        require(set(pair) == {'enqueue', 'running'}, 'missing trace pair')
        enq, run = pair['enqueue'], pair['running']
        keys = ('pid', 'tid', 'window_id', 'waking_ns', 'waker_pid', 'waker_tid', 'wake_stack_id', 'wake_stack_done_ns')
        require(all(enq[k] == run[k] for k in keys), 'wake-path identity changed before running')
        require(type(enq.get('waker_start_ticks')) is int and enq['waker_start_ticks'] >= 0 and
                type(enq.get('waker_target_depth')) is int and -1 <= enq['waker_target_depth'] <= 4 and
                all(enq[key] == run.get(key) for key in ('waker_start_ticks', 'waker_target_depth')),
                'invalid waker lifetime or ancestry')
        sid, done = enq['wake_stack_id'], enq['wake_stack_done_ns']
        require(type(sid) is int and type(done) is int and 0 <= done <= enq['ts_ns'] <= run['ts_ns'],
                'wake-path capture follows scheduling decision')
        if sid == -4096:
            require(done == 0, 'missing wake context has a completion timestamp')
            missing += 1
        else:
            require(enq['waking_ns'] <= done and done > 0, 'wake-path capture precedes wake')
            if sid < 0:
                require(sid >= -4095, 'invalid stack helper errno')
                errors[str(sid)] += 1
            else:
                referenced.add(sid)
                captured += 1
    require(referenced == set(stacks), 'stack dictionary differs from referenced IDs')
    totals = {'observed_enqueues': len(pairs), 'referenced_stacks': len(stacks),
              'captured_enqueues': captured, 'missing_context': missing, 'invalid_ids': 0,
              'lookup_failures': sum(s['lookup_errno'] != 0 for s in stacks.values()),
              'unresolved_frames': sum(s['unresolved_frames'] for s in stacks.values()),
              'depth_limited_stacks': sum(s['depth_limited'] for s in stacks.values())}
    require(all(integer(summary.get(k)) and summary[k] == v for k, v in totals.items()),
            'stack capture summary disagrees with trace pairs or dictionary')
    require(isinstance(summary.get('capture_errors'), dict) and
            all(integer(count, 1) for count in summary['capture_errors'].values()) and
            summary['capture_errors'] == dict(errors), 'stack helper error counts differ')
    return stacks, list(pairs.values()), summary


def distribution(values):
    """Use nearest-rank p95 on monotonic nanoseconds."""
    if not values:
        return {'count': 0}
    values = sorted(values)
    return {'count': len(values), 'min_ns': values[0], 'median_ns': median(values),
            'p95_ns': values[(95 * len(values) + 99) // 100 - 1], 'max_ns': values[-1]}


def verify_online_pairs(pairs, diagnostics):
    """Check prospective decisions on both sides of every verified dispatch pair."""
    counts = {0: 0, 1: 0, 2: 0}
    for pair in pairs:
        if diagnostics is None:
            require(all(type(row.get('wake_candidate', 0)) is int and row.get('wake_candidate', 0) == 0
                        for row in pair.values()), 'unexpected prospective candidate while disabled')
            continue
        enqueue, running = pair['enqueue'], pair['running']
        decision = enqueue.get('wake_candidate')
        require(type(decision) is int and decision in counts and type(running.get('wake_candidate')) is int
                and running['wake_candidate'] == decision, 'invalid prospective candidate or changed before running')
        counts[decision] += 1
    if diagnostics is not None:
        for code, counter in ((1, 'tcp_candidates'), (2, 'exit_pipe_candidates')):
            require(type(diagnostics.get(counter)) is int and diagnostics[counter] == counts[code],
                    'prospective candidate total differs from enqueue pairs')
    return counts if diagnostics is not None else None


ONLINE_RULES = {1: 'model_tcp_readable_epoll', 2: 'post_tool_helper_pipe_exit'}


def publication_class(frames):
    """Replay the two strict loader signatures on the retained kernel symbols."""
    epoll = readable = pipe = False
    for frame in frames:
        if frame is None:
            if epoll:
                break
            continue
        name = frame.split('.', 1)[0]
        if name in INTERRUPT_ROOTS or name.startswith(('asm_sysvec_', 'asm_common_interrupt', 'asm_exc_')):
            break
        if readable and name in ('tcp_data_ready', 'tcp_data_queue'):
            return 1
        if pipe and name == 'do_exit':
            return 2
        if epoll and name == 'sock_def_readable':
            readable = True
        if epoll and name == 'pipe_release':
            pipe = True
        if name == 'ep_poll_callback':
            epoll = True
    return 0


def online_report(pairs, stacks, windows, roles, diagnostics, seen, publications, source_classes=None):
    """Compare actual pre-enqueue decisions with symbolized stacks and independent hooks."""
    counts = verify_online_pairs(pairs, diagnostics)
    records = []
    for pair in pairs:
        enq, run = pair['enqueue'], pair['running']
        window = windows[enq['window_id']]
        role = roles.classify(enq)
        names = stacks.get(enq['wake_stack_id'], {}).get('frames', [])
        path = classify_stack(names)
        expected = 0
        tcp = path == 'tcp_readable_epoll'
        exit_pipe = path == 'exit_fd_release' and ordered_frames(
            causal_frames(names), {'ep_poll_callback'}, {'pipe_release'}, EXIT)
        if source_classes is not None:
            exact_class = source_classes.get(enq['wake_stack_id'], 0)
            tcp, exit_pipe = exact_class == 1, exact_class == 2
        if window['phase'] == 'model' and tcp:
            expected = 1
        if (window['phase'] == 'continuation' and window['open']['event'] == 'PostToolUse'
                and role['role'] == 'opening_hook_helper' and exit_pipe):
            expected = 2
        sid, flag, done = enq['wake_stack_id'], enq['wake_candidate'], enq['wake_stack_done_ns']
        publication = publications.get(sid)
        if flag:
            require(publication is not None and publication['class_id'] == flag and
                    publication['update_begin_ns'] <= done, 'prospective decision precedes matching class publication')
        if publication is None:
            state = 'no_class_published'
        elif done < publication['update_begin_ns']:
            state = 'prior_id_awaiting_publication' if enq['seq'] in seen else 'cold_id'
        elif enq['waking_ns'] <= publication['update_end_ns']:
            state = 'overlapping_publication_interval'
        else:
            state = 'already_published'
        records.append({'window_id': enq['window_id'], 'seq': enq['seq'], 'stack_id': sid,
                        'phase': window['phase'], 'path': path, 'waker_role': role['role'],
                        'target_pid': enq['pid'], 'target_tid': enq['tid'], 'waker_pid': enq['waker_pid'],
                        'waker_start_ticks': enq['waker_start_ticks'], 'opening_hook_pid': window['open']['pid'],
                        'expected': expected, 'observed': flag, 'prior_id': enq['seq'] in seen,
                        'publication_state': state, 'class_publication': publication,
                        'inside_hook_markers': window['open']['write_ns'] <= enq['waking_ns'] < window['close']['entry_ns'],
                        'waking_ns': enq['waking_ns'], 'capture_done_ns': enq['wake_stack_done_ns'],
                        'enqueue_ns': enq['ts_ns'], 'running_ns': run['ts_ns']})
    rules = {}
    for candidate, name in ONLINE_RULES.items():
        rule = {}
        for scope in ('published_window', 'between_hook_markers'):
            scoped = [r for r in records if scope == 'published_window' or r['inside_hook_markers']]
            flagged = [r for r in scoped if r['observed'] == candidate]
            expected = [r for r in scoped if r['expected'] == candidate]
            false_positives = [r for r in flagged if r['expected'] != candidate]
            misses = [r for r in expected if r['observed'] != candidate]
            rule[scope] = {'flagged_pairs': len(flagged), 'offline_path_pairs': len(expected),
                           'matching_pairs': len(flagged) - len(false_positives), 'unexpected_flags': len(false_positives),
                           'missed_pairs': len(misses), 'misses_with_prior_id': sum(r['prior_id'] for r in misses),
                           'miss_publication_states': dict(Counter(r['publication_state'] for r in misses)),
                           'flag_publication_states': dict(Counter(r['publication_state'] for r in flagged)),
                           'flagged_windows': len({r['window_id'] for r in flagged}),
                           'offline_path_windows': len({r['window_id'] for r in expected}),
                           'boundary_outcomes': dict(Counter(windows[r['window_id']]['next']['event'] for r in flagged
                                                           if windows[r['window_id']]['next'])),
                           'window_boundary_outcomes': dict(Counter(windows[wid]['next']['event']
                               for wid in {r['window_id'] for r in flagged} if windows[wid]['next'])),
                           'wake_to_classification_done': distribution([r['capture_done_ns'] - r['waking_ns'] for r in flagged]),
                           'classification_done_to_enqueue': distribution([r['enqueue_ns'] - r['capture_done_ns'] for r in flagged])}
        rules[name] = rule
    mismatches = [r for r in records if r['observed'] != r['expected']]
    return {'loader': diagnostics, 'candidate_values': counts, 'rules': rules,
            'publication_update_elapsed': distribution([p['update_end_ns'] - p['update_begin_ns']
                                                       for p in publications.values()]),
            'unexpected_flags': sum(r['observed'] != 0 for r in mismatches),
            'mismatches': mismatches, 'first_flag_by_rule': {name: next((r for r in records
                if r['observed'] == code), None) for code, name in ONLINE_RULES.items()},
            'interpretation': 'Ground truth here is the symbolized kernel path and hook lifetime. An authenticated workflow boundary is the next observed operation. Application-level readiness is unobserved.'}


def index_windows(agents):
    windows = defaultdict(dict)
    for agent in agents:
        hooks = agent['hooks']
        for i, hook in enumerate(hooks):
            for bridge in hook['bridges']:
                window = windows[bridge['window_id']]
                if bridge['action'] == 'BEGIN':
                    window.update(phase=bridge['phase'], pid=bridge['target_pid'], open=hook,
                                  begin_commit_ns=bridge['committed_ns'])
                else:
                    window.update(close=hook, end_publish_ns=bridge['published_ns'])
                    # In a continuation, the closing hook often IS the next request.
                    window['next'] = next((h for h in hooks[i:] if h['event'] in ('PreModelRequest', 'Stop')
                                          or h['event'] == 'PreToolUse' and h['guard']['decision'] == 'allow'), None)
    return dict(windows)


def recorded_signal_sources(directory, *, queue_depths=False):
    """Return the recorded runtime inputs for comparison across policy trials."""
    sources = json.loads((directory / 'source-sha256.json').read_text())
    required = {'Makefile', 'build/scx_agent', 'src/agent_shared.h', 'src/controller.c',
                'src/controller.h', 'src/runtime_control.c', 'src/runtime_control.h',
                'src/scx_agent.c', 'src/scx_agent.bpf.c', 'scripts/restricted_config.py',
                'scripts/run_restricted_demo.py', 'scripts/run_real_demo.py',
                'scripts/restricted_hook.py', 'scripts/codex_hook_probe.py',
                'scripts/codex_exec_child.py', 'scripts/restricted_processes.py',
                'scripts/restricted_workloads.py', 'scripts/socket_inventory.py'}
    if queue_depths:
        required.add('src/queue_depths.h')
    require(isinstance(sources, dict) and required <= sources.keys() and
            all(isinstance(value, str) and SHA256.fullmatch(value) for value in sources.values()),
            'incomplete or invalid runtime source digests')
    return {name: sources[name] for name in sorted(sources) if name in required or name.startswith('src/')}


def verify_signal_source(directory, scheduler, agents):
    """Reconcile a typed policy trial's wake classifications against independent evidence."""
    from replay_wake_ids import known_stack_sequences
    from wake_publications import verify_publications
    from wake_roles import WakeRoleIndex

    attached = only(scheduler, 'attached')
    require(attached.get('real_policy') in ('off', 'single', 'process', 'refined') and
            attached.get('classify_wakes') is True, 'policy trial lacks prospective wake classification')
    queue_depths = attached.get('queue_depths', False)
    require(type(queue_depths) is bool, 'invalid queue-depth sampling flag')
    sources = recorded_signal_sources(directory, queue_depths=queue_depths)
    stacks, pairs, capture = verify_paths(scheduler)
    classifier = only(scheduler, 'wake_classifier_summary')
    publications = verify_publications(scheduler, pairs, stacks, classifier)
    classes = {sid: publication_class(row['frames']) for sid, row in stacks.items()}
    require(all(classes[sid] == p['class_id'] for sid, p in publications.items()),
            'published wake class disagrees with its kernel frames')
    unpublished = sum(bool(kind) and sid not in publications for sid, kind in classes.items())
    require(unpublished <= classifier['lookup_failures'] + classifier['update_failures'],
            'matching kernel stacks missing from publication accounting')
    online = online_report(pairs, stacks, index_windows(agents), WakeRoleIndex(agents), classifier,
                           known_stack_sequences(pairs), publications, source_classes=classes)
    require(online['unexpected_flags'] == 0, 'wake candidate disagrees with its kernel path or hook lifetime')
    return {'runtime_source_sha256': sources, 'capture': capture, 'classifier': classifier,
            'unpublished_matching_stacks': unpublished,
            'rules': {name: rule['published_window'] for name, rule in online['rules'].items()}}


def analyze(directory):
    from replay_wake_ids import known_stack_sequences
    from wake_roles import WakeRoleIndex
    from socket_inventory import summarize_inventory
    scheduler = read_jsonl(directory / 'scheduler.jsonl')
    agents = [{'tasks': read_jsonl(p / 'tasks.jsonl'), 'hooks': read_jsonl(p / 'hooks.jsonl'),
               'acceptance': json.loads((p / 'acceptance.json').read_text()),
               'fixture': json.loads((p / 'fixture.json').read_text())}
              for p in sorted((directory / 'agents').iterdir()) if p.is_dir()]
    verified = verify_records(scheduler, read_jsonl(directory / 'workers.jsonl'), agents,
                              json.loads((directory / 'run.json').read_text()),
                              json.loads((directory / 'result.json').read_text()))
    stacks, pairs, diagnostics = verify_paths(scheduler)
    previously_seen = known_stack_sequences(pairs)
    windows = index_windows(agents)
    roles = WakeRoleIndex(agents)
    samples = [r for a in agents for r in a['tasks'] if r['type'] == 'socket_inventory']
    inventory = summarize_inventory(samples, windows)
    categories = {i: classify_stack(row['frames']) for i, row in stacks.items()}
    by_phase, by_role, per_window = defaultdict(Counter), defaultdict(Counter), {}
    costs, decision_leads, service_delays, examples = [], [], [], {}
    candidates = ('tcp_readable_epoll_in_model', 'descendant_exit_in_tool', 'opening_hook_exit_in_continuation')
    for wid, window in windows.items():
        nxt = window['next']
        per_window[wid] = {'phase': window['phase'], 'target_pid': window['pid'],
            'open_event': window['open']['event'], 'close_event': window['close']['event'],
            'close_hook_entry_ns': window['close']['entry_ns'],
            'tool_name': window['open'].get('tool_name'), 'next_step': nxt['event'] if nxt else 'none_observed',
            'next_step_entry_ns': nxt['entry_ns'] if nxt else None, 'paths': Counter(),
            'pairs_between_hook_markers': 0, 'prior_id_pairs': 0, 'candidates': {}}
        if window['phase'] == 'tool':
            per_window[wid]['tool_item'] = roles.tool_item(wid, window['pid'])
    # The strict verifier checks the original order and target lifetime of every retained pair.
    for pair in sorted(pairs, key=lambda p: p['enqueue']['waking_ns']):
        enq, run = pair['enqueue'], pair['running']
        wid, sid = enq['window_id'], enq['wake_stack_id']
        window, observed = windows[wid], per_window[wid]
        phase = window['phase']
        role_info = roles.classify(enq)
        role = role_info['role']
        path = categories.get(sid, 'capture_error')
        prior_id = enq['seq'] in previously_seen
        observed['paths'][path] += 1
        observed['prior_id_pairs'] += int(prior_id)
        by_phase[phase][path] += 1
        by_role[(phase, path)][role] += 1
        service_delays.append(run['ts_ns'] - enq['ts_ns'])
        if enq['wake_stack_done_ns']:
            costs.append(enq['wake_stack_done_ns'] - enq['waking_ns'])
            decision_leads.append(enq['ts_ns'] - enq['wake_stack_done_ns'])
        # A closing hook's own setup and an earlier phase's hook code can generate wakes.
        # The helper's write marker is the last recorded point inside the opening hook.
        inside = window['open']['write_ns'] <= enq['waking_ns'] < window['close']['entry_ns']
        observed['pairs_between_hook_markers'] += int(inside)
        selected = None
        if inside and phase == 'model' and path == 'tcp_readable_epoll':
            selected = candidates[0]
        elif inside and phase == 'tool' and path in EXIT_PATHS and role in CHILD_ROLES:
            selected = candidates[1]
        elif inside and phase == 'continuation' and path in EXIT_PATHS and role == 'opening_hook_helper':
            selected = candidates[2]
        if selected:
            counts = observed['candidates'].setdefault(selected, {'pairs': 0, 'tids': set(), 'prior_id_pairs': 0,
                'first_candidate_id_seen_earlier': prior_id,
                'first_seq': enq['seq'], 'first_waking_ns': enq['waking_ns']})
            counts['pairs'] += 1
            counts['prior_id_pairs'] += int(prior_id)
            counts['tids'].add(enq['tid'])
            counts['last_seq'], counts['last_waking_ns'] = enq['seq'], enq['waking_ns']
            if selected == 'descendant_exit_in_tool':
                item = observed['tool_item']
                if item is None:
                    when = 'landmarks_unavailable'
                elif enq['waking_ns'] < item['item_started_received_ns']:
                    when = 'before_item_started_receipt'
                elif enq['waking_ns'] <= item['item_completed_received_ns']:
                    when = 'between_start_and_completion_receipt'
                else:
                    when = 'after_completion_receipt'
                counts.setdefault('relative_to_cli_item', Counter())[when] += 1
        key = selected or f'{phase}/{path}'
        if key not in examples:
            examples[key] = {'phase': phase, 'path': path, 'window_id': wid, 'seq': enq['seq'], 'stack_id': sid,
                'target_pid': enq['pid'], 'target_tid': enq['tid'], 'waker_pid': enq['waker_pid'],
                'waker_tid': enq['waker_tid'], 'waker_role': role_info, 'opening_hook_pid': window['open']['pid'],
                'window_commit_ns': window['begin_commit_ns'], 'waking_ns': enq['waking_ns'],
                'capture_done_ns': enq['wake_stack_done_ns'], 'enqueue_ns': enq['ts_ns'], 'running_ns': run['ts_ns'],
                'stack_id_seen_in_prior_enqueue': prior_id,
                'opening_hook_write_ns': window['open']['write_ns'], 'tool_item': observed.get('tool_item'),
                'close_hook_entry_ns': window['close']['entry_ns'], 'next_step': observed['next_step'],
                'next_step_entry_ns': observed['next_step_entry_ns'], 'frames_leaf_to_root': stacks.get(sid, {}).get('frames', [])}
    for w in per_window.values():
        for matched in w['candidates'].values():
            matched['tids'] = sorted(matched['tids'])
    selection = {}
    for name, phase in zip(candidates, ('model','tool','continuation')):
        counted = [w for w in per_window.values() if w['phase'] == phase]
        hits = [w for w in counted if name in w['candidates']]
        selection[name] = {'phase_windows': len(counted), 'windows_with_candidate': len(hits),
                           'all_phase_pairs': sum(sum(w['paths'].values()) for w in counted),
                           'pairs_between_hook_markers': sum(w['pairs_between_hook_markers'] for w in counted),
                           'candidate_pairs': sum(w['candidates'][name]['pairs'] for w in hits),
                           'candidate_pairs_with_prior_id': sum(w['candidates'][name]['prior_id_pairs'] for w in hits),
                           'window_first_candidates_with_prior_id': sum(w['candidates'][name]['first_candidate_id_seen_earlier'] for w in hits),
                           'next_steps_all_windows': dict(Counter(w['next_step'] for w in counted)),
                           'next_steps_with_candidate': dict(Counter(w['next_step'] for w in hits))}
        for position in ('first', 'last'):
            marker = position + '_waking_ns'
            selection[name][position + '_wake_to_closing_hook_entry'] = distribution(
                [w['close_hook_entry_ns'] - w['candidates'][name][marker] for w in hits])
        if name == 'descendant_exit_in_tool':
            relative = Counter()
            for w in hits:
                relative.update(w['candidates'][name]['relative_to_cli_item'])
            selection[name]['relative_to_cli_item'] = relative
            selection[name]['phase_windows_with_tool_item'] = sum(w['tool_item'] is not None for w in counted)
            for position in ('first', 'last'):
                marker = position + '_waking_ns'
                selection[name][position + '_wake_to_cli_completion_receipt'] = distribution(
                    [w['tool_item']['item_completed_received_ns'] - w['candidates'][name][marker]
                     for w in hits if w['tool_item'] is not None])
    result = {'ok': True, 'verified_pairs': verified['wake_running_pairs'], 'registered_agents': verified['agent_count'],
            'scheduler_stats': verified['stats'], 'real_boosts_applied': verified['real_boosts_applied'],
            'path_capture': diagnostics, 'wake_to_capture_done': distribution(costs),
            'capture_done_to_enqueue': distribution(decision_leads), 'enqueue_to_running': distribution(service_delays),
            'category_pairs_by_phase': dict(by_phase), 'selection': selection,
            'candidate_scope': 'Waking from opening hook write to closing hook entry; next hook is an observed workflow endpoint. Semantic handler identity is unobserved.',
            'prior_id_scope': 'Same attachment only. A prior enqueue with this stack ID occurred before the current wake. This optimistic retrospective count excludes classification and map-update delays.',
            'path_role_counts': [{'phase': phase, 'path': path, 'counts': counts} for (phase, path), counts in sorted(by_role.items())],
            'windows': per_window, 'examples': examples, 'socket_inventory': inventory}
    classify_wakes = only(scheduler, 'attached').get('classify_wakes', False)
    require(type(classify_wakes) is bool, 'invalid prospective classifier mode')
    if classify_wakes:
        online = only(scheduler, 'wake_classifier_summary')
        from wake_publications import verify_publications
        publications = verify_publications(scheduler, pairs, stacks, online)
        result['online_classification'] = online_report(pairs, stacks, windows, roles, online, previously_seen, publications)
    else:
        require(not any(r['type'] in ('wake_class_publication', 'wake_classifier_summary') for r in scheduler),
                'unexpected class publication or summary while disabled')
        verify_online_pairs(pairs, None)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    args = parser.parse_args()
    try:
        result = analyze(args.directory)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        result = {'ok': False, 'error': str(exc) if isinstance(exc, EvidenceError) else type(exc).__name__}
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
