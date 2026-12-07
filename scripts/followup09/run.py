#!/usr/bin/python3
"""Run the bounded, checkpointed Follow-up 09 offline evaluation on its prepared host."""
import argparse
from contextlib import ExitStack
import fcntl
import json
import os
from pathlib import Path
import pwd
import re
import signal
import sys
import time
import traceback
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
sys.path[:0] = [str(HERE), str(SCRIPTS)]

from followup09 import campaign
from benchmark_e2e_native import EvaluationRunner, run_trial
from benchmark_e2e_witness import freeze_witnesses
from benchmark_grader import candidate_inventory
from benchmark_protocol import NATIVE_PROFILE, STABLE_HOME_PROFILE, STABLE_NATIVE_HOME_LAYOUT
from run_benchmark_cohort import CODEX, SPOOL, directory, read, write
from run_benchmark_e2e import CODEX_SHA256, OUTPUT as PREVIOUS, digest, initial, topology

OUTPUT = Path('/var/lib/cse506-followup09')
SESSION = re.compile(r'v2-f09-[a-zA-Z0-9-]{1,84}')


def handoff_account(uid):
    if os.getuid() != 0 or os.geteuid() != 0 or not sys.flags.isolated:
        raise ValueError('run requires isolated Python under the administrator handoff')
    handoff = {os.environ[k] for k in ('PKEXEC_UID', 'SUDO_UID') if k in os.environ}
    if type(uid) is not int or uid < 1000 or handoff != {str(uid)}:
        raise ValueError('workload uid must match the authenticated invoking account')
    account = pwd.getpwuid(uid)
    if account.pw_name == 'nobody':
        raise ValueError('workload and relay credentials must be distinct')
    return account


def save_screened(path, value):
    write(path, value)
    path.chmod(0o444)


def smoke_receipt(output, private, uid, cpu, stamp):
    """Reuse the preflight only for the exact protocol that produced it."""
    from followup09.wake_smoke import smoke

    target = output / ('wake-smoke-' + stamp + '.json')
    if not target.exists():
        try:
            result = smoke(private, uid, cpu)
        except Exception as exc:
            result = log_failure(private, 'wake-smoke', exc)
        save_screened(target, {**result, 'protocol_sha256': stamp})
    save_screened(output / 'wake-smoke.json', read(target))


def export_events(directory_path, session, value):
    """Publish the complete gzip receipt atomically and return its exact file digest."""
    if not SESSION.fullmatch(session):
        raise ValueError('invalid screened trial session')
    from followup09.archive import write_artifact

    target = directory_path / (session + '.json.gz')
    return {'ok': True, 'file': target.name, 'sha256': write_artifact(target, value, compressed=True)}


def collect_events(intent, result, job_paths, private_session, events):
    from followup09.archive import extract_trial

    session = intent['session_id']
    row = {**result, **intent}
    data = extract_trial(row, private_session, contention=intent['contention'], origin='followup09', source=None)
    for key in ('stage', 'session_id', 'trial_id', 'policy', 'composition', 'contention', 'protocol_sha256'):
        if key in data and data[key] != intent[key]:
            raise ValueError('screened event receipt contradicts its trial assignment')
        data[key] = intent[key]
    if any(a.get('ok') is False for a in result.get('agents', [])):
        try:
            from followup09.failure_receipt import failure_receipt
            data['failure_receipt'] = failure_receipt(row)
        except Exception as exc:
            data['failure_receipt'] = log_failure(private_session, 'failure-evidence', exc)
    if intent['stage'] == 'diagnostics':
        from followup09.wake_trace import export_wakes
        hooks = {instance: job_paths[instance].work / ('e2e-' + session + '-client') / 'hooks.jsonl'
                 for instance in intent['assigned_ids']}
        try:
            data['wake_trace'] = export_wakes(private_session, hooks, result.get('agents', []))
        except Exception as exc:
            data['wake_trace'] = log_failure(private_session, 'wake-export', exc)
    return export_events(events, session, data)


