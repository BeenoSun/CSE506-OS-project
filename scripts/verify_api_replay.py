#!/usr/bin/env python3
"""Verify an API-backed native Codex pilot offline and emit only aggregate results."""
import argparse
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

from audit_replay_artifacts import audit_private_hosted_archive
from replay_fidelity import compare_stream_clocks, timing_stats
from replay_local_checks import compare_local
from replay_tape import PUBLIC_API_SIGNATURE, load_tape
from verify_hosted_replay import STAGES, check_control_frames, model_evidence
from verify_real_demo import only, read_jsonl, require
from verify_replay import bind_manifest, check_acquisition, check_batch_rows, read_json, verify_run


API_SOURCE = 'openai_responses_api'
API_ORIGIN = 'https://api.openai.com/v1/responses'
HEX = re.compile(r'[0-9a-f]{64}')
SOURCES = {'scripts/' + name for name in (
    'run_api_replay.py', 'run_replay_trials.py', 'run_restricted_demo.py', 'api_replay_fds.py',
    'replay_record.py', 'replay_server.py', 'replay_api_budget.py', 'replay_tape.py',
    'replay_http_treatment.py', 'replay_private_controls.py', 'replay_private_screen.py',
    'restricted_config.py', 'restricted_workloads.py', 'restricted_hook.py', 'codex_exec_child.py', 'run_real_demo.py')}


def check_manifest(manifest, imported):
    from replay_api_budget import DEFAULT_MODEL, MAX_REQUESTS

    stages = STAGES[1:] if imported else STAGES
    if 'record_only' in manifest:
        require(not imported and manifest['record_only'] is True, 'invalid recording-only batch declaration')
        stages = STAGES[:1]
    check_batch_rows(manifest, stages)
    require(manifest.get('public_api') is True and manifest.get('api_origin') == API_ORIGIN
            and manifest.get('response_source') == ('imported_tapes' if imported else API_SOURCE)
            and manifest.get('imported_tapes') is imported
            and not any(key in manifest for key in ('local_upstream_port', 'local_model_process', 'prefix_origins'))
            and not manifest.get('scripted_local_control') and not any('origin' in row for row in manifest['runs']),
            'unexpected upstream or acquisition origin')
    require(manifest.get('private_controls') is True and manifest.get('publication_status') == 'withheld',
            'API pilot archive requires private handling')
    require(manifest.get('model') == DEFAULT_MODEL and type(manifest.get('max_model_attempts_per_agent')) is int
            and 2 <= manifest['max_model_attempts_per_agent'] <= MAX_REQUESTS,
            'unexpected model or request limit for budgeted API pilot')
    if 'authorized_extension' in manifest or 'fixture_profile' in manifest:
        from restricted_workloads import API_INTERVALS_PROFILE
        from verify_api_usage import GRANT_MAX_REQUESTS
        require(manifest.get('fixture_profile') == API_INTERVALS_PROFILE
                and manifest['max_model_attempts_per_agent'] <= GRANT_MAX_REQUESTS
                and ((imported and 'authorized_extension' not in manifest) or
                     (not imported and manifest.get('record_only') is True
                      and manifest.get('authorized_extension') is True)),
                'clarified fixture or recording grant is inconsistent with the acquisition mode')
    require(all(manifest.get(key, {}).get('state') == 'disabled' for key in ('state_before', 'state_after')),
            'scheduler active at a batch boundary')
    tapes = manifest.get('tapes')
    require(isinstance(tapes, dict) and set(tapes) == {'intervals'} and isinstance(tapes['intervals'], str)
            and HEX.fullmatch(tapes['intervals']), 'missing intervals tape digest')
    hashes = manifest.get('acquisition_sha256')
    required_sources = SOURCES | ({'scripts/replay_api_annotations.py'} if manifest.get('record_only') else set())
    require(isinstance(hashes, dict) and required_sources <= hashes.keys()
            and all(isinstance(value, str) and HEX.fullmatch(value) for value in hashes.values())
            and hashes['scripts/run_api_replay.py'] == manifest.get('driver_sha256'),
            'missing or inconsistent fixed-origin transport, budget, isolation or driver source digests')
    return stages


