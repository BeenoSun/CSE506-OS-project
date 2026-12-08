"""Start one unprivileged benchmark relay and authenticate its private readiness receipt."""
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
import fcntl
import json
import os
from pathlib import Path
import pwd
import re
import signal
import stat
import subprocess
import time
from urllib.parse import urlsplit

from api_replay_fds import LEDGER_PATH
from benchmark_protocol import NATIVE_PROFILE, PILOTS
from benchmark_relay_fds import relay_fds
from benchmark_tape import INSTANCE, MAX_EXCHANGES
from replay_private_controls import private_tape_location


RELAY = Path(__file__).resolve().with_name("benchmark_relay.py")
PYTHON = "/usr/bin/python3"


class RelayProcessError(RuntimeError):
    """A screened supervisor error safe to include in a public trial summary."""


@dataclass
class RelayProcess:
    endpoint: str
    journal: Path
    pid: int
    returncode: int | None = None


def _stop(process, *, timeout=12):
    if process.poll() is None:
        process.send_signal(signal.SIGTERM)
    try:
        return process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        return process.wait(timeout=3)


def _ready(directory, process, uid, cpu):
    until = time.monotonic() + 12
    while process.poll() is None and time.monotonic() < until:
        try:
            fd = os.open("ready.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        except FileNotFoundError:
            time.sleep(0.03)
            continue
        with os.fdopen(fd, "rb") as f:
            info = os.fstat(fd)
            if info.st_nlink == 2:
                # The relay installs readiness with link(2), then removes its temporary name.
                time.sleep(0.01)
                continue
            if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                    or info.st_uid != uid or info.st_nlink != 1 or not 1 <= info.st_size <= 4096):
                raise RelayProcessError("invalid_relay_identity")
            raw = f.read(4097)
        try:
            ready = json.loads(raw)
            endpoint = ready["base_url"]
            parsed = urlsplit(endpoint)
            proc = Path("/proc") / str(process.pid)
            uids = next(line for line in (proc / "status").read_text().splitlines()
                        if line.startswith("Uid:")).split()[1:]
            start_ticks = int((proc / "stat").read_text().rsplit(")", 1)[1].split()[19])
            if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port
                    or parsed.username is not None or parsed.password is not None or parsed.query
                    or parsed.fragment or not re.fullmatch(r"/[0-9a-f]{32}/v1", parsed.path)
                    or ready["pid"] != process.pid or ready["uid"] != uid or uids != [str(uid)] * 4
                    or ready["start_ticks"] != start_ticks or ready["cpu_affinity"] != [cpu]
                    or os.sched_getaffinity(process.pid) != {cpu}
                    or os.sched_getscheduler(process.pid) != os.SCHED_OTHER):
                raise RelayProcessError("invalid_relay_identity")
        except (KeyError, OSError, TypeError, ValueError, StopIteration) as exc:
            raise RelayProcessError("invalid_relay_identity") from exc
        return endpoint
    raise RelayProcessError("endpoint_startup_failed")


