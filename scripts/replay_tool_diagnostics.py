"""Fixed-vocabulary launch diagnostics for local, disposable model recordings."""
import hashlib
import json
import os
import re


EXEC_KEYS = frozenset(('cmd', 'workdir', 'shell', 'login', 'tty', 'yield_time_ms',
                       'max_output_tokens', 'sandbox_permissions', 'justification', 'prefix_rule'))
TOOL_NAMES = frozenset(('exec_command', 'apply_patch', 'write_stdin'))
SHELL_NAMES = {'/bin/bash': 'bash', '/usr/bin/bash': 'bash', 'bash': 'bash',
               '/bin/sh': 'sh', '/usr/bin/sh': 'sh', 'sh': 'sh',
               '/bin/zsh': 'zsh', '/usr/bin/zsh': 'zsh', 'zsh': 'zsh'}
JSON_TYPES = {str: 'string', int: 'number', float: 'number', bool: 'boolean',
              list: 'array', dict: 'object', type(None): 'null'}


def _arguments(raw, workspace):
    try:
        args = json.loads(raw) if isinstance(raw, str) else raw
    except (ValueError, RecursionError):
        args = None
    valid = isinstance(args, dict)
    if not valid:
        args = {}
    row = {'argument_status': 'object' if valid else 'invalid',
           'arguments': {key: JSON_TYPES[type(args[key])] for key in sorted(EXEC_KEYS & args.keys())},
           'unknown_arguments': bool(args.keys() - EXEC_KEYS), 'workdir': 'default',
           'shell': 'default', 'approval': 'default'}
    cmd = args.get('cmd')
    if isinstance(cmd, str):
        row['cmd_sha256'] = hashlib.sha256(cmd.encode('utf-8', errors='surrogatepass')).hexdigest()
    if 'workdir' in args:
        path = args['workdir']
        if not isinstance(path, str) or not path or '\x00' in path:
            row['workdir'] = 'invalid'
        elif not os.path.isabs(path):
            row['workdir'] = 'relative'
        else:
            row['workdir'] = 'matching' if workspace and os.path.normpath(path) == os.path.normpath(workspace) else 'outside'
    if 'shell' in args:
        shell = args['shell']
        row['shell'] = SHELL_NAMES.get(shell, 'other') if isinstance(shell, str) else 'invalid'
    if 'sandbox_permissions' in args:
        value = args['sandbox_permissions']
        if isinstance(value, str):
            row['approval'] = value if value in ('use_default', 'require_escalated') else 'other'
        else:
            row['approval'] = 'invalid'
    return row


def completed_tools(frames, workspace):
    """Return public tool shapes and session-private IDs used to link the next POST."""
    items = {}
    for _, frame in frames:
        # These frames are public, validated SSE events from make_exchange.
        fields = [line[5:].removeprefix(b' ') for line in frame.splitlines() if line.startswith(b'data:')]
        if not fields:
            continue
        try:
            event = json.loads(b'\n'.join(fields))
        except (ValueError, RecursionError):
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get('type')
        if kind in ('response.output_item.added', 'response.output_item.done'):
            i, item = event.get('output_index'), event.get('item')
            if type(i) is int and isinstance(item, dict):
                items[i] = item
        elif kind == 'response.function_call_arguments.done':
            i = event.get('output_index')
            if type(i) is int and i in items and 'arguments' in event:
                items[i] = {**items[i], 'arguments': event['arguments']}
        elif kind == 'response.completed':
            response = event.get('response')
            output = response.get('output') if isinstance(response, dict) else None
            if isinstance(output, list):
                for i, item in enumerate(output):
                    if isinstance(item, dict):
                        items[i] = item

    rows, ids = [], []
    for _, item in sorted(items.items()):
        if item.get('type') not in ('function_call', 'custom_tool_call'):
            continue
        name = item.get('name')
        namespace = item.get('namespace')
        if isinstance(name, str) and '.' in name:
            prefix, name = name.rsplit('.', 1)
            namespace = prefix if namespace in (None, prefix) else 'other'
        row = {'name': name if isinstance(name, str) and name in TOOL_NAMES else 'other',
               'namespace': 'absent' if namespace is None else 'functions' if namespace == 'functions' else 'other'}
        if row['name'] == 'exec_command':
            row.update(_arguments(item.get('arguments'), workspace))
        rows.append(row)
        ident = item.get('call_id')
        ids.append(ident if isinstance(ident, str) and ident else None)
    return rows, ids


def _outcome(output):
    if not isinstance(output, str):
        return 'other'
    # Search the tool wrapper before the actual stdout/stderr or truncation marker.
    header = re.split(r'(?m)^(?:Final output:|Output:|Original token count:)', output[:4096], maxsplit=1)[0]
    exit_code = re.search(r'(?m)^Process exited with code (-?\d+)\s*$', header)
    if exit_code:
        return 'command_succeeded' if int(exit_code[1]) == 0 else 'command_failed'
    if re.search(r'(?im)^Process running with session ID\b', header):
        return 'outstanding'
    header = header.lower()
    if any(marker in header for marker in ('approval', 'user rejected', 'rejected by user',
                                           'escalat', 'not approved')):
        return 'approval'
    if any(marker in header for marker in ('permission denied', 'operation not permitted',
                                           'access denied', 'sandbox denied', 'os error 13')):
        return 'permissions'
    if any(marker in header for marker in ('no such file or directory', 'working directory does not exist',
                                           'invalid working directory', 'os error 2)')):
        return 'cwd_missing'
    if any(marker in header for marker in ('invalid arguments', 'invalid argument',
                                           'failed to parse function arguments', 'unknown field',
                                           'missing field', 'invalid type', 'unexpected argument')):
        return 'invalid_arguments'
    return 'other'


def previous_results(request, pending_ids):
    """Match only the immediately preceding response's calls, preserving their order."""
    inputs = request.get('input')
    if not pending_ids:
        return []
    statuses = {}
    expected = {ident for ident in pending_ids if ident is not None}
    if isinstance(inputs, list):
        for item in inputs:
            if not isinstance(item, dict) or item.get('type') not in ('function_call_output', 'custom_tool_call_output'):
                continue
            ident = item.get('call_id')
            if isinstance(ident, str) and ident in expected:
                statuses[ident] = _outcome(item.get('output'))
    return [statuses.get(ident, 'no_result') for ident in pending_ids]
