"""Reconstruct the two measured sandbox-root listings from their full native hashes."""
from hashlib import sha256
import re


ROOT_NAMES = (".", "..", "bin", "dev", "etc", "lib", "lib64", "opt", "proc", "sbin", "usr", "var")
MOUNT_CLOCKS = {".", "..", "dev", "opt", "proc", "var"}
DIRECTORY = re.compile(
    r"^d[rwxStTs-]{9}[.+@]? +(?P<links>[1-9][0-9]*) +[^ \t]+ +[^ \t]+ +[0-9]+ +"
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) +(?:[1-9]|[12][0-9]|3[01]) +"
    r"(?P<minute>(?:[01][0-9]|2[0-3]):[0-5][0-9]) (?P<name>\S+)\n$"
)


def reconstruct_fifth(captured, target, minutes):
    """Try only known kernel-generated fields; the complete raw output must match its native SHA."""
    value = captured.decode("ascii")
    last_total = list(re.finditer(r"^total [0-9]+\n", value, re.MULTILINE))
    if not last_total:
        raise ValueError("missing sandbox root listing")
    start = last_total[-1].end()
    lines = value[start:].splitlines(keepends=True)
    if len(lines) != len(ROOT_NAMES):
        raise ValueError("unexpected sandbox root entries")
    clocks = []
    nlink = link_span = None
    for name, line in zip(ROOT_NAMES, lines, strict=True):
        match = DIRECTORY.fullmatch(line)
        if not match or match["name"] != name:
            raise ValueError("unexpected sandbox root row")
        if name in MOUNT_CLOCKS:
            a, b = match.span("minute")
            clocks.append((start + a, start + b))
        if name == "proc":
            a, b = match.span("links")
            nlink = int(match["links"])
            link_span = start + a, start + b
        start += len(line)
    # This bounded search is merely a way to supply candidates. Both native
    # full-byte hashes and both independent Responses digests gate acceptance.
    a, b = link_span
    for minute in minutes:
        if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", minute):
            raise ValueError("invalid historical clock")
        buf = bytearray(captured)
        for lo, hi in clocks:
            buf[lo:hi] = minute.encode("ascii")
        for count in range(max(2, nlink - 256), nlink + 257):
            candidate = buf[:a] + str(count).encode("ascii") + buf[b:]
            if sha256(candidate).hexdigest() == target:
                return candidate.decode("ascii")
    raise ValueError("sandbox root listing did not reproduce measured output")
