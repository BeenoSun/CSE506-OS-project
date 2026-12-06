"""Compare two native shell results for the same sealed benchmark command.

Only the HH:MM columns of sandbox-created directory entries may differ. The
mounted runtime, Codex's protected empty .agents directory, and the synthetic
parent of the granted checkout each have a fixed inventory. Their complete
listings identify the eligible rows. For a checkout listing, demand a leading
foreground ls (optionally after pwd) and allow only the root and parent entries.
The caller independently binds both output hashes and shell exits to native
receipts. Middle-clipped displays additionally require a positional anchor and
carry no whole-output equality claim.
"""
from dataclasses import dataclass
import hashlib
import json
from pathlib import PurePosixPath
import re
import shlex

from benchmark_directory_result_fidelity import CLIPPED_HEADER, clip_shape
from replay_record import _api_json_object, _invalid_json_constant
from replay_tape import EXEC_PREFIX


_LIMIT = 1 << 17
_ROLES = {"/opt": "opt", "/opt/cse506-offline": "runtime", "/opt/cse506-offline/bin": "runtime_bin"}
_INVENTORIES = {
    "opt": ("cse506-offline",), "runtime": ("bin",), "runtime_bin": ("codex",),
    "native_agents": (), "workspace_parent": ("workspace",),
}
_MINUTE = r"(?:[01][0-9]|2[0-3]):[0-5][0-9]"
_ROW = re.compile(
    r"(?P<mode>[d-][rwxStTs-]{9}[.+@]?) +[1-9][0-9]* +[^ \t\r\n]+ +[^ \t\r\n]+ +[0-9]+ +"
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) +(?:[1-9]|[12][0-9]|3[01]) +"
    rf"(?P<time>{_MINUTE}|[0-9]{{4}}) (?P<name>[^\r\n]+)\n")
# These external commands cannot change the enclosing shell's PATH or working directory.
# They may print arbitrary bytes. Only a complete, uniquely attributable ls group counts.
_EXTERNAL = frozenset("which whereis git rg grep egrep head tail cat sed find python python3 pip pip3 "
                      "echo printf test true false pwd ls uname wc sort cut readlink realpath "
                      "file env stat id tr awk du xargs basename dirname".split())


@dataclass(frozen=True)
class ListingComparison:
    projected_output: object
    original_stdout_sha256: str
    actual_stdout_sha256: str
    changed_fields: int
    minute_spans: tuple
    observed_minutes: tuple
    model_visible_only: bool
    directory_role: str


@dataclass(frozen=True)
class _Listing:
    role: str
    all_entries: bool
    pwd: bool
    first: bool
    header: str = ""
    consecutive: bool = False
    initial_headers: bool = False


def _sha(text):
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _clauses(command):
    """Split literal shell control operators without interpreting quoted source as shell syntax."""
    clauses, separators, start, quote, pos = [], [], 0, "", 0
    while pos < len(command):
        ch = command[pos]
        if ch == "\\" and quote != "'":
            if pos + 1 == len(command) or command[pos + 1] == "\n":
                return None
            pos += 2
            continue
        if ch in "\"'" and (not quote or quote == ch):
            quote = "" if quote else ch
        elif quote != "'" and (ch == "`" or command.startswith("$(", pos)):
            return None
        elif not quote and ch in ";&|\n":
            sep = ch
            if ch in "&|" and command[pos:pos + 2] == ch * 2:
                sep, pos = ch * 2, pos + 1
            if sep == "&":
                return None
            end = pos - len(sep) + 1
            piece = command[start:end].strip(" \t\n")
            if piece:
                clauses.append(piece)
                separators.append(";" if sep == "\n" else sep)
            elif sep != "\n":
                return None
            start = pos + 1
        elif not quote and ch in "(){}<>#":
            if ch in "<>" and command.startswith("2>/dev/null", max(0, pos - 1)) and ch == ">":
                pass  # An stderr-only redirection on a sibling command is harmless.
            else:
                return None
        pos += 1
    if quote:
        return None
    last = command[start:].strip(" \t\n")
    if last:
        clauses.append(last)
    elif separators and separators[-1] == ";":
        separators.pop()
    if not clauses or len(separators) != len(clauses) - 1:
        return None
    try:
        return [shlex.split(piece) for piece in clauses], separators
    except ValueError:
        return None


