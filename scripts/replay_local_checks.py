"""Check the real Codex tool lifecycle and disposable workspace for one replay agent."""
import hashlib
import json
from pathlib import Path

from replay_tape import frame_bytes, load_tape
from restricted_hook import TOOL_NAMES, digest
from restricted_workloads import IMPLEMENTATIONS, PUBLIC_COMMANDS, fixture_files
from verify_real_demo import integer, only, read_jsonl, require
from verify_restricted_demo import SHA256, verify_acceptance


def _hook_sequence(rows, started, finished):
    events, tools, model_spans, tool_spans = [], [], [], []
    model_key, tool = None, None
    previous = started
    for row in rows:
        event = row['event']
        now = row['entry_ns']
        require(integer(now, 1) and previous <= now <= finished, 'hook outside the local run or out of order')
        previous = now
        require(not row.get('synthetic') and not row['guard']['violations'], 'invalid workflow guard')
        if event == 'PreModelRequest':
            require(model_key is None, 'overlapping model requests')
            model_key, model_start = row['request_key'], now
        elif event == 'PostModelRequest':
            require(model_key is not None and row['request_key'] == model_key and
                    row['status'] == 'completed' and not row['error_present'], 'model request failed or mismatched')
            model_spans.append(now - model_start)
            model_key = None
        elif event == 'PreToolUse':
            require(tool is None and row['guard']['decision'] == 'allow', 'denied or overlapping tool call')
            name = row['tool_name']
            require(name in ('Bash', 'apply_patch', 'update_plan'), 'unexpected local tool')
            tool_id, command_digest = row['tool_use_id'], row.get('command_sha256')
            require(isinstance(tool_id, str) and SHA256.fullmatch(tool_id), 'invalid tool call identifier')
            require(command_digest is None or
                    (isinstance(command_digest, str) and SHA256.fullmatch(command_digest)), 'invalid command digest')
            require(name != 'Bash' or command_digest is not None, 'missing local shell command digest')
            tool = {'name': name, 'call_id_sha256': tool_id, 'command_sha256': command_digest}
            tool_start = now
        elif event == 'PostToolUse':
            require(tool is not None and row['tool_name'] == tool['name'] and row['tool_response_present'] is True
                    and row['tool_use_id'] == tool['call_id_sha256'] and
                    row.get('command_sha256') == tool['command_sha256'], 'unmatched local tool response')
            tools.append(tool)
            tool_spans.append(now - tool_start)
            tool = None
        else:
            require(event == 'Stop' and tool is None and model_key is None, 'unexpected or premature stop')
        events.append(event)
    require(events and events[-1] == 'Stop' and events.count('Stop') == 1 and model_spans and tools,
            'incomplete model/tool lifecycle')
    require(len({item['call_id_sha256'] for item in tools}) == len(tools), 'duplicate tool call identifier')
    return events, tools, model_spans, tool_spans


def _cli_outcomes(tasks):
    outcomes = []
    for row in tasks:
        if row.get('type') != 'codex_event' or row.get('event_type') != 'item.completed':
            continue
        kind = row.get('item_type')
        if kind not in ('command_execution', 'file_change'):
            continue
        status = row.get('item_status')
        require(status in ('completed', 'failed', 'declined'), 'missing final local tool item status')
        outcome = {'type': kind, 'status': status}
        if kind == 'command_execution':
            code = row.get('item_exit_code')
            require(type(code) is int, 'missing command exit code')
            outcome['exit_code'] = code
        outcomes.append(outcome)
    require(any(o['type'] == 'command_execution' for o in outcomes), 'no locally executed shell command')
    return outcomes


