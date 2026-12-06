"""Private disposition for generic metadata on native Responses output items.

Codex 0.169.0 decodes these four ResponseItem variants without a generic
metadata member. Their action arguments and the provider's event controls
take different paths. Only assistant messages may quarantine unreviewed
data. An action or reasoning item must carry reviewed telemetry.
"""
import json
import re

from replay_private_screen import private_moderation_payload_storable


ELIGIBLE = 1
ARCHIVE_ONLY = 2
TYPED_ANNOTATION_ITEMS = frozenset(('message', 'function_call', 'custom_tool_call', 'reasoning'))

# Intervention or action semantics are outside the annotation channel.
# Also refuse control-like members whose name would be changed by sanitizing.
CONTROL_WORDS = re.compile(
    r'guard|safety|moderat|verif|approv|refus|recourse|review|permission|authoriz|'
    r'block|reject|filter|interven|den(?:y|i[ae])|protect|policy|enforce|'
    r'challenge|restrict|allow|directive|instruction|assess|disposition|'
    r'verdict|decision|action|tool|command|execut|control|risk|consent|'
    r'security|sensitive|bypass|override|flagged|routing|recipient|'
    r'quarantin|escalat|redact|sanction|prohibit|forbid|disable|enable|'
    r'captcha|mfa|reauth|authenticat|sign_?in|log_?in|suspend',
    re.IGNORECASE)
IDENTIFIER = re.compile(r'[a-zA-Z][a-zA-Z0-9_]{0,63}\Z')
LABEL = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}\Z')
TURN_ID = re.compile(r'[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}\Z')


def _data_issue(value, depth=0):
    # Unknown data is eligible only for private quarantine. Labels/IDs,
    # finite measurements and plain JSON containers are sufficient for this
    # use. Free text and encoded secondary payloads have unresolved semantics.
    if depth > 12:
        return 'unbounded_or_ambiguous'
    if isinstance(value, dict):
        for key in value:
            if CONTROL_WORDS.search(key):
                return 'potential_intervention'
            if not IDENTIFIER.fullmatch(key):
                return 'unbounded_or_ambiguous'
        children = value.values()
    elif isinstance(value, list):
        children = value
    elif isinstance(value, str):
        if CONTROL_WORDS.search(value):
            return 'potential_intervention'
        return 'unbounded_or_ambiguous' if value and not LABEL.fullmatch(value) else None
    else:
        return None
    for child in children:
        if issue := _data_issue(child, depth + 1):
            return issue
    return None


def private_item_metadata_level(kind, metadata):
    """Return a private disposition or a fixed reason for stopping before native delivery."""
    try:
        size = len(json.dumps(metadata, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode())
    except (RecursionError, ValueError, UnicodeError):
        return None, 'unbounded_or_ambiguous'
    if size > 16 * 1024:
        return None, 'unbounded_or_ambiguous'
    if issue := _data_issue(metadata):
        return None, issue
    if not private_moderation_payload_storable(metadata):
        return None, 'sensitive_or_private_data'
    # These field meanings and types are specified for message telemetry in
    # the pinned protocol's InternalChatMessageMetadataPassthrough. Here they
    # are preserved in the generic, client-ignored slot, never promoted into
    # the native passthrough. Unknown ordinary data awaits independent review.
    for name, value in metadata.items():
        if name == 'content_token_count' and (value is None or type(value) is int and 0 <= value < 2**64):
            continue
        if name == 'create_time' and (value is None or type(value) in (int, float) and 0 <= value < 2**53):
            continue
        if name == 'turn_id' and (value is None or isinstance(value, str) and TURN_ID.fullmatch(value)):
            continue
        if kind == 'message':
            return ARCHIVE_ONLY, None
        return None, 'unreviewed_item_annotation'
    return ELIGIBLE, None