def _args(call, workspace):
    path = PurePosixPath(workspace) if isinstance(workspace, (str, PurePosixPath)) else None
    if (not path or not path.is_absolute() or ".." in path.parts or str(path) != str(workspace)
            or path.parts[-2:] != ("work", "workspace") or not isinstance(call, dict)
            or call.get("type") != "function_call" or call.get("namespace") not in (None, "functions")
            or call.get("name") not in ("exec_command", "functions.exec_command")
            or not isinstance(call.get("call_id"), str) or not call["call_id"]):
        return None
    try:
        args = json.loads(call["arguments"], object_pairs_hook=_api_json_object, parse_constant=_invalid_json_constant)
    except (KeyError, ValueError, TypeError, RecursionError):
        return None
    if (not isinstance(args, dict)
            or set(args) - {"cmd", "workdir", "shell", "login", "tty", "max_output_tokens",
                           "yield_time_ms", "sandbox_permissions"}
            or args.get("workdir", str(path)) != str(path)
            or args.get("shell", "/bin/bash") not in ("/bin/bash", "bash", "/usr/bin/bash")
            or args.get("tty", False) is not False
            or args.get("sandbox_permissions", "use_default") != "use_default"):
        return None
    cmd = args.get("cmd")
    budget = args.get("max_output_tokens")
    if budget is not None and (type(budget) is not int or budget < 0):
        return None
    if not isinstance(cmd, str) or not 0 < len(cmd) <= 32768 or "\x00" in cmd or "\r" in cmd:
        return None
    return cmd, budget


_LITERAL_LISTING = re.compile(
    r"[ \t\n]*(?:/usr/bin/|/bin/)?ls[ \t]+(?P<opts>(?:-[al]+[ \t]+)+)"
    r"(?P<path>/opt(?:/cse506-offline(?:/bin)?)?)/?[ \t]*(?P<end>;(?![;&])|\n|\Z)")
_STATUS = re.compile(r"\A(Process exited with code -?(?:0|[1-9][0-9]*)\n)(Output:|Final output:)\n")
_TRANSIENT_ENV = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=[A-Za-z0-9_./:+,%@-]*")
_EXTERNAL_ENV_CHILDREN = frozenset({"python", "python3", "git", "sed", "find", "grep", "rg", "pip", "pip3"})
def _system_operand(operand):
    path = PurePosixPath(operand)
    # /usr comes from the pinned system view and is outside the writable checkout.
    return str(path) in _ROLES or path == PurePosixPath("/bin") or path.is_relative_to("/usr")
_CANONICAL_DIR = re.compile(r"/(?:[A-Za-z0-9_.+-]+/)*[A-Za-z0-9_.+-]+/?")


def _literal_prefix(cmd):
    """A leading foreground ls writes its complete group before any subsequent shell command."""
    offset, rules = 0, []
    while (match := _LITERAL_LISTING.match(cmd, offset)):
        if "l" not in match["opts"]:
            break
        rules.append(_Listing(_ROLES[match["path"]], "a" in match["opts"], False, not rules, consecutive=bool(rules)))
        offset = match.end()
        if not match["end"]:
            break
    return rules


