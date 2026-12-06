"""Private handling for a documented, non-authorizing Codex UI event."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat


from replay_private_screen import private_moderation_payload_ok, private_moderation_payload_storable


MODERATION = 'openai_chatgpt_moderation_metadata'


ARCHIVE_REJECTION_CODES = frozenset((
    'event_shape', 'extra_envelope_fields', 'metadata_shape', 'extra_metadata_fields',
    'moderation_value_kind', 'payload_not_storable', 'invalid_event_identity',
))


def private_archive_rejection(event):
    """First failed storage predicate. The finite codes carry no provider data."""
    if not isinstance(event, dict) or event.get('type') != 'response.metadata':
        return 'event_shape'
    if set(event) - {'type', 'metadata', 'sequence_number', 'response_id', 'headers', 'obfuscation'}:
        return 'extra_envelope_fields'
    meta = event.get('metadata')
    if not isinstance(meta, dict):
        return 'metadata_shape'
    if set(meta) - {MODERATION, 'guardian'}:
        return 'extra_metadata_fields'
    value = meta.get(MODERATION)
    if not isinstance(value, dict):
        return 'moderation_value_kind'
    if not private_moderation_payload_storable(value):
        return 'payload_not_storable'
    if 'response_id' in event and (not isinstance(event['response_id'], str)
            or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_:-]{0,159}', event['response_id'])):
        return 'invalid_event_identity'
    seq = event.get('sequence_number', 0)
    if type(seq) is not int or not 0 <= seq < 2**63:
        return 'invalid_event_identity'
    return None


def is_archivable_control_event(event):
    """Identify the native metadata envelope without interpreting it as authorization."""
    return private_archive_rejection(event) is None


def is_private_control_event(event):
    """Executable subset for the pinned headless Codex reader; an archive may hold more.

    In v0.169.0 core reads final_answer_moderation, and the TUI reads safety_block
    and safety_recourse. None is used as the source of tool authorization. Those
    active controls and contexts requiring fresh action stay quarantined here.
    Public Guardian handling checks its independent action and response identity.
    """
    return (is_archivable_control_event(event) and
            private_moderation_payload_ok(event['metadata'][MODERATION]))


def moderation_frame_digest(frame):
    """Bind the full exact native JSON value when only other envelope fields are projected."""
    data = b'\n'.join(line[5:].lstrip(b' ') for line in frame.splitlines() if line.startswith(b'data:'))
    if not data or data == b'[DONE]':
        return None
    try:
        event = json.loads(data)
    except (ValueError, UnicodeError):
        return None
    if not is_archivable_control_event(event):
        return None
    encoded = json.dumps(event['metadata'][MODERATION], sort_keys=True, ensure_ascii=False,
                         separators=(',', ':'), allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def item_metadata_frame_digest(frame):
    """Bind private typed-item annotations to output positions and their original actions."""
    from replay_api_annotations import TYPED_ANNOTATION_ITEMS

    data = b'\n'.join(line[5:].lstrip(b' ') for line in frame.splitlines() if line.startswith(b'data:'))
    if not data or data == b'[DONE]':
        return None
    event = json.loads(data)
    if event.get('type') in ('response.output_item.added', 'response.output_item.done'):
        items = [(event.get('output_index'), event.get('item'))]
    else:
        response = event.get('response')
        items = enumerate(response.get('output') or []) if isinstance(response, dict) else ()
    values = []
    for index, item in items:
        if not isinstance(item, dict) or item.get('type') not in TYPED_ANNOTATION_ITEMS:
            continue
        metadata = item.get('metadata')
        if not isinstance(metadata, dict) or not metadata:
            continue
        if item['type'] == 'message':
            if item.get('role') == 'assistant':
                values.append([index, metadata])  # Preserve the digest of earlier message-only recordings.
        else:
            identity = {key: item[key] for key in ('type', 'id', 'call_id', 'name', 'namespace', 'arguments', 'input')
                        if key in item}
            values.append([index, identity, metadata])
    if not values:
        return None
    encoded = json.dumps(values, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


message_metadata_frame_digest = item_metadata_frame_digest


def private_tape_location(path, *, reading):
    """Keep a private tape in a real user-owned 0700 directory outside a Git checkout."""
    path = Path(path).absolute()
    folder = path.parent
    for ancestor in (folder, *folder.parents):
        git = ancestor / '.git'
        if git.is_file() or (git / 'HEAD').is_file():
            return False
    info = folder.lstat()
    if (not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700
            or folder != folder.resolve() or (os.geteuid() != 0 and info.st_uid != os.geteuid())):
        return False
    if reading:
        file_info = path.lstat()
        return (stat.S_ISREG(file_info.st_mode) and stat.S_IMODE(file_info.st_mode) == 0o600
                and file_info.st_uid == info.st_uid and file_info.st_nlink == 1)
    return True
