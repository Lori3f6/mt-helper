"""Ordered, transactional schema upgrades, including adoption of pre-0.4 state."""

from __future__ import annotations

import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from . import schema_brush, schema_magic, schema_messages
from .message_records import _backfill_message_history


def _initial_schema(connection):
    schema_brush.initialize(connection)
    schema_magic.initialize(connection)
    schema_messages.initialize(connection)
    _backfill_message_history(connection)


MIGRATIONS = ((_initial_schema, "adopt brush, magic and notification schemas"),)


def migrate(connection: sqlite3.Connection, path: Path) -> None:
    version = int(connection.execute("PRAGMA user_version").fetchone()[0])
    if version > len(MIGRATIONS):
        raise RuntimeError("数据库版本高于当前程序版本，请使用升级后的程序")
    if version == len(MIGRATIONS):
        return
    existing = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name IN ('brush_torrents', 'magic_torrents')"
    ).fetchone()
    if existing:
        target = path.with_name(f"{path.name}.pre-v{len(MIGRATIONS)}-{time.time_ns()}.bak")
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(descriptor)
        with closing(sqlite3.connect(target)) as backup:
            connection.backup(backup)
    connection.execute("BEGIN IMMEDIATE")
    try:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, description TEXT NOT NULL, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
        )
        for index, (upgrade, description) in enumerate(MIGRATIONS, 1):
            if index <= version:
                continue
            upgrade(connection)
            connection.execute(
                "INSERT INTO schema_migrations(version, description) VALUES (?, ?)",
                (index, description),
            )
            connection.execute(f"PRAGMA user_version = {index}")
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
