# From claude-codex-teamwork by UIengF, licensed under Apache-2.0
# with the original author's permission (see NOTICE).
# SPDX-License-Identifier: Apache-2.0
"""Small cross-platform advisory file lock used by teammate scripts."""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path
from types import TracebackType


if sys.platform == "win32":
    import msvcrt
else:
    import fcntl


class FileLock:
    """Advisory lock for serializing access to a path.

    The lock is taken on a sidecar ``.lock`` file so callers can still use
    atomic replacement on the protected target.
    """

    _guard = threading.Lock()
    _held: dict[Path, tuple[int, int]] = {}

    def __init__(self, path: str | os.PathLike[str], timeout: float = 10.0) -> None:
        target = Path(path).expanduser()
        self.lock_path = target.with_name(f"{target.name}.lock")
        self.timeout = timeout
        self._file = None
        self._owner = threading.get_ident()
        self._acquired = False

    def __enter__(self) -> FileLock:
        self.acquire()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.release()

    def acquire(self) -> None:
        with self._guard:
            held = self._held.get(self.lock_path)
            if held and held[0] == self._owner:
                self._held[self.lock_path] = (held[0], held[1] + 1)
                self._acquired = True
                return

        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.lock_path.open("a+b")
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
            os.fsync(handle.fileno())
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                if sys.platform == "win32":
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    handle.close()
                    raise TimeoutError(f"timed out waiting for file lock: {self.lock_path}")
                time.sleep(0.05)

        self._file = handle
        self._acquired = True
        with self._guard:
            self._held[self.lock_path] = (self._owner, 1)

    def release(self) -> None:
        if not self._acquired:
            return
        self._acquired = False

        with self._guard:
            held = self._held.get(self.lock_path)
            if held and held[0] == self._owner and held[1] > 1:
                self._held[self.lock_path] = (held[0], held[1] - 1)
                return
            self._held.pop(self.lock_path, None)

        if self._file is None:
            return
        try:
            if sys.platform == "win32":
                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)
        finally:
            self._file.close()
            self._file = None
