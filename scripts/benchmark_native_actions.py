"""Project authentic Codex CLI events into private, content-free native tool receipts."""
import hashlib
import json
from pathlib import PurePosixPath
import re
import shlex


ITEM_ID = re.compile(r"item_[0-9]{1,20}\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
KINDS = {"command_execution", "file_change"}
# A queued CLI event can be received after the synchronous closing hook. Only
# a complete genuine hook pair can establish execution order in that case.
MAX_DELIVERY_LAG_NS = 100_000_000


def _check(condition, reason):
    if not condition:
        raise ValueError(reason)


def _sha(text):
    _check(isinstance(text, str), "invalid native text")
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _hash(value):
    return isinstance(value, str) and SHA256.fullmatch(value) is not None


def changes_digest(pairs):
    """Fingerprint the exact workspace-relative (path, operation) projection of a patch."""
    canonical = []
    seen = set()
    for path, kind in pairs:
        _check(isinstance(path, str) and path and "\x00" not in path, "invalid native change path")
        relative = PurePosixPath(path)
        _check(relative.parts and not relative.is_absolute() and ".." not in relative.parts,
               "native change outside workspace")
        path = relative.as_posix()
        _check(path not in seen and kind in ("add", "update", "delete"), "invalid native change")
        seen.add(path)
        canonical.append([path, kind])
    return _sha(json.dumps(sorted(canonical), ensure_ascii=True, separators=(",", ":")))


def _command_digest(command):
    # Codex renders the actual argv with Rust shlex::try_join. Parse its shell
    # wrapper exactly once, preserving embedded quotes/newlines in the script.
    _check(isinstance(command, str), "missing native command")
    argv = shlex.split(command)
    _check(len(argv) == 3 and argv[0] in ("/bin/bash", "/usr/bin/bash", "bash",
                                         "/bin/sh", "/usr/bin/sh", "sh")
           and argv[1] in ("-c", "-lc"), "unexpected native shell invocation")
    return _sha(argv[2])


def action_row(row, workspace, timestamp_ns):
    """Read one raw CLI JSON event. Only standardized kinds, timings and hashes escape."""
    _check(isinstance(row, dict) and type(timestamp_ns) is int, "invalid native CLI envelope")
    event = row.get("type")
    if event in ("thread.started", "turn.started", "turn.completed"):
        return None
    _check(event in ("item.started", "item.updated", "item.completed"), "failed or unknown native CLI event")
    item = row.get("item")
    _check(isinstance(item, dict), "missing native item")
    kind = item.get("type")
    if kind in ("agent_message", "reasoning", "error"):
        # CLI item-level errors include non-fatal configuration warnings. An
        # unrecoverable CLI error has its own top-level error/turn.failed event.
        return None
    _check(kind in KINDS, "unsupported native tool")
    item_id = item.get("id")
    _check(isinstance(item_id, str) and ITEM_ID.fullmatch(item_id), "invalid native item identity")
    status = item.get("status")
    if event == "item.updated":
        _check(status == "in_progress", "invalid native item update")
        return None
    result = {"event": event, "kind": kind, "item_id": item_id, "ts_ns": timestamp_ns}
    if event == "item.started":
        _check(status == "in_progress", "invalid native action start")
        return result
    _check(status in ("completed", "failed"), "incomplete or declined native action")
    result["status"] = status
    if kind == "command_execution":
        code = item.get("exit_code")
        _check(type(code) is int, "missing actual shell exit")
        result.update(command_sha256=_command_digest(item.get("command")), exit_code=code,
                      output_sha256=_sha(item.get("aggregated_output")))
    else:
        changes = item.get("changes")
        _check(isinstance(changes, list) and (changes or status == "failed"), "missing native change set")
        pairs = []
        for change in changes:
            _check(isinstance(change, dict) and isinstance(change.get("path"), str), "invalid native change")
            path = PurePosixPath(change["path"])
            if path.is_absolute():
                _check(path.is_relative_to(workspace), "native change outside workspace")
                path = path.relative_to(workspace)
            pairs.append((path.as_posix(), change.get("kind")))
        result.update(changes_sha256=changes_digest(pairs), change_count=len(pairs))
    return result


def _model_gaps(hooks, started, finished):
    """Group native tool intent and outcome hooks between successive model requests."""
    gaps, known_tools = [], {}
    model = closing_model = None
    intents = []
    previous, stopped = started, False
    for row in hooks:
        ts, event, guard = row["entry_ns"], row["event"], row.get("guard", {})
        _check(not stopped and type(ts) is int and previous <= ts <= finished, "unordered native hook")
        previous = ts
        _check(not row.get("synthetic") and row.get("valid_json", True) and
               not guard.get("violations") and not guard.get("model_overlap") and
               not guard.get("phase_overlap") and not guard.get("tool_overlap"), "invalid native hook guard")
        if event == "PreModelRequest" or event == "Stop":
            _check(model is None, "native model overlap or premature stop")
            if closing_model is not None:
                gaps.append((closing_model, row, intents))
            closing_model, intents = None, []
            if event == "PreModelRequest":
                model = row
            else:
                stopped = True
        elif event == "PostModelRequest":
            _check(model and model.get("request_key") and model["request_key"] == row.get("request_key") and
                   row.get("status") == "completed" and row.get("error_present") is False,
                   "failed or mismatched native model request")
            model, closing_model = None, row
        elif event in ("PreToolUse", "PostToolUse"):
            _check(model is None and closing_model is not None, "native tool hook outside model gap")
            key, name = row.get("tool_use_id"), row.get("tool_name")
            _check(_hash(key) and name in ("Bash", "apply_patch"), "unknown native tool hook")
            if event == "PreToolUse":
                _check(key not in known_tools and _hash(row.get("command_sha256")) and
                       guard.get("decision") in ("allow", "deny"), "invalid native tool intent")
                intent = {"pre": row, "post": None}
                known_tools[key] = intent
                intents.append(intent)
            else:
                intent = known_tools.get(key)
                _check(intent is not None and intent in intents and intent["post"] is None and
                       intent["pre"]["tool_name"] == name and
                       intent["pre"]["command_sha256"] == row.get("command_sha256") and
                       row.get("tool_response_present") is True, "unmatched native tool outcome")
                intent["post"] = row
        else:
            raise ValueError("unexpected native hook event")
    _check(stopped and gaps, "incomplete native model lifecycle")
    return gaps


def _cli_pairs(rows, started, finished):
    previous, active, seen = started, None, set()
    pairs = []
    for row in rows:
        ts, item_id, kind = row["ts_ns"], row["item_id"], row["kind"]
        _check(type(ts) is int and previous <= ts <= finished and isinstance(item_id, str)
               and ITEM_ID.fullmatch(item_id) and kind in KINDS, "invalid native action receipt")
        previous = ts
        if row["event"] == "item.started":
            _check(active is None and item_id not in seen, "overlapping or reused native action")
            seen.add(item_id)
            active = row
        else:
            _check(row["event"] == "item.completed" and active is not None and active["item_id"] == item_id
                   and active["kind"] == kind and row.get("status") in ("completed", "failed"),
                   "unmatched native action completion")
            if kind == "command_execution":
                _check(_hash(row.get("command_sha256")) and _hash(row.get("output_sha256"))
                       and type(row.get("exit_code")) is int, "incomplete native shell receipt")
            else:
                count = row.get("change_count")
                _check(_hash(row.get("changes_sha256")) and type(count) is int
                       and count >= (row["status"] == "completed"), "incomplete native patch receipt")
            pairs.append((active, row))
            active = None
    _check(active is None and pairs, "incomplete native tool lifecycle")
    return pairs


def _matches(intent, first, last):
    pre, post = intent["pre"], intent["post"]
    if pre["guard"]["decision"] != "allow" or pre["entry_ns"] > first["ts_ns"]:
        return False
    if last["kind"] == "command_execution":
        if pre["tool_name"] != "Bash" or pre["command_sha256"] != last["command_sha256"]:
            return False
    return post is None or last["ts_ns"] <= post["entry_ns"] + MAX_DELIVERY_LAG_NS


def execution_spans(rows, hooks, started, finished):
    """Return paired actual actions and corroborating hooks, grouped by application model gap."""
    gaps = _model_gaps(hooks, started, finished)
    spans, used = [], set()
    for first, last in _cli_pairs(rows, started, finished):
        candidates = []
        for after, before, intents in gaps:
            if not after["entry_ns"] <= first["ts_ns"] <= before["entry_ns"] + MAX_DELIVERY_LAG_NS:
                continue
            in_gap = last["ts_ns"] <= before["entry_ns"]
            pending = [intent for intent in intents if intent["pre"]["entry_ns"] <= first["ts_ns"]]
            # Later observed intent supersedes a nonexecuted earlier intention.
            intent = pending[-1] if pending else None
            if intent and intent["pre"]["guard"]["decision"] == "deny":
                # A preceding denial cannot authorize a CLI outcome attributed to it.
                continue
            if intent and (intent["pre"]["tool_use_id"] in used or not _matches(intent, first, last)):
                intent = None
            if in_gap or (intent and intent["post"] and last["ts_ns"] <= before["entry_ns"] + MAX_DELIVERY_LAG_NS):
                candidates.append((after, before, intent))
        # Buffered stdout can overlap the next gap. Only a matching actual hook
        # pair permits crossing a model interval, and ambiguity is ineligible.
        matched = [candidate for candidate in candidates if candidate[2]]
        choices = matched or candidates
        _check(len(choices) == 1, "native action overlaps model or has ambiguous ordering")
        after, before, intent = choices[0]
        pre = post = None
        if intent:
            pre, post = intent["pre"], intent["post"]
            used.add(pre["tool_use_id"])
        spans.append({"start": first, "end": last, "pre_tool": pre, "post_tool": post,
                      "after_model": after, "before_model": before})
    for _, _, intents in gaps:
        for intent in intents:
            _check(not intent["post"] or intent["pre"]["tool_use_id"] in used,
                   "hook reported a result without matching native execution")
    return spans


def validate_actions(rows, hooks, started, finished):
    """Return stable actual effects; item IDs and local timing belong only to one session."""
    actions = []
    for span in execution_spans(rows, hooks, started, finished):
        row = span["end"]
        keys = (("command_sha256", "output_sha256", "exit_code") if row["kind"] == "command_execution"
                else ("changes_sha256", "change_count"))
        action = {key: row[key] for key in ("kind", "status", *keys)}
        if span["pre_tool"]:
            action["decision_sha256"] = span["pre_tool"]["command_sha256"]
        actions.append(action)
    return actions
