"""Give a Follow-up 07 recorder its own budget descriptor and one credential pipe."""
from contextlib import ExitStack, contextmanager
import os
from pathlib import Path

from api_replay_fds import ApiCredentialError, KEY_PATH, LEDGER_PATH, _private_fd


@contextmanager
def relay_fds(*, ledger_path):
    path = Path(ledger_path)
    if not path.is_absolute() or path.resolve() in (KEY_PATH.resolve(), LEDGER_PATH.resolve()):
        raise ApiCredentialError("invalid_benchmark_ledger")
    with ExitStack() as lifetime:
        try:
            ledger_fd, _ = _private_fd(lifetime, path, ledger=True)
        except (OSError, ValueError):
            raise ApiCredentialError("public_api_budget_ledger_unavailable") from None
        with ExitStack() as preparation:
            try:
                key_fd, size = _private_fd(preparation, KEY_PATH)
                if not 1 <= size <= 4096:
                    raise ValueError
            except (OSError, ValueError):
                raise ApiCredentialError("public_api_key_not_configured_or_insecure") from None
            reader, writer = os.pipe2(os.O_CLOEXEC)
            lifetime.callback(os.close, reader)
            preparation.callback(os.close, writer)
            while size:
                copied = os.splice(key_fd, writer, size)
                if not copied:
                    raise ApiCredentialError("public_api_credential_handoff_failed")
                size -= copied
        # Only the relay's inherited pipe and budget descriptor survive this point.
        yield reader, ledger_fd