def log_failure(private, kind, exc):
    """Keep exception details private and publish only the trusted source filename and line."""
    screened = {'ok': False, 'error_type': type(exc).__name__}
    for frame in traceback.extract_tb(exc.__traceback__):
        source = Path(frame.filename)
        if source.parent in (SCRIPTS, HERE) and re.fullmatch(r'[a-zA-Z0-9_]+\.py', source.name):
            screened['site'] = {'module': source.name, 'line': frame.lineno}
    with (private / f'{kind}-{time.time_ns()}.log').open('x') as log:
        traceback.print_exc(file=log)
    return screened


def prepare_native(account, revised, host, private, events, stamp):
    inventory = candidate_inventory(40)['candidates']
    args = SimpleNamespace(profile=NATIVE_PROFILE, protocol=STABLE_HOME_PROFILE,
                           native_home_layout=STABLE_NATIVE_HOME_LAYOUT, prepare_state=None,
                           inventory=inventory, max_requests=64, timeout=360,
                           commits={row['instance_id']: row['base_commit'] for row in inventory})
    runner = EvaluationRunner(args, account, SPOOL)
    paths = {}
    for instance in sorted({i for roster in revised['design']['compositions'].values() for i in roster}):
        job = runner.prepare(instance)
        if (not (job.state / 'base.git').is_dir() or not (job.state / 'dataset.json').is_file()
                or not (job.state / 'prompt.txt').is_file() or not job.tape.is_file()):
            raise ValueError('missing local benchmark state for offline evaluation')
        paths[instance] = job
    original = PREVIOUS / 'private'
    frozen = original / 'shared-two-patch-witnesses'
    shared = revised['shared_core']
    if not frozen.is_dir():
        raise ValueError('frozen qualification witness directory is missing')
    qualifications = []
    for row in shared['qualification']:
        name = re.sub(r'[^A-Za-z0-9-]', '-', row['trial_id']) + f'-a{row["attempt"]}'
        qualifications.append((original / name, row))
    if freeze_witnesses(runner, qualifications, frozen) != shared['patch_witnesses']:
        raise ValueError('original qualification witnesses changed')

    def dispatch(intent, ids, setting):
        session = intent['session_id']
        if (not SESSION.fullmatch(session) or campaign.protocol_digest() != stamp
                or intent['protocol_sha256'] != stamp):
            raise ValueError('runtime or assigned session changed before measurement')
        destination = private / session
        result = run_trial(runner, ids, trial_id=session, policy=intent['policy'],
                           workload_cpus=setting['workload_cpus'], service_cpus=host['service_cpus'],
                           workers=setting['workers'], worker_profile=setting.get('worker_profile'),
                           directory=destination, qualified_patch_directory=frozen, reliability_v2=True,
                           followup09=True, followup09_diagnostics=intent['stage'] == 'diagnostics')
        if campaign.protocol_digest() != stamp:
            raise ValueError('runtime changed during measurement')
        try:
            result['event_export'] = collect_events(intent, result, paths, destination, events)
        except Exception as exc:
            result['event_export'] = log_failure(private, 'event-export', exc)
        return result

    return dispatch


def load_state(target, archives, revised, heavy, stamp):
    if not target.exists():
        return campaign.new_campaign(revised, heavy, stamp)
    state = read(target)
    previous_stamp = state['protocol_sha256']
    campaign.validate_snapshot(state, revised, heavy, previous_stamp)
    if previous_stamp == stamp:
        return state
    if not campaign.can_revise(state) or not re.fullmatch(r'[a-f0-9]{64}', previous_stamp):
        raise ValueError('cannot change the frozen runtime for this campaign')
    past = archives / (previous_stamp + '.json')
    if (archives / (stamp + '.json')).exists():
        raise ValueError('cannot reopen a superseded protocol')
    if past.exists():
        if read(past) != state:
            raise ValueError('superseded protocol checkpoint differs')
    else:
        if len(list(archives.glob('*.json'))) >= campaign.MAX_PROTOCOLS - 1:
            raise ValueError('protocol revision budget exhausted')
        save_screened(past, state)
    smoke_file = target.parent / 'wake-smoke.json'
    old_smoke = target.parent / ('wake-smoke-' + previous_stamp + '.json')
    if smoke_file.exists() and not old_smoke.exists():
        prior_smoke = read(smoke_file)
        if prior_smoke.get('protocol_sha256', previous_stamp) == previous_stamp:
            save_screened(old_smoke, {**prior_smoke, 'protocol_sha256': previous_stamp})
    return campaign.new_campaign(revised, heavy, stamp)


