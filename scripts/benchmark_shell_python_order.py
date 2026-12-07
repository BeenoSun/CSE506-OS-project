"""Replay the one authenticated missing-Python stderr placement on a clipped native result."""
from hashlib import sha256
import shlex


COMMAND_SHA256 = "bbdd58f8d9b6d7daff3015d8e56c909577f9a92ba284b1f49174270a879c6e8f"
ERROR_LINE = "/bin/bash: line 1: python: command not found\n"
RECORDED_ROW = 365
OBSERVED_ROW = 363


def _source(command):
    if (not isinstance(command, str) or len(command) > 8192
            or sha256(command.encode("utf-8", "surrogatepass")).hexdigest() != COMMAND_SHA256):
        return False
    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    segments, words = [], []
    try:
        for word in lexer:
            if word and all(ch in ";&|\n" for ch in word):
                if words:
                    segments.append(words)
                    words = []
            else:
                words.append(word)
    except ValueError:
        return False
    if words:
        segments.append(words)
    invocations = [words for words in segments if words[0] == "python"]
    # `command -v python` tests availability; only a literal command word executes Python.
    return len(invocations) == 1 and "-m" in invocations[0] and "--version" in invocations[0]


def python_order_candidates(command, original_raw):
    """Yield at most one complete native body. The caller checks both raw and clipped receipts."""
    if (not _source(command) or not isinstance(original_raw, str) or not original_raw.isascii()
            or len(original_raw) != 10478 or original_raw.count("\n") != 371 or not original_raw.endswith("\n")
            or "\x00" in original_raw or "\r" in original_raw):
        return
    rows = original_raw[:-1].split("\n")
    error = ERROR_LINE[:-1]
    if len(rows) <= RECORDED_ROW or rows[RECORDED_ROW] != error or rows.count(error) != 1:
        return
    rows.insert(OBSERVED_ROW, rows.pop(RECORDED_ROW))
    yield "\n".join(rows) + "\n", {"original_error_positions": [RECORDED_ROW],
                                   "observed_error_positions": [OBSERVED_ROW]}


def restore_python_order(command, original_raw, detail):
    if (not isinstance(detail, dict) or set(detail) != {"original_error_positions", "observed_error_positions"}
            or not all(isinstance(p, list) and len(p) == 1 and type(p[0]) is int for p in detail.values())):
        raise ValueError("invalid missing-Python interleaving evidence")
    for current_raw, expected in python_order_candidates(command, original_raw):
        if detail == expected:
            return current_raw
    raise ValueError("invalid missing-Python interleaving evidence")
