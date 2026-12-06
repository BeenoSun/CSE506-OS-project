"""Privileged descriptor handoff for the reviewed public OpenAI API recorder."""
from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import stat


KEY_PATH = Path("/etc/cse506/openai-api-key")
LEDGER_PATH = Path("/var/lib/cse506-api-pilot/budget.json")


class ApiCredentialError(ValueError):
    """Only fixed configuration error codes cross the privileged boundary."""


def _fd(stack, path, flags, mode=0o600, *, dir_fd=None):
    descriptor = os.open(path, flags | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK, mode, dir_fd=dir_fd)
    stack.callback(os.close, descriptor)
    return descriptor


def _private_fd(stack, path, *, ledger=False):
    if ledger:
        path.parent.mkdir(mode=0o700, exist_ok=True)
    parent = _fd(stack, path.parent, os.O_RDONLY | os.O_DIRECTORY)
    directory = os.fstat(parent)
    if directory.st_uid != 0 or stat.S_IMODE(directory.st_mode) != 0o700:
        raise ValueError("API credential and budget directories must be root-owned and mode 0700")
    flags = (os.O_RDWR | os.O_APPEND | os.O_CREAT) if ledger else os.O_RDONLY
    descriptor = _fd(stack, path.name, flags, dir_fd=parent)
    info = os.fstat(descriptor)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1):
        raise ValueError("API credential and budget files must be single-link root-owned regular files, mode 0600")
    if ledger:
        os.fsync(parent)
    return descriptor, info.st_size


@contextmanager
def relay_fds():
    """Give only the recording relay a key pipe and stable append-only ledger handle."""
    with ExitStack() as lifetime:
        with ExitStack() as preparation:
            try:
                key_fd, size = _private_fd(preparation, KEY_PATH)
            except (OSError, ValueError):
                raise ApiCredentialError("public_api_key_not_configured_or_insecure") from None
            if not 1 <= size <= 4096:
                raise ApiCredentialError("public_api_key_not_configured_or_insecure")
            try:
                ledger_fd, _ = _private_fd(lifetime, LEDGER_PATH, ledger=True)
            except (OSError, ValueError):
                raise ApiCredentialError("public_api_budget_ledger_unavailable") from None
            reader, writer = os.pipe2(os.O_CLOEXEC)
            lifetime.callback(os.close, reader)
            preparation.callback(os.close, writer)
            remaining = size
            while remaining:
                transferred = os.splice(key_fd, writer, remaining)
                if not transferred:
                    raise ApiCredentialError("public_api_credential_handoff_failed")
                remaining -= transferred
        # splice transfers in kernel memory. The parent never reads or parses the key.
        yield reader, ledger_fd
