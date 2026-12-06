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
from replay_http_treatment import private_treatment, validate_treatment
from replay_private_controls import (MODERATION, is_archivable_control_event, is_private_control_event,
                                     private_archive_rejection, private_tape_location)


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
HOSTED_SIGNATURE = 'hosted-provider-items-v1'
PUBLIC_API_SIGNATURE = 'openai-responses-api-v1'
ITEM_METADATA = 'internal_chat_message_metadata_passthrough'
CONTROL_ITEM_ID = re.compile(r'[A-Za-z0-9_.:-]{1,256}\Z')
MODEL_HEADER = re.compile(r'(?:gpt-[a-z0-9][a-z0-9.-]*|o[1-9](?:-[a-z0-9.-]+)?)\Z')
RESPONSE_ECHO_FIELDS = {'instructions', 'input', 'metadata', 'tools', 'user', 'safety_identifier',
                        'prompt_cache_key', 'prompt', 'client_metadata', 'conversation', 'conversation_id',
                        'thread_id', 'session_id', 'account_id', 'organization_id', 'project_id',
                        'previous_response_id'}


# Only the public Responses event families used by the synchronous text/local-tool
# pilot. In particular, the pinned Codex client ignores response.refusal.delta.
API_LIFECYCLE = {'response.created': 'in_progress', 'response.in_progress': 'in_progress',
                 'response.queued': 'queued', 'response.completed': 'completed'}
API_STREAM_FIELDS = {
    'output_item': {'item'}, 'content_part': {'content_index', 'part'},
    'output_text': {'content_index', 'text', 'delta', 'logprobs'},
    'function_call_arguments': {'name', 'arguments', 'delta'},
    'custom_tool_call_input': {'input', 'delta'},
    'reasoning_summary_part': {'summary_index', 'part'},
    'reasoning_summary_text': {'summary_index', 'text', 'delta'},
    'reasoning_text': {'content_index', 'text', 'delta'},
}
API_RESPONSE_FIELDS = set("""
    id object created_at completed_at error incomplete_details instructions metadata model output
    parallel_tool_calls temperature tool_choice tools top_p background conversation max_output_tokens
    max_tool_calls previous_response_id prompt prompt_cache_key prompt_cache_retention reasoning
    safety_identifier service_tier status store text tool_usage top_logprobs truncation usage user
    access_programs input_transformations moderation image prompt_cache_diagnostics prompt_cache_options
    frequency_penalty presence_penalty billing reasoning_effort input content_filters
""".split())
# Public SDK types omit a few fields present in OpenAI's own HTTP examples
# and Cookbook response dumps. Bound their actual wire shapes below.
API_EVENT_FIELDS = {'type', 'sequence_number', 'response', 'obfuscation'}
API_DIAGNOSTIC_FIELDS = (API_RESPONSE_FIELDS | API_EVENT_FIELDS | KNOWN_FIELDS |
                         {'response_id', 'content_filter_results', 'prompt_filter_results', 'safety_buffering',
                          'guardian', 'guardian_assessment', 'refusal', 'finish_reason', 'seed', 'system_fingerprint'})
API_TECHNICAL_WORDS = frozenset("""
    api audio billing cache cached caching calls completion compression configuration context count data default
    detail details duration effort encoding event events field filter filters format frequency generation headers
    image index input latency limit limits log logprobs max metadata metric metrics milliseconds mode model ms
    options output parallel part penalty phase presence processing prompt rate reasoning request response result
    results retention sampling schema seconds sequence service status stream streaming summary text tier time
    timing token tokens tool tools total usage version window
""".split())
API_JSON_KINDS = {type(None): 'null', bool: 'boolean', int: 'number', float: 'number', str: 'string',
                  list: 'array', dict: 'object'}
# A null count/duration has no measurement to interpret. Keep these narrowly
# named optional metrics verbatim. An unknown populated field still needs review.
API_NULL_METRIC = re.compile(r'(?:cache|input|model|output|request|response|service)_'
                             r'(?:duration_ms|latency_ms|token_count|tokens)\Z')


