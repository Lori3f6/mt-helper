"""SQLite state for the independent magic farming service."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterable
from uuid import uuid4


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class MagicStateStore:
    """Persist only magic-owned tasks and observations.

    A separate table is used instead of category or name matching.  The table
    itself is the ownership record for the magic service.
    """

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path).expanduser()
        self._lock = threading.RLock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 30000")
        return connection

    @contextmanager
    def _connection(self):
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self._connection() as connection:
                connection.execute("PRAGMA journal_mode = WAL")
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS magic_meta (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS magic_torrents (
                        mteam_id TEXT PRIMARY KEY,
                        qbit_hash TEXT NOT NULL DEFAULT '',
                        name TEXT NOT NULL DEFAULT '',
                        category TEXT NOT NULL DEFAULT '',
                        tags TEXT NOT NULL DEFAULT '',
                        size_bytes INTEGER NOT NULL DEFAULT 0,
                        discount TEXT NOT NULL DEFAULT '',
                        free_end_at TEXT NOT NULL DEFAULT '',
                        mteam_created_at TEXT NOT NULL DEFAULT '',
                        seeders INTEGER,
                        leechers INTEGER,
                        candidate_a REAL,
                        density REAL,
                        local_a REAL,
                        state TEXT NOT NULL DEFAULT 'active',
                        progress REAL NOT NULL DEFAULT 0,
                        added_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        last_seen_at TEXT NOT NULL,
                        pause_source TEXT NOT NULL DEFAULT 'none',
                        last_site_snapshot_id INTEGER,
                        last_action_id TEXT NOT NULL DEFAULT '',
                        last_action_reason TEXT NOT NULL DEFAULT '',
                        added_snapshot_seq INTEGER
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS magic_snapshots (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        fetched_at TEXT NOT NULL,
                        fetched_unix REAL NOT NULL,
                        snapshot_seq INTEGER NOT NULL UNIQUE,
                        site_a REAL,
                        site_count INTEGER,
                        site_final_bs REAL,
                        formula_b REAL,
                        count_b REAL,
                        target_final_b REAL,
                        formula_target_b_estimate REAL,
                        target_a_estimate REAL,
                        a_gap_estimate REAL,
                        pending_a REAL NOT NULL DEFAULT 0,
                        local_a REAL,
                        local_final_bs REAL,
                        a_delta REAL,
                        final_delta REAL,
                        local_valid_count INTEGER NOT NULL DEFAULT 0,
                        local_invalid_count INTEGER NOT NULL DEFAULT 0,
                        source_status TEXT NOT NULL DEFAULT 'success',
                        formula_params_json TEXT NOT NULL DEFAULT '{}',
                        raw_json TEXT NOT NULL DEFAULT '{}'
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS magic_actions (
                        action_id TEXT PRIMARY KEY,
                        created_at TEXT NOT NULL,
                        created_unix REAL NOT NULL,
                        action_type TEXT NOT NULL,
                        snapshot_seq INTEGER,
                        qbit_hashes TEXT NOT NULL DEFAULT '[]',
                        estimated_delta_a REAL NOT NULL DEFAULT 0,
                        wait_until TEXT NOT NULL DEFAULT '',
                        wait_until_unix REAL,
                        status TEXT NOT NULL DEFAULT 'pending',
                        finished_at TEXT NOT NULL DEFAULT '',
                        finished_unix REAL,
                        reason TEXT NOT NULL DEFAULT '',
                        message TEXT NOT NULL DEFAULT ''
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS magic_candidates (
                        mteam_id TEXT PRIMARY KEY,
                        name TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL DEFAULT '',
                        size_bytes INTEGER NOT NULL DEFAULT 0,
                        discount TEXT NOT NULL DEFAULT '',
                        discount_end_at TEXT NOT NULL DEFAULT '',
                        seeders INTEGER,
                        leechers INTEGER,
                        candidate_a_estimate REAL,
                        density REAL,
                        last_checked_at TEXT NOT NULL DEFAULT '',
                        last_checked_unix REAL,
                        search_kind TEXT NOT NULL DEFAULT '',
                        cooldown_until TEXT NOT NULL DEFAULT '',
                        cooldown_until_unix REAL,
                        failure_reason TEXT NOT NULL DEFAULT '',
                        source_page INTEGER,
                        predicted_seeders INTEGER,
                        raw_json TEXT NOT NULL DEFAULT '{}'
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS magic_metrics (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        qbit_hash TEXT NOT NULL,
                        observed_at TEXT NOT NULL,
                        observed_unix REAL NOT NULL,
                        progress REAL NOT NULL DEFAULT 0,
                        downloaded_bytes INTEGER,
                        uploaded_bytes INTEGER,
                        download_speed INTEGER,
                        upload_speed INTEGER,
                        amount_left INTEGER,
                        state TEXT NOT NULL DEFAULT '',
                        local_a REAL
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS magic_cooldowns (
                        mteam_id TEXT PRIMARY KEY,
                        cooldown_until TEXT NOT NULL,
                        cooldown_until_unix REAL NOT NULL,
                        reason TEXT NOT NULL DEFAULT '',
                        updated_at TEXT NOT NULL
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS magic_replacements (
                        replacement_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        old_mteam_id TEXT NOT NULL,
                        new_mteam_id TEXT NOT NULL,
                        old_hash TEXT NOT NULL DEFAULT '',
                        new_hash TEXT NOT NULL DEFAULT '',
                        old_size_bytes INTEGER NOT NULL DEFAULT 0,
                        new_size_bytes INTEGER NOT NULL DEFAULT 0,
                        old_local_a REAL NOT NULL DEFAULT 0,
                        new_local_a REAL NOT NULL DEFAULT 0,
                        delta_a REAL NOT NULL DEFAULT 0,
                        old_density REAL NOT NULL DEFAULT 0,
                        new_density REAL NOT NULL DEFAULT 0,
                        density_gain_ratio REAL NOT NULL DEFAULT 0,
                        site_a_before REAL,
                        site_final_b_before REAL,
                        site_count_before INTEGER,
                        delta_b_formula REAL,
                        status TEXT NOT NULL DEFAULT 'pending_validation',
                        created_at TEXT NOT NULL,
                        created_unix REAL NOT NULL,
                        validate_after TEXT NOT NULL DEFAULT '',
                        validate_after_unix REAL,
                        validation_min_snapshot_seq INTEGER,
                        validation_deadline TEXT NOT NULL DEFAULT '',
                        validation_deadline_unix REAL,
                        validated_at TEXT NOT NULL DEFAULT '',
                        validated_unix REAL,
                        validation_success_count INTEGER NOT NULL DEFAULT 0,
                        verified_old_local_a REAL,
                        verified_new_local_a REAL,
                        verified_delta_a REAL,
                        verified_delta_b_formula REAL,
                        site_final_b_after REAL,
                        site_count_after INTEGER,
                        validation_snapshot_id INTEGER,
                        old_deleted_at TEXT NOT NULL DEFAULT '',
                        old_deleted_unix REAL,
                        failure_reason TEXT NOT NULL DEFAULT '',
                        action_id TEXT NOT NULL DEFAULT ''
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_magic_metrics_hash_time
                    ON magic_metrics (qbit_hash, observed_unix)
                    """
                )
                connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_magic_actions_time
                    ON magic_actions (created_unix, action_id)
                    """
                )
                connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_magic_replacements_status_time
                    ON magic_replacements (status, created_unix, replacement_id)
                    """
                )
                connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_magic_replacements_old_new
                    ON magic_replacements (old_mteam_id, new_mteam_id)
                    """
                )
                self._ensure_columns(
                    connection,
                    "magic_torrents",
                    (
                        ("tags", "TEXT NOT NULL DEFAULT ''"),
                        ("free_end_at", "TEXT NOT NULL DEFAULT ''"),
                        ("mteam_created_at", "TEXT NOT NULL DEFAULT ''"),
                        ("seeders", "INTEGER"),
                        ("leechers", "INTEGER"),
                        ("candidate_a", "REAL"),
                        ("density", "REAL"),
                        ("local_a", "REAL"),
                        ("pause_source", "TEXT NOT NULL DEFAULT 'none'"),
                        ("last_site_snapshot_id", "INTEGER"),
                        ("last_action_id", "TEXT NOT NULL DEFAULT ''"),
                        ("last_action_reason", "TEXT NOT NULL DEFAULT ''"),
                        ("added_snapshot_seq", "INTEGER"),
                    ),
                )
                self._ensure_columns(
                    connection,
                    "magic_snapshots",
                    (
                        ("local_a", "REAL"),
                        ("local_final_bs", "REAL"),
                        ("a_delta", "REAL"),
                        ("final_delta", "REAL"),
                        ("local_valid_count", "INTEGER NOT NULL DEFAULT 0"),
                        ("local_invalid_count", "INTEGER NOT NULL DEFAULT 0"),
                        ("source_status", "TEXT NOT NULL DEFAULT 'success'"),
                        ("formula_params_json", "TEXT NOT NULL DEFAULT '{}'"),
                        ("raw_json", "TEXT NOT NULL DEFAULT '{}'"),
                    ),
                )
                self._ensure_columns(
                    connection,
                    "magic_replacements",
                    (
                        ("old_hash", "TEXT NOT NULL DEFAULT ''"),
                        ("new_hash", "TEXT NOT NULL DEFAULT ''"),
                        ("old_size_bytes", "INTEGER NOT NULL DEFAULT 0"),
                        ("new_size_bytes", "INTEGER NOT NULL DEFAULT 0"),
                        ("old_local_a", "REAL NOT NULL DEFAULT 0"),
                        ("new_local_a", "REAL NOT NULL DEFAULT 0"),
                        ("delta_a", "REAL NOT NULL DEFAULT 0"),
                        ("old_density", "REAL NOT NULL DEFAULT 0"),
                        ("new_density", "REAL NOT NULL DEFAULT 0"),
                        ("density_gain_ratio", "REAL NOT NULL DEFAULT 0"),
                        ("site_a_before", "REAL"),
                        ("site_final_b_before", "REAL"),
                        ("site_count_before", "INTEGER"),
                        ("delta_b_formula", "REAL"),
                        ("status", "TEXT NOT NULL DEFAULT 'pending_validation'"),
                        ("created_at", "TEXT NOT NULL DEFAULT ''"),
                        ("created_unix", "REAL NOT NULL DEFAULT 0"),
                        ("validate_after", "TEXT NOT NULL DEFAULT ''"),
                        ("validate_after_unix", "REAL"),
                        ("validation_min_snapshot_seq", "INTEGER"),
                        ("validation_deadline", "TEXT NOT NULL DEFAULT ''"),
                        ("validation_deadline_unix", "REAL"),
                        ("validated_at", "TEXT NOT NULL DEFAULT ''"),
                        ("validated_unix", "REAL"),
                        ("validation_success_count", "INTEGER NOT NULL DEFAULT 0"),
                        ("verified_old_local_a", "REAL"),
                        ("verified_new_local_a", "REAL"),
                        ("verified_delta_a", "REAL"),
                        ("verified_delta_b_formula", "REAL"),
                        ("site_final_b_after", "REAL"),
                        ("site_count_after", "INTEGER"),
                        ("validation_snapshot_id", "INTEGER"),
                        ("old_deleted_at", "TEXT NOT NULL DEFAULT ''"),
                        ("old_deleted_unix", "REAL"),
                        ("failure_reason", "TEXT NOT NULL DEFAULT ''"),
                        ("action_id", "TEXT NOT NULL DEFAULT ''"),
                    ),
                )
            self.path.chmod(0o600)

    @staticmethod
    def _ensure_columns(
        connection: sqlite3.Connection,
        table: str,
        columns: Iterable[tuple[str, str]],
    ) -> None:
        existing = {
            str(row[1]) for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
        }
        for name, definition in columns:
            if name not in existing:
                connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")

    def _meta(self, key: str, default: str = "") -> str:
        with self._lock, self._connection() as connection:
            row = connection.execute("SELECT value FROM magic_meta WHERE key = ?", (key,)).fetchone()
            return str(row[0]) if row else default

    def _set_meta(self, key: str, value: Any) -> None:
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                INSERT INTO magic_meta (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, str(value)),
            )

    def rows(self) -> list[dict[str, Any]]:
        with self._lock, self._connection() as connection:
            return [dict(row) for row in connection.execute(
                "SELECT * FROM magic_torrents ORDER BY added_at DESC"
            ).fetchall()]

    def count(self) -> int:
        with self._lock, self._connection() as connection:
            return int(connection.execute("SELECT COUNT(*) FROM magic_torrents").fetchone()[0])

    def record_map(self) -> dict[str, dict[str, Any]]:
        return {
            str(row.get("qbit_hash", "")).lower(): row
            for row in self.rows()
            if str(row.get("qbit_hash", "")).strip()
        }

    def record_added(
        self,
        *,
        mteam_id: str,
        qbit_hash: str,
        name: str,
        category: str,
        tags: str,
        size_bytes: int,
        discount: str,
        free_end_at: str,
        mteam_created_at: str,
        seeders: int | None,
        leechers: int | None,
        candidate_a: float | None,
        density: float | None,
        snapshot_seq: int | None,
        reason: str,
    ) -> None:
        now = utc_now()
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                INSERT INTO magic_torrents
                (mteam_id, qbit_hash, name, category, tags, size_bytes, discount, free_end_at,
                 mteam_created_at, seeders, leechers, candidate_a, density, state, progress,
                 added_at, updated_at, last_seen_at, pause_source, last_action_reason,
                 added_snapshot_seq)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', 0, ?, ?, ?, 'none', ?, ?)
                ON CONFLICT(mteam_id) DO UPDATE SET
                    qbit_hash = CASE WHEN excluded.qbit_hash <> '' THEN excluded.qbit_hash ELSE magic_torrents.qbit_hash END,
                    name = excluded.name,
                    category = excluded.category,
                    tags = excluded.tags,
                    size_bytes = excluded.size_bytes,
                    discount = excluded.discount,
                    free_end_at = excluded.free_end_at,
                    mteam_created_at = excluded.mteam_created_at,
                    seeders = excluded.seeders,
                    leechers = excluded.leechers,
                    candidate_a = excluded.candidate_a,
                    density = excluded.density,
                    state = 'active',
                    updated_at = excluded.updated_at,
                    last_seen_at = excluded.last_seen_at,
                    last_action_reason = excluded.last_action_reason,
                    added_snapshot_seq = excluded.added_snapshot_seq
                """,
                (
                    str(mteam_id), str(qbit_hash), name, category, tags, int(size_bytes),
                    str(discount).upper(), free_end_at, mteam_created_at, seeders, leechers,
                    candidate_a, density, now, now, now, reason, snapshot_seq,
                ),
            )

    def create_replacement(
        self,
        *,
        old_mteam_id: str,
        new_mteam_id: str,
        old_hash: str,
        new_hash: str,
        old_size_bytes: int,
        new_size_bytes: int,
        old_local_a: float,
        new_local_a: float,
        delta_a: float,
        old_density: float,
        new_density: float,
        density_gain_ratio: float,
        site_a_before: float | None,
        site_final_b_before: float | None,
        site_count_before: int | None,
        delta_b_formula: float | None,
        validate_after_unix: float,
        validation_min_snapshot_seq: int | None,
        validation_deadline_unix: float,
        action_id: str = "",
    ) -> int:
        created_unix = time.time()
        with self._lock, self._connection() as connection:
            cursor = connection.execute(
                """
                INSERT INTO magic_replacements
                (old_mteam_id, new_mteam_id, old_hash, new_hash, old_size_bytes,
                 new_size_bytes, old_local_a, new_local_a, delta_a, old_density,
                 new_density, density_gain_ratio, site_a_before, site_final_b_before,
                 site_count_before, delta_b_formula, status, created_at, created_unix,
                 validate_after, validate_after_unix, validation_min_snapshot_seq,
                 validation_deadline,
                 validation_deadline_unix, action_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                        'pending_validation', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(old_mteam_id),
                    str(new_mteam_id),
                    str(old_hash),
                    str(new_hash),
                    int(old_size_bytes),
                    int(new_size_bytes),
                    float(old_local_a),
                    float(new_local_a),
                    float(delta_a),
                    float(old_density),
                    float(new_density),
                    float(density_gain_ratio),
                    site_a_before,
                    site_final_b_before,
                    site_count_before,
                    delta_b_formula,
                    datetime.fromtimestamp(created_unix, tz=UTC).isoformat(timespec="seconds"),
                    created_unix,
                    datetime.fromtimestamp(validate_after_unix, tz=UTC).isoformat(timespec="seconds"),
                    float(validate_after_unix),
                    validation_min_snapshot_seq,
                    datetime.fromtimestamp(validation_deadline_unix, tz=UTC).isoformat(timespec="seconds"),
                    float(validation_deadline_unix),
                    str(action_id),
                ),
            )
            return int(cursor.lastrowid)

    def record_replacement_start(
        self,
        *,
        old_mteam_id: str,
        new_mteam_id: str,
        old_hash: str,
        new_hash: str,
        name: str,
        category: str,
        tags: str,
        size_bytes: int,
        discount: str,
        free_end_at: str,
        mteam_created_at: str,
        seeders: int | None,
        leechers: int | None,
        candidate_a: float,
        density: float,
        snapshot_seq: int | None,
        old_size_bytes: int,
        old_local_a: float,
        new_local_a: float,
        delta_a: float,
        old_density: float,
        new_density: float,
        density_gain_ratio: float,
        site_a_before: float | None,
        site_final_b_before: float | None,
        site_count_before: int | None,
        delta_b_formula: float | None,
        validate_after_unix: float,
        validation_min_snapshot_seq: int | None,
        validation_deadline_unix: float,
        reason: str,
        action_message: str,
    ) -> tuple[str, int]:
        """Atomically persist the task, action, and replacement relation."""

        action_id = uuid4().hex[:16]
        created_unix = time.time()
        created_at = datetime.fromtimestamp(created_unix, tz=UTC).isoformat(timespec="seconds")
        wait_until = datetime.fromtimestamp(
            validation_deadline_unix,
            tz=UTC,
        ).isoformat(timespec="seconds")
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                INSERT INTO magic_actions
                (action_id, created_at, created_unix, action_type, snapshot_seq, qbit_hashes,
                 estimated_delta_a, wait_until, wait_until_unix, status, reason, message)
                VALUES (?, ?, ?, 'replacement', ?, ?, ?, ?, ?, 'pending_validation', ?, ?)
                """,
                (
                    action_id,
                    created_at,
                    created_unix,
                    snapshot_seq,
                    self._json([str(old_hash), str(new_hash)]),
                    float(delta_a),
                    wait_until,
                    float(validation_deadline_unix),
                    str(reason),
                    str(action_message),
                ),
            )
            connection.execute(
                """
                INSERT INTO magic_torrents
                (mteam_id, qbit_hash, name, category, tags, size_bytes, discount, free_end_at,
                 mteam_created_at, seeders, leechers, candidate_a, density, state, progress,
                 added_at, updated_at, last_seen_at, pause_source, last_action_reason,
                 added_snapshot_seq)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', 0, ?, ?, ?, 'none', ?, ?)
                ON CONFLICT(mteam_id) DO UPDATE SET
                    qbit_hash = CASE WHEN excluded.qbit_hash <> '' THEN excluded.qbit_hash ELSE magic_torrents.qbit_hash END,
                    name = excluded.name,
                    category = excluded.category,
                    tags = excluded.tags,
                    size_bytes = excluded.size_bytes,
                    discount = excluded.discount,
                    free_end_at = excluded.free_end_at,
                    mteam_created_at = excluded.mteam_created_at,
                    seeders = excluded.seeders,
                    leechers = excluded.leechers,
                    candidate_a = excluded.candidate_a,
                    density = excluded.density,
                    state = 'active',
                    updated_at = excluded.updated_at,
                    last_seen_at = excluded.last_seen_at,
                    last_action_reason = excluded.last_action_reason,
                    added_snapshot_seq = excluded.added_snapshot_seq
                """,
                (
                    str(new_mteam_id), str(new_hash), str(name), str(category), str(tags),
                    int(size_bytes), str(discount).upper(), str(free_end_at), str(mteam_created_at),
                    seeders, leechers, float(candidate_a), float(density), created_at, created_at,
                    created_at, str(reason), snapshot_seq,
                ),
            )
            cursor = connection.execute(
                """
                INSERT INTO magic_replacements
                (old_mteam_id, new_mteam_id, old_hash, new_hash, old_size_bytes,
                 new_size_bytes, old_local_a, new_local_a, delta_a, old_density,
                 new_density, density_gain_ratio, site_a_before, site_final_b_before,
                 site_count_before, delta_b_formula, status, created_at, created_unix,
                 validate_after, validate_after_unix, validation_min_snapshot_seq,
                 validation_deadline, validation_deadline_unix, action_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                        'pending_validation', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(old_mteam_id), str(new_mteam_id), str(old_hash), str(new_hash),
                    int(old_size_bytes), int(size_bytes), float(old_local_a), float(new_local_a),
                    float(delta_a), float(old_density), float(new_density), float(density_gain_ratio),
                    site_a_before, site_final_b_before, site_count_before, delta_b_formula,
                    created_at, created_unix,
                    datetime.fromtimestamp(validate_after_unix, tz=UTC).isoformat(timespec="seconds"),
                    float(validate_after_unix), validation_min_snapshot_seq,
                    wait_until, float(validation_deadline_unix), action_id,
                ),
            )
            return action_id, int(cursor.lastrowid)

    def replacement_rows(
        self,
        *,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM magic_replacements"
        parameters: list[Any] = []
        if status:
            query += " WHERE status = ?"
            parameters.append(str(status))
        query += " ORDER BY created_unix DESC, replacement_id DESC LIMIT ?"
        parameters.append(max(1, min(500, int(limit))))
        with self._lock, self._connection() as connection:
            rows = connection.execute(query, tuple(parameters)).fetchall()
        return [dict(row) for row in rows]

    def pending_replacements(self, limit: int = 20) -> list[dict[str, Any]]:
        return self.replacement_rows(status="pending_validation", limit=limit)

    def active_replacement_for_new(self, mteam_id: str) -> dict[str, Any] | None:
        with self._lock, self._connection() as connection:
            row = connection.execute(
                """
                SELECT * FROM magic_replacements
                WHERE new_mteam_id = ? AND status = 'pending_validation'
                ORDER BY replacement_id DESC LIMIT 1
                """,
                (str(mteam_id),),
            ).fetchone()
        return dict(row) if row else None

    def pending_replacement_hashes(self) -> set[str]:
        """Return qBittorrent hashes still involved in a replacement."""

        with self._lock, self._connection() as connection:
            rows = connection.execute(
                """
                SELECT old_hash, new_hash FROM magic_replacements
                WHERE status = 'pending_validation'
                """
            ).fetchall()
        result: set[str] = set()
        for row in rows:
            for key in ("old_hash", "new_hash"):
                value = str(row[key] or "").strip().lower()
                if value:
                    result.add(value)
        return result

    def update_replacement(self, replacement_id: int, **updates: Any) -> None:
        allowed = {
            "status",
            "validated_at",
            "validated_unix",
            "validation_success_count",
            "verified_old_local_a",
            "verified_new_local_a",
            "verified_delta_a",
            "verified_delta_b_formula",
            "site_final_b_after",
            "site_count_after",
            "validation_snapshot_id",
            "old_deleted_at",
            "old_deleted_unix",
            "failure_reason",
            "action_id",
        }
        values = {key: value for key, value in updates.items() if key in allowed}
        if not values:
            return
        assignments = ", ".join(f"{key} = ?" for key in values)
        parameters = [values[key] for key in values]
        parameters.append(int(replacement_id))
        with self._lock, self._connection() as connection:
            connection.execute(
                f"UPDATE magic_replacements SET {assignments} WHERE replacement_id = ?",
                tuple(parameters),
            )

    def _mark_replacement_hash_missing(
        self,
        connection: sqlite3.Connection,
        torrent_hash: str,
    ) -> None:
        connection.execute(
            """
            UPDATE magic_replacements
            SET status = CASE
                    WHEN lower(old_hash) = lower(?) THEN 'old_task_missing'
                    ELSE 'new_task_missing'
                END,
                        failure_reason = CASE
                    WHEN lower(old_hash) = lower(?) THEN '旧任务在 qBittorrent 中不存在'
                    ELSE '新任务在 qBittorrent 中不存在'
                END
            WHERE status = 'pending_validation'
              AND (lower(old_hash) = lower(?) OR lower(new_hash) = lower(?))
            """,
            (torrent_hash, torrent_hash, torrent_hash, torrent_hash),
        )
        connection.execute(
            """
            UPDATE magic_actions
            SET status = 'error', finished_at = ?, finished_unix = ?,
                message = CASE WHEN message = '' THEN '替换任务中的 qBittorrent 任务已不存在' ELSE message END
            WHERE action_id IN (
                SELECT action_id FROM magic_replacements
                WHERE status IN ('old_task_missing', 'new_task_missing')
                  AND action_id <> ''
                  AND (lower(old_hash) = lower(?) OR lower(new_hash) = lower(?))
            )
              AND status NOT IN ('success', 'error', 'observed', 'stopped')
            """,
            (utc_now(), time.time(), torrent_hash, torrent_hash),
        )

    def reconcile(
        self,
        tasks: list[dict[str, Any]],
        *,
        healthy: bool,
        empty_confirmed: bool = False,
    ) -> dict[str, Any]:
        """Sync tracked tasks and only remove records after a healthy view."""

        if not healthy:
            return {"active_hashes": set(), "removed": [], "healthy": False}
        by_hash = {
            str(task.get("hash", "")).lower(): task
            for task in tasks
            if str(task.get("hash", "")).strip()
        }
        now = utc_now()
        removed: list[dict[str, Any]] = []
        active_hashes: set[str] = set()
        with self._lock, self._connection() as connection:
            records = connection.execute("SELECT * FROM magic_torrents").fetchall()
            for record in records:
                task = by_hash.get(str(record["qbit_hash"]).lower()) if record["qbit_hash"] else None
                if task is None and not record["qbit_hash"] and tasks:
                    prefix = f"[{record['mteam_id']}]"
                    matches = [
                        item for item in tasks
                        if str(item.get("name", "")).startswith(prefix)
                        and str(item.get("name", "")) == str(record["name"])
                    ]
                    task = matches[0] if matches else None
                if task is None:
                    if not record["qbit_hash"] and self._record_is_recent(record, 10 * 60):
                        continue
                    if tasks or empty_confirmed:
                        removed.append(dict(record))
                        if record["qbit_hash"]:
                            self._mark_replacement_hash_missing(connection, str(record["qbit_hash"]))
                        connection.execute(
                            "DELETE FROM magic_torrents WHERE mteam_id = ?", (record["mteam_id"],)
                        )
                        if record["qbit_hash"]:
                            connection.execute(
                                "DELETE FROM magic_metrics WHERE lower(qbit_hash) = lower(?)",
                                (record["qbit_hash"],),
                            )
                    continue
                task_hash = str(task.get("hash", ""))
                active_hashes.add(task_hash.lower())
                old_state = str(record["state"] or "").lower()
                old_pause_source = str(record["pause_source"] or "none")
                new_state = str(task.get("state", record["state"]) or "")
                pause_source = old_pause_source
                if self._is_paused_state(new_state):
                    if old_pause_source not in {"target", "replacement", "manual"} and not self._is_paused_state(old_state):
                        pause_source = "manual"
                elif old_pause_source in {"target", "replacement", "manual"}:
                    # qBittorrent 中的恢复动作视为用户确认，后续不自动代替用户暂停。
                    pause_source = "none"
                old_hash = str(record["qbit_hash"] or "")
                if old_hash and old_hash.lower() != task_hash.lower():
                    connection.execute(
                        "UPDATE magic_metrics SET qbit_hash = ? WHERE lower(qbit_hash) = lower(?)",
                        (task_hash, old_hash),
                    )
                connection.execute(
                    """
                    UPDATE magic_torrents
                    SET qbit_hash = ?, name = ?, category = ?, tags = ?, state = ?, progress = ?,
                        updated_at = ?, last_seen_at = ?, pause_source = ?
                    WHERE mteam_id = ?
                    """,
                    (
                        task_hash,
                        str(task.get("name", record["name"])),
                        str(task.get("category", record["category"])),
                        str(task.get("tags", record["tags"])),
                        new_state,
                        float(task.get("progress", record["progress"]) or 0),
                        now,
                        now,
                        pause_source,
                        record["mteam_id"],
                    ),
                )
        return {"active_hashes": active_hashes, "removed": removed, "healthy": True}

    @staticmethod
    def _record_is_recent(record: sqlite3.Row, seconds: int) -> bool:
        try:
            added = datetime.fromisoformat(str(record["added_at"]))
            if added.tzinfo is None:
                added = added.replace(tzinfo=UTC)
            age = (datetime.now(UTC) - added.astimezone(UTC)).total_seconds()
            return 0 <= age <= seconds
        except (TypeError, ValueError):
            return False

    @staticmethod
    def _is_paused_state(state: str) -> bool:
        normalized = str(state or "").lower().replace("_", "")
        return normalized in {"paused", "pauseddl", "pausedup"}

    def set_empty_confirmation_count(self, count: int) -> None:
        self._set_meta("empty_confirmations", max(0, int(count)))

    def empty_confirmation_count(self) -> int:
        try:
            return max(0, int(self._meta("empty_confirmations", "0")))
        except ValueError:
            return 0

    def set_cooldown(
        self,
        mteam_id: str,
        cooldown_hours: int,
        reason: str,
        now_unix: float | None = None,
    ) -> None:
        torrent_id = str(mteam_id).strip()
        if not torrent_id:
            return
        current = time.time() if now_unix is None else float(now_unix)
        until = current + max(0, int(cooldown_hours)) * 60 * 60
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                INSERT INTO magic_cooldowns
                (mteam_id, cooldown_until, cooldown_until_unix, reason, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(mteam_id) DO UPDATE SET
                    cooldown_until = excluded.cooldown_until,
                    cooldown_until_unix = excluded.cooldown_until_unix,
                    reason = excluded.reason,
                    updated_at = excluded.updated_at
                """,
                (
                    torrent_id,
                    datetime.fromtimestamp(until, tz=UTC).isoformat(timespec="seconds"),
                    until,
                    str(reason),
                    utc_now(),
                ),
            )

    def is_in_cooldown(self, mteam_id: str, now_unix: float | None = None) -> bool:
        current = time.time() if now_unix is None else float(now_unix)
        with self._lock, self._connection() as connection:
            row = connection.execute(
                "SELECT cooldown_until_unix FROM magic_cooldowns WHERE mteam_id = ?",
                (str(mteam_id),),
            ).fetchone()
        return bool(row and float(row[0] or 0) > current)

    def cooldown_map(self, now_unix: float | None = None) -> dict[str, dict[str, Any]]:
        current = time.time() if now_unix is None else float(now_unix)
        with self._lock, self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM magic_cooldowns WHERE cooldown_until_unix > ?",
                (current,),
            ).fetchall()
        return {str(row["mteam_id"]): dict(row) for row in rows}

    def purge_expired_cooldowns(self, now_unix: float | None = None) -> int:
        current = time.time() if now_unix is None else float(now_unix)
        with self._lock, self._connection() as connection:
            cursor = connection.execute(
                "DELETE FROM magic_cooldowns WHERE cooldown_until_unix <= ?",
                (current,),
            )
            return int(cursor.rowcount)

    def purge_history(self, retention_days: int, now_unix: float | None = None) -> dict[str, int]:
        days = max(0, int(retention_days))
        if days <= 0:
            return {"snapshots": 0, "actions": 0, "metrics": 0}
        current = time.time() if now_unix is None else float(now_unix)
        cutoff = current - days * 24 * 60 * 60
        with self._lock, self._connection() as connection:
            result = {}
            for table in ("magic_snapshots", "magic_actions", "magic_metrics"):
                cursor = connection.execute(
                    f"DELETE FROM {table} WHERE "
                    f"{'fetched_unix' if table == 'magic_snapshots' else 'created_unix' if table == 'magic_actions' else 'observed_unix'} < ?",
                    (cutoff,),
                )
                result[table.removeprefix("magic_")] = int(cursor.rowcount)
            return result

    def update_local_a(self, mteam_id: str, local_a: float | None) -> None:
        with self._lock, self._connection() as connection:
            connection.execute(
                "UPDATE magic_torrents SET local_a = ?, updated_at = ? WHERE mteam_id = ?",
                (local_a, utc_now(), str(mteam_id)),
            )

    def update_site_observation(
        self,
        mteam_id: str,
        *,
        seeders: int | None,
        leechers: int | None,
        snapshot_id: int | None,
    ) -> None:
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                UPDATE magic_torrents
                SET seeders = ?, leechers = ?, last_site_snapshot_id = ?, updated_at = ?
                WHERE mteam_id = ?
                """,
                (seeders, leechers, snapshot_id, utc_now(), str(mteam_id)),
            )

    def update_category(self, torrent_hash: str, category: str) -> None:
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                UPDATE magic_torrents
                SET category = ?, updated_at = ?
                WHERE lower(qbit_hash) = lower(?)
                """,
                (category, utc_now(), torrent_hash),
            )

    def remove_hash(self, torrent_hash: str, *, mark_replacements: bool = True) -> None:
        with self._lock, self._connection() as connection:
            if mark_replacements:
                self._mark_replacement_hash_missing(connection, torrent_hash)
            connection.execute(
                "DELETE FROM magic_torrents WHERE lower(qbit_hash) = lower(?)", (torrent_hash,)
            )
            connection.execute(
                "DELETE FROM magic_metrics WHERE lower(qbit_hash) = lower(?)", (torrent_hash,)
            )

    def set_pause_source(
        self,
        hashes: list[str],
        source: str,
        *,
        action_id: str = "",
        reason: str = "",
    ) -> None:
        if not hashes:
            return
        with self._lock, self._connection() as connection:
            for torrent_hash in hashes:
                connection.execute(
                    """
                    UPDATE magic_torrents
                    SET pause_source = ?, last_action_id = ?, last_action_reason = ?, updated_at = ?
                    WHERE lower(qbit_hash) = lower(?)
                    """,
                    (source, action_id, reason, utc_now(), torrent_hash),
                )

    def resume_target_paused(self) -> list[str]:
        with self._lock, self._connection() as connection:
            rows = connection.execute(
                "SELECT qbit_hash FROM magic_torrents WHERE pause_source = 'target' AND qbit_hash <> ''"
            ).fetchall()
            return [str(row[0]) for row in rows]

    def clear_pause_source(self, hashes: list[str]) -> None:
        if not hashes:
            return
        with self._lock, self._connection() as connection:
            for torrent_hash in hashes:
                connection.execute(
                    """
                    UPDATE magic_torrents SET pause_source = 'none', updated_at = ?
                    WHERE lower(qbit_hash) = lower(?) AND pause_source = 'target'
                    """,
                    (utc_now(), torrent_hash),
                )

    def update_action(
        self,
        action_id: str,
        *,
        status: str,
        message: str | None = None,
        reason: str | None = None,
    ) -> None:
        """Update an action and finish it when a terminal status is supplied."""

        action_id = str(action_id).strip()
        if not action_id:
            return
        assignments = ["status = ?"]
        parameters: list[Any] = [str(status)]
        if message is not None:
            assignments.append("message = ?")
            parameters.append(str(message))
        if reason is not None:
            assignments.append("reason = ?")
            parameters.append(str(reason))
        if status in {"success", "error", "observed", "stopped"}:
            assignments.extend(["finished_at = ?", "finished_unix = ?"])
            parameters.extend([utc_now(), time.time()])
        parameters.append(action_id)
        with self._lock, self._connection() as connection:
            connection.execute(
                f"UPDATE magic_actions SET {', '.join(assignments)} WHERE action_id = ?",
                tuple(parameters),
            )

    def record_metric(self, task: dict[str, Any], local_a: float | None) -> None:
        torrent_hash = str(task.get("hash", "")).strip()
        if not torrent_hash:
            return
        observed_unix = time.time()
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                INSERT INTO magic_metrics
                (qbit_hash, observed_at, observed_unix, progress, downloaded_bytes,
                 uploaded_bytes, download_speed, upload_speed, amount_left, state, local_a)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    torrent_hash,
                    utc_now(),
                    observed_unix,
                    float(task.get("progress", 0) or 0),
                    self._optional_int(task.get("downloaded", task.get("completed"))),
                    self._optional_int(task.get("uploaded")),
                    self._optional_int(task.get("dlspeed")),
                    self._optional_int(task.get("upspeed")),
                    self._optional_int(task.get("amount_left")),
                    str(task.get("state", "")),
                    local_a,
                ),
            )
    def record_snapshot(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        with self._lock, self._connection() as connection:
            row = connection.execute("SELECT COALESCE(MAX(snapshot_seq), 0) FROM magic_snapshots").fetchone()
            sequence = int(row[0] or 0) + 1
            fetched_unix = float(snapshot.get("fetched_unix", time.time()))
            cursor = connection.execute(
                """
                INSERT INTO magic_snapshots
                (fetched_at, fetched_unix, snapshot_seq, site_a, site_count, site_final_bs,
                 formula_b, count_b, target_final_b, formula_target_b_estimate,
                 target_a_estimate, a_gap_estimate, pending_a, local_a, local_final_bs,
                 a_delta, final_delta, local_valid_count, local_invalid_count, source_status,
                 formula_params_json, raw_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(snapshot.get("fetched_at") or utc_now()),
                    fetched_unix,
                    sequence,
                    snapshot.get("site_a"),
                    snapshot.get("site_count"),
                    snapshot.get("site_final_bs"),
                    snapshot.get("formula_b"),
                    snapshot.get("count_b"),
                    snapshot.get("target_final_b"),
                    snapshot.get("formula_target_b_estimate"),
                    snapshot.get("target_a_estimate"),
                    snapshot.get("a_gap_estimate"),
                    float(snapshot.get("pending_a", 0) or 0),
                    snapshot.get("local_a"),
                    snapshot.get("local_final_bs"),
                    snapshot.get("a_delta"),
                    snapshot.get("final_delta"),
                    int(snapshot.get("local_valid_count", 0) or 0),
                    int(snapshot.get("local_invalid_count", 0) or 0),
                    str(snapshot.get("source_status", "success")),
                    self._json(snapshot.get("formula_params", {})),
                    self._json(snapshot.get("raw", {})),
                ),
            )
            snapshot_id = int(cursor.lastrowid)
        return {**snapshot, "id": snapshot_id, "snapshot_seq": sequence}

    def latest_snapshot(self) -> dict[str, Any] | None:
        with self._lock, self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM magic_snapshots ORDER BY snapshot_seq DESC LIMIT 1"
            ).fetchone()
        return self._snapshot_view(row) if row else None

    def snapshots(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock, self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM magic_snapshots ORDER BY snapshot_seq DESC LIMIT ?",
                (max(1, min(200, int(limit))),),
            ).fetchall()
        return [self._snapshot_view(row) for row in rows]

    def record_action(
        self,
        *,
        action_type: str,
        snapshot_seq: int | None,
        qbit_hashes: list[str],
        estimated_delta_a: float,
        wait_until_unix: float | None,
        status: str,
        reason: str,
        message: str = "",
    ) -> str:
        action_id = uuid4().hex[:16]
        created_unix = time.time()
        wait_until = datetime.fromtimestamp(wait_until_unix, tz=UTC).isoformat(timespec="seconds") if wait_until_unix else ""
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                INSERT INTO magic_actions
                (action_id, created_at, created_unix, action_type, snapshot_seq, qbit_hashes,
                 estimated_delta_a, wait_until, wait_until_unix, status, reason, message)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    action_id,
                    utc_now(),
                    created_unix,
                    str(action_type),
                    snapshot_seq,
                    self._json(qbit_hashes),
                    float(estimated_delta_a or 0),
                    wait_until,
                    wait_until_unix,
                    str(status),
                    str(reason),
                    str(message),
                ),
            )
        return action_id

    def recent_actions(self, limit: int = 10) -> list[dict[str, Any]]:
        with self._lock, self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM magic_actions ORDER BY created_unix DESC, action_id DESC LIMIT ?",
                (max(1, min(100, int(limit))),),
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            try:
                item["qbit_hashes"] = json.loads(item.get("qbit_hashes", "[]"))
            except json.JSONDecodeError:
                item["qbit_hashes"] = []
            result.append(item)
        return result

    def has_pending_action(self, action_type: str, reason_prefix: str = "") -> bool:
        query = "SELECT 1 FROM magic_actions WHERE action_type = ? AND status = 'pending_site'"
        parameters: list[Any] = [str(action_type)]
        if reason_prefix:
            query += " AND reason LIKE ?"
            parameters.append(f"{reason_prefix}%")
        query += " LIMIT 1"
        with self._lock, self._connection() as connection:
            return connection.execute(query, tuple(parameters)).fetchone() is not None

    def finish_pending_actions(
        self,
        action_type: str,
        reason_prefix: str = "",
        status: str = "observed",
    ) -> int:
        query = "UPDATE magic_actions SET status = ?, finished_at = ?, finished_unix = ? WHERE action_type = ? AND status = 'pending_site'"
        now = time.time()
        parameters: list[Any] = [str(status), utc_now(), now, str(action_type)]
        if reason_prefix:
            query += " AND reason LIKE ?"
            parameters.append(f"{reason_prefix}%")
        with self._lock, self._connection() as connection:
            cursor = connection.execute(query, tuple(parameters))
            return int(cursor.rowcount)

    def upsert_candidate(self, candidate: dict[str, Any]) -> None:
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                INSERT INTO magic_candidates
                (mteam_id, name, created_at, size_bytes, discount, discount_end_at,
                 seeders, leechers, candidate_a_estimate, density, last_checked_at,
                 last_checked_unix, search_kind, cooldown_until, cooldown_until_unix,
                 failure_reason, source_page, predicted_seeders, raw_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(mteam_id) DO UPDATE SET
                    name = excluded.name,
                    created_at = excluded.created_at,
                    size_bytes = excluded.size_bytes,
                    discount = excluded.discount,
                    discount_end_at = excluded.discount_end_at,
                    seeders = excluded.seeders,
                    leechers = excluded.leechers,
                    candidate_a_estimate = excluded.candidate_a_estimate,
                    density = excluded.density,
                    last_checked_at = excluded.last_checked_at,
                    last_checked_unix = excluded.last_checked_unix,
                    search_kind = excluded.search_kind,
                    failure_reason = excluded.failure_reason,
                    source_page = excluded.source_page,
                    predicted_seeders = excluded.predicted_seeders,
                    raw_json = excluded.raw_json
                """,
                (
                    str(candidate.get("mteam_id", "")),
                    str(candidate.get("name", "")),
                    str(candidate.get("created_at", "")),
                    int(candidate.get("size_bytes", 0) or 0),
                    str(candidate.get("discount", "")).upper(),
                    str(candidate.get("discount_end_at", "")),
                    candidate.get("seeders"),
                    candidate.get("leechers"),
                    candidate.get("candidate_a_estimate"),
                    candidate.get("density"),
                    str(candidate.get("last_checked_at", utc_now())),
                    float(candidate.get("last_checked_unix", time.time())),
                    str(candidate.get("search_kind", "")),
                    str(candidate.get("cooldown_until", "")),
                    candidate.get("cooldown_until_unix"),
                    str(candidate.get("failure_reason", "")),
                    candidate.get("source_page"),
                    candidate.get("predicted_seeders"),
                    self._json(candidate.get("raw", {})),
                ),
            )

    def update_candidate_failure(self, mteam_id: str, reason: str, cooldown_until_unix: float) -> None:
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                UPDATE magic_candidates
                SET failure_reason = ?, cooldown_until = ?, cooldown_until_unix = ?,
                    last_checked_at = ?, last_checked_unix = ?
                WHERE mteam_id = ?
                """,
                (
                    str(reason),
                    datetime.fromtimestamp(cooldown_until_unix, tz=UTC).isoformat(timespec="seconds"),
                    float(cooldown_until_unix),
                    utc_now(),
                    time.time(),
                    str(mteam_id),
                ),
            )

    def candidate_rows(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock, self._connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM magic_candidates
                ORDER BY candidate_a_estimate DESC, density DESC, size_bytes ASC, mteam_id ASC
                LIMIT ?
                """,
                (max(1, min(500, int(limit))),),
            ).fetchall()
        result = []
        now = time.time()
        cooldowns = self.cooldown_map(now)
        for row in rows:
            item = dict(row)
            cooldown = cooldowns.get(str(item.get("mteam_id", "")))
            item["cooldown_active"] = bool(
                (item.get("cooldown_until_unix") and float(item["cooldown_until_unix"]) > now)
                or cooldown
            )
            if cooldown:
                item["cooldown_until"] = cooldown["cooldown_until"]
                item["failure_reason"] = cooldown["reason"]
            try:
                item["raw"] = json.loads(item.get("raw_json", "{}"))
            except json.JSONDecodeError:
                item["raw"] = {}
            result.append(item)
        return result

    def metrics_for_hash(self, torrent_hash: str, since_unix: float = 0) -> list[dict[str, Any]]:
        with self._lock, self._connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM magic_metrics
                WHERE lower(qbit_hash) = lower(?) AND observed_unix >= ?
                ORDER BY observed_unix DESC
                """,
                (torrent_hash, since_unix),
            ).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _snapshot_view(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        for key in ("formula_params_json", "raw_json"):
            output_key = key.removesuffix("_json")
            try:
                item[output_key] = json.loads(item.get(key, "{}"))
            except json.JSONDecodeError:
                item[output_key] = {}
        return item

    @staticmethod
    def _json(value: Any) -> str:
        try:
            return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        except (TypeError, ValueError):
            return "{}"

    @staticmethod
    def _optional_int(value: Any) -> int | None:
        if value is None:
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None
