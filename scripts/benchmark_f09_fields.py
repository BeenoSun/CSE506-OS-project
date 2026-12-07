"""Reconstruct bounded display fields and a split diagnostic from a sealed full native result."""
from collections import defaultdict
from datetime import datetime
from hashlib import sha256
import re
import shlex

from benchmark_gnu_stream_order import _operands, diagnostic_kind
from benchmark_sealed_ls import _eligible


# These full command hashes come from the frozen native recordings. Their ls output
# inventories were independently observed; only generated directory rows qualify.
DIRECTORY_COMMANDS = {
    "41889a239e96a0525c352feb64fcd47a62450f33dfe2deb32bf45b8576f0261a",
    "57e6b0fd6d58edbae31ff1aa53afd152ac059a0fee08680ffb21e87af8d2465d",
    "f8568a229291eebbe354bc8a8fcc385b6988d9846f193f0f209483146c983ddb",
    "296be82d93c877b54b5c559b19251bc9bd5bd1b2397779d95082c86a069c524a",
    "62fa1bce58b1e1b0cf6737e578d320a34a4a139df3191df35a796b8133794554",
}
ROOT = "57e6b0fd6d58edbae31ff1aa53afd152ac059a0fee08680ffb21e87af8d2465d"
DURATION = "32dece64de2650c15e8704493c207f94eafb68e6707faa65cf807f743124e667"
SPLIT = "e4b60b631859dd452c96545ad7fc27e2efa232d7651aa867018d6abf8eca0065"
GENERATED = {".", "..", "workspace", "cse506-offline", "bin"}
ROOT_NAMES = {".", "..", "dev", "opt", "proc", "var"}
STAMP = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) (?: [1-9]|[12][0-9]|3[01]) (?:[01][0-9]|2[0-3]):[0-5][0-9]"
DIRECTORY = re.compile(r"^(d[rwxStTs-]{9}[.+@]? +)([1-9][0-9]{0,8})( +[^ \t\n]+ +[^ \t\n]+ +[0-9]+ +)("
                       + STAMP + r")( )([^\r\n]+)$", re.MULTILINE)
SECONDS = re.compile(r"(?<![\w.])(?:0|[1-9][0-9]{0,2})\.[0-9]{1,3}s(?![\w.])")
SUMMARY = re.compile(r"(?:[0-9]+ (?:passed|failed|skipped|deselected|xfailed|xpassed|warnings?|errors?)\b.*? in )"
                     r"((?:0|[1-9][0-9]{0,2})\.[0-9]{1,3}s)(?:\s*=*)?$")


def sha(text):
    return sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _clock(value):
    if not re.fullmatch(STAMP, value):
        return False
    try:
        datetime.strptime("2000 " + value, "%Y %b %d %H:%M")
    except ValueError:
        return False
    return True


def _runs_pytest(command):
    if any(c in command for c in "\n;&|<>$()`"):
        return False
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    return (bool(words) and words[0] in ("pytest", "py.test", "/usr/bin/pytest") or
            len(words) >= 3 and words[0] in ("python", "python3", "/usr/bin/python3") and words[1:3] == ["-m", "pytest"])


def display_slots(full, call, cmd, workspace):
    """Enumerate writable display spans in this original body. All other bytes are fixed."""
    command_hash = sha(cmd)
    probe = "Process exited with code 0\nOutput:\n" + full
    eligible = _eligible(call, probe, workspace) if command_hash not in DIRECTORY_COMMANDS else None
    minute_ends = {b for _, b in eligible[2][0]} if eligible else set()
    slots = []
    for m in DIRECTORY.finditer(full):
        name = m[6]
        known = command_hash in DIRECTORY_COMMANDS and name in (ROOT_NAMES if command_hash == ROOT else GENERATED)
        if known or m.end(4) in minute_ends:
            slots.append(("date", *m.span(4)))
            if command_hash == ROOT and name == "proc":
                slots.append(("links", *m.span(2)))
    if command_hash == DURATION:
        # The immutable scikit-learn call contains a single test duration.
        matches = list(SECONDS.finditer(full))
        if len(matches) == 1:
            slots.append(("seconds", *matches[0].span()))
    elif _runs_pytest(cmd):
        last = full.rstrip("\n").rsplit("\n", 1)[-1]
        if m := SUMMARY.search(last):
            prefix = last[:m.start()]
            if not prefix.strip("= "):
                offset = len(full.rstrip("\n")) - len(last)
                slots.append(("seconds", offset + m.start(1), offset + m.end(1)))
    slots.sort(key=lambda s: s[1])
    return slots if len(slots) <= 48 else []


def _values(kind, old, value):
    if not isinstance(value, str) or len(value) > 16:
        return False
    if kind == "date":
        return _clock(value)
    if kind == "links":
        return re.fullmatch(r"[1-9][0-9]{0,8}", value) is not None
    return SECONDS.fullmatch(value) is not None and len(value.split(".")[1]) == len(old.split(".")[1])