@contextmanager
def running_relay(mode, candidate, workspace, private, tape, relay_uid, cpu, max_requests,
                  phase, ledger_path, *, scripts_dir=None, workflow_profile=None, retain_tool_results=False,
                  listing_proof=None, compare_retained_directories=False, initial_git_head=None,
                  capture_patch_originals=False, qualified_patch_witness_fd=None, reliability_v2=False,
                  diagnostic_commands=(), shell_witness_fd=None, followup09=False, fixed_outcomes=None):
    """Yield a live loopback endpoint. After exit the handle contains its final status.

    The supervisor supplies only descriptor numbers in recorder argv, closes its
    copies before starting Codex, and never opens the key or ledger for replay.
    """
    workspace, private, tape = map(Path, (workspace, private, tape))
    from benchmark_e2e_shell_witness import SOURCES as HISTORICAL_SHELLS
    if shell_witness_fd is not None and (not reliability_v2 or candidate not in HISTORICAL_SHELLS
            or mode != "replay" or type(shell_witness_fd) is not int or shell_witness_fd < 3):
        raise RelayProcessError("invalid_reliability_shell_witness")
    if diagnostic_commands and (mode != "replay" or workflow_profile != NATIVE_PROFILE or initial_git_head is None
            or reliability_v2 or capture_patch_originals or not 1 <= len(diagnostic_commands) <= 2
            or any(not re.fullmatch("[0-9a-f]{64}", c) for c in diagnostic_commands)):
        raise RelayProcessError("invalid_diagnostic_configuration")
    if type(reliability_v2) is not bool or reliability_v2 and (
            mode != "replay" or workflow_profile != NATIVE_PROFILE or initial_git_head is None or capture_patch_originals):
        raise RelayProcessError("invalid_reliability_replay_configuration")
    if type(followup09) is not bool or followup09 and not reliability_v2:
        raise RelayProcessError("invalid_followup09_replay_configuration")
    if fixed_outcomes is not None and not followup09:
        raise RelayProcessError("fixed outcomes require an offline Follow-up 09 session")
    if initial_git_head is not None and (mode != "replay" or workflow_profile != NATIVE_PROFILE
            or not isinstance(initial_git_head, str) or not re.fullmatch("[0-9a-f]{40}", initial_git_head)):
        raise RelayProcessError("invalid_evaluation_initial_checkout")
    if (capture_patch_originals or qualified_patch_witness_fd is not None) and (
            initial_git_head is None or (capture_patch_originals and qualified_patch_witness_fd is not None)):
        raise RelayProcessError("invalid_qualification_witness_configuration")
    if qualified_patch_witness_fd is not None:
        fd = qualified_patch_witness_fd
        if type(fd) is not int or fd < 3:
            raise RelayProcessError("invalid_qualification_witness_descriptor")
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) not in (0o400, 0o600) or not 0 < info.st_size <= 1024 * 1024
                or fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE != os.O_RDONLY):
            raise RelayProcessError("invalid_qualification_witness_descriptor")
    if compare_retained_directories and (mode != "replay" or workflow_profile != NATIVE_PROFILE):
        raise RelayProcessError("invalid_replay_directory_evidence")
    if listing_proof is not None and (mode != "replay" or workflow_profile != NATIVE_PROFILE
            or candidate != PILOTS[0] or Path(listing_proof).parent != tape.parent.parent
            or Path(listing_proof).name not in ("listing-proof.json", "listing-proof-2.json")):
        raise RelayProcessError("invalid_replay_listing_proof")
    if retain_tool_results and (mode != "record" or workflow_profile != NATIVE_PROFILE):
        raise RelayProcessError("invalid_tool_result_retention")
    if mode == "live" and (workflow_profile != NATIVE_PROFILE
            or ledger_path != Path("/var/lib/cse506-followup10/budget/usage.jsonl")
            or tape != private / "unused" or any((capture_patch_originals, retain_tool_results))):
        raise RelayProcessError("invalid_live_configuration")
    if (mode not in ("record", "replay", "live") or workflow_profile not in (None, NATIVE_PROFILE)
            or not INSTANCE.fullmatch(candidate)
            or phase not in ("feasibility", "screening") or not 1 <= max_requests <= MAX_EXCHANGES
            or type(relay_uid) is not int or relay_uid <= 0 or cpu not in os.sched_getaffinity(0)
            or not all(path.is_absolute() for path in (workspace, private, tape))):
        raise RelayProcessError("invalid_relay_configuration")
    if mode in ("record", "live") and (not ledger_path or not Path(ledger_path).is_absolute()
                             or Path(ledger_path).resolve() == LEDGER_PATH.resolve()):
        raise RelayProcessError("invalid_benchmark_ledger")
    if (not private_tape_location(private / "ready.json", reading=False)
            or not private_tape_location(tape, reading=mode == "replay")
            or private.stat().st_uid != relay_uid or tape.parent.stat().st_uid != relay_uid):
        raise RelayProcessError("invalid_relay_directory")
    try:
        gid = pwd.getpwuid(relay_uid).pw_gid
    except KeyError:
        gid = relay_uid
    if gid <= 0:
        raise RelayProcessError("invalid_relay_identity")
    script = RELAY if scripts_dir is None else Path(scripts_dir) / RELAY.name
    if not script.is_absolute():
        raise RelayProcessError("invalid_relay_configuration")
    command = [PYTHON, "-E", "-s", "-B", str(script), "--mode", mode, "--instance", candidate,
               "--workspace", str(workspace), "--tape", str(tape), "--ready", str(private / "ready.json"),
               "--journal", str(private / "journal.jsonl"), "--cpu", str(cpu),
               "--max-requests", str(max_requests), "--phase", phase]
    if workflow_profile is not None:
        command.extend(("--workflow-profile", workflow_profile))
    if initial_git_head is not None:
        command.extend(("--initial-git-head", initial_git_head))
    if diagnostic_commands:
        command += ["--diagnose-shell-commands", ",".join(diagnostic_commands)]
    if reliability_v2:
        command.append("--reliability-v2")
    if followup09:
        command.append("--followup09")
    if fixed_outcomes is not None:
        command.extend(("--fixed-trajectory-outcomes", json.dumps(fixed_outcomes, separators=(",", ":"))))
    if capture_patch_originals:
        command.append("--capture-patch-originals")
    if retain_tool_results:
        command.append("--retain-tool-results")
    with ExitStack() as scope:
        directory = os.open(private, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
        scope.callback(os.close, directory)
        with ExitStack() as launch:
            # Anchor creates to this directory inode and refuse existing names.
            log = os.open("relay.log", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                          0o600, dir_fd=directory)
            launch.callback(os.close, log)
            descriptors = ()
            if mode in ("record", "live"):
                descriptors = launch.enter_context(relay_fds(ledger_path=ledger_path))
                key, ledger = descriptors
                command += ["--api-key-fd", str(key), "--api-budget-ledger-fd", str(ledger)]
            elif listing_proof is not None:
                fd = os.open(listing_proof, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
                launch.callback(os.close, fd)
                info = os.fstat(fd)
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                        or stat.S_IMODE(info.st_mode) not in (0o400, 0o600) or not 0 < info.st_size <= 1024 * 1024):
                    raise RelayProcessError("invalid_replay_listing_proof")
                descriptors = (fd,)
                command += ["--listing-proof-fd", str(fd)]
            if compare_retained_directories:
                command.append("--compare-retained-directories")
                for name, option in (("tool-results.json", "--tool-results-fd"), ("journal.jsonl", "--record-journal-fd")):
                    fd = os.open(tape.parent / name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
                    launch.callback(os.close, fd)
                    info = os.fstat(fd)
                    if (not stat.S_ISREG(info.st_mode) or info.st_uid != relay_uid or info.st_nlink != 1
                            or stat.S_IMODE(info.st_mode) != 0o600 or not 0 < info.st_size <= 64 * 1024 * 1024):
                        raise RelayProcessError("invalid_replay_directory_evidence")
                    descriptors += (fd,)
                    command += [option, str(fd)]
            if shell_witness_fd is not None:
                descriptors += (shell_witness_fd,)
                command += ["--shell-witness-fd", str(shell_witness_fd)]
            if qualified_patch_witness_fd is not None:
                descriptors += (qualified_patch_witness_fd,)
                command += ["--qualified-patch-witness-fd", str(qualified_patch_witness_fd)]
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                       env={"HOME": str(private), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
                                       cwd=private, close_fds=True, pass_fds=descriptors,
                                       user=relay_uid, group=gid, extra_groups=[], umask=0o077,
                                       start_new_session=True)
        handle = RelayProcess("", private / "journal.jsonl", process.pid)
        try:
            handle.endpoint = _ready(directory, process, relay_uid, cpu)
            yield handle
        finally:
            handle.returncode = _stop(process, timeout=60 if retain_tool_results else 12)