def _rules(cmd, workspace):
    prefix = _literal_prefix(cmd)
    if prefix:
        return tuple(prefix)
    parsed = _clauses(cmd)
    if not parsed:
        return None
    clauses, separators = parsed
    listing, last_directory = [], None
    for i, words in enumerate(clauses):
        if not words:
            return None
        command = words[0]
        if _TRANSIENT_ENV.fullmatch(command):
            child = next((word for word in words if not _TRANSIENT_ENV.fullmatch(word)), None)
            if child not in _EXTERNAL_ENV_CHILDREN:
                return None
            # A literal environment prefix on an external child does not survive in
            # the shell running the subsequent ls. A bare assignment or builtin can.
            continue
        if command.startswith(("/usr/bin/", "/bin/")) and command.rsplit("/", 1)[0] in ("/bin", "/usr/bin"):
            command = command.rsplit("/", 1)[1]
        if command == "command" and words[1:2] == ["-v"]:
            continue
        if command not in _EXTERNAL:
            return None
        if command != "ls":
            continue
        flags, operands = "", []
        for arg in words[1:]:
            if arg.startswith("-") and re.fullmatch(r"-[al]+", arg):
                flags += arg[1:]
            elif arg == "--" and not operands:
                continue
            else:
                operands.append(arg)
        if "l" not in flags:
            continue
        pwd = i == 1 and clauses[0] == ["pwd"]
        if (i and separators[i - 1] != ";" and not (pwd and separators[0] == "&&")
                or i < len(separators) and separators[i] == "|"):
            continue
        if not operands or operands == ["."] or operands == [str(workspace)]:
            if "a" in flags and (i == 0 or pwd):
                listing.append(_Listing("workspace", True, pwd, i == 0))
            continue
        if len(operands) == 1 and operands[0] in (".agents", "./.agents", "..", "../") and "a" in flags:
            role = "workspace_parent" if operands[0] in ("..", "../") else "native_agents"
            adjacent = last_directory == i - 1 and separators[i - 1] == ";"
            listing.append(_Listing(role, True, pwd, i == 0, consecutive=adjacent))
            last_directory = i
            continue
        if not all(_CANONICAL_DIR.fullmatch(arg) and ".." not in PurePosixPath(arg).parts for arg in operands):
            continue
        for operand in operands:
            role = _ROLES.get(operand.rstrip("/"))
            if role:
                header = operand + ":\n" if len(operands) > 1 else ""
                initial_headers = i == 0 and bool(header) and all(_system_operand(arg) for arg in operands)
                listing.append(_Listing(role, "a" in flags, pwd, i == 0 and not header, header,
                                        initial_headers=initial_headers))
    if not listing or len({rule.role for rule in listing}) != len(listing):
        return None
    return tuple(listing)


def _roles(rules):
    return "+".join(rule.role for rule in rules)


def classify_listing_command(call, workspace):
    args = _args(call, workspace)
    rules = _rules(args[0], workspace) if args else None
    return {"eligible": bool(rules), "directory_role": _roles(rules) if rules else "unsupported"}


def _shape(value):
    if isinstance(value, list):
        if (len(value) != 1 or not isinstance(value[0], dict) or set(value[0]) != {"type", "text"}
                or value[0]["type"] != "input_text"):
            return None
        text = value[0]["text"]
    else:
        text = value
    if not isinstance(text, str) or not 0 < len(text) <= _LIMIT:
        return None
    match = EXEC_PREFIX.match(text) or _STATUS.match(text)
    if not match or match.end() == len(text):
        return None
    return text[:match.end()], text[match.end():], isinstance(value, list), (match[1], match[2])


def _clip(body, budget):
    if not body.startswith("Warning: truncated output") and " truncated…" not in body:
        return ()
    try:
        _, _, _, retained, unit = clip_shape(body, budget)
    except ValueError:
        return None
    if unit != "chars":
        return None
    prefix = CLIPPED_HEADER.match(body).end()
    return prefix, prefix + retained // 2, len(body) - retained // 2


def _group(rule, workspace, body, clipping):
    lines = body.splitlines(keepends=True)
    offsets, pos = [], 0
    for line in lines:
        offsets.append(pos)
        pos += len(line)
    inventories = _INVENTORIES.get(rule.role, ())
    names = ((".", "..") if rule.all_entries else ()) + inventories
    found = []
    for i, line in enumerate(lines):
        if not re.fullmatch(r"total [0-9]+\n", line) or i + len(names) >= len(lines):
            continue
        if rule.header and (i == 0 or lines[i - 1] != rule.header):
            continue
        if rule.first or rule.pwd:
            start = clipping[0] if clipping else 0
            expected = str(workspace) + "\n" if rule.pwd else ""
            if body[start:offsets[i]] != expected:
                continue
        rows = []
        for j, name in enumerate(names, i + 1):
            row = _ROW.fullmatch(lines[j])
            mode = "-" if rule.role == "runtime_bin" and name == "codex" else "d"
            if not row or row["name"] != name or row["mode"][0] != mode:
                break
            if mode == "d" and re.fullmatch(_MINUTE, row["time"]):
                a, b = row.span("time")
                rows.append((offsets[j] + a, offsets[j] + b))
        else:
            end = offsets[i + len(names)] + len(lines[i + len(names)])
            if (rule.role != "workspace" and i + len(names) + 1 < len(lines)
                    and re.match(r"[bcdlps?-][rwxStTs-]{9}[.+@]? +", lines[i + len(names) + 1])):
                continue
            if clipping and not (clipping[0] <= offsets[i] < end <= clipping[1] or offsets[i] >= clipping[2]):
                continue
            if rows:
                found.append((tuple(rows), offsets[i], end))
    return found[0] if len(found) == 1 else None