def local_agent(trial_dir, agent_id):
    directory = Path(trial_dir) / 'agents' / str(agent_id)
    fixture = json.loads((directory / 'fixture.json').read_text())
    acceptance = json.loads((directory / 'acceptance.json').read_text())
    tasks = read_jsonl(directory / 'tasks.jsonl')
    hooks = read_jsonl(directory / 'hooks.jsonl')
    start, finish = only(tasks, 'task_start'), only(tasks, 'task_result')
    uid, pid = start['uid'], start['pid']
    require(integer(uid, 1) and start['euid'] == uid and start['task_id'] == int(agent_id)
            and all(row.get('task_id') == int(agent_id) for row in tasks)
            and finish['pid'] == pid and finish['completed'] is True and finish['returncode'] == 0
            and finish['timed_out'] is False and finish['request_budget_exhausted'] is False,
            'incomplete local task or invalid agent identity')
    require(all(row.get('uid') == row.get('euid') == uid and
                row.get('nearest_codex_ancestor', {}).get('pid') == pid for row in hooks),
            'local tool or model hook belongs to a different coordinator')
    accepted = verify_acceptance({'acceptance': acceptance, 'fixture': fixture}, uid)
    name = accepted['workload']
    profile = fixture.get('profile')
    run = json.loads((Path(trial_dir) / 'run.json').read_text())
    profiles = run.get('fixture_profiles', {})
    require(isinstance(profiles, dict) and profiles.get(name) == profile,
            'declared run profile differs from initial fixture profile')
    files = fixture_files(name, profile)
    expected = {path: hashlib.sha256(source.encode()).hexdigest() for path, source in files.items()}
    require(fixture['source_sha256'] == fixture.get('observed_initial_sha256') == expected and
            fixture['implementation_files'] == list(IMPLEMENTATIONS[name]) and
            fixture['public_test_command'] == PUBLIC_COMMANDS[name], 'initial workspace differs from public fixture')
    require(isinstance(fixture.get('prompt_sha256'), str) and SHA256.fullmatch(fixture['prompt_sha256'])
            and fixture['prompt_sha256'] == finish['prompt_sha256'], 'fixture prompt mismatch')
    for path, digest in acceptance['implementation_sha256'].items():
        saved = directory / 'implementation' / path
        require(saved.is_file() and not saved.is_symlink() and hashlib.sha256(saved.read_bytes()).hexdigest() == digest,
                'retained implementation differs from accepted file')
    final_workspace = json.loads((directory / 'workspace.json').read_text())['final_source_sha256']
    require(isinstance(final_workspace, dict) and all(isinstance(path, str) and Path(path).name == path and
            isinstance(value, str) and SHA256.fullmatch(value) for path, value in final_workspace.items()) and
            all(final_workspace.get(path) == value for path, value in acceptance['implementation_sha256'].items()),
            'workspace hashes differ from accepted implementation')
    if profile is not None:
        require(final_workspace.get('test_replay_contract.py') == expected['test_replay_contract.py'],
                'public contract test changed during execution')
    regression_changes = sorted(path for path, value in final_workspace.items() if
                                path.startswith('test') and path.endswith('.py') and expected.get(path) != value)
    started, finished = finish['started_ns'], finish['finished_ns']
    require(integer(started, 1) and integer(finished, 1) and started <= start['ts_ns'] < finished,
            'invalid task execution interval')
    events, tools, models, tool_spans = _hook_sequence(hooks, started, finished)
    return {'workload': name, 'cpu': start['cpu'], 'uid': uid, 'pid': pid,
            'started_ns': started, 'finished_ns': finished, 'wall_ns': finished - started,
            'prompt_sha256': fixture['prompt_sha256'], 'initial_sha256': expected, 'fixture_profile': profile,
            'regression_test_changes': regression_changes,
            'final_sha256': acceptance['implementation_sha256'], 'final_workspace_sha256': final_workspace,
            'acceptance': accepted,
            'acceptance_outcomes': [{'kind': c['kind'], 'code': c['returncode']} for c in acceptance['checks']],
            'hook_sequence': events, 'tool_calls': tools, 'cli_tool_outcomes': _cli_outcomes(tasks),
            'model_requests': len(models), 'model_elapsed_ns': models, 'tool_elapsed_ns': tool_spans,
            'outside_model_wall_ns': finished - started - sum(models)}


def compare_local(recorded, replayed):
    for key in ('workload', 'cpu', 'uid', 'fixture_profile', 'prompt_sha256', 'initial_sha256', 'final_sha256',
                'final_workspace_sha256', 'acceptance', 'acceptance_outcomes', 'hook_sequence', 'tool_calls', 'cli_tool_outcomes',
                'model_requests'):
        require(recorded[key] == replayed[key], f'local execution diverged: {key}')
    return {'same_tool_calls': len(recorded['tool_calls']), 'same_model_requests': recorded['model_requests'],
            'same_cli_tool_outcomes': len(recorded['cli_tool_outcomes']),
            'wall_difference_ns': replayed['wall_ns'] - recorded['wall_ns'],
            'outside_model_wall_difference_ns': replayed['outside_model_wall_ns'] - recorded['outside_model_wall_ns'],
            'tool_wall_differences_ns': [b - a for a, b in zip(recorded['tool_elapsed_ns'],
                                                                replayed['tool_elapsed_ns'])]}


