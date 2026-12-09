"""Freeze the Follow-up 09 experiment and gate high-load comparisons on complete concurrent replays."""
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import re

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
REPO = SCRIPTS.parent
EVIDENCE = REPO / 'docs/evidence'
REVISED_SHA256 = '13f02a52b302ba734857e9ded69467cec831062c886a1987a6f9e6d215814345'
HEAVY_SHA256 = 'f7e4f43a8827a79cbc4dc81a7043b1033fcc879e132d16d77620cf9de48a790a'
MAX_ATTEMPTS = 2
MAX_PROTOCOLS = 3
TERMINAL = ('completed', 'completed_with_failures', 'completed_diagnostics_only')


def load_sources(revised_path=EVIDENCE / 'followup08-reliability/snapshot.json',
                 heavy_path=EVIDENCE / 'followup08-heavy/snapshot.json'):
    sources = []
    for path, stamp in ((revised_path, REVISED_SHA256), (heavy_path, HEAVY_SHA256)):
        raw = Path(path).read_bytes()
        if sha256(raw).hexdigest() != stamp:
            raise ValueError('published input snapshot differs')
        sources.append(json.loads(raw))
    return tuple(sources)


def protocol_digest():
    """Bind native execution, verification and diagnostic instrumentation across the campaign."""
    digest = sha256()
    for path in sorted(SCRIPTS.rglob('*')):
        if (not path.is_file() or path.suffix not in ('.py', '.c', '.h', '.sh')
                or path.name.startswith(('report_', 'plot_', 'diagnose_', 'analyze_'))):
            continue
        digest.update(path.relative_to(REPO).as_posix().encode() + b'\0' + sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def new_campaign(revised, heavy, protocol_sha256):
    if (not re.fullmatch('[0-9a-f]{64}', protocol_sha256) or revised['host'] != heavy['host']
            or revised['design']['pool'] != heavy['design']['pool']
            or revised['design']['compositions'] != heavy['design']['compositions']):
        raise ValueError('incompatible Follow-up 08 sources or protocol digest')
    references = {}
    for row in revised['trials']:
        for agent in row['agents']:
            if agent['ok']:
                key = agent['instance_id']
                fields = ('recording_sha256', 'patch_sha256', 'model_requests', 'tool_calls', 'prior_official_run_ids')
                ref = {k: agent[k] for k in fields}
                if key in references and references[key] != ref:
                    raise ValueError('inconsistent historical trajectory reference')
                references[key] = ref
    order = [dict(r, trial_id=r['trial_id'].replace('heavy-', 'f09-', 1), stage='trials')
             for r in heavy['design']['order']]
    if len(order) != 27 or len(references) != 10:
        raise ValueError('incomplete frozen design')
    design = {**deepcopy(heavy['design']), 'order': order, 'references': references}
    freeze = {'low': deepcopy(revised['freeze']['low']), 'moderate': deepcopy(revised['freeze']['high']),
              'high': deepcopy(heavy['freeze']['high'])}
    return {'schema': 1, 'host': deepcopy(heavy['host']), 'design': design, 'freeze': freeze,
            'source_sha256': HEAVY_SHA256, 'revised_sha256': REVISED_SHA256, 'protocol_sha256': protocol_sha256,
            'state': 'planned', 'active': None, 'gate_ok': None, 'validation': [], 'trials': [],
            'diagnostics': [], 'prior_attempts': []}


def gate_order():
    return [dict(stage='validation', trial_id=f'f09-qual-{comp}-{policy}', composition=comp,
                 contention='high', policy=policy, repetition=1, order=i)
            for i, (comp, policy) in enumerate((('mixed', 'B1'), ('tool_only', 'B1'), ('transition_only', 'B1'),
                                                 ('mixed', 'B2'), ('mixed', 'B3')), 1)]


def diag_order(passed):
    """A balanced within-setting policy order, using moderate as the fallback for a failed high gate."""
    levels = ('high', 'moderate') if passed else ('moderate',)
    rows = []
    for repetition, policies in enumerate((('B1', 'B2', 'B3'), ('B2', 'B3', 'B1'), ('B3', 'B1', 'B2')), 1):
        for level in levels:
            for policy in policies:
                rows.append(dict(stage='diagnostics', trial_id=f'f09-diag-r{repetition}-mixed-{level}-{policy}',
                                 composition='mixed', contention=level, policy=policy, repetition=repetition,
                                 order=len(rows) + 1))
    return rows


def assignment(state, desc, attempt):
    setting = state['freeze'][desc['contention']]
    name = desc['trial_id'].replace('_', '-')
    stamp = state['protocol_sha256']
    return {**desc, 'attempt': attempt, 'session_id': f'v2-{name}-{stamp[:12]}-a{attempt}',
            'protocol_sha256': stamp, 'assigned_ids': list(state['design']['compositions'][desc['composition']]),
            'workload_cpus': list(setting['workload_cpus']), 'workers': setting['workers'],
            'worker_profile': setting.get('worker_profile'), 'setting': setting['name']}


def pilot_assignment(state, attempt):
    desc = dict(stage='pilot', trial_id='f09-pilot-mixed-B1', composition='mixed',
                contention='high', policy='B1', repetition=1, order=0)
    row = assignment(state, desc, attempt)
    ids = ['matplotlib__matplotlib-23987', 'pytest-dev__pytest-5692']
    if not set(ids) <= set(row['assigned_ids']):
        raise ValueError('pilot trajectory outside frozen mixed roster')
    return dict(row, assigned_ids=ids)


def run_pilot(state, save, dispatch):
    """Checkpoint the two-workload test before any qualification or timing measurement."""
    history = state.setdefault('pilot_attempts', [])
    if history and history[-1].get('qualified') is True:
        return True
    if history and 'ok' not in history[-1]:
        history[-1].update(ok=False, qualified=False, reason='interrupted', infrastructure_error=True)
        save(state)
    while (not history or history[-1].get('infrastructure_error')) and len(history) < MAX_ATTEMPTS:
        intent = pilot_assignment(state, len(history) + 1)
        history.append(intent)
        state['state'] = 'piloting'
        save(state)
        result = dispatch(intent, intent['assigned_ids'], state['freeze']['high'])
        if any(k in result and result[k] != v for k, v in intent.items()) or type(result.get('ok')) is not bool:
            raise ValueError('pilot assignment changed')
        row = {**result, **intent}
        row['qualified'] = full_validation(state, row)
        history[-1] = row
        save(state)
        if row['qualified']:
            return True
    state['state'] = 'pilot_failed'
    save(state)
    return False


def full_validation(state, row, *, expected_loader=None):
    """Require overlapping verified native clients, the frozen placement and the actual kernel policy."""
    agents = row.get('agents', [])
    ids, cpus, policy = row['assigned_ids'], row['workload_cpus'], row['policy']
    arm, observer = row.get('policy_evidence', {}), row.get('observer', {})
    kernel_class = 0 if policy == 'B1' else 7
    if (row.get('ok') is not True or row.get('infrastructure_error') or row.get('reliability_v2') is not True
            or len(ids) != (2 if row.get('stage') == 'pilot' else 5) or [a.get('instance_id') for a in agents] != ids
            or row.get('cleanup') != dict.fromkeys(ids, True) or arm.get('policy') != policy
            or arm.get('cleanup_ok') is not True or arm.get('design_hooks_enabled') is not (policy != 'B1')
            or arm.get('before', {}).get('state') != 'disabled' or arm.get('after', {}).get('state') != 'disabled'
            or observer.get('policy') != policy or observer.get('ok') is not True or observer.get('observer_errors') != []
            or any(observer.get(k, {}).get('ok') is not True for k in ('scheduler', 'monitor_enrollment', 'enrollment'))):
        return False
    if policy == 'B1':
        if not arm['before'] == arm.get('active') == arm['after'] or arm['before'].get('enable_seq') is None:
            return False
    elif (arm.get('active', {}).get('state') != 'enabled' or arm.get('attached', {}).get('real_policy') !=
          {'B2': 'off', 'B3': 'refined'}[policy] or arm.get('policy_accounting', {}).get('complete') is not True
          or (arm.get('loader_sha256') != expected_loader if expected_loader is not None
              else arm.get('source_commit') != state['design']['scheduler_revision'])):
        return False
    for agent in agents:
        relay = agent.get('relay', {})
        ref = state['design']['references'][agent['instance_id']]
        if (any(agent.get(k) != v for k, v in ref.items()) or agent.get('affinity') != cpus
                or agent.get('policy') != kernel_class or agent.get('returncode') != 0 or agent.get('grade') != 'accepted'
                or any(agent.get(k) is not True for k in ('ok', 'replay_ok', 'grade_ok', 'matching_patch'))
                or agent.get('replay_outbound_requests') != 0 or relay.get('outbound_post_attempts') != 0
                or relay.get('journal_status') != 'complete' or relay.get('divergence_count') != 0
                or relay.get('exchange_count') != ref['model_requests'] or type(agent.get('started_ns')) is not int
                or type(agent.get('finished_ns')) is not int or not 0 < agent['started_ns'] < agent['finished_ns']):
            return False
        if state.get('fixed_trajectory') and (
                row.get('fixed_trajectory') is not True or agent.get('fixed_trajectory') is not True
                or agent.get('matching_tool_calls') != ref['tool_calls']
                or agent.get('matching_action_statuses') != ref['tool_calls']
                or agent.get('matching_exit_codes') != agent.get('matching_shell_actions')
                or agent.get('matching_shell_actions', -1) + agent.get('matching_patch_actions', -1) != ref['tool_calls']
                or any(type(agent.get(k)) is not int or agent[k] < 0
                       for k in ('fixed_record_tool_cpu_ns', 'fixed_replay_tool_cpu_ns'))):
            return False
    if max(a['started_ns'] for a in agents) >= min(a['finished_ns'] for a in agents):
        return False
    workers = row.get('background', [])
    return len(workers) == row['workers'] and all(
        w.get('policy') == kernel_class and w.get('affinity') == cpus and w.get('enrollment', {}).get('ok') is True
        and w.get('stopped_by_driver') is True and w.get('iterations', 0) > 0 and w.get('cpu_ns', 0) > 0
        and (row['contention'] != 'high' or w.get('load_mode') == 'continuous') for w in workers)


def gate_passed(state):
    passed = {row['trial_id'] for row in state['validation'] if full_validation(state, row)}
    return passed == {r['trial_id'] for r in gate_order()}


def next_gate(state):
    for round_number in range(1, MAX_ATTEMPTS + 1):
        for desc in gate_order():
            rows = [row for row in state['validation'] if row['trial_id'] == desc['trial_id']]
            interruptions = sum(r['trial_id'] == desc['trial_id'] for r in state['prior_attempts'])
            if len(rows) + interruptions < round_number and not any(full_validation(state, row) for row in rows):
                return desc
    return None


def can_revise(state):
    return not state['trials'] and state['gate_ok'] is not True and state['active'] is None and (
        state['gate_ok'] is False or state['state'] in ('stopped', 'infrastructure_blocked'))


def validate_snapshot(state, revised, heavy, protocol_sha256):
    original = new_campaign(revised, heavy, protocol_sha256)
    for key in ('schema', 'host', 'design', 'freeze', 'source_sha256', 'revised_sha256', 'protocol_sha256'):
        if state[key] != original[key]:
            raise ValueError(f'frozen Follow-up 09 campaign differs at {key}')
    if state.get('fixed_trajectory'):
        pilots = state.get('pilot_attempts', [])
        if len(pilots) > MAX_ATTEMPTS:
            raise ValueError('too many pilot attempts')
        for i, row in enumerate(pilots, 1):
            if (any(row.get(k) != v for k, v in pilot_assignment(state, i).items())
                    or i < len(pilots) and not row.get('infrastructure_error')
                    or 'ok' in row and row.get('qualified') is not full_validation(state, row)):
                raise ValueError('invalid fixed trajectory pilot receipt')
        if (state['validation'] or state['trials'] or state['diagnostics'] or state['active'] or state['gate_ok'] is not None
            ) and not (pilots and pilots[-1].get('qualified') is True):
            raise ValueError('five-agent experiment started without the high-contention pilot')
    stages = ('validation', 'trials', 'diagnostics')
    schedules = dict(validation=gate_order(), trials=state['design']['order'], diagnostics=diag_order(state['gate_ok'] is True))
    descriptors = {desc['trial_id']: desc for batch in schedules.values() for desc in batch}
    history = [*state['prior_attempts'], *(r for stage in stages for r in state[stage])]
    if state['active']:
        history.append(state['active'])
    counts = Counter()
    for row in sorted(history, key=lambda r: (r['trial_id'], r['attempt'])):
        key = row['trial_id']
        counts[key] += 1
        if key not in descriptors or counts[key] > MAX_ATTEMPTS:
            raise ValueError('unknown or exhausted Follow-up 09 assignment')
        expected = assignment(state, descriptors[key], counts[key])
        if any(k not in row or row[k] != v for k, v in expected.items()):
            raise ValueError('attempt identity or placement differs')
    for row in state['prior_attempts']:
        if row.get('ok') is not False or not (row.get('infrastructure_error') or row.get('reason') == 'interrupted'):
            raise ValueError('unjustified Follow-up 09 retry')
    for stage in stages:
        for row in state[stage]:
            if (row.get('stage') != stage or row.get('infrastructure_error') or type(row.get('ok')) is not bool
                    or row.get('reliability_v2') is not True or row.get('followup09') is not True):
                raise ValueError('missing native Follow-up 09 receipt or wrong stage')
            if row['ok'] and not full_validation(state, row):
                raise ValueError('incomplete successful native trial')
        if stage != 'validation' and [r['trial_id'] for r in state[stage]] != [
                r['trial_id'] for r in schedules[stage][:len(state[stage])]]:
            raise ValueError('measured cells differ from assigned order')
    if any(r.get('qualified') is not full_validation(state, r) for r in state['validation']):
        raise ValueError('gate summary differs from native validation')
    for desc in schedules['validation']:
        rows = [r for r in state['validation'] if r['trial_id'] == desc['trial_id']]
        if any(r['qualified'] for r in rows[:-1]):
            raise ValueError('qualified composition ran an unnecessary extra gate')
    gate = state['gate_ok']
    if gate is not None and (type(gate) is not bool or gate is not gate_passed(state) or next_gate(state) is not None):
        raise ValueError('incorrect gate decision')
    if state['trials'] and gate is not True or state['diagnostics'] and gate is None:
        raise ValueError('comparison or diagnostic launched before qualification decision')
    if gate is True and state['diagnostics'] and len(state['trials']) != len(schedules['trials']):
        raise ValueError('diagnostics interleaved with comparative timing')
    if state['active']:
        pending, stage = state['active'], state['active']['stage']
        if stage == 'validation':
            wanted = next_gate(state)
        else:
            if gate is None or stage == 'trials' and gate is not True:
                raise ValueError('active comparison without positive gate')
            completed = len(state[stage])
            wanted = schedules[stage][completed] if completed < len(schedules[stage]) else None
        if not wanted or pending['trial_id'] != wanted['trial_id']:
            raise ValueError('active receipt is not the next scheduled attempt')
    if state['state'] in TERMINAL:
        want = ('completed_diagnostics_only' if gate is False else
                'completed' if all(r['ok'] for r in state['trials']) else 'completed_with_failures')
        if (state['state'] != want or state['active'] or gate is None or len(state['diagnostics']) != len(schedules['diagnostics'])
                or gate and len(state['trials']) != len(schedules['trials'])):
            raise ValueError('premature terminal state')


def execute(state, save, dispatch, *, qualify_only=False):
    if state['state'] in TERMINAL:
        return
    if state['active']:
        state['prior_attempts'].append(dict(state['active'], ok=False, reason='interrupted'))
        state['active'] = None
        save(state)

    def run(desc):
        stage = desc['stage']
        attempt = 1 + sum(row['trial_id'] == desc['trial_id'] for row in [*state['prior_attempts'], *state[stage]])
        if attempt > MAX_ATTEMPTS:
            state['state'] = 'infrastructure_blocked'
            save(state)
            return False
        intent = assignment(state, desc, attempt)
        state['active'] = intent
        save(state)
        try:
            result = dispatch(intent, intent['assigned_ids'], state['freeze'][desc['contention']])
        except Exception as exc:
            # The synchronous dispatcher has unwound. Keep the exact attempted assignment
            # and only its exception class in public state. The host records its traceback privately.
            state['prior_attempts'].append(dict(intent, ok=False, infrastructure_error=True,
                                                reason='dispatch_failed', error_type=type(exc).__name__))
            state['active'] = None
            state['state'] = 'stopped'
            save(state)
            raise
        if (result.get('reliability_v2') is not True or result.get('followup09') is not True
                or type(result.get('ok')) is not bool or any(k in result and result[k] != v for k, v in intent.items())
                or result.get('ok') and result.get('infrastructure_error')):
            raise ValueError('native Follow-up 09 assignment or protocol changed')
        row = dict(result, **intent)
        if row.get('infrastructure_error'):
            state['prior_attempts'].append(row)
        else:
            if stage == 'validation':
                row['qualified'] = full_validation(state, row)
            if row['ok'] and not full_validation(state, row):
                raise ValueError('successful native receipt lacks full concurrent verification')
            state[stage].append(row)
        state['active'] = None
        save(state)
        return True

    if state['gate_ok'] is None:
        state['state'] = 'qualifying'
        while (desc := next_gate(state)) is not None:
            if not run(desc):
                return
        state['gate_ok'] = gate_passed(state)
        state['state'] = 'gate_passed' if state['gate_ok'] else 'gate_failed'
        save(state)
    if qualify_only:
        return
    stages = []
    if state['gate_ok']:
        stages.append(('trials', state['design']['order']))
    stages.append(('diagnostics', diag_order(state['gate_ok'])))
    for stage, schedule in stages:
        state['state'] = 'measuring' if stage == 'trials' else 'diagnosing'
        while len(state[stage]) < len(schedule):
            if not run(schedule[len(state[stage])]):
                return
    state['state'] = ('completed_diagnostics_only' if not state['gate_ok'] else
                      'completed' if all(row['ok'] for row in state['trials']) else 'completed_with_failures')
    save(state)