def check_endpoint(manifest, run, rows, mode):
    start, end = only(rows, 'server_start'), only(rows, 'summary')
    require(run.get('public_api') is True and run.get('record_model') is False
            and run.get('hosted_tool_scope') == 'native-fixture-v1' and run.get('codex_version') == '0.169.0'
            and run.get('model_transport') == 'local-responses-http', 'unexpected native CLI or tool profile')
    require(isinstance(run.get('codex_executable_sha256'), str) and HEX.fullmatch(run['codex_executable_sha256'])
            and type(run.get('api_client_tcp_port')) is int and 0 < run['api_client_tcp_port'] <= 65535
            and run.get('model_server_ports') == [run['api_client_tcp_port']],
            'missing native executable or relay port identity')
    cap = manifest['max_model_attempts_per_agent']
    require(start.get('private_controls') is True and type(start.get('max_requests')) is int
            and type(run.get('max_model_attempts_per_agent')) is int
            and start['max_requests'] == run['max_model_attempts_per_agent'] == cap,
            'CLI or endpoint disagrees with the API pilot budget')
    require(start.get('mode') == end.get('mode') == mode, 'endpoint phase mismatch')
    if mode == 'record':
        require(start.get('source') == API_SOURCE and start.get('api_origin') == API_ORIGIN
                and start.get('api_model') == manifest['model'], 'recording did not use the fixed public API')
        require(('authorized_extension' not in start and 'authorized_extension' not in manifest) or
                (manifest.get('authorized_extension') is True and start.get('authorized_extension') is True),
                'endpoint recording grant does not match the manifest')
    else:
        require(mode == 'replay' and start.get('source') == 'tape'
                and all(not any(key in row for key in ('api_origin', 'api_model', 'api_budget', 'api_usage', 'api_request',
                                                      'outbound_post_attempts', 'authorized_extension')) for row in rows),
                'offline replay contains an upstream or inference receipt')


@dataclass
class Batch:
    manifest: dict
    manifest_sha256: str
    tape: dict
    stages: dict
    journals: dict
    private_frames: int
    message_metadata_frames: int = 0
    item_metadata_frames: int = 0


def read_batch(directory, imported):
    directory = Path(directory)
    path = directory / 'batch.json'
    require(directory.is_dir() and not directory.is_symlink() and path.is_file() and not path.is_symlink(),
            'invalid batch directory or manifest')
    raw = path.read_bytes()
    manifest = json.loads(raw)
    stages = check_manifest(manifest, imported)
    names = {name for name, _, _ in stages}
    require({p.name for p in directory.iterdir()} == names | {'batch.json', 'streams', 'tapes'},
            'unexpected acquisition contents')
    audit = audit_private_hosted_archive(directory)
    require(audit['ok'] and audit['counts']['tapes'] == 1, 'private archive failed confidentiality or integrity review')
    message_frames = audit['counts'].get('private_message_metadata_frames', 0)
    item_frames = audit['counts'].get('private_item_metadata_frames', message_frames)
    if item_frames:
        require('scripts/replay_api_annotations.py' in manifest['acquisition_sha256'],
                'annotated tape lacks a recorded metadata classifier source')
    require({p.name for p in (directory / 'streams').iterdir()} == names, 'unexpected stream directory')
    tape_path = directory / 'tapes' / 'intervals.json'
    digest = sha256(tape_path.read_bytes()).hexdigest()
    require(manifest['tapes']['intervals'] == digest, 'intervals tape does not match batch digest')
    tape = load_tape(tape_path, private_controls=True)
    require(all(e['request'].get('normalization') == PUBLIC_API_SIGNATURE for e in tape['exchanges']),
            'tape lacks the public API native request comparison profile')
    identity = model_evidence(tape, manifest['model'])
    require(all(identity['returned_by_exchange']), 'API did not return a model for every native model request')
    reports, journals = {}, {}
    for name, mode, workloads in stages:
        agent = directory / name / 'agents'
        streams = directory / 'streams' / name
        require({p.name for p in agent.iterdir()} == {'1'} and {p.name for p in streams.iterdir()} == {'intervals.jsonl'}
                and {p.name for p in (agent / '1' / 'implementation').iterdir()} == {'intervals.py'},
                'unexpected workload, agent, or stream')
        journal = read_jsonl(streams / 'intervals.jsonl')
        raw_run = read_json(directory / name / 'run.json')
        check_endpoint(manifest, raw_run, journal, mode)
        started = only(read_jsonl(agent / '1' / 'tasks.jsonl'), 'task_start')
        require(type(started.get('api_client_tcp_port')) is int and
                started['api_client_tcp_port'] == raw_run['api_client_tcp_port'],
                'native process did not install the recorded endpoint port restriction')
        check_control_frames(tape, journal)
        # Public API credentials live at the relay. Both native clients use an anonymous loopback provider.
        # check_endpoint above separately binds the record phase to the fixed public origin.
        trial = verify_run(directory, name, mode, workloads, {'intervals': tape_path}, private_controls=True)
        trial['codex_executable_sha256'] = raw_run['codex_executable_sha256']
        bind_manifest(manifest, trial, {'intervals': digest})
        check_acquisition(directory, name, manifest)
        workload = trial['workloads']['intervals']
        require(workload['local']['fixture_profile'] == manifest.get('fixture_profile') and
                any(c['shell_command_digest_checked'] for c in workload['model_to_tool']),
                'expected the declared intervals fixture and a model-issued real shell command')
        require(read_json(directory / name / 'result.json').get('state_after') == 'disabled', 'scheduler did not detach')
        reports[mode], journals[mode] = trial, journal
    require(path.read_bytes() == raw, 'batch manifest changed during verification')
    return Batch(manifest, sha256(raw).hexdigest(), tape, reports, journals, audit['counts']['private_control_frames'],
                 message_frames, item_frames)


