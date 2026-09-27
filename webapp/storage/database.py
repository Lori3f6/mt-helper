"""SQLite connection lifecycle, ordered migrations and consistent backups."""
from __future__ import annotations

from ..settings_schema import resolve_database_path

import os
import sqlite3
import threading
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from ..settings_schema import DEFAULT_BRUSH_DATABASE_PATH

_MIGRATION_LOCK = threading.RLock()


class Database:
    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path or resolve_database_path()).expanduser()
        self.lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        from .migrations import migrate

        with _MIGRATION_LOCK, self.connection() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            migrate(connection, self.path)
        self.path.chmod(0o600)

    @contextmanager
    def connection(self):
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 30000")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def backup(self, destination: Path | str) -> Path:
        target = Path(destination).expanduser()
        if target.resolve() == self.path.resolve():
            raise ValueError("backup destination must differ from the database")
        target.parent.mkdir(parents=True, exist_ok=True)
        # Exclusive creation prevents overwriting an existing backup.
        descriptor = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(descriptor)
        try:
            with self.lock, self.connection() as source:
                with closing(sqlite3.connect(target)) as backup:
                    source.backup(backup)
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        return target


class Repository:
    """Shared connection mechanics; each repository owns its SQL operations."""

    def __init__(self, database: Database) -> None:
        self.database = database
        self.path = database.path
        self._lock = database.lock

    def _connection(self):
        return self.database.connection()


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
