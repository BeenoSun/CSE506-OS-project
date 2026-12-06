"""Versioned Codex Responses SSE tapes for the disposable course workloads."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import tempfile

from restricted_workloads import WORKLOAD_NAMES


VERSION = 1
MAX_STREAM_BYTES = 16 * 1024 * 1024
MAX_TAPE_BYTES = 64 * 1024 * 1024
MAX_REQUEST_NS = 240 * 1_000_000_000
HEX_DIGEST = re.compile(r'[0-9a-f]{64}')
KNOWN_FIELDS = frozenset((
    'model', 'instructions', 'tools', 'tool_choice', 'parallel_tool_calls', 'reasoning',
    'store', 'include', 'stream', 'metadata', 'text', 'previous_response_id', 'temperature',
    'client_metadata', 'top_p', 'service_tier', 'truncation', 'max_output_tokens', 'stream_options',
    'prompt_cache_retention', 'max_tool_calls', 'background', 'user', 'safety_identifier',
))
# Read only the exec tool's own prefix; stdout may itself print these labels.
EXEC_PREFIX = re.compile(r'\A(?:Chunk ID: [\da-fA-F]+\n)?Wall time: [0-9.]+ seconds?\n'
                         r'(Process exited with code -?\d+\n)'
                         r'(?:Original token count: \d+\n)?(Final output:|Output:)\n')
UNITTEST_TIME = re.compile(r'(?m)^(Ran \d+ tests? in )\d+(?:\.\d+)?s'
                           r'(?=\n\n(?:OK|FAILED)(?: \([^\n]*\))?\n?\Z)')


class TapeError(ValueError):
    """An unsupported, incomplete or divergent interaction."""


def _json_bytes(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False,
                      allow_nan=False).encode()


def _digest(value):
    return hashlib.sha256(_json_bytes(value)).hexdigest()


def _runs_unittest(arguments):
    """Recognize a Python unittest invocation, including one following a shell separator."""
    try:
        args = json.loads(arguments) if isinstance(arguments, str) else arguments
        if not isinstance(args, dict):
            return False
        command = args.get('cmd', args.get('command'))
        if not isinstance(command, str):
            return False
        words = shlex.shlex(command, posix=True, punctuation_chars=';&|')
        words.whitespace_split = True
        segment = []
        for word in words:
            if word in (';', '&&', '||', '|', '&'):
                segment = []
            else:
                segment.append(word)
        return (len(segment) >= 3 and re.fullmatch(r'python(?:3(?:\.\d+)?)?', Path(segment[0]).name)
                is not None and segment[1:3] == ['-m', 'unittest'])
    except ValueError:
        return False


def _normalize_output(output, call, workspace):
    if not isinstance(output, str):
        return output
    # Commands and their transcripts have different semantics. Normalize exec
    # wrapper timing only on the result of a previously identified exec call.
    name = (call or {}).get('name')
    if name and name.split('.')[-1] in ('exec_command', 'Bash', 'bash'):
        match = EXEC_PREFIX.match(output)
        if match:
            output = match[1] + match[2] + '\n' + output[match.end():]
        if _runs_unittest(call.get('arguments')):
            output = UNITTEST_TIME.sub(r'\g<1><elapsed>s', output)
    if workspace:
        output = _workspace_string(output, workspace)
    return output


def _workspace_string(value, workspace):
    # Only whole path components, never a sibling with the same prefix.
    pattern = re.escape(str(workspace).rstrip('/')) + r'(?=$|[/\s"\'`<>:,;\)\]])'
    return re.sub(pattern, '<fixture-workspace>', value)


def _context(item, workspace):
    if not workspace or not isinstance(item, dict) or item.get('role') not in ('developer', 'user', 'system'):
        return item
    def normalize(text):
        if isinstance(text, str) and any(mark in text for mark in (
                '<environment_context>', '<permissions instructions>', '<permissions_instructions>')):
            if text.startswith('<environment_context>') and text.rstrip().endswith('</environment_context>'):
                text = re.sub(r'(?m)^(\s*<current_date>)\d{4}-\d{2}-\d{2}(</current_date>\s*)$',
                              r'\g<1><run-date>\g<2>', text)
            return _workspace_string(text, workspace)
        return text

    content = item.get('content')
    if isinstance(content, list):
        content = [({**part, 'text': normalize(part['text'])} if isinstance(part, dict) and
                   part.get('type') in ('input_text', 'text') and 'text' in part else part)
                   for part in content]
    else:
        content = normalize(content)
    return {**item, 'content': content} if 'content' in item else item


UUID = r'[a-fA-F0-9]{8}-(?:[a-fA-F0-9]{4}-){3}[a-fA-F0-9]{12}'
CLIENT_CONTEXT_FIELDS = {'root_turn_id', 'session_id', 'thread_id', 'turn_id', 'x-codex-window-id',
                         'x-codex-installation-id'}
TURN_CONTEXT_FIELDS = {'installation_id', 'session_id', 'thread_id', 'turn_id', 'root_turn_id',
                       'window_id', 'context_window_id', 'turn_started_at_unix_ms'}
REASONING_MARKER = 'cse506-replay-sha256:'
OPAQUE_REASONING_FIELDS = {'encrypted_content', 'reasoning_signature'}
MODEL_HEADER = re.compile(r'(?:gpt-[a-z0-9][a-z0-9.-]*|o[1-9](?:-[a-z0-9.-]+)?)\Z')
CONTROL_METADATA = {'openai_verification_recommendation', 'openai_chatgpt_moderation_metadata',
                    'guardian_assessment', 'safety_buffering'}
RESPONSE_ECHO_FIELDS = {'instructions', 'input', 'metadata', 'tools', 'user', 'safety_identifier',
                        'prompt_cache_key', 'prompt', 'client_metadata', 'conversation', 'conversation_id',
                        'thread_id', 'session_id', 'account_id', 'organization_id', 'project_id',
                        'previous_response_id'}


def _client_metadata(metadata):
    if not isinstance(metadata, dict):
        return metadata
    result = {k: ('<fresh-id>' if k in CLIENT_CONTEXT_FIELDS else v) for k, v in metadata.items()}
    inner = result.get('x-codex-turn-metadata')
    if isinstance(inner, str):
        try:
            inner = json.loads(inner)
        except ValueError:
            return result
        if isinstance(inner, dict):
            result['x-codex-turn-metadata'] = {k: ('<fresh>' if k in TURN_CONTEXT_FIELDS else v)
                                               for k, v in inner.items()}
    return result


def _reasoning_marker(value):
    if value is None or value == '':
        return value
    if not isinstance(value, str):
        raise TapeError('unsupported opaque reasoning field')
    if value.startswith(REASONING_MARKER) and HEX_DIGEST.fullmatch(value[len(REASONING_MARKER):]):
        return value
    return REASONING_MARKER + hashlib.sha256(value.encode()).hexdigest()


def _public_objects(value):
    """Copy only transformed JSON branches. A completed event can repeat its earlier items."""
    if isinstance(value, list):
        return [_public_objects(child) for child in value]
    if not isinstance(value, dict):
        return value
    if value.get('type') == 'reasoning_text' or (value.get('type') == 'reasoning' and value.get('content')):
        raise TapeError('unsupported raw reasoning content')
    if value.get('encrypted_function_args'):
        raise TapeError('unsupported encrypted function arguments')
    return {key: (_reasoning_marker(child) if key in OPAQUE_REASONING_FIELDS else _public_objects(child))
            for key, child in value.items()}


def public_model_headers(headers):
    """Keep only the model-name fields the native client consumes from SSE JSON headers."""
    if not isinstance(headers, dict):
        return {}
    result = {}
    for key, value in headers.items():
        if key.lower() in ('openai-model', 'x-openai-model'):
            model = value[0] if isinstance(value, list) and len(value) == 1 else value
            if isinstance(model, str) and len(model) <= 96 and MODEL_HEADER.fullmatch(model):
                result[key] = value
    return result


def _public_event(event):
    if not isinstance(event, dict):
        raise TapeError('invalid SSE event')
    kind = event.get('type', '')
    if (not isinstance(kind, str) or 'encrypted' in kind or 'reasoning_signature' in kind
            or kind.startswith('response.reasoning_text.')):
        raise TapeError('unsupported streamed private response field')
    metadata = event.get('metadata')
    if (event.get('safety_buffering') or isinstance(metadata, dict) and
            (metadata.get('type') == 'safety_buffering' or any(metadata.get(key) for key in CONTROL_METADATA))):
        # The live CLI has already received this event. Do not publish a replay
        # that discards an intervention or exports its account-specific reasons.
        raise TapeError('unsupported provider control metadata')
    output = _public_objects(event)
    if 'headers' in output:
        output['headers'] = public_model_headers(output['headers'])
    if kind in ('response.metadata', 'response.headers'):
        # Native control envelopes can carry arbitrary top-level account/routing
        # values. They do not carry model text, call arguments or tool results.
        nested_headers = output.get('response')
        output = {k: v for k, v in output.items() if k in ('type', 'sequence_number', 'response_id', 'headers')}
        if isinstance(nested_headers, dict) and 'headers' in nested_headers:
            output['response'] = {'headers': public_model_headers(nested_headers['headers'])}
    response = output.get('response')
    if isinstance(response, dict):
        if 'headers' in response:
            response['headers'] = public_model_headers(response['headers'])
        for field in RESPONSE_ECHO_FIELDS:
            if response.get(field):
                del response[field]
    return output


def project_frame(frame):
    """Preserve each frame's bytes unless parsed SSE data includes private envelope fields.

    A multipart SSE event can contain several data lines. The SSE consumer joins
    those lines with newlines before parsing JSON. In the projected copy, one
    data line carries the replacement JSON and the others become SSE comments.
    This keeps the same application frame, timestamp, and single JSON event.
    """
    try:
        text = frame.decode('utf-8')
    except UnicodeError:
        return frame  # Complete-stream validation checks split UTF-8 and JSON before publication.
    blocks = re.split(r'(\r\n\r\n|\n\n|\r\r)', text)
    changed = False
    for n in range(0, len(blocks), 2):
        fields = re.split(r'(\r\n|\n|\r)', blocks[n])
        positions = [i for i in range(0, len(fields), 2) if fields[i].startswith('data:')]
        if not positions:
            continue
        payload = '\n'.join(fields[i][5:].removeprefix(' ') for i in positions)
        try:
            event = json.loads(payload)
        except ValueError:
            continue  # Includes [DONE] and frames that split the JSON payload.
        public = _public_event(event)
        if public == event:
            continue
        fields[positions[0]] = 'data: ' + json.dumps(public, ensure_ascii=False, separators=(',', ':'))
        for i in positions[1:]:
            fields[i] = ':'
        blocks[n] = ''.join(fields)
        changed = True
    return ''.join(blocks).encode() if changed else frame


def request_signature(body, workspace=None):
    """Fingerprint the ordered input, tool associations and all semantic request fields."""
    if not isinstance(body, dict) or not isinstance(body.get('input'), (str, list)):
        raise TapeError('expected a Responses request with input')
    fields = {}
    extra_fields = {}
    for key, value in body.items():
        if key in ('input', 'prompt_cache_key'):
            continue
        if key in KNOWN_FIELDS:
            fields[key] = _digest(_client_metadata(value) if key == 'client_metadata' else value)
        else:
            extra_fields[key] = value
    if extra_fields:
        fields['other_fields'] = _digest(extra_fields)
    if 'prompt_cache_key' in body:
        # Codex derives this opaque cache routing key from its fresh session ID.
        fields['prompt_cache_key'] = _digest('present')
    input_items = body['input']
    if isinstance(input_items, str):
        inputs = [_digest(input_items)]
        input_type = 'text'
    else:
        inputs = []
        tools = {}
        for item in input_items:
            if not isinstance(item, dict):
                raise TapeError('invalid Responses input item')
            kind = item.get('type')
            if kind in ('function_call', 'custom_tool_call') and 'call_id' in item:
                tools[item['call_id']] = item
            if kind in ('function_call_output', 'custom_tool_call_output') and 'output' in item:
                item = {**item, 'output': _normalize_output(item['output'], tools.get(item.get('call_id')), workspace)}
            # The client mints msg_<UUID> IDs for bootstrap context, tool schemas and prompts.
            # Their contents and ordered positions still participate in the signature.
            if ((item.get('role') in ('developer', 'system', 'user') or kind == 'additional_tools')
                    and re.fullmatch(r'(?:[a-z_]+_)?' + UUID, str(item.get('id', '')))):
                item = {**item, 'id': '<client-item>'}
            # Native Codex mints an fco_<UUID> wrapper ID for the local result.
            # call_id links that result to the precise model-selected command.
            if kind == 'function_call_output' and re.fullmatch('fco_' + UUID, str(item.get('id', ''))):
                item = {**item, 'id': '<client-result>'}
            if kind == 'reasoning':
                item = _public_objects(item)
            inputs.append(_digest(_context(item, workspace)))
        input_type = 'items'
    parts = {'fields': fields, 'input': inputs, 'input_type': input_type}
    return {**parts, 'sha256': _digest(parts)}


def signature_differences(actual, expected):
    """Report safe field names and zero-based item positions, without printing input."""
    if actual == expected:
        return []
    fields = sorted(set(actual['fields']) | set(expected['fields']))
    diff = [k for k in fields if actual['fields'].get(k) != expected['fields'].get(k)]
    if actual['input_type'] != expected['input_type']:
        diff.append('input_type')
    if len(actual['input']) != len(expected['input']):
        diff.append('input_length')
    diff.extend(f'input[{i}]' for i, (a, b) in enumerate(zip(actual['input'], expected['input'])) if a != b)
    return diff or ['signature']


def _validate_signature(sig):
    if not isinstance(sig, dict) or set(sig) != {'sha256','fields','input','input_type'}:
        raise TapeError('invalid request signature')
    if (not isinstance(sig['fields'], dict) or set(sig['fields']) - (KNOWN_FIELDS | {'other_fields','prompt_cache_key'})
            or not isinstance(sig['input'], list) or sig['input_type'] not in ('text', 'items')):
        raise TapeError('invalid request signature components')
    for value in [*sig['fields'].values(), *sig['input']]:
        if not isinstance(value, str) or not HEX_DIGEST.fullmatch(value):
            raise TapeError('invalid request digest')
    if sig['sha256'] != _digest({k: v for k, v in sig.items() if k != 'sha256'}):
        raise TapeError('request signature digest mismatch')


def frame_bytes(exchange):
    for frame in exchange['frames']:
        if set(frame) == {'offset_ns', 'data'} and isinstance(frame['data'], str):
            data = frame['data'].encode('utf-8')
        elif set(frame) == {'offset_ns', 'base64'} and isinstance(frame['base64'], str):
            try:
                data = base64.b64decode(frame['base64'], validate=True)
            except ValueError as exc:
                raise TapeError('invalid encoded stream frame') from exc
        else:
            raise TapeError('invalid stream frame')
        yield frame['offset_ns'], data


def _valid_offset(n):
    return type(n) is int and 0 <= n <= MAX_REQUEST_NS


def _validate_stream(data):
    try:
        sse = data.decode('utf-8').replace('\r\n','\n').replace('\r','\n')
    except UnicodeError as exc:
        raise TapeError('invalid SSE encoding') from exc
    if not sse.endswith('\n\n'):
        raise TapeError('incomplete SSE frame')
    started = completed = done = False
    for block in sse.split('\n\n'):
        lines = block.split('\n')
        parts = [line[5:].removeprefix(' ') for line in lines if line.startswith('data:')]
        if not parts:
            continue  # SSE comment or keepalive.
        payload = '\n'.join(parts)
        if payload == '[DONE]':
            if not completed or done:
                raise TapeError('unexpected SSE end marker')
            done = True
            continue
        if completed or done:
            raise TapeError('event after completed stream')
        try:
            event = json.loads(payload)
        except ValueError as exc:
            raise TapeError('invalid SSE event JSON') from exc
        if not isinstance(event, dict):
            raise TapeError('invalid SSE event')
        if _public_event(event) != event:
            raise TapeError('unprojected private response field in tape')
        kind = event.get('type')
        if kind in ('error','response.failed','response.incomplete','response.cancelled'):
            raise TapeError('unsuccessful model response')
        if kind == 'response.created':
            if started:
                raise TapeError('duplicate response.created')
            started = True
        elif kind == 'response.completed':
            if not started or not isinstance(event.get('response'), dict):
                raise TapeError('unmatched response.completed')
            completed = True
    if not completed:
        raise TapeError('missing response.completed')


def _validate_exchange(exchange):
    if not isinstance(exchange, dict) or set(exchange) != {'request','headers_ns','frames','response_sha256'}:
        raise TapeError('invalid exchange')
    _validate_signature(exchange['request'])
    if not _valid_offset(exchange['headers_ns']) or not isinstance(exchange['frames'], list):
        raise TapeError('invalid response timing')
    previous = exchange['headers_ns']
    stream = bytearray()
    for offset, frame in frame_bytes(exchange):
        if not _valid_offset(offset) or offset < previous or not frame:
            raise TapeError('unordered or empty response frame')
        previous = offset
        if len(stream) + len(frame) > MAX_STREAM_BYTES:
            raise TapeError('response exceeds tape limit')
        stream.extend(frame)
    if hashlib.sha256(stream).hexdigest() != exchange['response_sha256']:
        raise TapeError('response content digest mismatch')
    _validate_stream(stream)


def make_exchange(signature, frames, headers_ns=0):
    encoded = []
    digest = hashlib.sha256()
    total = 0
    for offset, payload in frames:
        payload = project_frame(payload)
        total += len(payload)
        if total > MAX_STREAM_BYTES:
            raise TapeError('response exceeds tape limit')
        digest.update(payload)
        try:
            frame = {'data': payload.decode('utf-8')}
        except UnicodeDecodeError:
            frame = {'base64': base64.b64encode(payload).decode('ascii')}
        encoded.append({'offset_ns': offset, **frame})
    exchange = {'request': signature, 'headers_ns': headers_ns, 'frames': encoded,
                'response_sha256': digest.hexdigest()}
    _validate_exchange(exchange)
    return exchange


def _validate_tape(tape):
    if not isinstance(tape, dict) or set(tape) != {'version','workload','exchanges'}:
        raise TapeError('invalid tape structure')
    if type(tape['version']) is not int or tape['version'] != VERSION or tape['workload'] not in WORKLOAD_NAMES:
        raise TapeError('unsupported tape version or workload')
    if not isinstance(tape['exchanges'], list) or not tape['exchanges'] or len(tape['exchanges']) > 128:
        raise TapeError('invalid tape exchange count')
    for exchange in tape['exchanges']:
        _validate_exchange(exchange)


def load_tape(path):
    path = Path(path)
    if path.stat().st_size > MAX_TAPE_BYTES:
        raise TapeError('tape exceeds size limit')
    with path.open(encoding='utf-8') as f:
        tape = json.load(f)
    _validate_tape(tape)
    return tape


def write_tape(path, workload, exchanges):
    """Publish a validated tape atomically, without overwriting an existing recording."""
    tape = {'version': VERSION, 'workload': workload, 'exchanges': exchanges}
    _validate_tape(tape)
    path = Path(path)
    payload = json.dumps(tape, ensure_ascii=False, indent=2).encode() + b'\n'
    if len(payload) > MAX_TAPE_BYTES:
        raise TapeError('tape exceeds size limit')
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp_path = Path(tmp.name)
        try:
            tmp.write(payload)
            tmp.flush()
            os.link(tmp_path, path)
        finally:
            tmp_path.unlink()
