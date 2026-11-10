"""Brush task ownership, metrics, candidate rejection and cooldown state."""

from __future__ import annotations

import json
import math
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .brush_history import BrushHistory
from .database import Database, Repository, utc_now
from .messages import MessageStore
from .reannounce import ReannounceStateStore

BRUSH_MANAGEMENT_LOCK = threading.RLock()

ID_IN_NAME = re.compile(r"\[(\d+)\]")
RSS_CACHE_TIMEZONE = timezone(timedelta(hours=8))
RSS_REJECTION_RULES_VERSION = "5"
TRACKER_UNREGISTERED_REASON = "Tracker 报告 Not registered"


class BrushStateStore(Repository):
    def __init__(
        self, path: Path | str | None = None, *, database: Database | None = None,
        site_id: str = "mteam-default",
    ) -> None:
        super().__init__(database or Database(path))
        self.site_id = site_id
        self.message_store = MessageStore(self.database)
        self.history = BrushHistory(self.database, site_id)
        self.reannounce = ReannounceStateStore(self.database)

    def has_id(self, mteam_id: str) -> bool:
        with self._lock, self._connection() as connection:
            return (
                connection.execute(
                    "SELECT 1 FROM brush_torrents WHERE mteam_id = ?", (str(mteam_id),)
                ).fetchone()
                is not None
            )

    def cached_rejection(self, mteam_id: str, now_unix: float | None = None) -> str | None:
        if now_unix is None:
            now_unix = time.time()
        key = str(mteam_id).strip()
        if not key:
            return None
        with self._lock, self._connection() as connection:
            row = connection.execute(
                "SELECT reason, expires_at_unix FROM brush_rss_rejections WHERE mteam_id = ?",
                (key,),
            ).fetchone()
            if row is None:
                return None
            if float(row["expires_at_unix"] or 0) <= float(now_unix):
                connection.execute("DELETE FROM brush_rss_rejections WHERE mteam_id = ?", (key,))
                return None
            return str(row["reason"] or "")

    def prepare_rss_cache(
        self, *, reset_daily: bool, force_reset: bool = False, now_unix: float | None = None
    ) -> None:
        """Invalidate old rules, optionally per GMT+8 day or explicitly at server startup."""
        now = time.time() if now_unix is None else now_unix
        day = datetime.fromtimestamp(now, RSS_CACHE_TIMEZONE).date().isoformat()
        with self._lock, self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            metadata = dict(
                connection.execute(
                    "SELECT key, value FROM brush_meta WHERE key IN (?, ?)",
                    ("rss_rejection_rules_version", "rss_cache_reset_day"),
                ).fetchall()
            )
            rules_changed = (
                metadata.get("rss_rejection_rules_version") != RSS_REJECTION_RULES_VERSION
            )
            new_day = reset_daily and metadata.get("rss_cache_reset_day") != day
            if force_reset or rules_changed or new_day:
                connection.execute("DELETE FROM brush_rss_rejections")
            if rules_changed:
                connection.execute(
                    "INSERT OR REPLACE INTO brush_meta (key, value) VALUES (?, ?)",
                    ("rss_rejection_rules_version", RSS_REJECTION_RULES_VERSION),
                )
            if new_day:
                connection.execute(
                    "INSERT OR REPLACE INTO brush_meta (key, value) VALUES (?, ?)",
                    ("rss_cache_reset_day", day),
                )

    def cache_rejection(
        self,
        mteam_id: str,
        reason: str,
        ttl_minutes: int | float,
        now_unix: float | None = None,
    ) -> None:
        key = str(mteam_id).strip()
        if not key:
            return
        if now_unix is None:
            now_unix = time.time()
        try:
            ttl = max(0.0, float(ttl_minutes))
        except (TypeError, ValueError):
            ttl = 0.0
        with self._lock, self._connection() as connection:
            if ttl <= 0:
                connection.execute("DELETE FROM brush_rss_rejections WHERE mteam_id = ?", (key,))
                return
            connection.execute(
                """
                INSERT INTO brush_rss_rejections (mteam_id, reason, updated_at_unix, expires_at_unix, site_id)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(mteam_id) DO UPDATE SET
                    reason = excluded.reason,
                    updated_at_unix = excluded.updated_at_unix,
                    expires_at_unix = excluded.expires_at_unix,
                    site_id = excluded.site_id
                """,
                (key, str(reason), float(now_unix), float(now_unix) + ttl * 60, self.site_id),
            )

    def clear_filter_rejections(self) -> int:
        """Clear RSS filter judgments while retaining tracker safety blocks."""
        with self._lock, self._connection() as connection:
            cursor = connection.execute(
                "DELETE FROM brush_rss_rejections WHERE reason <> ?",
                (TRACKER_UNREGISTERED_REASON,),
            )
            return max(0, int(cursor.rowcount))

    def clear_all_rss_rejections(self) -> int:
        """Clear every cached RSS rejection, including tracker status blocks."""
        with self._lock, self._connection() as connection:
            cursor = connection.execute("DELETE FROM brush_rss_rejections")
            return max(0, int(cursor.rowcount))

    def purge_expired_rejections(self, now_unix: float | None = None) -> int:
        if now_unix is None:
            now_unix = time.time()
        with self._lock, self._connection() as connection:
            cursor = connection.execute(
                "DELETE FROM brush_rss_rejections WHERE expires_at_unix <= ?",
                (float(now_unix),),
            )
            return max(0, int(cursor.rowcount))

    def is_in_cooldown(
        self,
        mteam_id: str,
        now_unix: float | None = None,
        cooldown_hours: int | float | None = None,
    ) -> bool:
        if now_unix is None:
            now_unix = time.time()
        with self._lock, self._connection() as connection:
            if cooldown_hours is None:
                return (
                    connection.execute(
                        """
                    SELECT 1 FROM brush_torrent_cooldowns
                    WHERE mteam_id = ? AND cooldown_until_unix > ?
                    """,
                        (str(mteam_id), float(now_unix)),
                    ).fetchone()
                    is not None
                )
            try:
                hours = max(0.0, float(cooldown_hours))
            except (TypeError, ValueError):
                hours = 0.0
            return (
                connection.execute(
                    """
                SELECT 1 FROM brush_torrent_cooldowns
                WHERE mteam_id = ? AND deleted_unix + ? * 3600 > ?
                """,
                    (str(mteam_id), hours, float(now_unix)),
                ).fetchone()
                is not None
            )

    def record_deletion_cooldown(
        self,
        mteam_id: str,
        cooldown_hours: int | float,
        reason: str = "stallDL",
        now_unix: float | None = None,
    ) -> None:
        mteam_id = str(mteam_id).strip()
        if not mteam_id:
            return
        if now_unix is None:
            now_unix = time.time()
        try:
            hours = max(0.0, float(cooldown_hours))
        except (TypeError, ValueError):
            hours = 0.0
        deleted_unix = float(now_unix)
        cooldown_until_unix = deleted_unix + hours * 3600
        deleted_at = datetime.fromtimestamp(deleted_unix, timezone.utc).isoformat(
            timespec="seconds"
        )
        cooldown_until = datetime.fromtimestamp(cooldown_until_unix, timezone.utc).isoformat(
            timespec="seconds"
        )
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                INSERT INTO brush_torrent_cooldowns
                (mteam_id, reason, deleted_at, deleted_unix, cooldown_until, cooldown_until_unix, site_id)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(mteam_id) DO UPDATE SET
                    reason = excluded.reason,
                    deleted_at = excluded.deleted_at,
                    deleted_unix = excluded.deleted_unix,
                    cooldown_until = excluded.cooldown_until,
                    cooldown_until_unix = excluded.cooldown_until_unix,
                    site_id = excluded.site_id
                """,
                (
                    mteam_id,
                    str(reason),
                    deleted_at,
                    deleted_unix,
                    cooldown_until,
                    cooldown_until_unix,
                    self.site_id,
                ),
            )

    def purge_expired_cooldowns(
        self,
        now_unix: float | None = None,
        cooldown_hours: int | float | None = None,
    ) -> int:
        if now_unix is None:
            now_unix = time.time()
        with self._lock, self._connection() as connection:
            if cooldown_hours is None:
                cursor = connection.execute(
                    "DELETE FROM brush_torrent_cooldowns WHERE cooldown_until_unix <= ?",
                    (float(now_unix),),
                )
            else:
                try:
                    hours = max(0.0, float(cooldown_hours))
                except (TypeError, ValueError):
                    hours = 0.0
                cursor = connection.execute(
                    """
                    DELETE FROM brush_torrent_cooldowns
                    WHERE deleted_unix + ? * 3600 <= ?
                    """,
                    (hours, float(now_unix)),
                )
            return max(0, int(cursor.rowcount))

    def rows(self) -> list[dict[str, Any]]:
        with self._lock, self._connection() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    "SELECT * FROM brush_torrents ORDER BY added_at DESC"
                ).fetchall()
            ]

    def pending_space_deletion(self) -> dict[str, Any] | None:
        with self._lock, self._connection() as connection:
            row = connection.execute("SELECT value FROM brush_meta WHERE key = 'pending_space_deletion'").fetchone()
            return json.loads(row[0]) if row else None

    def set_pending_space_deletion(self, pending: dict[str, Any] | None) -> None:
        with self._lock, self._connection() as connection:
            if pending is None:
                connection.execute("DELETE FROM brush_meta WHERE key = 'pending_space_deletion'")
            else:
                connection.execute("INSERT OR REPLACE INTO brush_meta (key, value) VALUES (?, ?)",
                                   ("pending_space_deletion", json.dumps(pending)))

    def refresh_protection(self, tasks: list[dict[str, Any]]) -> None:
        """Category changes transfer management to the user, permanently until resumed."""
        by_hash = {str(task.get("hash", "")).lower(): task for task in tasks}
        with BRUSH_MANAGEMENT_LOCK, self._lock, self._connection() as connection:
            for row in connection.execute("SELECT qbit_hash, category FROM brush_torrents").fetchall():
                task = by_hash.get(str(row["qbit_hash"]).lower())
                if task is not None and str(task.get("category", row["category"])) != row["category"]:
                    connection.execute(
                        "UPDATE brush_torrents SET protected = 1 WHERE lower(qbit_hash) = lower(?)",
                        (row["qbit_hash"],),
                    )

    def set_protected(self, torrent_hash: str, protected: bool, category: str | None = None) -> None:
        with BRUSH_MANAGEMENT_LOCK, self._lock, self._connection() as connection:
            connection.execute(
                "UPDATE brush_torrents SET protected = ?, category = COALESCE(?, category), updated_at = ? "
                "WHERE lower(qbit_hash) = lower(?)",
                (int(protected), category, utc_now(), torrent_hash),
            )

    def count(self) -> int:
        with self._lock, self._connection() as connection:
            return int(connection.execute("SELECT COUNT(*) FROM brush_torrents").fetchone()[0])

    def record_added(
        self,
        *,
        mteam_id: str,
        qbit_hash: str,
        name: str,
        category: str,
        size_bytes: int,
        discount: str,
        discount_end_unix: float | None = None,
        task: dict[str, Any] | None = None,
    ) -> None:
        now = utc_now()
        observed = task or {}
        progress = float(observed.get("progress", 0) or 0)
        progress = min(1.0, max(0.0, progress)) if math.isfinite(progress) else 0.0
        added_at = now
        try:
            added_on = float(observed.get("added_on") or 0)
            if added_on > 0:
                added_at = datetime.fromtimestamp(added_on, timezone.utc).isoformat()
        except (ValueError, TypeError, OverflowError, OSError):
            pass
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                INSERT INTO brush_torrents
                (mteam_id, qbit_hash, name, category, size_bytes, discount, discount_end_unix, state,
                 progress, added_at, updated_at, last_seen_at, site_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(mteam_id) DO UPDATE SET
                    qbit_hash = excluded.qbit_hash,
                    name = excluded.name,
                    category = excluded.category,
                    size_bytes = excluded.size_bytes,
                    discount = excluded.discount,
                    discount_end_unix = excluded.discount_end_unix,
                    site_id = excluded.site_id,
                    state = excluded.state,
                    progress = excluded.progress,
                    updated_at = excluded.updated_at,
                    last_seen_at = excluded.last_seen_at
                """,
                (
                    str(mteam_id),
                    str(qbit_hash),
                    name,
                    category,
                    int(size_bytes),
                    discount,
                    discount_end_unix,
                    str(observed.get("state") or "active"),
                    progress,
                    added_at,
                    now,
                    now,
                    self.site_id,
                ),
            )

    def update_discount(
        self,
        mteam_id: str,
        discount: str,
        discount_end_unix: float | None,
        checked_at: float | None = None,
    ) -> None:
        """写入单个任务最新的优惠信息，并记录这次查询时间。"""
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                UPDATE brush_torrents
                SET discount = ?, discount_end_unix = ?, discount_checked_at = ?, updated_at = ?
                WHERE mteam_id = ?
                """,
                (
                    str(discount),
                    discount_end_unix,
                    time.time() if checked_at is None else float(checked_at),
                    utc_now(),
                    str(mteam_id),
                ),
            )

    def mark_discount_checked(self, mteam_id: str, checked_at: float | None = None) -> None:
        """只更新查询时间，不动优惠本身。查询失败时用它把该任务排到队尾。"""
        with self._lock, self._connection() as connection:
            connection.execute(
                "UPDATE brush_torrents SET discount_checked_at = ? WHERE mteam_id = ?",
                (time.time() if checked_at is None else float(checked_at), str(mteam_id)),
            )

    def discount_refresh_batch(self, limit: int) -> list[dict[str, Any]]:
        """挑出下一批要查询优惠的任务。

        未完成的排在前面（只有它们会被「失去免费优惠」这条规则删除），同组里优先
        最久没查过的；`discount_checked_at` 为 NULL 的历史任务排在最前。每批有上限，
        因为查询要走 M-Team API，而刷流和保种检查跑在同一个线程里。
        """
        if limit <= 0:
            return []
        with self._lock, self._connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM brush_torrents
                ORDER BY (progress < 1) DESC, discount_checked_at ASC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
            return [dict(row) for row in rows]

    def reconcile(self, tasks: list[dict[str, Any]]) -> set[str]:
        """Refresh tracked tasks and remove records whose qB task disappeared."""
        self.refresh_protection(tasks)
        by_hash = {str(task.get("hash", "")).lower(): task for task in tasks if task.get("hash")}
        by_id: dict[str, dict[str, Any]] = {}
        for task in tasks:
            name = str(task.get("name", ""))
            for mteam_id in ID_IN_NAME.findall(name):
                by_id.setdefault(mteam_id, task)

        now = utc_now()
        active_hashes: set[str] = set()
        with self._lock, self._connection() as connection:
            records = connection.execute("SELECT * FROM brush_torrents").fetchall()
            for record in records:
                task = (
                    by_hash.get(str(record["qbit_hash"]).lower()) if record["qbit_hash"] else None
                )
                if task is None and not record["qbit_hash"]:
                    candidate = by_id.get(str(record["mteam_id"]))
                    if candidate and str(candidate.get("name", "")) == str(record["name"]):
                        task = candidate
                if task is None:
                    connection.execute(
                        "DELETE FROM brush_torrents WHERE mteam_id = ?", (record["mteam_id"],)
                    )
                    if record["qbit_hash"]:
                        connection.execute(
                            "DELETE FROM brush_torrent_metrics WHERE qbit_hash = lower(?)",
                            (record["qbit_hash"],),
                        )
                    continue
                task_hash = str(task.get("hash", ""))
                if not record["protected"]:
                    active_hashes.add(task_hash.lower())
                if record["qbit_hash"] and record["qbit_hash"].lower() != task_hash.lower():
                    connection.execute(
                        "UPDATE brush_torrent_metrics SET qbit_hash = lower(?) WHERE qbit_hash = lower(?)",
                        (task_hash, record["qbit_hash"]),
                    )
                connection.execute(
                    """
                    UPDATE brush_torrents
                    SET qbit_hash = ?, name = ?, category = ?, state = ?, progress = ?,
                        updated_at = ?, last_seen_at = ?
                    WHERE mteam_id = ?
                    """,
                    (
                        task_hash,
                        str(task.get("name", record["name"])),
                        str(task.get("category", record["category"])),
                        str(task.get("state", "")),
                        float(task.get("progress", 0) or 0),
                        now,
                        now,
                        record["mteam_id"],
                    ),
                )
        return active_hashes

    def update_category(self, torrent_hash: str, category: str, *, user_initiated: bool = False) -> None:
        with BRUSH_MANAGEMENT_LOCK, self._lock, self._connection() as connection:
            connection.execute(
                "UPDATE brush_torrents SET protected = CASE WHEN ? AND category <> ? THEN 1 ELSE protected END, "
                "category = ?, updated_at = ? WHERE lower(qbit_hash) = lower(?)",
                (int(user_initiated), category, category, utc_now(), torrent_hash),
            )

    def remove_hash(self, torrent_hash: str) -> None:
        with self._lock, self._connection() as connection:
            connection.execute(
                "DELETE FROM brush_torrents WHERE lower(qbit_hash) = lower(?)", (torrent_hash,)
            )
            connection.execute(
                "DELETE FROM brush_torrent_metrics WHERE qbit_hash = lower(?)",
                (torrent_hash,),
            )

    def record_metric(
        self, task: dict[str, Any], record: dict[str, Any] | None = None,
        score: float | None = None,
    ) -> None:
        self.record_metrics([(task, record, score)])

    def record_metrics(self, entries, *, now: float | None = None) -> None:
        """One transaction, one expiry cleanup, at most one upload sample/minute."""
        observed = time.time() if now is None else now
        minute = int(observed // 60) * 60
        with self._lock, self._connection() as connection:
            connection.execute(
                "DELETE FROM brush_torrent_metrics WHERE observed_unix < ?",
                (observed - 65 * 60,),
            )
            connection.execute(
                """DELETE FROM brush_torrent_metrics WHERE qbit_hash NOT IN
                   (SELECT lower(qbit_hash) FROM brush_torrents WHERE qbit_hash != '')"""
            )
            for task, record, score in entries:
                torrent_hash = str(task.get("hash", "")).strip().lower()
                if not torrent_hash:
                    continue
                uploaded = self._optional_int(task.get("uploaded"))
                if uploaded is not None:
                    connection.execute(
                        """INSERT INTO brush_torrent_metrics
                           (qbit_hash, observed_unix, uploaded_bytes, site_id)
                           SELECT ?, ?, ?, ? WHERE NOT EXISTS (
                               SELECT 1 FROM brush_torrent_metrics
                               WHERE qbit_hash = ? AND observed_unix >= ? AND observed_unix < ?
                           ) AND EXISTS (
                               SELECT 1 FROM brush_torrents WHERE lower(qbit_hash) = ?
                           )""",
                        (torrent_hash, observed, uploaded, self.site_id,
                         torrent_hash, minute, minute + 60, torrent_hash),
                    )
                mteam_id = str((record or {}).get("mteam_id", "")).strip()
                if mteam_id:
                    connection.execute(
                        "UPDATE brush_torrents SET score = ? WHERE mteam_id = ?", (score, mteam_id)
                    )

    def metrics(self, torrent_hash: str, since_unix: float = 0) -> list[dict[str, Any]]:
        with self._lock, self._connection() as connection:
            rows = connection.execute(
                """SELECT * FROM brush_torrent_metrics
                   WHERE qbit_hash = ? AND observed_unix >= ? ORDER BY observed_unix DESC""",
                (str(torrent_hash).strip().lower(), since_unix),
            ).fetchall()
            return [dict(row) for row in rows]

    def metrics_batch(self, torrent_hashes, since_unix: float) -> dict[str, list[dict[str, Any]]]:
        hashes = {str(value).strip().lower() for value in torrent_hashes}
        result = {value: [] for value in hashes}
        with self._lock, self._connection() as connection:
            rows = connection.execute(
                """SELECT * FROM brush_torrent_metrics WHERE observed_unix >= ?
                   ORDER BY observed_unix DESC""", (since_unix,),
            )
            for row in rows:
                if row["qbit_hash"] in result:
                    result[row["qbit_hash"]].append(dict(row))
        return result

    @staticmethod
    def _optional_int(value: Any) -> int | None:
        if value is None:
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    def record_message(
        self,
        *,
        source: str,
        event_type: str,
        severity: str,
        title: str,
        message: str,
        details: str = "",
        trace_id: str = "",
        error_type: str = "",
        traceback_text: str = "",
        payload: dict[str, Any] | None = None,
        occurred_unix: float | None = None,
    ) -> int:
        return self.message_store.record_message(
            source=source,
            event_type=event_type,
            severity=severity,
            title=title,
            message=message,
            details=details,
            trace_id=trace_id,
            error_type=error_type,
            traceback_text=traceback_text,
            payload=payload,
            occurred_unix=occurred_unix,
            site_id=self.site_id,
        )

    def messages(self, page: int = 1, page_size: int = 20, severity: str = "all") -> dict[str, Any]:
        return self.message_store.messages(page, page_size, severity)

    def message(self, message_id: int) -> dict[str, Any] | None:
        return self.message_store.message(message_id)

    def messages_after(self, message_id: int, limit: int = 100) -> list[dict[str, Any]]:
        return self.message_store.messages_after(message_id, limit)

    def latest_message_id(self) -> int:
        return self.message_store.latest_message_id()

    def purge_logs(self, retention_days: int | float, now_unix: float | None = None) -> int:
        self.message_store.purge(float(retention_days or 0), now_unix)
        return self.history.purge_logs(retention_days, now_unix)

    def start_brush_run(self, now_unix: float | None = None) -> int:
        return self.history.start_brush_run(now_unix)

    def latest_brush_cycle_times(self) -> dict[str, str]:
        return self.history.latest_cycle_times()

    def finish_brush_run(
        self,
        run_id: int,
        *,
        status: str,
        message: str,
        added_count: int = 0,
        deleted_count: int = 0,
        trace_id: str = "",
        error_type: str = "",
        traceback_text: str = "",
        report: dict[str, Any] | None = None,
        now_unix: float | None = None,
    ) -> int | None:
        return self.history.finish_brush_run(
            run_id,
            status=status,
            message=message,
            added_count=added_count,
            deleted_count=deleted_count,
            trace_id=trace_id,
            error_type=error_type,
            traceback_text=traceback_text,
            report=report,
            now_unix=now_unix,
        )

    def record_log_event(
        self,
        event_type: str,
        *,
        run_id: int | None = None,
        source: str = "刷流",
        mteam_id: str = "",
        qbit_hash: str = "",
        name: str = "",
        category: str = "",
        size_bytes: int = 0,
        discount: str = "",
        reason: str = "",
        message: str = "",
        task_snapshot: dict[str, Any] | None = None,
        occurred_unix: float | None = None,
    ) -> None:
        return self.history.record_log_event(
            event_type,
            run_id=run_id,
            source=source,
            mteam_id=mteam_id,
            qbit_hash=qbit_hash,
            name=name,
            category=category,
            size_bytes=size_bytes,
            discount=discount,
            reason=reason,
            message=message,
            task_snapshot=task_snapshot,
            occurred_unix=occurred_unix,
        )

    def logs(self, since_unix: float, page: int = 1, page_size: int = 20) -> dict[str, Any]:
        return self.history.logs(since_unix, page, page_size)

    def auto_reannounce_states(self) -> dict[str, dict[str, Any]]:
        return self.reannounce.auto_reannounce_states()

    def save_auto_reannounce_state(
        self,
        torrent_hash: str,
        *,
        added_on: float,
        baseline_peers: int | None,
        attempts: int,
        next_attempt_at: float,
        stopped: bool = False,
    ) -> None:
        return self.reannounce.save_auto_reannounce_state(
            torrent_hash,
            added_on=added_on,
            baseline_peers=baseline_peers,
            attempts=attempts,
            next_attempt_at=next_attempt_at,
            stopped=stopped,
        )

    def mark_auto_reannounce_pending(
        self,
        torrent_hash: str,
        *,
        peer_count: int | None,
        attempt: int,
        pending_since: float,
        task_name: str,
    ) -> None:
        return self.reannounce.mark_auto_reannounce_pending(
            torrent_hash,
            peer_count=peer_count,
            attempt=attempt,
            pending_since=pending_since,
            task_name=task_name,
        )

    def clear_auto_reannounce_pending(self, torrent_hash: str) -> None:
        return self.reannounce.clear_auto_reannounce_pending(torrent_hash)

    def prune_auto_reannounce_states(self, active_hashes: set[str], older_than: float) -> None:
        return self.reannounce.prune_auto_reannounce_states(active_hashes, older_than)
