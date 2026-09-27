"""Magic replacements persistence."""

from __future__ import annotations

import sqlite3
import time
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from .database import Repository, utc_now
from .values import _json


class MagicReplacements(Repository):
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
                    datetime.fromtimestamp(validate_after_unix, tz=UTC).isoformat(
                        timespec="seconds"
                    ),
                    float(validate_after_unix),
                    validation_min_snapshot_seq,
                    datetime.fromtimestamp(validation_deadline_unix, tz=UTC).isoformat(
                        timespec="seconds"
                    ),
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
                    _json([str(old_hash), str(new_hash)]),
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
                    str(new_mteam_id),
                    str(new_hash),
                    str(name),
                    str(category),
                    str(tags),
                    int(size_bytes),
                    str(discount).upper(),
                    str(free_end_at),
                    str(mteam_created_at),
                    seeders,
                    leechers,
                    float(candidate_a),
                    float(density),
                    created_at,
                    created_at,
                    created_at,
                    str(reason),
                    snapshot_seq,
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
                    str(old_mteam_id),
                    str(new_mteam_id),
                    str(old_hash),
                    str(new_hash),
                    int(old_size_bytes),
                    int(size_bytes),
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
                    created_at,
                    created_unix,
                    datetime.fromtimestamp(validate_after_unix, tz=UTC).isoformat(
                        timespec="seconds"
                    ),
                    float(validate_after_unix),
                    validation_min_snapshot_seq,
                    wait_until,
                    float(validation_deadline_unix),
                    action_id,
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