def _tape_call(item):
    kind = item.get('type')
    if kind not in ('function_call', 'custom_tool_call'):
        require(not isinstance(kind, str) or not kind.endswith('_call'), 'unsupported model tool call')
        return None
    name, raw_id = TOOL_NAMES.get(item.get('name')), item.get('call_id')
    require(name and isinstance(raw_id, str) and raw_id, 'unknown model tool or missing call identifier')
    call = {'name': name, 'call_id_sha256': digest(raw_id)}
    if name == 'Bash' and kind == 'function_call':
        arguments = json.loads(item['arguments'])
        require(isinstance(arguments, dict), 'invalid shell argument object')
        command = arguments.get('cmd', arguments.get('command'))
        if isinstance(command, str):
            call['command_sha256'] = hashlib.sha256(command.encode('utf-8', 'surrogatepass')).hexdigest()
    return call


def _response_calls(exchange):
    # An SSE event can straddle transport frames. Parse the reassembled stream
    # using blank-line event boundaries and the SSE multi-line data rule.
    stream = b''.join(data for _, data in frame_bytes(exchange)).decode('utf-8')
    stream = stream.replace('\r\n', '\n').replace('\r', '\n')
    items, completed = [], []
    for block in stream.split('\n\n'):
        parts = [line[5:].removeprefix(' ') for line in block.split('\n') if line.startswith('data:')]
        if not parts or parts == ['[DONE]']:
            continue
        event = json.loads('\n'.join(parts))
        if event.get('type') == 'response.output_item.done':
            item = _tape_call(event['item'])
            if item:
                items.append(item)
        elif event.get('type') == 'response.completed':
            for item in event['response'].get('output') or []:
                call = _tape_call(item)
                if call:
                    completed.append(call)
    if items and completed:
        require(items == completed, 'completed response disagrees with streamed tool calls')
    return items or completed


def bind_tape_tools(tape_path, summary, *, private_controls=False):
    """Join actual model outputs to later pre-tool hooks and the next client request (one-based)."""
    tape = load_tape(tape_path, private_controls=private_controls)
    require(tape['workload'] == summary['workload'], 'model workload differs from hooks')
    return bind_exchange_tools(tape['exchanges'], summary)


def bind_exchange_tools(exchanges, summary):
    """Bind a validated sequence of exchanges to independently captured native hooks."""
    require(len(exchanges) == summary['model_requests'], 'model exchange count differs from hooks')
    model_calls = [(i, call) for i, ex in enumerate(exchanges, 1) for call in _response_calls(ex)]
    request, positions = 0, []
    awaiting_next, opened = [], None
    for event in summary['hook_sequence']:
        if event == 'PreModelRequest':
            request += 1
            for position in awaiting_next:
                position['next_request'] = request
            awaiting_next.clear()
        elif event == 'PreToolUse':
            require(opened is None, 'overlapping tool hooks')
            opened = {'exchange': request, 'next_request': None}
            positions.append(opened)
        elif event == 'PostToolUse':
            require(opened is not None, 'tool response has no pre-tool hook')
            awaiting_next.append(opened)
            opened = None
    hooks = summary['tool_calls']
    require(opened is None and len(positions) == len(hooks) == len(model_calls),
            'model and hook tool call counts differ')
    bindings = []
    for (source, call), position, hook in zip(model_calls, positions, hooks, strict=True):
        expected_next = source + 1 if source < len(exchanges) else None
        require(position == {'exchange': source, 'next_request': expected_next} and
                all(hook.get(key) == value for key, value in call.items()),
                'model tool call disagrees with observed local hook')
        bindings.append({**position, 'name': call['name'], 'call_id_sha256': call['call_id_sha256'],
                         'shell_command_digest_checked': 'command_sha256' in call})
    return bindings