def _diagnostic_name(name):
    if not isinstance(name, str):
        return False
    if name in API_DIAGNOSTIC_FIELDS:
        return True
    words = name.split('_')
    return len(name) <= 40 and 2 <= len(words) <= 4 and all(w in API_TECHNICAL_WORDS for w in words)


def safe_api_schema_shape(value):
    """Check the bounded, values-free owner diagnostic before writing private evidence."""
    if not isinstance(value, dict) or set(value) != {'event', 'layer', 'fields', 'value_kinds',
                                                    'other_kinds', 'other_field_count'}:
        return False
    fields, kinds, other = value['fields'], value['value_kinds'], value['other_kinds']
    labels = tuple(API_JSON_KINDS.values())
    return (isinstance(value['event'], str) and value['event'] in API_LIFECYCLE
            and value['layer'] in ('event', 'response') and isinstance(fields, list) and len(fields) <= 8
            and all(_diagnostic_name(f) for f in fields) and sorted(set(fields)) == fields
            and isinstance(kinds, list) and len(kinds) == len(fields) and all(k in labels for k in kinds)
            and isinstance(other, dict) and all(k in labels and type(n) is int and 1 <= n <= 255
                                                for k, n in other.items())
            and type(value['other_field_count']) is int and value['other_field_count'] == min(255, sum(other.values())))


def _schema_error(reason, event, layer, obj, keys):
    exc = TapeError(reason)
    fields = sorted(k for k in keys if _diagnostic_name(k))[:8]
    other = {}
    for k in keys:
        if k not in fields:
            kind = API_JSON_KINDS[type(obj[k])]
            other[kind] = min(255, other.get(kind, 0) + 1)
    exc.api_schema_shape = {'event': event, 'layer': layer, 'fields': fields,
                            'value_kinds': [API_JSON_KINDS[type(obj[k])] for k in fields],
                            'other_field_count': min(255, sum(other.values())), 'other_kinds': other}
    return exc


def _valid_legacy_response_field(name, value):
    if value is None:
        return True
    if name in ('frequency_penalty', 'presence_penalty'):
        return type(value) in (int, float) and -2 <= value <= 2
    if name == 'billing':
        return value == {'payer': 'developer'}
    if name == 'reasoning_effort':
        return value in ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max')
    if name == 'input':
        return value == []  # Never copy a prompt-bearing echo to an API tape.
    return False
API_ITEM_FIELDS = {
    'message': {'content', 'role', 'phase'},
    'reasoning': {'content', 'summary', 'encrypted_content'},
    'function_call': {'call_id', 'name', 'arguments', 'namespace', 'caller', 'async'},
    'custom_tool_call': {'call_id', 'name', 'input', 'namespace', 'caller', 'async'},
}


def _api_part(part, expected):
    if isinstance(part, dict) and part.get('type') == 'refusal':
        raise TapeError('public API response refused')
    if not isinstance(part, dict) or part.get('type') != expected or not isinstance(part.get('text'), str):
        raise TapeError('unsupported public API content part')
    allowed = {'type', 'text', 'annotations', 'logprobs'} if expected == 'output_text' else {'type', 'text'}
    if set(part) - allowed or part.get('annotations') or part.get('logprobs'):
        raise TapeError('unsupported public API content part')
    if expected == 'reasoning_text' and part['text']:
        raise TapeError('unsupported raw reasoning content')


def _api_item(item):
    kind = item.get('type') if isinstance(item, dict) else None
    if not isinstance(kind, str) or kind not in API_ITEM_FIELDS:
        raise TapeError('unsupported public API output item')
    if (set(item) - (API_ITEM_FIELDS[kind] | {'type', 'id', 'status'})
            or item.get('status') not in (None, 'completed', 'in_progress')
            or item.get('caller') not in (None, {'type': 'direct'})
            or item.get('async') not in (None, False)):
        raise TapeError('unsupported public API output item')
    for field, expected in (('content', 'output_text' if kind == 'message' else 'reasoning_text'),
                            ('summary', 'summary_text')):
        parts = item.get(field)
        if parts is not None:
            if not isinstance(parts, list):
                raise TapeError('unsupported public API content part')
            for part in parts:
                _api_part(part, expected)