def trial_counts(trial):
    agent = trial['workloads']['intervals']
    local, stream = agent['local'], agent['stream']
    kernel = trial['kernel']['agents'][0]
    return {'mode': trial['mode'], 'model_requests': stream['request_count'], 'tools': len(agent['model_to_tool']),
            'acceptance_checks_passed': local['acceptance']['acceptance_checks'], 'wall_ns': local['wall_ns'],
            'tool_elapsed_ns': sum(local['tool_elapsed_ns']), 'stream_frames': stream['frame_count'],
            'stream_bytes': stream['byte_count'], 'wire_bytes': stream['wire_byte_count'],
            'projected_frames': stream['projected_frame_count'], 'frame_abs_error_ns': stream['frame_abs_error_ns'],
            'gap_abs_error_ns': stream['gap_abs_error_ns'], 'header_abs_error_ns': stream['header_abs_error_ns'],
            'tcp_wakes': kernel['response_ready']['classified_wakes'],
            'post_tool_wakes': kernel['request_ready']['classified_wakes'],
            'tcp_wakes_during_requests': agent['tcp_during_exchange']['between_request_and_last_flush'],
            'wake_run_pairs': trial['wake_run_pairs'], 'preferred_admissions': trial['preferred_admissions'],
            'scheduler_detached': True}


def compare_pair(original, replay, same_batch):
    from verify_api_usage import verify_usage

    first, second = original.stages['record'], replay.stages['replay']
    recorded, replayed = (trial['workloads']['intervals'] for trial in (first, second))
    require(all(first[k] == second[k] for k in ('codex_version', 'codex_executable_sha256', 'loader_sha256')),
            'Codex or scheduler build changed between recording and replay')
    if same_batch:
        require(recorded['local']['finished_ns'] <= replayed['local']['started_ns'] and
                (recorded['stream']['server_pid'], recorded['stream']['server_start_ticks']) !=
                (replayed['stream']['server_pid'], replayed['stream']['server_start_ticks']),
                'recording and replay did not use successive distinct endpoint lifetimes')
    require(second['kernel']['agents'][0]['both_signals_observed']
            and replayed['tcp_during_exchange']['between_request_and_last_flush'] > 0,
            'replay lacks a genuine kernel readiness signal or a TCP wake within a request')
    local = compare_local(recorded['local'], replayed['local'])
    clocks = compare_stream_clocks(recorded['stream'], replayed['stream'])
    budget = verify_usage(original.tape, original.journals['record'], replay.journals['replay'],
                          model=original.manifest['model'], max_requests=original.manifest['max_model_attempts_per_agent'],
                          authorized_extension=original.manifest.get('authorized_extension', False))
    return {'ok': True, 'response_source': API_SOURCE, 'api_origin': API_ORIGIN,
            'archive_publication': 'withheld', 'native_codex_version': first['codex_version'],
            'requested_model': original.manifest['model'], 'api_usage': budget,
            'matching_requests': local['same_model_requests'], 'matching_tools': local['same_tool_calls'],
            'matching_tool_outcomes': local['same_cli_tool_outcomes'], 'matching_final_files': True,
            'private_control_frames_in_tape': original.private_frames,
            'private_message_metadata_frames_in_tape': original.message_metadata_frames,
            'private_item_metadata_frames_in_tape': original.item_metadata_frames,
            'first_frame_abs_delay_change_ns': timing_stats([abs(x['first_delay_change_ns']) for x in clocks]),
            'last_frame_abs_delay_change_ns': timing_stats([abs(x['last_delay_change_ns']) for x in clocks]),
            'runs': [trial_counts(first), trial_counts(second)]}