def apply_fields(full, slots, replacements):
    if not isinstance(replacements, list) or len(replacements) > len(slots):
        raise ValueError("invalid display substitutions")
    pieces, end, previous = [], 0, -1
    for change in replacements:
        if not isinstance(change, list) or len(change) != 2:
            raise ValueError("invalid display substitution")
        index, value = change
        if type(index) is not int or not previous < index < len(slots):
            raise ValueError("invalid display position")
        kind, a, b = slots[index]
        if not _values(kind, full[a:b], value) or full[a:b] == value:
            raise ValueError("invalid replacement display")
        pieces.extend((full[end:a], value))
        end, previous = b, index
    return "".join([*pieces, full[end:]])


def infer_fields(full, visible, actual, slots, *, clipping_half=None):
    """Extract only visible replacements from the received bytes. Check the entire result later."""
    if not slots:
        return []
    # Project full native offsets onto the visible prefix/suffix of the CLI clip.
    mapped = {}
    for i, (_, a, b) in enumerate(slots):
        if clipping_half is None:
            mapped[i] = a, b
        elif b <= clipping_half:
            prefix = visible.index("\n\n") + 2
            mapped[i] = a + prefix, b + prefix
        elif a >= len(full) - clipping_half:
            mapped[i] = a + len(visible) - len(full), b + len(visible) - len(full)
    old_lines = visible.splitlines(keepends=True)
    old_start, line_index = 0, 0
    per_line = defaultdict(list)
    for i, (a, b) in mapped.items():
        while line_index < len(old_lines) and a >= old_start + len(old_lines[line_index]):
            old_start += len(old_lines[line_index])
            line_index += 1
        if line_index < len(old_lines):
            per_line[line_index].append((i, a-old_start, b-old_start))
    replacements = []
    new_lines = actual.splitlines(keepends=True)
    for row, fields in per_line.items():
        # A single concurrent stderr line can move past this listing row. Match
        # unchanged line bytes first at the original position, then other positions.
        pattern, end = [], 0
        for i, a, b in fields:
            kind = slots[i][0]
            var = {"date": STAMP, "links": r"[1-9][0-9]{0,8}", "seconds": SECONDS.pattern}[kind]
            pattern.extend((re.escape(old_lines[row][end:a]), "(" + var + ")"))
            end = b
        pattern.append(re.escape(old_lines[row][end:]))
        exp = re.compile("".join(pattern))
        match = exp.fullmatch(new_lines[row]) if row < len(new_lines) else None
        if match is None:
            candidates = {m.groups() for line in new_lines if (m := exp.fullmatch(line))}
            if len(candidates) != 1:
                continue
            values = candidates.pop()
        else:
            values = match.groups()
        for (i, a, b), new in zip(fields, values, strict=True):
            if old_lines[row][a:b] != new:
                replacements.append([i, new])
    return replacements


def _parts(cmd, body):
    if sha(cmd) != SPLIT or not body.isascii() or len(body) > 65536:
        return None
    offsets = [(m.start(), m.end()) for m in re.finditer(r"^ls: [^\n]{1,512}\n", body, re.MULTILINE)
               if diagnostic_kind(m[0], _operands(cmd)) == "ls"]
    if len(offsets) != 1:
        return None
    a, b = offsets[0]
    return body[:a] + body[b:], body[a:b]


def restore_split(cmd, original, split):
    pair = _parts(cmd, original)
    if (not pair or not isinstance(split, list) or len(split) != 3
            or any(type(n) is not int for n in split)):
        raise ValueError("invalid interleaved ls diagnostic")
    ordinary, error = pair
    cut, a, b = split
    if not 1 <= cut < len(error) or not 0 <= a < b <= len(ordinary):
        raise ValueError("invalid interleaved diagnostic placement")
    return ordinary[:a] + error[:cut] + ordinary[a:b] + error[cut:] + ordinary[b:]


def infer_split(cmd, original, actual):
    """Find a two-piece monotone shuffle, retaining every byte in each underlying stream."""
    pair = _parts(cmd, original)
    if not pair or len(actual) != len(original) or not actual.isascii() or original == actual:
        return None
    ordinary, error = pair
    # In a common prefix the divergence may start with bytes also present in
    # normal stdout. Search all occurrences of the distinguishable prefix/suffix.
    for cut in [4, *range(1, len(error))]:
        first, second = error[:cut], error[cut:]
        if len(first) >= len(second):
            starts = [m.start() for m in re.finditer(re.escape(first), actual)]
            for a in starts:
                if actual[:a] != ordinary[:a]:
                    continue
                tail = actual[a+cut:]
                for m in re.finditer(re.escape(second), tail):
                    b = a + m.start()
                    if b > a and ordinary[a:b] == tail[:m.start()] and ordinary[b:] == tail[m.end():]:
                        return [cut, a, b]
        else:
            for m in re.finditer(re.escape(second), actual):
                b = m.start() - cut
                if b < 0 or actual[m.end():] != ordinary[b:]:
                    continue
                for p in re.finditer(re.escape(first), actual[:m.start()]):
                    a = p.start()
                    if a < b and ordinary[:a] == actual[:a] and ordinary[a:b] == actual[p.end():m.start()]:
                        return [cut, a, b]
    return None
