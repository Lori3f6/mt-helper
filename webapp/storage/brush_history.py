"""Brush cycle history and atomic notification records."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

from .database import Repository
from .message_records import _mirror_brush_log


class BrushHistory(Repository):
    def __init__(self, database, site_id: str = "mteam-default") -> None:
        super().__init__(database)
        self.site_id = site_id

    def latest_cycle_times(self) -> dict[str, str]:
        with self._lock, self._connection() as connection:
            row = connection.execute(
                """
                SELECT occurred_at, finished_at FROM brush_logs
                WHERE event_type = 'cycle' AND site_id = ?
                ORDER BY occurred_unix DESC, id DESC LIMIT 1
                """,
                (self.site_id,),
            ).fetchone()
        return {
            "last_cycle_started": str(row["occurred_at"] or "") if row else "",
            "last_cycle_finished": str(row["finished_at"] or "") if row else "",
        }

    def purge_logs(self, retention_days: int | float, now_unix: float | None = None) -> int:
        try:
            days = max(0.0, float(retention_days))
        except (TypeError, ValueError):
            days = 0.0
        if days <= 0:
            return 0
        if now_unix is None:
            now_unix = time.time()
        cutoff = float(now_unix) - days * 24 * 60 * 60
        with self._lock, self._connection() as connection:
            cursor = connection.execute(
                "DELETE FROM brush_logs WHERE occurred_unix < ?",
                (cutoff,),
            )
            return max(0, int(cursor.rowcount))

    def start_brush_run(self, now_unix: float | None = None) -> int:
        if now_unix is None:
            now_unix = time.time()
        occurred_unix = float(now_unix)
        occurred_at = datetime.fromtimestamp(occurred_unix, timezone.utc).isoformat(
            timespec="seconds"
        )
        with self._lock, self._connection() as connection:
            cursor = connection.execute(
                """
                INSERT INTO brush_logs
                (event_type, source, status, occurred_at, occurred_unix, site_id)
                VALUES ('cycle', '刷流', 'running', ?, ?, ?)
                """,
                (occurred_at, occurred_unix, self.site_id),
            )
            run_id = int(cursor.lastrowid)
            connection.execute(
                "UPDATE brush_logs SET run_id = ? WHERE id = ?",
                (run_id, run_id),
            )
            row = connection.execute("SELECT * FROM brush_logs WHERE id = ?", (run_id,)).fetchone()
            if row:
                _mirror_brush_log(connection, dict(row))
            return run_id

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
        if now_unix is None:
            now_unix = time.time()
        finished_unix = float(now_unix)
        finished_at = datetime.fromtimestamp(finished_unix, timezone.utc).isoformat(
            timespec="seconds"
        )
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                UPDATE brush_logs
                SET status = ?, finished_at = ?, finished_unix = ?, message = ?,
                    added_count = ?, deleted_count = ?, trace_id = ?, error_type = ?, traceback = ?
                WHERE id = ? AND event_type = 'cycle'
                """,
                (
                    str(status),
                    finished_at,
                    finished_unix,
                    str(message),
                    max(0, int(added_count)),
                    max(0, int(deleted_count)),
                    str(trace_id),
                    str(error_type),
                    str(traceback_text),
                    int(run_id),
                ),
            )
            row = connection.execute(
                "SELECT * FROM brush_logs WHERE id = ?", (int(run_id),)
            ).fetchone()
            if row:
                payload = dict(row)
                if report is not None:
                    payload["cycle_report"] = report
                return _mirror_brush_log(connection, payload)
            return None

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
        if occurred_unix is None:
            occurred_unix = time.time()
        occurred_unix = float(occurred_unix)
        occurred_at = datetime.fromtimestamp(occurred_unix, timezone.utc).isoformat(
            timespec="seconds"
        )
        try:
            size = max(0, int(size_bytes or 0))
        except (TypeError, ValueError):
            size = 0
        with self._lock, self._connection() as connection:
            cursor = connection.execute(
                """
                INSERT INTO brush_logs
                (run_id, event_type, source, status, occurred_at, occurred_unix,
                 mteam_id, qbit_hash, name, category, size_bytes, discount, reason, message, site_id)
                VALUES (?, ?, ?, 'success', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(run_id) if run_id is not None else None,
                    str(event_type),
                    str(source),
                    occurred_at,
                    occurred_unix,
                    str(mteam_id),
                    str(qbit_hash),
                    str(name),
                    str(category),
                    size,
                    str(discount),
                    str(reason),
                    str(message),
                    self.site_id,
                ),
            )
            row = connection.execute(
                "SELECT * FROM brush_logs WHERE id = ?", (int(cursor.lastrowid),)
            ).fetchone()
            if row:
                payload = dict(row)
                if task_snapshot is not None:
                    payload["task_snapshot"] = task_snapshot
                _mirror_brush_log(connection, payload)

    def logs(self, since_unix: float, page: int = 1, page_size: int = 20) -> dict[str, Any]:
        page = max(1, int(page))
        page_size = min(100, max(1, int(page_size)))
        with self._lock, self._connection() as connection:
            total = int(
                connection.execute(
                    "SELECT COUNT(*) FROM brush_logs WHERE occurred_unix >= ?",
                    (float(since_unix),),
                ).fetchone()[0]
            )
            offset = (page - 1) * page_size
            rows = connection.execute(
                """
                SELECT * FROM brush_logs
                WHERE occurred_unix >= ?
                ORDER BY occurred_unix DESC, id DESC
                LIMIT ? OFFSET ?
                """,
                (float(since_unix), page_size, offset),
            ).fetchall()
        return {
            "items": [dict(row) for row in rows],
            "page": page,
            "page_size": page_size,
            "total": total,
            "total_pages": (total + page_size - 1) // page_size if total else 0,
        }