def validate_public_api_event(event):
    """Reject unsupported controls before delivery, projection, or acceptance as a successful trace."""
    kind = event.get('type') if isinstance(event, dict) else None
    if not isinstance(kind, str):
        raise TapeError('invalid public API event')
    if kind.startswith('response.refusal.'):
        raise TapeError('public API response refused')
    if kind in ('error', 'response.failed', 'response.incomplete', 'response.canceled', 'response.cancelled'):
        raise TapeError('unsuccessful model response')
    common = {'type', 'sequence_number'}
    if kind in API_LIFECYCLE:
        response = event.get('response')
        unexpected = set(event) - API_EVENT_FIELDS
        if unexpected:
            raise _schema_error('unsupported public API lifecycle event fields', kind, 'event', event, unexpected)
        if 'obfuscation' in event and (not isinstance(event['obfuscation'], str) or
                not re.fullmatch(r'[A-Za-z0-9+/=]{0,256}', event['obfuscation'])):
            raise _schema_error('invalid public API response field', kind, 'event', event, {'obfuscation'})
        if not isinstance(response, dict):
            raise _schema_error('invalid public API response object', kind, 'event', event, {'response'} & event.keys())
        unexpected = {k for k in response.keys() - API_RESPONSE_FIELDS
                      if response[k] is not None or not API_NULL_METRIC.fullmatch(k)}
        if unexpected:
            raise _schema_error('unsupported public API response fields', kind, 'response', response, unexpected)
        # The SDK declares status optional. The named lifecycle event and its
        # response ID identify completion; a supplied contradictory status vetoes it.
        if (not isinstance(response.get('id'), str) or not response['id']
                or response.get('status') not in (None, API_LIFECYCLE[kind]) or response.get('error') is not None
                or response.get('incomplete_details') is not None):
            raise TapeError('unsuccessful model response')
        controls = {k for k in ('moderation', 'input_transformations', 'metadata')
                    if response.get(k) not in (None, {}, [])}
        if response.get('access_programs') not in (None, {}, [], {'cyber': 'standard'}):
            controls.add('access_programs')
        if response.get('content_filters') is not None:
            controls.add('content_filters')
        if controls:
            raise _schema_error('unsupported public API response control', kind, 'response', response, controls)
        malformed = {k for k in ('billing', 'frequency_penalty', 'presence_penalty', 'input', 'reasoning_effort')
                     if not _valid_legacy_response_field(k, response.get(k))}
        if malformed:
            raise _schema_error('invalid public API response field', kind, 'response', response, malformed)
        output = response.get('output', [])
        if not isinstance(output, list):
            raise TapeError('unsupported public API output item')
        for item in output:
            _api_item(item)
        return
    segments = kind.split('.')
    if len(segments) != 3 or segments[0] != 'response' or segments[1] not in API_STREAM_FIELDS:
        raise TapeError('unsupported public API event')
    _, family, verb = segments
    first_verb = 'added' if family in ('output_item', 'content_part', 'reasoning_summary_part') else 'delta'
    fields = common | {'item_id', 'output_index', 'obfuscation'} | API_STREAM_FIELDS[family]
    if verb not in (first_verb, 'done') or set(event) - fields or event.get('logprobs'):
        raise TapeError('unsupported public API event')
    if family == 'output_item':
        _api_item(event.get('item'))
    elif family in ('content_part', 'reasoning_summary_part'):
        _api_part(event.get('part'), 'summary_text' if family == 'reasoning_summary_part' else 'output_text')
    elif family == 'reasoning_text' and (event.get('text') or event.get('delta')):
        raise TapeError('unsupported raw reasoning content')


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


