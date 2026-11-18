"""Ordered, transactional schema upgrades, including adoption of pre-0.4 state."""

from __future__ import annotations

import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from . import schema_brush, schema_magic, schema_messages
from .message_records import _backfill_message_history
from .schema_utils import ensure_columns


def _initial_schema(connection):
    schema_brush.initialize(connection)
    schema_magic.initialize(connection)
    schema_messages.initialize(connection)
    _backfill_message_history(connection)


def _add_site_identity(connection):
    """Mark existing tracker records as the original M-Team instance."""
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS site_instances (
            site_id TEXT PRIMARY KEY,
            adapter_type TEXT NOT NULL,
            display_name TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    connection.execute(
        """
        INSERT OR IGNORE INTO site_instances (site_id, adapter_type, display_name)
        VALUES ('mteam-default', 'mteams', 'M-Team')
        """
    )
    scoped_tables = (
        "brush_torrents", "brush_torrent_metrics", "brush_torrent_cooldowns",
        "brush_rss_rejections", "brush_auto_reannounce", "brush_logs",
        "magic_torrents", "magic_snapshots", "magic_actions", "magic_candidates",
        "magic_metrics", "magic_cooldowns", "magic_replacements",
    )
    for table in scoped_tables:
        ensure_columns(
            connection, table, (("site_id", "TEXT NOT NULL DEFAULT 'mteam-default'"),)
        )
    ensure_columns(connection, "messages", (("site_id", "TEXT NOT NULL DEFAULT ''"),))
    connection.execute(
        """
        UPDATE messages SET site_id = 'mteam-default'
        WHERE site_id = '' AND source IN ('刷流', '刷魔', 'M-Team 账号信息')
        """
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_brush_site_torrents ON brush_torrents (site_id, mteam_id)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_brush_site_rejections ON brush_rss_rejections (site_id, mteam_id)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_magic_site_torrents ON magic_torrents (site_id, mteam_id)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_messages_site_time ON messages (site_id, occurred_unix)"
    )


def _add_site_message_imports(connection):
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS site_message_imports (
            site_id TEXT NOT NULL,
            source_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            PRIMARY KEY (site_id, source_id)
        )
        """
    )


def _add_brush_protection(connection):
    ensure_columns(connection, "brush_torrents", (("protected", "INTEGER NOT NULL DEFAULT 0"),))


def _compact_brush_metrics(connection):
    """Only the rolling upload counter is consumed by brush efficiency display."""
    cutoff = time.time() - 65 * 60
    connection.execute("""
        CREATE TABLE brush_upload_samples (
            qbit_hash TEXT NOT NULL,
            observed_unix REAL NOT NULL,
            uploaded_bytes INTEGER NOT NULL,
            site_id TEXT NOT NULL DEFAULT 'mteam-default',
            PRIMARY KEY (qbit_hash, observed_unix)
        ) WITHOUT ROWID
    """)
    # Keep the latest usable sample per minute, only for currently tracked tasks.
    connection.execute("""
        INSERT INTO brush_upload_samples
        SELECT lower(qbit_hash), max(observed_unix), uploaded_bytes, site_id
        FROM brush_torrent_metrics
        WHERE observed_unix >= ? AND uploaded_bytes IS NOT NULL
          AND lower(qbit_hash) IN (SELECT lower(qbit_hash) FROM brush_torrents)
        GROUP BY lower(qbit_hash), CAST(observed_unix / 60 AS INTEGER)
    """, (cutoff,))
    connection.execute("DROP TABLE brush_torrent_metrics")
    connection.execute("ALTER TABLE brush_upload_samples RENAME TO brush_torrent_metrics")
    connection.execute("CREATE INDEX idx_brush_metrics_time ON brush_torrent_metrics(observed_unix)")


MIGRATIONS = (
    (_initial_schema, "adopt brush, magic and notification schemas"),
    (_add_site_identity, "identify the original M-Team site instance"),
    (_add_site_message_imports, "merge site brush notifications centrally"),
    (_add_brush_protection, "persist manual brush retention protection"),
    (_compact_brush_metrics, "retain only bounded rolling brush upload samples"),
)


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
