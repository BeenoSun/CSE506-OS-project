"""Reassemble the two missing-ripgrep diagnostics on the witnessed checkout inventories."""
import re
import shlex

from benchmark_gnu_stream_order import _order


# The caller pins the complete command, model call, input position and tape digest. Also
# recognize the two literal program invocations so this parser cannot move lookalike
# output from a command that merely prints or searches for a diagnostic.
EXPECTED_COMMANDS = ["git", "rg", "rg", "ls"]
MISSING = re.compile(r"/(?:usr/)?bin/(?:bash|sh|dash): (?:line )?[1-9][0-9]{0,3}: rg: (?:command )?not found\n")
DENIAL = re.compile(r"(?:permission denied|operation not permitted|approval required|sandbox denied)", re.IGNORECASE)


def _inventory(command):
    if not isinstance(command, str) or len(command) > 8192:
        return False
    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    names, first = [], True
    try:
        for word in lexer:
            if re.fullmatch(r"[;&|\n]+", word):
                first = True
            elif first:
                if re.fullmatch(r"[A-Za-z_]\w*=.*", word):
                    continue
                name = re.sub(r"^/(?:usr/)?bin/(?=(?:git|ls)$)", "", word)
                names.append(name)
                first = False
    except ValueError:
        return False
    return names == EXPECTED_COMMANDS


def _split(raw):
    if (not isinstance(raw, str) or not 0 < len(raw) <= 4096 or not raw.endswith("\n")
            or "\r" in raw or "\x00" in raw):
        return None
    lines = [line + "\n" for line in raw[:-1].split("\n")]
    if not 3 <= len(lines) <= 80:
        return None
    errors, ordinary, positions = [], [], []
    for index, line in enumerate(lines):
        if MISSING.fullmatch(line):
            errors.append(line)
            positions.append(index)
        elif DENIAL.search(line):
            return None
        else:
            ordinary.append(line)
    return (ordinary, errors, positions) if len(errors) == 2 else None


def project_missing_order(command, original_raw, current_raw):
    """Return the sealed original only when both complete ordered streams agree."""
    if not _inventory(command):
        return None
    original, current = _split(original_raw), _split(current_raw)
    if not original or not current or original[:2] != current[:2] or original[2] == current[2]:
        return None
    return original_raw, {"original_error_positions": original[2], "observed_error_positions": current[2]}


def restore_missing_order(command, original_raw, detail):
    """Rebuild the complete observed native body, requiring the same typed projection."""
    original = _split(original_raw)
    if (not original or not _inventory(command) or not isinstance(detail, dict)
            or set(detail) != {"original_error_positions", "observed_error_positions"}):
        raise ValueError("invalid missing-program interleaving evidence")
    before = detail["original_error_positions"]
    if (not isinstance(before, list) or any(type(index) is not int for index in before)
            or before != original[2]):
        raise ValueError("invalid original missing-program positions")
    current_raw = _order(original[0], original[1], detail["observed_error_positions"])
    if project_missing_order(command, original_raw, current_raw) != (original_raw, detail):
        raise ValueError("invalid observed missing-program positions")
    return current_raw