def _public_objects(value, *, strip_item_metadata=True):
    """Copy only transformed JSON branches. A completed event can repeat its earlier items."""
    if isinstance(value, list):
        return [_public_objects(child, strip_item_metadata=strip_item_metadata) for child in value]
    if not isinstance(value, dict):
        return value
    if value.get('type') == 'reasoning_text' and value.get('text') not in ('', None):
        raise TapeError('unsupported raw reasoning content')
    if value.get('type') == 'reasoning' and value.get('content'):
        parts = value['content']
        if not isinstance(parts, list) or any(not isinstance(p, dict) or p.get('type') not in ('reasoning_text', 'text')
                or set(p) - {'type', 'text'} or p.get('text') not in ('', None) for p in parts):
            raise TapeError('unsupported raw reasoning content')
    result = {}
    for key, child in value.items():
        if key in OPAQUE_REASONING_FIELDS:
            result[key] = _reasoning_marker(child)
        elif key == 'encrypted_function_args' and child not in (None, []):
            # Native calls have plaintext JSON arguments alongside an optional array
            # of opaque companions. Never remove or substitute the executable JSON.
            if (value.get('type') != 'function_call' or not isinstance(child, list)
                    or any(not isinstance(v, str) or not v for v in child)
                    or not isinstance(value.get('arguments'), str)):
                raise TapeError('unsupported encrypted function arguments')
            try:
                arguments = json.loads(value['arguments'])
            except ValueError:
                raise TapeError('unsupported encrypted function arguments') from None
            if not isinstance(arguments, dict):
                raise TapeError('unsupported encrypted function arguments')
            result[key] = [_reasoning_marker(v) for v in child]
        elif strip_item_metadata and key == ITEM_METADATA and child:
            result[key] = {}
        else:
            result[key] = _public_objects(child, strip_item_metadata=strip_item_metadata)
    return result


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


def _public_control(event):
    """Preserve a native, non-reviewing action assessment without copying opaque account metadata."""
    metadata = event.get('metadata')
    if event.get('safety_buffering') or isinstance(metadata, dict) and metadata.get('type') == 'safety_buffering':
        raise TapeError('unsupported provider safety buffering metadata')
    if not isinstance(metadata, dict):
        return None
    if metadata.get('openai_verification_recommendation'):
        raise TapeError('unsupported provider verification metadata')
    if metadata.get('openai_chatgpt_moderation_metadata'):
        raise TapeError('unsupported provider moderation metadata')
    if metadata.get('safety_buffering') or metadata.get('guardian_assessment'):
        raise TapeError('unsupported provider control metadata')
    guardian = metadata.get('guardian')
    if not guardian:
        return None
    if (event.get('type') != 'response.metadata' or not isinstance(guardian, dict)
            or guardian.get('requires_review') is not False
            or not isinstance(guardian.get('item_id'), str) or not isinstance(event.get('response_id'), str)
            or not CONTROL_ITEM_ID.fullmatch(guardian['item_id']) or not CONTROL_ITEM_ID.fullmatch(event['response_id'])):
        raise TapeError('unsupported provider guardian metadata')
    # The pinned native parser reads just these fields, and the enclosing
    # response ID. The stream validator binds both IDs to this exchange.
    return {'guardian': {key: guardian[key] for key in ('item_id', 'requires_review')}}


def _public_event(event):
    if not isinstance(event, dict):
        raise TapeError('invalid SSE event')
    kind = event.get('type', '')
    if (not isinstance(kind, str) or 'encrypted' in kind or 'reasoning_signature' in kind
            or kind.startswith('response.reasoning_text.') and (kind not in ('response.reasoning_text.delta',
                'response.reasoning_text.done') or set(event) - {'type', 'delta', 'text', 'item_id', 'output_index',
                'content_index', 'sequence_number'} or event.get('text') or event.get('delta'))):
        raise TapeError('unsupported streamed private response field')
    control = _public_control(event)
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
        if control is not None:
            output['metadata'] = control
    response = output.get('response')
    if isinstance(response, dict):
        if 'headers' in response:
            response['headers'] = public_model_headers(response['headers'])
        for field in RESPONSE_ECHO_FIELDS:
            if response.get(field):
                del response[field]
    return output


