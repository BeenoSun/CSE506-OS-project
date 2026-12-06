"""Private handling for a documented, non-authorizing Codex UI event."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat


from replay_private_screen import private_moderation_payload_ok, private_moderation_payload_storable


MODERATION = 'openai_chatgpt_moderation_metadata'


def is_archivable_control_event(event):
    """Identify the native metadata envelope, without interpreting a private control as authorization."""
    if not isinstance(event, dict) or event.get('type') != 'response.metadata':
        return False
    if set(event) - {'type', 'metadata', 'sequence_number', 'response_id', 'headers', 'obfuscation'}:
        return False
    meta = event.get('metadata')
    if not isinstance(meta, dict) or set(meta) - {MODERATION, 'guardian'}:
        return False
    if not private_moderation_payload_storable(meta.get(MODERATION)):
        return False
    if 'response_id' in event and (not isinstance(event['response_id'], str)
            or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_:-]{0,159}', event['response_id'])):
        return False
    seq = event.get('sequence_number', 0)
    return type(seq) is int and 0 <= seq < 2**63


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
