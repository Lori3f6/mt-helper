"""Magic task ownership and reconciliation, with focused repositories."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .database import Database, Repository, utc_now
from .magic_candidates import MagicCandidates
from .magic_history import MagicHistory
from .magic_replacements import MagicReplacements


class MagicStateStore(Repository):
    def __init__(self, path: Path | str | None = None, *, database: Database | None = None) -> None:
        super().__init__(database or Database(path))
        self.replacements = MagicReplacements(self.database)
        self.candidates = MagicCandidates(self.database)
        self.history = MagicHistory(self.database)

    def _meta(self, key: str, default: str = "") -> str:
        with self._lock, self._connection() as connection:
            row = connection.execute(
                "SELECT value FROM magic_meta WHERE key = ?", (key,)
            ).fetchone()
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
            return [
                dict(row)
                for row in connection.execute(
                    "SELECT * FROM magic_torrents ORDER BY added_at DESC"
                ).fetchall()
            ]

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
                    str(mteam_id),
                    str(qbit_hash),
                    name,
                    category,
                    tags,
                    int(size_bytes),
                    str(discount).upper(),
                    free_end_at,
                    mteam_created_at,
                    seeders,
                    leechers,
                    candidate_a,
                    density,
                    now,
                    now,
                    now,
                    reason,
                    snapshot_seq,
                ),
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
                task = (
                    by_hash.get(str(record["qbit_hash"]).lower()) if record["qbit_hash"] else None
                )
                if task is None and not record["qbit_hash"] and tasks:
                    prefix = f"[{record['mteam_id']}]"
                    matches = [
                        item
                        for item in tasks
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
                            self._mark_replacement_hash_missing(
                                connection, str(record["qbit_hash"])
                            )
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
                    if old_pause_source not in {
                        "target",
                        "replacement",
                        "manual",
                    } and not self._is_paused_state(old_state):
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
        return self.replacements.create_replacement(
            old_mteam_id=old_mteam_id,
            new_mteam_id=new_mteam_id,
            old_hash=old_hash,
            new_hash=new_hash,
            old_size_bytes=old_size_bytes,
            new_size_bytes=new_size_bytes,
            old_local_a=old_local_a,
            new_local_a=new_local_a,
            delta_a=delta_a,
            old_density=old_density,
            new_density=new_density,
            density_gain_ratio=density_gain_ratio,
            site_a_before=site_a_before,
            site_final_b_before=site_final_b_before,
            site_count_before=site_count_before,
            delta_b_formula=delta_b_formula,
            validate_after_unix=validate_after_unix,
            validation_min_snapshot_seq=validation_min_snapshot_seq,
            validation_deadline_unix=validation_deadline_unix,
            action_id=action_id,
        )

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
        return self.replacements.record_replacement_start(
            old_mteam_id=old_mteam_id,
            new_mteam_id=new_mteam_id,
            old_hash=old_hash,
            new_hash=new_hash,
            name=name,
            category=category,
            tags=tags,
            size_bytes=size_bytes,
            discount=discount,
            free_end_at=free_end_at,
            mteam_created_at=mteam_created_at,
            seeders=seeders,
            leechers=leechers,
            candidate_a=candidate_a,
            density=density,
            snapshot_seq=snapshot_seq,
            old_size_bytes=old_size_bytes,
            old_local_a=old_local_a,
            new_local_a=new_local_a,
            delta_a=delta_a,
            old_density=old_density,
            new_density=new_density,
            density_gain_ratio=density_gain_ratio,
            site_a_before=site_a_before,
            site_final_b_before=site_final_b_before,
            site_count_before=site_count_before,
            delta_b_formula=delta_b_formula,
            validate_after_unix=validate_after_unix,
            validation_min_snapshot_seq=validation_min_snapshot_seq,
            validation_deadline_unix=validation_deadline_unix,
            reason=reason,
            action_message=action_message,
        )

    def replacement_rows(
        self, *, status: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        return self.replacements.replacement_rows(status=status, limit=limit)

    def pending_replacements(self, limit: int = 20) -> list[dict[str, Any]]:
        return self.replacements.pending_replacements(limit)

    def active_replacement_for_new(self, mteam_id: str) -> dict[str, Any] | None:
        return self.replacements.active_replacement_for_new(mteam_id)

    def pending_replacement_hashes(self) -> set[str]:
        return self.replacements.pending_replacement_hashes()

    def update_replacement(self, replacement_id: int, **updates: Any) -> None:
        return self.replacements.update_replacement(replacement_id, **updates)

    def _mark_replacement_hash_missing(
        self, connection: sqlite3.Connection, torrent_hash: str
    ) -> None:
        return self.replacements._mark_replacement_hash_missing(connection, torrent_hash)

    def set_cooldown(
        self, mteam_id: str, cooldown_hours: int, reason: str, now_unix: float | None = None
    ) -> None:
        return self.candidates.set_cooldown(mteam_id, cooldown_hours, reason, now_unix)

    def is_in_cooldown(self, mteam_id: str, now_unix: float | None = None) -> bool:
        return self.candidates.is_in_cooldown(mteam_id, now_unix)

    def cooldown_map(self, now_unix: float | None = None) -> dict[str, dict[str, Any]]:
        return self.candidates.cooldown_map(now_unix)

    def purge_expired_cooldowns(self, now_unix: float | None = None) -> int:
        return self.candidates.purge_expired_cooldowns(now_unix)

    def upsert_candidate(self, candidate: dict[str, Any]) -> None:
        return self.candidates.upsert_candidate(candidate)

    def update_candidate_failure(
        self, mteam_id: str, reason: str, cooldown_until_unix: float
    ) -> None:
        return self.candidates.update_candidate_failure(mteam_id, reason, cooldown_until_unix)

    def candidate_rows(self, limit: int = 100) -> list[dict[str, Any]]:
        return self.candidates.candidate_rows(limit)

    def purge_history(self, retention_days: int, now_unix: float | None = None) -> dict[str, int]:
        return self.history.purge_history(retention_days, now_unix)

    def record_metric(self, task: dict[str, Any], local_a: float | None) -> None:
        return self.history.record_metric(task, local_a)

    def record_snapshot(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        return self.history.record_snapshot(snapshot)

    def latest_snapshot(self) -> dict[str, Any] | None:
        return self.history.latest_snapshot()

    def snapshots(self, limit: int = 20) -> list[dict[str, Any]]:
        return self.history.snapshots(limit)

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
        return self.history.record_action(
            action_type=action_type,
            snapshot_seq=snapshot_seq,
            qbit_hashes=qbit_hashes,
            estimated_delta_a=estimated_delta_a,
            wait_until_unix=wait_until_unix,
            status=status,
            reason=reason,
            message=message,
        )

    def recent_actions(self, limit: int = 10) -> list[dict[str, Any]]:
        return self.history.recent_actions(limit)

    def has_pending_action(self, action_type: str, reason_prefix: str = "") -> bool:
        return self.history.has_pending_action(action_type, reason_prefix)

    def finish_pending_actions(
        self, action_type: str, reason_prefix: str = "", status: str = "observed"
    ) -> int:
        return self.history.finish_pending_actions(action_type, reason_prefix, status)

    def update_action(
        self, action_id: str, *, status: str, message: str | None = None, reason: str | None = None
    ) -> None:
        return self.history.update_action(action_id, status=status, message=message, reason=reason)

    def metrics_for_hash(self, torrent_hash: str, since_unix: float = 0) -> list[dict[str, Any]]:
        return self.history.metrics_for_hash(torrent_hash, since_unix)