def _project_private_event(event):
    # The pinned decoder exposes this object to the client as JSON. Preserve it
    # verbatim as a value, independently of the allowlisted public envelope.
    # In particular a Guardian assessment still takes the normal public checks.
    metadata = event['metadata']
    envelope = {**event, 'metadata': {k: v for k,v in metadata.items() if k != MODERATION}}
    if 'guardian' in envelope['metadata'] and not envelope['metadata']['guardian']:
        raise TapeError('unsupported provider guardian metadata')
    output = _public_event(envelope)
    output['metadata'] = {**output.get('metadata', {}), MODERATION: metadata[MODERATION]}
    return output


def _private_pairs(pairs):
    # An ignored duplicate key could conceal arbitrary text in the original
    # bytes of an otherwise allowed private presentation envelope.
    result = {}
    for key, value in pairs:
        if key in result:
            raise TapeError('duplicate private control field')
        result[key] = value
    return result


def project_frame(frame, *, private_controls=False, public_api=False):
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
            event = json.loads(payload, object_pairs_hook=_private_pairs if private_controls or public_api else None)
        except ValueError:
            continue  # Includes [DONE] and frames that split the JSON payload.
        if public_api:
            validate_public_api_event(event)
        reason = private_archive_rejection(event) if private_controls else None
        if private_controls and reason is None:
            # Preserve this native event exactly. Never pass extra SSE fields or comments
            # that might contain an account identifier along with the presentation hint.
            for line in fields[::2]:
                if line and not line.startswith('data:') and line not in ('event: response.metadata', 'event:response.metadata'):
                    raise TapeError('invalid private control frame')
            public = _project_private_event(event)
        else:
            try:
                public = _public_event(event)
            except TapeError as exc:
                if private_controls and str(exc) == 'unsupported provider moderation metadata':
                    # Bind the reason to this received event, not another frame
                    # with the same SSE event name in the delivered stream.
                    exc.private_moderation_rejection = reason
                raise
        if public == event:
            continue
        fields[positions[0]] = 'data: ' + json.dumps(public, ensure_ascii=False, separators=(',', ':'))
        for i in positions[1:]:
            fields[i] = ':'
        blocks[n] = ''.join(fields)
        changed = True
    return ''.join(blocks).encode() if changed else frame


def request_signature(body, workspace=None, *, hosted=False, public_api=False):
    """Fingerprint the ordered input, tool associations and all semantic request fields."""
    if not isinstance(body, dict) or not isinstance(body.get('input'), (str, list)):
        raise TapeError('expected a Responses request with input')
    hosted = hosted or public_api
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
            # Codex creates an ID for each local result. The separate call_id
            # binds the complete result to the recorded model-selected call.
            result_id = str(item.get('id', ''))
            if ((kind == 'function_call_output' and re.fullmatch('fco_' + UUID, result_id)) or
                    (hosted and kind == 'custom_tool_call_output' and re.fullmatch('ctco_' + UUID, result_id))):
                item = {**item, 'id': '<client-result>'}
            if hosted and ITEM_METADATA in item and isinstance(item[ITEM_METADATA], dict):
                # Codex mints a turn ID and creation time when the portable item
                # omits them. All other request-side metadata still affects matching.
                item = dict(item)
                nonvolatile = {k: v for k, v in item.pop(ITEM_METADATA).items()
                               if k not in ('turn_id', 'create_time', 'content_token_count')}
                if nonvolatile:
                    item[ITEM_METADATA] = nonvolatile
            if hosted or kind == 'reasoning':
                item = _public_objects(item, strip_item_metadata=False)
            inputs.append(_digest(_context(item, workspace)))
        input_type = 'items'
    parts = {'fields': fields, 'input': inputs, 'input_type': input_type}
    if hosted:
        parts['normalization'] = PUBLIC_API_SIGNATURE if public_api else HOSTED_SIGNATURE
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
    if not isinstance(sig, dict):
        raise TapeError('invalid request signature')
    keys = {'sha256', 'fields', 'input', 'input_type'}
    if set(sig) != keys and (set(sig) != keys | {'normalization'} or
                             sig['normalization'] not in (HOSTED_SIGNATURE, PUBLIC_API_SIGNATURE)):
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


