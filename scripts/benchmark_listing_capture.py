"""Read-only capture of pinned stable-home Matplotlib commands for the private verifier."""
from hashlib import sha256
import json
import os
from pathlib import Path
import pwd
import re
import resource
import shlex
import stat
import subprocess
import sys
import tempfile


WORKSPACE = (Path("/var/lib/cse506-followup07/protocols/native-tools-v3-stable-home/tasks") /
             "matplotlib__matplotlib-23987/work/workspace")
CODEX = Path("/opt/cse506-offline/bin/codex")
COMMAND_SHA256 = "41889a239e96a0525c352feb64fcd47a62450f33dfe2deb32bf45b8576f0261a"
FIFTH_COMMAND_SHA256 = "57e6b0fd6d58edbae31ff1aa53afd152ac059a0fee08680ffb21e87af8d2465d"
RANGES = re.compile(r"[1-9][0-9]{0,4},[1-9][0-9]{0,4}p(?:;[1-9][0-9]{0,4},[1-9][0-9]{0,4}p)*")
LIMIT = 2 * 1024 * 1024


def checked_source(workspace, args):
    if len(args) != 4 or args[:2] != ["sed", "-n"] or not RANGES.fullmatch(args[2]):
        raise ValueError("unexpected source read")
    relative = Path(args[3])
    path = workspace / relative
    if (relative.is_absolute() or ".." in relative.parts or not re.fullmatch(r"[A-Za-z0-9_./-]+", args[3])
            or args[3].startswith("-") or path.resolve(strict=True) != path or not path.is_file()):
        raise ValueError("unexpected source path")


def checked_command(workspace, command):
    if (workspace != WORKSPACE or workspace.resolve(strict=True) != workspace or not workspace.is_dir() or
            not isinstance(command, str) or len(command) > 2048):
        raise ValueError("unexpected listing request")
    digest = sha256(command.encode()).hexdigest()
    if digest not in (COMMAND_SHA256, FIFTH_COMMAND_SHA256):
        raise ValueError("unexpected listing request")
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    branches = [[]]
    for token in lexer:
        if token == ";":
            branches.append([])
        else:
            branches[-1].append(token)
    if digest == COMMAND_SHA256:
        if (len(branches) != 6 or branches[2:] != [
                ["ls", "-al", ".."], ["ls", "-al", str(CODEX.parent)],
                ["python3", "-m", "pytest", "--version"], ["git", "rev-parse", "--is-shallow-repository"]]):
            raise ValueError("unexpected listing command")
        for args in branches[:2]:
            checked_source(workspace, args)
        parts = [shlex.join(args) for args in branches]
    else:
        if (len(branches) != 7 or branches[2] != ["ls", "-a", "/usr/local/bin", "/usr/local/lib", "/tmp"] or
                branches[5] != ["git", "status", "--short", "--ignored", "|", "head", "-35"] or
                branches[6] != ["ls", "-al", "/"]):
            raise ValueError("unexpected listing command")
        for args in (branches[0], branches[1], branches[4]):
            checked_source(workspace, args)
        grep = branches[3]
        if (len(grep) != 8 or grep[:3] != ["grep", "-R", "-nE"] or
                not re.fullmatch(r"[A-Za-z_]+=False\|[A-Za-z_]+=False", grep[3]) or
                grep[4:] != ["lib/matplotlib/tests", "|", "head", "-45"]):
            raise ValueError("unexpected search command")
        search_dir = workspace / grep[4]
        if (search_dir.resolve(strict=True) != search_dir or not search_dir.is_dir() or
                any(path.is_symlink() for path in search_dir.rglob("*"))):
            raise ValueError("unexpected search directory")
        parts = [shlex.join(args) for args in branches]
        for i in (3, 5):
            args = branches[i]
            separator = args.index("|")
            parts[i] = shlex.join(args[:separator]) + " | " + shlex.join(args[separator + 1:])
        # PROC_SUPER_MAGIC identifies the same mount whose link count the final listing observes.
        parts.insert(0, 'test "$(/usr/bin/stat -f -c %t /proc)" = 9fa0 || exit 1')
    return "{ " + "; ".join(parts) + "; } 2>&1"


def capture_command(workspace: Path, command: str) -> bytes:
    uid = os.getuid()
    if uid == 0 or uid != os.geteuid():
        raise ValueError("ordinary user required")
    program = checked_command(workspace, command)
    if workspace.stat().st_uid != uid:
        raise ValueError("unexpected workspace owner")
    grants = {":minimal": "read", str(CODEX): "read", str(workspace): "read"}
    table = ", ".join(json.dumps(k) + "=" + json.dumps(v) for k, v in grants.items())
    argv = [str(CODEX), "--no-daemon", "sandbox", "-C", str(workspace), "-P", "fixture",
            "-c", 'default_permissions="fixture"', "-c", "permissions.fixture.filesystem={" + table + "}",
            "-c", "permissions.fixture.network.enabled=false", "--",
            "/bin/bash", "--noprofile", "--norc", "-c", program]
    account = pwd.getpwuid(uid)
    with tempfile.TemporaryDirectory(dir="/tmp") as directory, tempfile.TemporaryFile() as output:
        home = Path(directory)
        (home / ".codex").mkdir(mode=0o700)
        env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": directory,
               "USER": account.pw_name, "LOGNAME": account.pw_name, "CODEX_HOME": str(home / ".codex"),
               "XDG_RUNTIME_DIR": f"/run/user/{uid}", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONSAFEPATH": "1",
               "PYTHONNOUSERSITE": "1", "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "GIT_OPTIONAL_LOCKS": "0",
               "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
               "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.fsmonitor", "GIT_CONFIG_VALUE_0": "false"}
        completed = subprocess.run(argv, cwd=workspace, env=env, stdin=subprocess.DEVNULL, stdout=output,
                                   stderr=subprocess.DEVNULL, timeout=30, close_fds=True,
                                   preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (LIMIT, LIMIT)))
        output.seek(0)
        captured = output.read(LIMIT)
        if completed.returncode or not 0 < len(captured) < LIMIT:
            raise ValueError("sandbox capture failed")
        return captured


def main():
    try:
        parent_status = Path(f"/proc/{os.getppid()}/status").read_bytes()
        if (os.getuid() == 0 or os.getuid() != os.geteuid() or
                not stat.S_ISFIFO(os.fstat(sys.stdout.fileno()).st_mode) or
                not re.search(rb"^Uid:\s+0\s+0\s+0\s+0$", parent_status, re.MULTILINE)):
            raise ValueError("private parent pipe required")
        raw = sys.stdin.buffer.read(8193)
        if len(raw) > 8192:
            raise ValueError("oversized request")
        request = json.loads(raw)
        if not isinstance(request, dict) or set(request) != {"workspace", "command"}:
            raise ValueError("invalid request")
        sys.stdout.buffer.write(capture_command(Path(request["workspace"]), request["command"]))
        return 0
    except (OSError, ValueError, TypeError, subprocess.SubprocessError, RuntimeError):
        print("Private Matplotlib command capture failed.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
