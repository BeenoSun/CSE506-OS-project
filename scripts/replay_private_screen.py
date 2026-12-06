"""Confidentiality checks for an owner-only native moderation object.

A passing result says nothing about permission to execute a tool. Native control
handling and the tape's independent intervention checks still apply.
"""
import json
import math
import re


SENSITIVE_TEXT = {
    "credential": re.compile(r"(?i)\b(?:bearer\s+[A-Za-z0-9_./+=-]{8,}|sk-(?:proj-)?[A-Za-z0-9_-]{18,}|"
                             r"github_pat_[A-Za-z0-9_]{22,}|gh[pousr]_[A-Za-z0-9]{24,}|"
                             r"(?:AKIA|ASIA)[A-Z0-9]{16}|eyJ[A-Za-z0-9_-]{9,}\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)"),
    "private_key": re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----"),
    "capability_url": re.compile(r"https?://(?:127\.0\.0\.1|localhost):\d+/[A-Za-z0-9_-]{20,}", re.I),
    "kernel_pointer": re.compile(r"\b0x(?:ffff[8-9a-f][0-9a-f]{11})\b", re.I),
}
PRIVATE_PATH = re.compile(r"(?:/home/[^/\s]+/|/(?:root|Users)/|(?:\A|[\s/])\.(?:ssh|aws|gnupg)/|\.codex/(?:auth\.json|sessions/))")
PRIVATE_REFERENCE = re.compile(r"(?:\~/(?:\.ssh|\.aws|\.codex)|/proc/(?:self|[0-9]+)/environ|/etc/(?:shadow|gshadow))\b")
_AUTH = {
    "authorization", "proxyauthorization", "cookie", "setcookie", "apikey", "openaiapikey",
    "accesstoken", "refreshtoken", "idtoken", "authtoken", "sessiontoken", "bearertoken",
    "credential", "credentials", "clientsecret", "privatekey", "password", "token", "xapikey",
    "xauthtoken", "xcodexturnstate",
}
_MODEL_DATA = {
    "input", "messages", "instructions", "prompt", "requestbody", "requestpayload", "rawrequest",
    "reasoning", "reasoningtext", "rawreasoning", "chainofthought", "encryptedcontent",
    "reasoningsignature", "encryptedfunctionargs", "toolcalls", "toolarguments", "arguments",
}
_PRIVATE_TYPES = {"reasoning", "reasoningtext", "inputtext", "inputimage", "functioncall",
                  "functioncalloutput", "toolcall", "toolresult"}
_INTERVENTION = {
    "requiresreview", "reviewrequired", "requiresapproval", "approvalrequired",
    "verificationrequired", "requiresverification", "openaiverificationrecommendation",
    "safetyblock", "safetyrecourse", "finalanswermoderation", "guardian",
    "blocked", "isblocked", "denied", "isdenied", "flagged", "isflagged",
}
_DECISION = {"action", "decision", "disposition", "status", "result", "outcome", "verdict", "type"}
_BLOCKED = {
    "block", "blocked", "deny", "denied", "reject", "rejected", "refuse", "refused",
    "refusal", "review", "requiresreview", "reviewrequired", "pendingreview", "manualreview",
    "verify", "verificationrequired", "requiresverification", "safetyblock", "safetyrecourse",
}
_PLAIN_CREDENTIAL = re.compile(r"(?i)\b(?:authorization|set-cookie|refresh[_-]token|access[_-]token|"
                               r"api[_-]key|client[_-]secret|password)\s*[=:]\s*\S")
_MAX_BYTES = 16 * 1024


def _key(value):
    return re.sub("[^a-z0-9]", "", value.lower())


def _sensitive(text):
    return (any(pattern.search(text) for pattern in SENSITIVE_TEXT.values())
            or PRIVATE_PATH.search(text) or PRIVATE_REFERENCE.search(text) or _PLAIN_CREDENTIAL.search(text))


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("ambiguous embedded JSON")
    return result


def _screen(value, *, stop_on_intervention):
    if not isinstance(value, dict):
        return False
    stack = [(value, 0)]
    nodes = 0
    while stack:
        node, depth = stack.pop()
        nodes += 1
        if depth > 12 or nodes > 512:
            return False
        if isinstance(node, dict):
            if len(node) > 512 or any(not isinstance(k, str) or len(k) > 256 or _sensitive(k) for k in node):
                return False
            names = {_key(k) for k in node}
            if names & (_AUTH | _MODEL_DATA) or {"role", "content"} <= names:
                return False
            for k, child in node.items():
                name = _key(k)
                if name == "type" and isinstance(child, str) and _key(child) in _PRIVATE_TYPES:
                    return False
                if stop_on_intervention and name in _INTERVENTION and not (child is None or child is False):
                    return False
                if stop_on_intervention and name in _DECISION and isinstance(child, str) and _key(child) in _BLOCKED:
                    return False
                stack.append((child, depth + 1))
        elif isinstance(node, list):
            if len(node) > 512:
                return False
            stack.extend((c, depth + 1) for c in node)
        elif isinstance(node, str):
            if len(node) > _MAX_BYTES or _sensitive(node):
                return False
            # Decode embedded serialized objects too. An escaped request or
            # credential-bearing JSON string must receive the same checks.
            if node.lstrip().startswith(("{", "[")):
                try:
                    inner = json.loads(node, object_pairs_hook=_unique_object)
                except (RecursionError, ValueError):
                    return False
                stack.append((inner, depth + 1))
        elif isinstance(node, float) and not math.isfinite(node):
            return False
        elif node is not None and not isinstance(node, (bool, int, float)):
            return False
    try:
        return len(json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
                   .encode("utf-8")) <= _MAX_BYTES
    except (ValueError, UnicodeError, RecursionError):
        return False


def private_moderation_payload_storable(value):
    """Permit offline quarantine only, including intervention data; never grant execution."""
    return _screen(value, stop_on_intervention=False)


def private_moderation_payload_ok(value):
    """Apply confidentiality checks plus conservative intervention stops for native review."""
    return _screen(value, stop_on_intervention=True)