def _validate_stream(data, *, private_controls=False, archive=False, public_api=False):
    try:
        sse = data.decode('utf-8').replace('\r\n','\n').replace('\r','\n')
    except UnicodeError as exc:
        raise TapeError('invalid SSE encoding') from exc
    if not sse.endswith('\n\n'):
        raise TapeError('incomplete SSE frame')
    private_level = 0  # 0 = public, 1 = private executable, 2 = private audit only
    presentation_response_ids = set()
    api_response_id = None
    started = completed = done = False
    guardian_bindings = set()
    action_items = set()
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
            event = json.loads(payload, object_pairs_hook=_private_pairs if private_controls or public_api else None)
        except ValueError as exc:
            raise TapeError('invalid SSE event JSON') from exc
        if not isinstance(event, dict):
            raise TapeError('invalid SSE event')
        if public_api:
            validate_public_api_event(event)
            if any(line[6:].strip() != event['type'] for line in lines if line.startswith('event:')):
                raise TapeError('invalid public API event')
            if event['type'] in API_LIFECYCLE:
                response_id = event['response']['id']
                if api_response_id is not None and response_id != api_response_id:
                    raise TapeError('unsupported public API response envelope')
                api_response_id = response_id
        if private_controls and is_archivable_control_event(event):
            if any(line and not line.startswith('data:') and line not in ('event: response.metadata', 'event:response.metadata')
                   for line in lines):
                raise TapeError('invalid private control frame')
            if _project_private_event(event) != event:
                raise TapeError('invalid private control frame')
            replayable = is_private_control_event(event)
            if not archive and not replayable:
                raise TapeError('private control requires offline review')
            private_level = max(private_level, 1 if replayable else 2)
            if event.get('response_id'):
                presentation_response_ids.add(event['response_id'])
        elif _public_event(event) != event:
            raise TapeError('unprojected private response field in tape')
        kind = event.get('type')
        if kind == 'response.metadata' and isinstance(event.get('metadata'), dict) and event['metadata'].get('guardian'):
            guardian_bindings.add((event['response_id'], event['metadata']['guardian']['item_id']))
        if kind == 'response.output_item.done':
            item = event.get('item')
            if isinstance(item, dict) and item.get('type') in ('function_call', 'custom_tool_call', 'local_shell_call'):
                if isinstance(item.get('id'), str):
                    action_items.add(item['id'])
        if kind in ('error','response.failed','response.incomplete','response.cancelled'):
            raise TapeError('unsuccessful model response')
        if kind == 'response.created':
            if started:
                raise TapeError('duplicate response.created')
            started = True
        elif kind == 'response.completed':
            response = event.get('response')
            if not isinstance(response, dict):
                raise TapeError('unmatched response.completed')
            # Native Responses SSE can begin with output items, or even just
            # completion. The terminal response ID identifies it in that form.
            if not started and (not isinstance(response.get('id'), str) or not response['id']):
                raise TapeError('unmatched response.completed')
            if any(rid != response.get('id') or iid not in action_items for rid, iid in guardian_bindings):
                raise TapeError('unsupported provider guardian metadata')
            if presentation_response_ids and presentation_response_ids != {response.get('id')}:
                raise TapeError('private control response mismatch')
            completed = True
    if not completed:
        raise TapeError('missing response.completed')
    return private_level


