"""Account a native benchmark's serialized model and foreground Bash phases on Linux.

The host hooks open/close one tool slot. The Bash startup file executes the
meter inside the existing sandbox. Only the fresh measurement directory needs
sandbox write access. Each closed receipt is moved into the host's private
sibling directory. No command text, output or model content is persisted.
"""

import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import stat
import sys
import time


KEY = re.compile(r"[0-9a-f]{64}\Z")
FIELDS = {"tool_key", "command_sha256", "start_ns", "end_ns", "cpu_ns", "reaped"}
ACTIVE = "active.json"
RECEIPT = "complete.json"
ARCHIVE = "tool-accounting"
METHOD = "Linux wait4, foreground Bash subreaper, user plus system CPU"


def _digest(command):
    return hashlib.sha256(os.fsencode(command)).hexdigest()


def _write(path, record):
    with path.open("x", encoding="ascii") as stream:
        json.dump(record, stream, sort_keys=True)


def _read(path):
    # Shared scratch is visible to the public benchmark. Do not follow links,
    # block on a FIFO, or copy unbounded or arbitrary content into the host log.
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("expected a regular measurement file")
            data = stream.read(1025)
        if len(data) > 1024:
            raise ValueError("oversized measurement file")
        record = json.loads(data)
    except (OSError, UnicodeError, ValueError) as exc:
        raise ValueError("missing or invalid CPU measurement") from exc
    if not isinstance(record, dict):
        raise ValueError("invalid measurement structure")
    return record


def prepare_tool(measurement_dir, tool_key, original_cmd):
    """Arm precisely one Bash action after the existing guard has allowed it."""
    if not isinstance(tool_key, str) or not KEY.fullmatch(tool_key):
        raise ValueError("invalid tool identity")
    scratch = Path(measurement_dir)
    if any(scratch.iterdir()):
        raise ValueError("stale or overlapping tool measurement")
    _write(scratch / ACTIVE, {"tool_key": tool_key, "command_sha256": _digest(original_cmd)})


def _validate_receipt(record, tool_key, command_sha256):
    if (set(record) != FIELDS or record["tool_key"] != tool_key
            or record["command_sha256"] != command_sha256):
        raise ValueError("mismatched tool measurement")
    numbers = ("start_ns", "end_ns", "cpu_ns", "reaped")
    if (any(type(record[key]) is not int for key in numbers)
            or not 0 < record["start_ns"] <= record["end_ns"]
            or record["cpu_ns"] < 0 or record["reaped"] < 1):
        raise ValueError("invalid kernel measurement")


def finish_tool(measurement_dir, tool_key):
    """Archive a complete matched receipt outside the tool's writable area."""
    scratch = Path(measurement_dir)
    active = _read(scratch / ACTIVE)
    if not KEY.fullmatch(tool_key) or active.get("tool_key") != tool_key:
        raise ValueError("tool identity changed during measurement")
    command_sha256 = active.get("command_sha256")
    if not isinstance(command_sha256, str) or not KEY.fullmatch(command_sha256):
        raise ValueError("invalid tool command digest")
    record = _read(scratch / RECEIPT)
    _validate_receipt(record, tool_key, command_sha256)
    archive = scratch.parent / ARCHIVE
    archive.mkdir(mode=0o700, exist_ok=True)
    _write(archive / (tool_key + ".json"), record)
    (scratch / RECEIPT).unlink()
    (scratch / ACTIVE).unlink()


def _run(scratch, login, command, shell_args):
    active = _read(scratch / ACTIVE)
    if (not isinstance(active.get("tool_key"), str)
            or not KEY.fullmatch(active["tool_key"])
            or active.get("command_sha256") != _digest(command)):
        raise ValueError("shell invocation does not match the native hook")
    # PR_SET_CHILD_SUBREAPER makes orphans reparent here. wait4 returns the
    # usage of each reaped process *including* descendants it already waited
    # for. Each unit of service is then included once, even for tiny children.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "PR_SET_CHILD_SUBREAPER")
    started = time.monotonic_ns()
    main = os.fork()
    if main == 0:
        try:
            os.environ.pop("BASH_ENV", None)
            os.environ.pop("CSE506_BENCHMARK_USAGE", None)
            level = os.environ.get("SHLVL", "")
            if level.isdecimal() and int(level):
                os.environ["SHLVL"] = str(int(level) - 1)
            # The outer login shell already loaded its startup files. Preserve
            # login-shell status, cwd, exported environment, argv and stdio.
            flags = "-lc" if login == "login" else "-c"
            os.execv("/bin/bash", ["/bin/bash", "--noprofile", "--norc",
                                   flags, command, *shell_args])
        except BaseException:
            os._exit(126)
    cpu_ns = reaped = 0
    main_status = None
    while True:
        try:
            pid, status, usage = os.wait4(-1, 0)
        except ChildProcessError:
            break
        reaped += 1
        # Linux exports timeval microseconds. Avoid a tick-quantized /proc sum.
        cpu_ns += (round(usage.ru_utime * 1_000_000)
                   + round(usage.ru_stime * 1_000_000)) * 1000
        if pid == main:
            main_status = os.waitstatus_to_exitcode(status)
    if main_status is None:
        raise RuntimeError("did not reap foreground shell")
    _write(scratch / RECEIPT, {**active, "start_ns": started, "end_ns": time.monotonic_ns(),
                               "cpu_ns": cpu_ns, "reaped": reaped})
    if main_status < 0:
        signum = -main_status
        if signum not in (signal.SIGKILL, signal.SIGSTOP):
            signal.signal(signum, signal.SIG_DFL)
        os.kill(os.getpid(), signum)
    return main_status


