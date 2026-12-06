"""Check whether the recorded pilot failures match the measured foreground-shell correction."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import stat

from benchmark_tape import read_tape
from inspect_benchmark_pilot_tool import classify_tool, model_calls
from replay_tape import PUBLIC_API_SIGNATURE, _validate_exchange
from restricted_hook import digest


PILOTS = ("astropy__astropy-7746", "matplotlib__matplotlib-23987", "pytest-dev__pytest-5221")
HERE_PATCH = re.compile(
    r"(?:cd[ \t]+(?P<cwd>[^\n;&|]+?)[ \t]*&&[ \t]*)?(?:apply_patch|applypatch)[ \t]*"
    r"<<[ \t]*(?P<quote>['\"]?)(?P<label>[A-Za-z_][A-Za-z0-9_]*)(?P=quote)[ \t]*\n"
    r"(?P<body>.*)\n(?P=label)", re.DOTALL)


def result(cause, *, applicable=False, **screened):
    return {"applicable": applicable, "cause": cause, **screened}


def local_patch(cmd, workspace):
    body = cmd.strip()
    if not body.startswith("*** Begin Patch"):
        match = HERE_PATCH.fullmatch(body)
        if not match:
            return False
        if match["cwd"]:
            try:
                words = shlex.split(match["cwd"])
            except ValueError:
                return False
            if len(words) != 1 or not re.fullmatch(r"[\w./ -]+", words[0]):
                return False
            directory = Path(os.path.abspath(Path(workspace) / words[0]))
            if not directory.is_relative_to(workspace):
                return False
        body = match["body"]
    lines = body.splitlines()
    if len(lines) < 3 or lines[0] != "*** Begin Patch" or lines[-1] != "*** End Patch":
        return False
    # Attribute only a local checkout edit. Never turn a request involving a
    # protected or external path into authority to perform that operation.
    paths = [PurePosixPath(row.partition(": ")[2]) for row in lines
             if row.startswith(("*** Add File: ", "*** Update File: ", "*** Delete File: ", "*** Move to: "))]
    return bool(paths) and all(path.parts and not path.is_absolute() and
                               not {"..", ".git", ".codex", ".agents"}.intersection(path.parts) for path in paths)


def inspect_pilot(exchanges, hooks, workspace):
    calls = {}
    explicit_login = 0
    for exchange in exchanges:
        try:
            if exchange.get("request", {}).get("normalization") != PUBLIC_API_SIGNATURE:
                raise ValueError
            _validate_exchange(exchange, private_controls=True, archive=False)
            items = model_calls(exchange)
        except (ValueError, RuntimeError, KeyError, TypeError):
            return result("provider_or_tape_validation_failed")
        for item in items:
            call_id = item.get("call_id")
            if not isinstance(call_id, str) or not call_id or digest(call_id) in calls:
                return result("ambiguous_model_decision")
            calls[digest(call_id)] = item
            shape = classify_tool(item, workspace)
            if shape.get("family") == "exec_command":
                if shape.get("approval") not in ("default", "use_default"):
                    return result("nondefault_permission_request")
                if json.loads(item["arguments"]).get("login") is True:
                    explicit_login += 1
    opens = [h for h in hooks if h.get("event") == "PreToolUse"]
    if not opens:
        return result("no_native_tool_hook", model_decisions=len(calls), explicit_login=explicit_login)
    posts = [h.get("tool_use_id") for h in hooks if h.get("event") == "PostToolUse"]
    if len(set(posts)) != len(posts) or any(h.get("event") == "PostModelRequest" and
            (h.get("status") != "completed" or h.get("error_present") is not False) for h in hooks):
        return result("incomplete_lifecycle_evidence")
    candidate = None
    opened = set()
    for row in opens:
        key = row.get("tool_use_id")
        if key not in calls or key in opened:
            return result("unmatched_tool_identity")
        opened.add(key)
        guard = row.get("guard", {})
        if guard.get("decision") == "deny":
            if candidate is not None and guard.get("reason") == "overlapping_tools" and guard.get("tool_overlap") is True:
                continue
            return result("independent_guard_denial")
        if (guard.get("decision") != "allow" or guard.get("reason") != "ok" or guard.get("violations") or
                row.get("tool_name") != "Bash" or candidate is not None):
            return result("incomplete_lifecycle_evidence")
        if key not in posts:
            candidate = row
    if not set(posts) <= opened or candidate is None:
        return result("no_unclosed_allowed_shell")
    target = calls[candidate["tool_use_id"]]
    shape = classify_tool(target, workspace)
    if (shape.get("family") != "exec_command" or shape.get("namespace") not in ("absent", "functions") or
            shape.get("shell") not in ("bash", "default") or shape.get("cwd") not in ("matching", "default") or
            shape.get("tty") not in ("default", "disabled") or shape.get("unknown_arguments") is not False):
        return result("unclosed_other_tool_form", tool=shape)
    args = json.loads(target["arguments"])
    cmd = args.get("cmd")
    if (not isinstance(cmd, str) or hashlib.sha256(cmd.encode("utf-8", "surrogatepass")).hexdigest()
            != candidate.get("command_sha256")):
        return result("unmatched_command_identity")
    if not local_patch(cmd, workspace):
        return result("unclosed_shell_cause_unproven", tool=shape,
                      explicit_login=args.get("login") is True)
    return result("permitted_shell_patch_missing_completion", applicable=True, tool=shape)


def read_hooks(path):
    limit = 8 * 1024 * 1024
    if path.resolve(strict=True) != path:
        raise ValueError("unexpected hook path")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
            raise ValueError("invalid hooks")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("oversized hooks")
    return [json.loads(line) for line in data.splitlines()]


def remediation_evidence(legacy_root):
    pilots = {}
    for instance in PILOTS:
        task = Path(legacy_root) / "tasks" / instance
        try:
            exchanges = read_tape(task / "record-relay/tape.json", instance)
            hooks = read_hooks(task / "work/record-client/hooks.jsonl")
            pilots[instance] = inspect_pilot(exchanges, hooks, task / "work/workspace")
        except (OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError):
            pilots[instance] = result("retained_evidence_unavailable_or_unverified")
    veto = {"provider_or_tape_validation_failed", "retained_evidence_unavailable_or_unverified",
            "nondefault_permission_request", "independent_guard_denial", "ambiguous_model_decision",
            "incomplete_lifecycle_evidence", "unmatched_tool_identity", "unmatched_command_identity"}
    ok = any(p["applicable"] for p in pilots.values()) and not any(p["cause"] in veto for p in pilots.values())
    return {"applicable": ok, "pilots": pilots}