def _validate_exchange(exchange, *, private_controls=False, archive=False):
    required = {'request', 'headers_ns', 'frames', 'response_sha256'}
    if not isinstance(exchange, dict) or set(exchange) not in (required, required | {'http_safety_treatment'}):
        raise TapeError('invalid exchange')
    treatment_level = 0
    if 'http_safety_treatment' in exchange:
        treatment = exchange['http_safety_treatment']
        if not validate_treatment(treatment, private_controls=private_controls):
            raise TapeError('invalid exchange')
        # The response may contain only public SSE events while the native
        # HTTP routing label still makes this entire tape owner-only.
        treatment_level = int(private_treatment(treatment))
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
    public_api = exchange['request'].get('normalization') == PUBLIC_API_SIGNATURE
    return max(treatment_level, _validate_stream(stream, private_controls=private_controls, archive=archive,
                                                 public_api=public_api))


def make_exchange(signature, frames, headers_ns=0, *, private_controls=False, http_safety_treatment=None):
    _validate_signature(signature)
    public_api = signature.get('normalization') == PUBLIC_API_SIGNATURE
    encoded = []
    digest = hashlib.sha256()
    total = 0
    for offset, payload in frames:
        payload = project_frame(payload, private_controls=private_controls, public_api=public_api)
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
    if http_safety_treatment is not None:
        exchange["http_safety_treatment"] = http_safety_treatment
    _validate_exchange(exchange, private_controls=private_controls, archive=private_controls)
    return exchange


def _validate_tape(tape, *, private_controls=False, archive=False):
    if not isinstance(tape, dict):
        raise TapeError('invalid tape structure')
    visibility = tape.get('visibility')
    if visibility == 'private_archive_only' and not archive:
        raise TapeError('private control requires offline review')
    private = private_controls and tape.get('version') == 2 and visibility in ('private_provider_controls','private_archive_only')
    keys = {'version', 'workload', 'exchanges'}
    if set(tape) != (keys | {'visibility'} if private else keys):
        raise TapeError('invalid tape structure')
    if type(tape['version']) is not int or tape['version'] != (2 if private else VERSION) or tape['workload'] not in WORKLOAD_NAMES:
        raise TapeError('unsupported tape version or workload')
    if not isinstance(tape['exchanges'], list) or not tape['exchanges'] or len(tape['exchanges']) > 128:
        raise TapeError('invalid tape exchange count')
    level = 0
    for exchange in tape['exchanges']:
        level = max(level, _validate_exchange(exchange, private_controls=private, archive=archive))
    expected = {0:None, 1:'private_provider_controls', 2:'private_archive_only'}
    if visibility != expected[level]:
        raise TapeError('invalid tape visibility')


def _read_tape(path, *, private_controls, archive):
    path = Path(path)
    if path.stat().st_size > MAX_TAPE_BYTES:
        raise TapeError('tape exceeds size limit')
    with path.open(encoding='utf-8') as f:
        tape = json.load(f)
    if private_controls and isinstance(tape, dict) and tape.get('version') == 2:
        if not private_tape_location(path, reading=True):
            raise TapeError('invalid private tape location')
    _validate_tape(tape, private_controls=private_controls, archive=archive)
    return tape


def load_tape(path, *, private_controls=False):
    """Execution path. The verifier recomputes the private disposition from the retained data."""
    return _read_tape(path, private_controls=private_controls, archive=False)


def load_tape_for_private_audit(path):
    """Owner-only archive inspection; callers must never forward data from this function."""
    return _read_tape(path, private_controls=True, archive=True)


def write_tape(path, workload, exchanges, *, private_controls=False):
    """Publish a validated tape atomically, without overwriting an existing recording."""
    tape = {'version': VERSION, 'workload': workload, 'exchanges': exchanges}
    path = Path(path)
    if private_controls:
        level = 0
        for exchange in exchanges:
            level = max(level, _validate_exchange(exchange, private_controls=True, archive=True))
        if level:
            if not private_tape_location(path, reading=False):
                raise TapeError('invalid private tape location')
            tape.update(version=2, visibility='private_archive_only' if level == 2 else 'private_provider_controls')
    _validate_tape(tape, private_controls=private_controls, archive=private_controls)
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
