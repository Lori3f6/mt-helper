"""Notification center repository, independent of brush and magic services."""

from __future__ import annotations

import time
from typing import Any

from .database import Repository
from .message_records import _decode_message, _insert_message


class MessageStore(Repository):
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
        site_id: str = "",
    ) -> int:
        """Persist a message or error in the shared message center."""
        level = str(severity).lower()
        if level not in {"info", "warning", "error"}:
            level = "info"
        with self._lock, self._connection() as connection:
            message_id = _insert_message(
                connection,
                source=source,
                event_type=event_type,
                severity=level,
                title=title,
                message=message,
                details=details,
                trace_id=trace_id,
                error_type=error_type,
                traceback_text=traceback_text,
                payload=payload,
                occurred_unix=occurred_unix,
            )
            if site_id:
                connection.execute(
                    "UPDATE messages SET site_id = ? WHERE id = ?", (str(site_id), message_id)
                )
            return message_id

    def messages(self, page: int = 1, page_size: int = 20, severity: str = "all") -> dict[str, Any]:
        page = max(1, int(page))
        page_size = min(100, max(1, int(page_size)))
        level = str(severity or "all").lower()
        if level not in {"all", "info", "warning", "error"}:
            level = "all"
        where = "" if level == "all" else "WHERE severity = ?"
        params: tuple[Any, ...] = () if level == "all" else (level,)
        with self._lock, self._connection() as connection:
            total = int(
                connection.execute(f"SELECT COUNT(*) FROM messages {where}", params).fetchone()[0]
            )
            max_id = int(
                connection.execute("SELECT COALESCE(MAX(id), 0) FROM messages").fetchone()[0]
            )
            rows = connection.execute(
                f"SELECT * FROM messages {where} ORDER BY occurred_unix DESC, id DESC LIMIT ? OFFSET ?",
                (*params, page_size, (page - 1) * page_size),
            ).fetchall()
        return {
            "items": [_decode_message(row, include_traceback=False) for row in rows],
            "page": page,
            "page_size": page_size,
            "severity": level,
            "total": total,
            "total_pages": (total + page_size - 1) // page_size if total else 0,
            "latest_id": max_id,
        }

    def message(self, message_id: int) -> dict[str, Any] | None:
        with self._lock, self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM messages WHERE id = ?", (int(message_id),)
            ).fetchone()
        return _decode_message(row, include_traceback=True) if row else None

    def messages_after(self, message_id: int, limit: int = 100) -> list[dict[str, Any]]:
        limit = min(500, max(1, int(limit)))
        with self._lock, self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM messages WHERE id > ? ORDER BY id LIMIT ?",
                (max(0, int(message_id)), limit),
            ).fetchall()
        return [_decode_message(row, include_traceback=False) for row in rows]

    def latest_message_id(self) -> int:
        with self._lock, self._connection() as connection:
            return int(
                connection.execute("SELECT COALESCE(MAX(id), 0) FROM messages").fetchone()[0]
            )

    def purge(self, retention_days: float, now_unix: float | None = None) -> int:
        if retention_days <= 0:
            return 0
        cutoff = (time.time() if now_unix is None else now_unix) - retention_days * 86400
        with self._lock, self._connection() as connection:
            cursor = connection.execute("DELETE FROM messages WHERE occurred_unix < ?", (cutoff,))
            return max(0, cursor.rowcount)