def summarize(run_dir, start_ns, end_ns):
    """Use actual completed hook phases and wait4 receipts within agent lifetime."""
    if type(start_ns) is not int or type(end_ns) is not int or not 0 < start_ns < end_ns:
        raise ValueError("invalid native execution interval")
    directory = Path(run_dir)
    try:
        with (directory / "hooks.jsonl").open(encoding="utf-8") as stream:
            hooks = [json.loads(line) for line in stream]
    except (OSError, UnicodeError, ValueError) as exc:
        raise ValueError("cannot read native lifecycle trace") from exc
    wall_ns = end_ns - start_ns
    llm_to_tool = tool_to_llm = cpu_ns = 0
    active = previous = None
    last = start_ns
    receipts = set()
    saw_stop = False
    for hook in hooks:
        if not isinstance(hook, dict):
            raise ValueError("invalid lifecycle record")
        event, timestamp = hook.get("event"), hook.get("entry_ns")
        if type(timestamp) is not int or not last <= timestamp <= end_ns or saw_stop:
            raise ValueError("invalid hook timing")
        last = timestamp
        guard = hook.get("guard", {})
        if guard.get("violations") or guard.get("decision") == "deny":
            raise ValueError("restricted workflow violation")
        if event in ("PreModelRequest", "PreToolUse"):
            if active is not None:
                raise ValueError("overlapping native phases")
            kind = "model" if event == "PreModelRequest" else "tool"
            key = hook.get("request_key" if kind == "model" else "tool_key")
            if not isinstance(key, str) or not key:
                raise ValueError("missing native phase identity")
            if kind == "tool" and (not KEY.fullmatch(key) or key in receipts
                                   or hook.get("tool_name") != "Bash"):
                raise ValueError("unaccounted or duplicate local tool")
            if previous is None and kind != "model":
                raise ValueError("workflow did not start with a model request")
            llm_to_tool += previous == "model" and kind == "tool"
            tool_to_llm += previous == "tool" and kind == "model"
            active = (kind, key, timestamp, hook.get("command_sha256"))
        elif event in ("PostModelRequest", "PostToolUse"):
            kind = "model" if event == "PostModelRequest" else "tool"
            key = hook.get("request_key" if kind == "model" else "tool_key")
            if not active or (kind, key) != active[:2]:
                raise ValueError("unmatched native phase completion")
            if kind == "model":
                if hook.get("status") != "completed":
                    raise ValueError("unsuccessful model request")
            else:
                if hook.get("tool_name") != "Bash" or not hook.get("tool_response_present"):
                    raise ValueError("missing completed native tool")
                if not isinstance(active[3], str) or not KEY.fullmatch(active[3]):
                    raise ValueError("missing verified command digest")
                record = _read(directory / ARCHIVE / (key + ".json"))
                _validate_receipt(record, key, active[3])
                if not active[2] <= record["start_ns"] <= record["end_ns"] <= timestamp:
                    raise ValueError("tool CPU interval outside its hook pair")
                cpu_ns += record["cpu_ns"]
                receipts.add(key)
            previous, active = kind, None
        elif event == "Stop":
            if active is not None or previous != "model":
                raise ValueError("incomplete model/tool phase at stop")
            saw_stop = True
        else:
            raise ValueError("unexpected native lifecycle event")
    if not saw_stop:
        raise ValueError("missing native stop hook")
    if ({path.name for path in (directory / ARCHIVE).glob("*")}
            != {key + ".json" for key in receipts} or any((directory / "tool-usage").iterdir())):
        raise ValueError("unmatched tool accounting files")
    return {"tool_cpu_ns": cpu_ns, "wall_ns": wall_ns, "llm_to_tool": llm_to_tool,
            "tool_to_llm": tool_to_llm, "tool_calls": len(receipts), "accounting": METHOD,
            "C": cpu_ns / wall_ns, "F": (llm_to_tool + tool_to_llm) * 60_000_000_000 / wall_ns}


if __name__ == "__main__":
    # The bootstrap supplies the original shell's command, $0 and $@ verbatim.
    try:
        sys.exit(_run(Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4:]))
    except (OSError, ValueError, RuntimeError, IndexError):
        print("Native benchmark tool measurement failed", file=sys.stderr)
        sys.exit(125)