def run(uid, *, qualify_only=False):
    account = handoff_account(uid)
    os.umask(0o077)
    host = topology()
    output = directory(OUTPUT, 0, 0, 0o711)
    private = directory(output / 'private', 0, 0, 0o700)
    events = directory(output / 'events', 0, 0, 0o755)
    archives = directory(output / 'previous-epochs', 0, 0, 0o755)
    target = output / 'status.json'
    with ExitStack() as resources:
        for lock_path in (PREVIOUS / 'private/campaign.lock', SPOOL / 'batch.lock'):
            lock = resources.enter_context(lock_path.open('a'))
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

        revised, heavy = campaign.load_sources(PREVIOUS / 'reliability-v2/status.json', PREVIOUS / 'heavy/status.json')
        if host != revised['host'] or initial(host)['design']['pool'] != revised['design']['pool']:
            raise ValueError('current host placement or frozen recordings differ')
        stamp = campaign.protocol_digest()
        state = load_state(target, archives, revised, heavy, stamp)

        def save(snapshot):
            save_screened(target, snapshot)
            print(json.dumps({'state': snapshot['state'], 'active': (snapshot['active'] or {}).get('session_id'),
                              **{key: len(snapshot[key]) for key in ('validation', 'trials', 'diagnostics')}}), flush=True)

        if not target.exists() or read(target)['protocol_sha256'] != stamp:
            save(state)
        if state['state'] in campaign.TERMINAL:
            return 0
        if Path('/sys/kernel/sched_ext/state').read_text().strip() != 'disabled' or digest(CODEX) != CODEX_SHA256:
            raise ValueError('baseline scheduler or pinned Codex preflight failed')
        os.sched_setaffinity(0, host['service_cpus'])
        try:
            from followup09.archive import export_archives
            export_archives()
        except Exception as exc:
            save_screened(output / 'archive-error.json', log_failure(private, 'archive-export', exc))
        try:
            from followup09.witness import source_inventory
            save_screened(output / 'witness-inventory.json', source_inventory())
        except Exception as exc:
            save_screened(output / 'witness-inventory-error.json', log_failure(private, 'witness-inventory', exc))
        if not qualify_only:
            smoke_receipt(output, private, account.pw_uid, host['service_cpus'][0], stamp)
        try:
            dispatch = prepare_native(account, revised, host, private, events, stamp)
            campaign.execute(state, save, dispatch, qualify_only=qualify_only)
            campaign.validate_snapshot(state, revised, heavy, stamp)
        except Exception as exc:
            state.update(state='stopped', failure=log_failure(private, 'failure', exc))
            save(state)
            return 2
    return 0 if state['state'] in (*campaign.TERMINAL, 'gate_passed', 'gate_failed') else 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument('--plan', action='store_true', help='print the prospective design without starting workers')
    actions.add_argument('--run', action='store_true', help='run or resume the bounded offline evaluation')
    actions.add_argument('--qualify-only', action='store_true', help='run or resume the bounded pre-comparison gates')
    parser.add_argument('--uid', type=int, default=1000, help='ordinary workload account from the administrator handoff')
    options = parser.parse_args()
    if options.plan:
        state = campaign.new_campaign(*campaign.load_sources(), campaign.protocol_digest())
        print(json.dumps({'host': state['host'], 'freeze': state['freeze'], 'protocol_sha256': state['protocol_sha256'],
                          'validation': campaign.gate_order(), 'comparison': state['design']['order'],
                          'diagnostics_if_qualified': campaign.diag_order(True),
                          'diagnostics_if_blocked': campaign.diag_order(False)}, indent=2))
        return 0
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    return run(options.uid, qualify_only=options.qualify_only)


if __name__ == '__main__':
    raise SystemExit(main())
