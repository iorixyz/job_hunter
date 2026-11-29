"""Single-instance lock so two scheduled scans can never run at once.

Why this matters: the scan runs as a scheduled job, and both macOS and Windows
suspend such a job when the machine sleeps. A run frozen mid-flight (observed:
1h32m on 2026-10-09) can still be alive when the next day's job fires. Two
processes then read and rewrite ``output/state.json`` concurrently and one
silently loses its updates.

An *advisory file lock* is used rather than a plain PID file because the OS
releases it automatically when the process exits for any reason — including a
crash or being killed — so a stale lock cannot wedge future runs. The mechanism
differs by platform:

* POSIX — ``fcntl.flock`` on the whole file.
* Windows — ``msvcrt.locking`` on the first byte. Windows has no flock, and a
  bare ``import fcntl`` would make this module (and therefore the whole tool)
  fail to import at all.

Both are non-blocking: contention raises :class:`AlreadyRunning` immediately
rather than making a scheduled run wait.
"""

from __future__ import annotations

import errno
import os
import sys
from typing import Optional

if sys.platform == "win32":  # pragma: no cover - exercised on Windows only
    import msvcrt

    def _lock_file(fd: int) -> None:
        # msvcrt locks a byte range starting at the current position.
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _unlock_file(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

    _CONTENTION_ERRNOS = (errno.EACCES, errno.EAGAIN, errno.EDEADLK, 36)
else:
    import fcntl

    def _lock_file(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock_file(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)

    _CONTENTION_ERRNOS = (errno.EACCES, errno.EAGAIN)


class AlreadyRunning(RuntimeError):
    """Raised when another scan holds the lock."""

    def __init__(self, path: str, holder: Optional[str] = None):
        self.path = path
        self.holder = holder
        detail = f"（持有者 {holder}）" if holder else ""
        super().__init__(f"另一个扫描进程正在运行{detail}: {path}")


class ScanLock:
    """Advisory exclusive lock held for the lifetime of a scan."""

    def __init__(self, path: str):
        self.path = path
        self._fd: Optional[int] = None

    def acquire(self) -> "ScanLock":
        directory = os.path.dirname(self.path)
        if directory:
            os.makedirs(directory, exist_ok=True)

        try:
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o644)
        except OSError:
            raise
        try:
            _lock_file(fd)
        except OSError as exc:
            holder = self._read_holder(fd)
            os.close(fd)
            if exc.errno in _CONTENTION_ERRNOS:
                raise AlreadyRunning(self.path, holder) from None
            raise

        self._fd = fd
        # Record the holder for diagnostics; the lock itself is what enforces it.
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            os.ftruncate(fd, 0)
            # Windows byte-range locks prohibit reading byte zero through a
            # second handle, including in this process. Keep diagnostics after
            # that byte so a contending process can still report the holder.
            os.write(fd, f"\npid={os.getpid()} started={_now()}\n".encode("utf-8"))
            os.fsync(fd)
        except OSError:
            # Diagnostics are best-effort; never fail the scan over them.
            pass
        return self

    @staticmethod
    def _read_holder(fd: int) -> Optional[str]:
        try:
            os.lseek(fd, 1 if sys.platform == "win32" else 0, os.SEEK_SET)
            data = os.read(fd, 256).decode("utf-8", "replace").strip()
            return data or None
        except OSError:
            return None

    def release(self) -> None:
        if self._fd is None:
            return
        try:
            _unlock_file(self._fd)
        except OSError:
            pass
        try:
            os.close(self._fd)
        except OSError:
            pass
        self._fd = None

    # ---------------------------------------------------------- context mgr
    def __enter__(self) -> "ScanLock":
        return self.acquire()

    def __exit__(self, *exc_info) -> None:
        self.release()

    @property
    def held(self) -> bool:
        return self._fd is not None


def _now() -> str:
    import datetime as _dt

    return _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
