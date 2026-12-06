"""Keep a fresh, stable, owner-only Codex home per measured workspace on this Linux host."""
from contextlib import contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import shutil
import stat

from benchmark_protocol import STABLE_NATIVE_HOME_LAYOUT


def read_private(fd, name):
    with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb") as f:
        info = os.fstat(f.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
            raise ValueError("unexpected native home ownership record")
        return f.read(256)


def write_private(fd, name, data):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    with os.fdopen(os.open(name, flags, 0o600, dir_fd=fd), "wb") as f:
        f.write(data)


def clear_home(fd):
    """Only remove the 0700 tree whose device/inode this launcher recorded under its lock."""
    try:
        info = os.stat("home", dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        if "active" in os.listdir(fd):
            read_private(fd, "active")
            os.unlink("active", dir_fd=fd)
        return
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError("unexpected native home tree")
    try:
        active = read_private(fd, "active")
    except FileNotFoundError:
        # An interruption after mkdir and before the identity write can leave an empty home.
        os.rmdir("home", dir_fd=fd)
        return
    if active != f"{info.st_dev} {info.st_ino}\n".encode("ascii") or not shutil.rmtree.avoids_symlink_attacks:
        raise ValueError("native home directory identity changed")
    shutil.rmtree("home", dir_fd=fd)
    os.unlink("active", dir_fd=fd)


@contextmanager
def stable_native_home(workspace, *, tmp_root=Path("/tmp")):
    """Hold a nonblocking lock while the native process and all its hooks use the path."""
    uid = os.getuid()
    if uid == 0 or uid != os.geteuid() or Path(workspace) != Path(workspace).resolve(strict=True):
        raise ValueError("stable native home requires an ordinary user and a canonical workspace")
    key = hashlib.sha256(os.fsencode(workspace)).hexdigest()
    parent = tmp_root / f"cse506-codex-home-{uid}-{key[:32]}"
    expected = f"{STABLE_NATIVE_HOME_LAYOUT}\n{key}\n".encode("ascii")
    try:
        parent.mkdir(mode=0o700)
        new = True
    except FileExistsError:
        new = False
    fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_uid != uid or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError("unexpected stable native home parent")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # A crash between mkdir and writing our owner record leaves no contents to adopt.
        if new or not os.listdir(fd):
            write_private(fd, "owner", expected)
        if read_private(fd, "owner") != expected or set(os.listdir(fd)) - {"owner", "active", "home"}:
            raise ValueError("unrecognized stable native home parent")
        clear_home(fd)
        os.mkdir("home", mode=0o700, dir_fd=fd)
        home = os.stat("home", dir_fd=fd, follow_symlinks=False)
        write_private(fd, "active", f"{home.st_dev} {home.st_ino}\n".encode("ascii"))
        try:
            yield parent / "home"
        finally:
            clear_home(fd)
        # Keep the tiny owner record and lock inode stable across record/replay and retries.
    finally:
        os.close(fd)