def _dot_inventories(body):
    """Locate all long-listing inventories that could belong to the same relative operand."""
    lines = body.splitlines(keepends=True)
    starts, offset = [], 0
    for i, line in enumerate(lines):
        if re.fullmatch(r"total [0-9]+\n", line) and i + 2 < len(lines):
            first, second = _ROW.fullmatch(lines[i + 1]), _ROW.fullmatch(lines[i + 2])
            if first and first["name"] == "." and second and second["name"] == "..":
                starts.append(offset)
        offset += len(line)
    return starts


def _groups(rules, workspace, body, budget):
    clipping = _clip(body, budget)
    if clipping is None:
        return None
    groups = [_group(rule, workspace, body, clipping) for rule in rules]
    if not all(groups):
        return None
    if any(rule.role in {"native_agents", "workspace_parent"} for rule in rules):
        # A counterfeit empty listing followed by a real, NONempty .agents listing
        # must not authorize changes to the first group.
        if _dot_inventories(body) != [group[1] for rule, group in zip(rules, groups) if rule.all_entries]:
            return None
    initial_header = rules[0].initial_headers and groups[0][2] <= (clipping[1] if clipping else 0)
    if clipping and not (rules[0].first or rules[0].pwd or initial_header):
        # An unseen real listing and a lookalike in an unrelated visible program's
        # output cannot be ruled out without a leading-output anchor.
        return None
    for preceding, following, rule in zip(groups, groups[1:], rules[1:]):
        if preceding[2] > following[1] or ((clipping or rule.consecutive) and preceding[2] != following[1]):
            return None
    return tuple(span for group in groups for span in group[0]), bool(clipping)


def _eligible(call, value, workspace):
    args, shape = _args(call, workspace), _shape(value)
    if not args or not shape:
        return None
    cmd, budget = args
    rules = _rules(cmd, workspace)
    groups = _groups(rules, workspace, shape[1], budget) if rules else None
    return (rules, shape, groups, budget) if groups else None


def eligible_listing(call, original_value, workspace):
    return _eligible(call, original_value, workspace) is not None


listing_candidate = eligible_listing


def listing_capability(call, original_value, workspace):
    """Name the evidenced source layout that allows this offline preflight."""
    result = _eligible(call, original_value, workspace)
    if result is None:
        return None
    rules, shape, _, _ = result
    nonzero = shape[3][0] != "Process exited with code 0\n"
    if len(rules) > 1 or any(rule.header for rule in rules):
        return "multiple_listings_nonzero_exit" if nonzero else "multiple_listings"
    return "matched_nonzero_exit" if nonzero else "single_directory_exit_zero"


def listing_original_sha256(call, original_value, workspace):
    result = _eligible(call, original_value, workspace)
    if result is None:
        return None
    _, shape, groups, _ = result
    return None if groups[1] else _sha(shape[1])


def compare_listing(call, original_value, actual_value, workspace):
    result = _eligible(call, original_value, workspace)
    after = _shape(actual_value)
    if not result or not after:
        return None
    rules, before, group, budget = result
    original, actual = before[1], after[1]
    if before[2:] != after[2:] or len(original) != len(actual) or group != _groups(rules, workspace, actual, budget):
        return None
    changed, observed, pos = [], [], 0
    for start, end in group[0]:
        if original[pos:start] != actual[pos:start]:
            return None
        if original[start:end] != actual[start:end]:
            changed.append((start, end))
            observed.append(actual[start:end])
        pos = end
    if original[pos:] != actual[pos:] or not changed:
        return None
    replacement = after[0] + original
    projected = [{"type": "input_text", "text": replacement}] if after[2] else replacement
    return ListingComparison(projected, _sha(original), _sha(actual), len(changed),
                             tuple(changed), tuple(observed), group[1], _roles(rules))
