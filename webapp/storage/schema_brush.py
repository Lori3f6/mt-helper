"""Version 1 schema for brush tables; existing columns are preserved."""

from .schema_utils import ensure_columns


def initialize(connection):
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS brush_torrents (
            mteam_id TEXT PRIMARY KEY,
            qbit_hash TEXT NOT NULL DEFAULT '',
            name TEXT NOT NULL DEFAULT '',
            category TEXT NOT NULL DEFAULT '',
            size_bytes INTEGER NOT NULL DEFAULT 0,
            discount TEXT NOT NULL DEFAULT '',
            discount_end_unix REAL,
            discount_checked_at REAL,
            score REAL,
            state TEXT NOT NULL DEFAULT 'active',
            progress REAL NOT NULL DEFAULT 0,
            added_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL
        )
        """
    )

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS brush_meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """
    )

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS brush_torrent_metrics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            qbit_hash TEXT NOT NULL,
            observed_at TEXT NOT NULL,
            observed_unix REAL NOT NULL,
            progress REAL NOT NULL DEFAULT 0,
            downloaded_bytes INTEGER,
            uploaded_bytes INTEGER,
            download_speed INTEGER,
            upload_speed INTEGER,
            state TEXT NOT NULL DEFAULT '',
            seeders INTEGER,
            leechers INTEGER,
            score REAL
        )
        """
    )

    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_brush_metrics_hash_time
        ON brush_torrent_metrics (qbit_hash, observed_unix)
        """
    )

    ensure_columns(
        connection,
        "brush_torrent_metrics",
        (("seeders", "INTEGER"), ("leechers", "INTEGER"), ("score", "REAL")),
    )

    ensure_columns(
        connection,
        "brush_torrents",
        (
            ("discount_end_unix", "REAL"),
            ("discount_checked_at", "REAL"),
            ("score", "REAL"),
        ),
    )

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS brush_torrent_cooldowns (
            mteam_id TEXT PRIMARY KEY,
            reason TEXT NOT NULL DEFAULT 'stallDL',
            deleted_at TEXT NOT NULL,
            deleted_unix REAL NOT NULL,
            cooldown_until TEXT NOT NULL,
            cooldown_until_unix REAL NOT NULL
        )
        """
    )

    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_brush_cooldowns_until
        ON brush_torrent_cooldowns (cooldown_until_unix)
        """
    )

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS brush_rss_rejections (
            mteam_id TEXT PRIMARY KEY,
            reason TEXT NOT NULL,
            updated_at_unix REAL NOT NULL,
            expires_at_unix REAL NOT NULL
        )
        """
    )

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS brush_auto_reannounce (
            torrent_hash TEXT PRIMARY KEY,
            added_on REAL NOT NULL,
            baseline_peers INTEGER,
            attempts INTEGER NOT NULL DEFAULT 0,
            next_attempt_at REAL NOT NULL,
            stopped INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        )
        """
    )

    ensure_columns(
        connection,
        "brush_auto_reannounce",
        (
            ("pending_peer_count", "INTEGER"),
            ("pending_attempt", "INTEGER"),
            ("pending_since", "REAL"),
            ("task_name", "TEXT NOT NULL DEFAULT ''"),
        ),
    )

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS brush_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id INTEGER,
            event_type TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT '刷流',
            status TEXT NOT NULL DEFAULT 'success',
            occurred_at TEXT NOT NULL,
            occurred_unix REAL NOT NULL,
            finished_at TEXT NOT NULL DEFAULT '',
            finished_unix REAL,
            mteam_id TEXT NOT NULL DEFAULT '',
            qbit_hash TEXT NOT NULL DEFAULT '',
            name TEXT NOT NULL DEFAULT '',
            category TEXT NOT NULL DEFAULT '',
            size_bytes INTEGER NOT NULL DEFAULT 0,
            discount TEXT NOT NULL DEFAULT '',
            reason TEXT NOT NULL DEFAULT '',
            message TEXT NOT NULL DEFAULT '',
            added_count INTEGER NOT NULL DEFAULT 0,
            deleted_count INTEGER NOT NULL DEFAULT 0,
            trace_id TEXT NOT NULL DEFAULT '',
            error_type TEXT NOT NULL DEFAULT '',
            traceback TEXT NOT NULL DEFAULT ''
        )
        """
    )

    ensure_columns(
        connection,
        "brush_logs",
        (
            ("trace_id", "TEXT NOT NULL DEFAULT ''"),
            ("error_type", "TEXT NOT NULL DEFAULT ''"),
            ("traceback", "TEXT NOT NULL DEFAULT ''"),
        ),
    )

    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_brush_logs_time
        ON brush_logs (occurred_unix, id)
        """
    )
