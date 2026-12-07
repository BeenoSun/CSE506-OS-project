"""Prove position changes of genuine-looking GNU diagnostics without reordering normal output."""
from hashlib import sha256
from itertools import combinations
from math import comb
from pathlib import PurePosixPath
import re
import shlex


MAX_BYTES = 1 << 20
MAX_ROWS = 8192
MAX_ERRORS = 8
MAX_SEARCH = 20_000
MAX_HASH_BYTES = 256 << 20
TOOLS = {"ls", "grep", "find"}
SEPARATORS = {";", "&&", "||", "|"}
OPERAND = re.compile(r"[A-Za-z0-9_./@+=,:*?%\[\] -]{1,512}\Z")
LS_ERROR = re.compile(r"ls: cannot access (.+): No such file or directory\n\Z")
OTHER_ERROR = re.compile(r"(find|grep): (.+): No such file or directory\n\Z")


def _operands(command):
    """Allow only operands literally present in a direct GNU invocation of the sealed command."""
    if not isinstance(command, str) or len(command) > 16384:
        return {}
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    branches = [[]]
    conditional = [False]
    try:
        for token in lexer:
            if token in SEPARATORS:
                conditional.append(token in {"&&", "||"} or token == "|" and conditional[-1])
                branches.append([])
            else:
                branches[-1].append(token)
    except ValueError:
        return {}
    # An outer subshell/group redirection, exec, shell function, or sourced script can redirect
    # diagnostic bytes for later commands. Scope this parser to direct top-level tool invocations.
    if (any(token in {"{", "}"} or re.fullmatch(r"[();<>|&]*[()][();<>|&]*", token)
            for branch in branches for token in branch)
            or any(branch and branch[0] in {"exec", "source", ".", "alias", "function", "eval", "trap",
                                             "if", "then", "else", "while", "until", "for", "do", "case"}
                   for branch in branches)):
        return {}
    operands = {}
    suppressed = {}
    for branch, conditional_branch in zip(branches, conditional):
        if not branch:
            continue
        name = PurePosixPath(branch[0]).name
        if name not in TOOLS or branch[0] not in (name, "/bin/" + name, "/usr/bin/" + name):
            continue
        words = [s for s in branch[1:] if not s.startswith("-") and OPERAND.fullmatch(s)]
        # grep's pattern isn't an input filename. Any ambiguous mode, -e or -f stays unsupported.
        if name == "grep":
            if any(v in ("-e", "-f") or v.startswith("--") for v in branch[1:]):
                continue
            words = [s for s in [v for v in branch[1:] if not v.startswith("-")][1:] if OPERAND.fullmatch(s)]
        if name == "find":
            words = []
            for s in branch[1:]:
                if s.startswith("-") or s in ("(", "!"):
                    break
                if OPERAND.fullmatch(s):
                    words.append(s)
        # If the same operand is also invoked with a redirection, its source stream is ambiguous.
        redirects = any(re.fullmatch(r"[<>&|]+", word) for word in branch[1:])
        table = suppressed if redirects or conditional_branch else operands
        table.setdefault(name, set()).update(words)
    for name, words in suppressed.items():
        if name in operands:
            operands[name].difference_update(words)
    return operands


def diagnostic_kind(line, operands):
    """Return a fixed GNU tool label only for a whole missing-operand line on a declared operand."""
    if line.startswith("ls:"):
        m = LS_ERROR.fullmatch(line)
        if not m:
            return None
        tool, shown = "ls", m[1]
    else:
        m = OTHER_ERROR.fullmatch(line)
        if not m:
            return None
        tool, shown = m.groups()
    for opening, closing in (("'", "'"), ("‘", "’")):
        if shown.startswith(opening) and shown.endswith(closing):
            shown = shown[len(opening):-len(closing)]
            break
    return tool if shown in operands.get(tool, ()) else None


def _split(raw, operands):
    if (not isinstance(raw, str) or len(raw) > MAX_BYTES or "\x00" in raw or "\r" in raw
            or not raw.endswith("\n")):
        return None
    parts = raw.split("\n")
    if len(parts) > MAX_ROWS + 1:
        return None
    stdout, errors, positions = [], [], []
    for i, text in enumerate(parts[:-1]):
        line = text + "\n"
        if diagnostic_kind(line, operands):
            errors.append(line)
            positions.append(i)
        else:
            stdout.append(line)
    if not 1 <= len(errors) <= MAX_ERRORS or not stdout:
        return None
    return stdout, errors, positions


def _order(stdout, errors, positions):
    if (not isinstance(positions, list) or len(positions) != len(errors)
            or not all(type(p) is int for p in positions) or positions != sorted(set(positions))
            or positions[0] < 0 or positions[-1] >= len(stdout) + len(errors)):
        raise ValueError("invalid diagnostic line positions")
    rows = []
    previous = 0
    for n, (position, error) in enumerate(zip(positions, errors)):
        cut = position - n
        rows.extend(stdout[previous:cut])
        rows.append(error)
        previous = cut
    return "".join([*rows, *stdout[previous:]])


def project_gnu_order(command, original_raw, current_raw):
    """Restore historical diagnostic positions, leaving every other current byte for the caller to verify."""
    operands = _operands(command)
    old, new = _split(original_raw, operands), _split(current_raw, operands)
    if (not old or not new or old[1] != new[1] or old[2] == new[2]
            or len(old[0]) != len(new[0])):
        return None
    projected = _order(new[0], new[1], old[2])
    return projected, {"original_error_positions": old[2], "observed_error_positions": new[2]}


def compare_gnu_order(command, original_raw, current_raw):
    """Require the historical bytes to agree in their entirety after only error placement is restored."""
    result = project_gnu_order(command, original_raw, current_raw)
    return result if result is not None and result[0] == original_raw else None


def restore_gnu_order(command, intermediate_raw, detail):
    """Rebuild all observed aggregate stdout bytes from the intermediate and privately observed positions."""
    split = _split(intermediate_raw, _operands(command))
    if (not split or not isinstance(detail, dict) or set(detail) != {"original_error_positions", "observed_error_positions"}
            or detail["original_error_positions"] != split[2] or detail["observed_error_positions"] == split[2]
            or any(type(p) is not int for p in detail["original_error_positions"])):
        raise ValueError("invalid original diagnostic position witness")
    return _order(split[0], split[1], detail["observed_error_positions"])


def candidate_gnu_orders(command, raw, *, limit=MAX_SEARCH):
    """Yield only complete, order-preserving merges; bound both candidate count and hashing workload."""
    split = _split(raw, _operands(command))
    if not split:
        return
    stdout, errors, previous = split
    count = len(stdout) + len(errors)
    bound = min(MAX_SEARCH, limit, MAX_HASH_BYTES // max(1, len(raw.encode("utf-8", "surrogatepass"))))
    candidates = (combinations(range(count), len(errors)) if comb(count, len(errors)) <= bound
                  else (range(start, start + len(errors)) for start in range(count - len(errors) + 1)))
    for checked, positions in enumerate(candidates):
        if checked >= bound:
            break
        positions = list(positions)
        if positions != previous:
            yield _order(stdout, errors, positions)


def reconstruct_gnu_order(command, raw, expected_raw_sha):
    """Recover one concrete aggregate only when its entire measured UTF-8 byte hash agrees."""
    if not isinstance(expected_raw_sha, str) or re.fullmatch(r"[a-f0-9]{64}", expected_raw_sha) is None:
        return None
    for candidate in candidate_gnu_orders(command, raw):
        if sha256(candidate.encode("utf-8", "surrogatepass")).hexdigest() == expected_raw_sha:
            return candidate
    return None