def verify_api_recording(directory):
    from verify_api_usage import verify_record_usage

    batch = read_batch(directory, imported=False)
    require(batch.manifest.get('record_only') is True, 'expected a completed dedicated recording')
    usage = verify_record_usage(batch.tape, batch.journals['record'], model=batch.manifest['model'],
                                max_requests=batch.manifest['max_model_attempts_per_agent'],
                                authorized_extension=batch.manifest.get('authorized_extension', False))
    return {'ok': True, 'record_only': True, 'response_source': API_SOURCE, 'api_origin': API_ORIGIN,
            'archive_publication': 'withheld', 'api_usage': usage,
            'private_message_metadata_frames_in_tape': batch.message_metadata_frames,
            'private_item_metadata_frames_in_tape': batch.item_metadata_frames,
            'runs': [trial_counts(batch.stages['record'])]}


def imported_replay(original, directory):
    replay = read_batch(directory, imported=True)
    require(replay.manifest.get('reference_manifest_sha256') == original.manifest_sha256
            and replay.manifest.get('fixture_profile') == original.manifest.get('fixture_profile')
            and all(replay.manifest[key] == original.manifest[key]
                    for key in ('tapes', 'model', 'max_model_attempts_per_agent', 'acquisition_sha256',
                                'cpu', 'server_cpu')),
            'original batch digest, tape, acquisition source, model, CPUs, or request cap differs')
    return replay


def compare_repeats(first, second):
    old, new = (stage['workloads']['intervals'] for stage in (first, second))
    clients = {(agent['local']['pid'], agent['local']['started_ns']) for agent in (old, new)}
    endpoints = {(agent['stream']['server_pid'], agent['stream']['server_start_ticks']) for agent in (old, new)}
    require(len(clients) == len(endpoints) == 2, 'repeat reused a client or endpoint lifetime')
    requests = list(zip(old['stream']['requests'], new['stream']['requests'], strict=True))
    # Both replays have already passed the recording comparison, including the
    # ordered requests, stream content, tools, acceptance checks and kernel signals.
    return {'distinct_replays': 2, 'matching_requests': len(requests),
            'first_frame_abs_delay_change_ns': timing_stats([abs(a['first_offset_ns'] - b['first_offset_ns'])
                                                            for a, b in requests]),
            'last_frame_abs_delay_change_ns': timing_stats([abs(a['last_offset_ns'] - b['last_offset_ns'])
                                                           for a, b in requests]),
            'wall_abs_difference_ns': abs(old['local']['wall_ns'] - new['local']['wall_ns']),
            'runs': [trial_counts(first), trial_counts(second)]}


def verify_api(directory, reference=None, previous_replay=None):
    original = read_batch(reference if reference is not None else directory, imported=False)
    require(previous_replay is None or reference is not None, 'repeat comparison requires an original recording')
    prior = None
    if original.manifest.get('record_only') is not True:
        paired = compare_pair(original, original, same_batch=True)
        if reference is None:
            return paired
        prior = original
    require(reference is not None and Path(directory).resolve() != Path(reference).resolve(),
            'expected a separate original API acquisition and offline replay')
    replay = imported_replay(original, directory)
    result = compare_pair(original, replay, same_batch=False)
    if previous_replay is not None:
        require(len({Path(p).resolve() for p in (directory, reference, previous_replay)}) == 3,
                'expected separate original and repeat archives')
        prior = imported_replay(original, previous_replay)
        compare_pair(original, prior, same_batch=False)
    if prior is not None:
        result['repeatability'] = compare_repeats(prior.stages['replay'], replay.stages['replay'])
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    original = parser.add_mutually_exclusive_group()
    original.add_argument('--reference', type=Path, help='original verified API batch for a standalone replay')
    original.add_argument('--record-only', action='store_true', help='verify a dedicated live acquisition')
    parser.add_argument('--previous-replay', type=Path, help='compare two independently verified offline replays')
    parser.add_argument('--output', type=Path, help='write aggregate results outside the private acquisition')
    args = parser.parse_args()
    if args.previous_replay is not None and args.reference is None:
        parser.error('--previous-replay requires --reference')
    if args.output and any(args.output.resolve().is_relative_to(p.resolve())
                           for p in (args.directory, args.reference, args.previous_replay) if p):
        parser.error('place aggregate verification outside the original and replay archives')
    try:
        report = (verify_api_recording(args.directory) if args.record_only
                  else verify_api(args.directory, args.reference, args.previous_replay))
    except (ValueError, KeyError, IndexError, OSError, TypeError, RuntimeError):
        # Scope includes untrusted strings in private journals and provider responses.
        print(json.dumps({'ok': False, 'error': 'private_api_evidence_failed_verification'}), file=sys.stderr)
        return 1
    data = json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + '\n'
    if args.output:
        args.output.write_text(data)
    else:
        print(data, end='')
    return 0


if __name__ == '__main__':
    sys.exit(main())
