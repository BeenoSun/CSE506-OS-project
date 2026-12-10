"""Deliver already-screened demo lines independently to the transcript and terminal."""
import os
from pathlib import Path
from queue import Full, Queue
import threading
import time


def stamp(start_ns, message, now_ns=None):
    now = time.monotonic_ns() if now_ns is None else now_ns
    return f"[+{(now - start_ns) / 1e9:6.2f}s] {message}"


class ScreenedOutput:
    def __init__(self, transcript_path, *, start_ns=None, terminal_fd=1):
        self.path = Path(transcript_path)
        self.start_ns = time.monotonic_ns() if start_ns is None else start_ns
        self.terminal_fd = terminal_fd
        self.events = Queue(maxsize=512)
        self.screen = Queue(maxsize=512)
        self.record_error = None
        self.terminal_complete = False
        self.closed = False

    def __enter__(self):
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
        self.file = os.fdopen(os.open(self.path, flags, 0o600), "wb")
        self.display = threading.Thread(target=self._display, name="demo-terminal", daemon=True)
        self.recorder = threading.Thread(target=self._record, name="demo-transcript", daemon=True)
        self.display.start()
        self.recorder.start()
        return self

    def emit(self, line):
        # Callers project native records onto a fixed vocabulary before this boundary.
        if (not isinstance(line, str) or not line.startswith("[+") or len(line) > 420
                or not line.isascii() or not line.isprintable()):
            raise ValueError("invalid public demo line")
        if self.closed:
            raise RuntimeError("demo transcript is closed")
        try:
            self.events.put_nowait((line + "\n").encode("ascii"))
        except Full as exc:
            raise RuntimeError("demo transcript queue exceeded its limit") from exc

    def say(self, message):
        self.emit(stamp(self.start_ns, message))

    def _record(self):
        screen_behind = False
        try:
            while (line := self.events.get()) is not None:
                if self.record_error is None:
                    try:
                        self.file.write(line)
                        self.file.flush()
                    except OSError as exc:
                        self.record_error = exc
                if not screen_behind:
                    try:
                        self.screen.put_nowait(line)
                    except Full:
                        screen_behind = True
            if self.record_error is None:
                self.file.flush()
                os.fsync(self.file.fileno())
                os.fchmod(self.file.fileno(), 0o444)
        except OSError as exc:
            self.record_error = exc
        finally:
            self.file.close()
            if not screen_behind:
                try:
                    self.screen.put_nowait(None)
                except Full:
                    pass

    def _display(self):
        try:
            while (line := self.screen.get()) is not None:
                view = memoryview(line)
                while view:
                    count = os.write(self.terminal_fd, view)
                    if count <= 0:
                        return
                    view = view[count:]
            self.terminal_complete = True
        except OSError:
            # A disconnected terminal cannot stop acquisition or truncate its evidence.
            return

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.events.put(None)
        self.recorder.join()
        # An unread pipe may hold the display thread inside write(). It is a daemon
        # and never owns a loader, journal or replay descriptor.
        self.display.join(timeout=.25)
        if self.record_error is not None:
            raise OSError("unable to save the screened demo transcript") from self.record_error

    def __exit__(self, *_):
        self.close()
