"""One scheduler process per state database, released automatically on exit."""

from __future__ import annotations

import os
from pathlib import Path

from .errors import WebAppError


class ProcessLease:
    def __init__(self, database_path: Path | str):
        path = Path(database_path).expanduser().resolve()
        self.path = path.with_name(path.name + ".lock")
        self._file = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        self._file = os.fdopen(descriptor, "r+b")
        try:
            if os.name == "nt":
                import msvcrt

                if self.path.stat().st_size == 0:
                    self._file.write(b"\0")
                    self._file.flush()
                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._file.seek(0)
            self._file.write(str(os.getpid()).encode("ascii"))
            self._file.truncate()
            self._file.flush()
        except OSError as exc:
            self._file.close()
            self._file = None
            raise WebAppError("此数据目录已有服务运行，请使用网页或 CLI 控制现有服务", 409) from exc
        return self

    def __exit__(self, *_args):
        if self._file is not None:
            if os.name == "nt":
                import msvcrt

                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_UNLCK, 1)
            self._file.close()
            self._file = None
        # Keep the inode: unlinking would allow a second process to lock a new file.
