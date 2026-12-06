"""Verify the pinned client's asynchronous Git enrichment on the initial offline request."""
import json
from pathlib import Path
import re

from replay_tape import CLIENT_CONTEXT_FIELDS, TURN_CONTEXT_FIELDS, _client_metadata, _digest


TURN = "x-codex-turn-metadata"
PROOF = "initial_git_enrichment"
ENUMS = {"sandbox": {"seccomp", "none"}, "sandbox_mode": {"workspace-write", "read-only"},
         "agent_name": {"/root"}, "thread_source": {"user"}, "request_kind": {"turn"}, "history_initialization": {"new"},
         "turn_trigger": {"user", "user_input"}, "model": {"gpt-6.2-sol"},
         "reasoning_effort": {"medium"}}
BOOLS = {"auto_review_enabled", "node_repl_auto_review_required", "node_repl_disabled",
         "history_ingest_requested", "analytics_enabled"}
FUNCTIONS = {"exec_command", "write_stdin", "apply_patch", "update_plan", "view_image",
             "request_user_input", "request_permissions"}


def _public_tools(namespaces):
    if not isinstance(namespaces, dict) or set(namespaces) - {"functions"}:
        return False
    for name, namespace in namespaces.items():
        if (not isinstance(namespace, dict) or set(namespace) != {"name", "functions"}
                or namespace["name"] != name or not isinstance(namespace["functions"], dict)):
            return False
        for key, function in namespace["functions"].items():
            if (key not in FUNCTIONS or not isinstance(function, dict) or
                    set(function) != {"name", "source", "direct", "deferred", "code_mode_name"} or
                    function["name"] != key or function["source"] != {"kind": "harness"} or
                    type(function["direct"]) is not bool or type(function["deferred"]) is not bool or
                    function["code_mode_name"] not in (None, key, name + "." + key)):
                return False
    return True


def _reviewed(template):
    """Only fixed public settings and already-redacted identity markers can enter the audit witness."""
    if not isinstance(template, dict) or not isinstance(template.get(TURN), dict):
        return False
    if any(k != TURN and (k not in CLIENT_CONTEXT_FIELDS or v != "<fresh-id>") for k, v in template.items()):
        return False
    for k, v in template[TURN].items():
        if k in TURN_CONTEXT_FIELDS and v == "<fresh>":
            continue
        if k in ENUMS and isinstance(v, str) and v in ENUMS[k]:
            continue
        if k in BOOLS and type(v) is bool:
            continue
        if k == "window_number" and type(v) is int and 0 <= v <= 1:
            continue
        if k == "tool_namespaces_info" and _public_tools(v):
            continue
        return False
    return True


def _workspace(workspace, head):
    if not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}", head):
        raise ValueError("invalid pinned Git head")
    p = Path(workspace)
    if not p.is_absolute() or ".." in p.parts or str(p) != str(workspace):
        raise ValueError("invalid Git root")
    # Codex 0.169.0 omits associated_remote_urls when git remote -v is empty.
    return {str(p): {"latest_git_commit_hash": head, "has_changes": False}}


def _variant(template, enriched, root):
    return {**template, TURN: {**template[TURN], "workspaces": root}} if enriched else template


def _replace_digest(signature, stamp):
    parts = {k: v for k, v in signature.items() if k != "sha256"}
    if _digest(parts) != signature.get("sha256"):
        raise ValueError("invalid whole request digest")
    parts["fields"] = {**parts["fields"], "client_metadata": stamp}
    return {**parts, "sha256": _digest(parts)}


def verify_initial_git(proof, expected, workspace, head):
    """Rebuild both complete request signatures using the same audited metadata and verified Git base."""
    if not isinstance(proof, dict) or set(proof) != {"template", "observed_enriched", "observed_signature"}:
        raise ValueError("invalid Git enrichment witness")
    template, enriched = proof["template"], proof["observed_enriched"]
    if not _reviewed(template) or type(enriched) is not bool:
        raise ValueError("unreviewed Git metadata witness")
    root = _workspace(workspace, head)
    actual = proof["observed_signature"]
    if (actual["fields"].get("client_metadata") != _digest(_variant(template, enriched, root)) or
            _replace_digest(actual, _digest(_variant(template, not enriched, root))) != expected):
        raise ValueError("Git enrichment does not explain both signed requests")


def initial_git_match(request, signature, components, exchange, workspace, head, diagnostic=None):
    """Only called on exchange zero, after an unsuccessful strict full comparison."""
    if components != exchange["request_components"]:
        return None
    def mark(value):
        if diagnostic is not None:
            diagnostic["initial_git_check"] = value
    metadata = request.get("client_metadata")
    if not isinstance(metadata, dict) or not isinstance(metadata.get(TURN), str):
        return None
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate metadata keys")
        return result
    try:
        decoded = json.loads(metadata[TURN], object_pairs_hook=unique)
        if not isinstance(decoded, dict):
            return None
        root = _workspace(workspace, head)
        enriched = "workspaces" in decoded
        if enriched and _digest(decoded["workspaces"]) != _digest(root):
            mark("workspace_differs_from_clean_pin")
            return None
        normalized = _client_metadata(metadata)
        template = {**normalized, TURN: {k: v for k, v in normalized[TURN].items() if k != "workspaces"}}
        rebuilt = _replace_digest(signature, _digest(_variant(template, not enriched, root)))
        if rebuilt != exchange["request"]:
            mark("git_projection_did_not_match")
            return None
        if not _reviewed(template):
            mark("git_projection_matched_unreviewed_shape")
            if diagnostic is not None:
                # Emit only reviewed source-key labels and counts, never unknown names or values.
                bad = [k for k, v in template[TURN].items() if not _reviewed({TURN: {k: v}})]
                known = set(ENUMS) | TURN_CONTEXT_FIELDS | BOOLS | {"window_number", "tool_namespaces_info"}
                diagnostic["initial_git_unknown_key_count"] = len(set(bad) - known)
                diagnostic["initial_git_unreviewed_known_fields"] = sorted(set(bad) & known)
            return None
        proof = {"template": template, "observed_enriched": enriched, "observed_signature": signature}
        verify_initial_git(proof, exchange["request"], workspace, head)
    except (ValueError, KeyError, TypeError):
        return None
    return proof


def verified_git_exchanges(exchanges, journal, workspace, head, evaluation):
    seen = 0
    for row in journal:
        if PROOF not in row:
            continue
        if (evaluation is None or seen or row.get("type") != "exchange" or row.get("index") != 0
                or row.get("request_components") != exchanges[0]["request_components"]
                or row.get("request_sha256") != _digest(exchanges[0]["request"])):
            raise ValueError("unexpected Git enrichment receipt")
        verify_initial_git(row[PROOF], exchanges[0]["request"], workspace, head)
        seen += 1
    return seen
