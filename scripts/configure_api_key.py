"""Install the API pilot credential from a hidden terminal prompt."""
import argparse
import getpass
import os
from pathlib import Path
import secrets
import stat
import sys
import warnings


KEY_DIRECTORY = Path("/etc/cse506")
KEY_NAME = "openai-api-key"


class ConfigurationError(ValueError):
    """A fixed message safe to display to the operator."""


class KeyParser(argparse.ArgumentParser):
    def error(self, message):
        # Command-line mistakes can contain credentials.
        self.exit(2, "Use only --replace or --help. Enter the key at the hidden prompt.\n")


def read_terminal_key():
    # getpass normally falls back to echoed input when a TTY is unavailable.
    # Escalate its warning to an error before that fallback reads anything.
    with open("/dev/tty", "w") as terminal, warnings.catch_warnings():
        if not terminal.isatty():
            raise ConfigurationError("An interactive terminal is required.")
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass("OpenAI API key (hidden): ", stream=terminal)


def install_key(directory, read_key, *, owner, replace=False):
    try:
        os.mkdir(directory, 0o700)
    except FileExistsError:
        pass
    directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory_fd)
        if info.st_uid != owner or stat.S_IMODE(info.st_mode) != 0o700:
            raise ConfigurationError("The key directory must belong to root and have mode 0700.")
        try:
            target = os.stat(KEY_NAME, dir_fd=directory_fd, follow_symlinks=False)
        except FileNotFoundError:
            target = None
        if target is not None:
            if not replace:
                raise ConfigurationError("A key already exists. Use --replace to rotate it.")
            if (target.st_uid != owner or not stat.S_ISREG(target.st_mode) or
                    stat.S_IMODE(target.st_mode) != 0o600 or target.st_nlink != 1):
                raise ConfigurationError("Existing key must be a root-owned, single-link 0600 regular file.")
        key = read_key()
        if not 1 <= len(key) <= 4096 or not all("!" <= char <= "~" for char in key):
            raise ConfigurationError("Enter a key of up to 4096 visible ASCII characters without spaces.")
        tmp = ".openai-api-key-" + secrets.token_hex(16)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory_fd)
        try:
            with os.fdopen(fd, "wb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(key.encode("ascii"))
                stream.flush()
                os.fsync(stream.fileno())
            if replace:
                os.replace(tmp, KEY_NAME, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
            else:
                # link fails atomically if a concurrent installer created the destination.
                os.link(tmp, KEY_NAME, src_dir_fd=directory_fd, dst_dir_fd=directory_fd, follow_symlinks=False)
        finally:
            try:
                os.unlink(tmp, dir_fd=directory_fd)
            except FileNotFoundError:
                pass
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def main():
    parser = KeyParser(description=__doc__)
    parser.add_argument("--replace", action="store_true", help="explicitly rotate an existing key")
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.exit(1, "Run this command with sudo in a local terminal.\n")
    try:
        install_key(KEY_DIRECTORY, read_terminal_key, owner=0, replace=args.replace)
    except ConfigurationError as exc:
        parser.exit(1, str(exc) + "\n")
    except (OSError, ValueError, EOFError, getpass.GetPassWarning, KeyboardInterrupt):
        parser.exit(1, "Key installation did not complete. Use a local interactive terminal and check file permissions.\n")
    print("Installed /etc/cse506/openai-api-key with mode 0600.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
