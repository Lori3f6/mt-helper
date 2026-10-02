"""Message serialization and migration from historical brush logs."""

from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime, timezone
from typing import Any

from .database import utc_now


def _insert_message(
    connection: sqlite3.Connection,
    *,
    source: str,
    event_type: str,
    severity: str,
    title: str,
    message: str,
    occurred_unix: float | None = None,
    occurred_at: str = "",
    details: str = "",
    trace_id: str = "",
    error_type: str = "",
    traceback_text: str = "",
    payload: dict[str, Any] | None = None,
) -> int:
    if occurred_unix is None:
        occurred_unix = time.time()
    occurred_unix = float(occurred_unix)
    occurred_at = occurred_at or datetime.fromtimestamp(occurred_unix, timezone.utc).isoformat(
        timespec="seconds"
    )
    cursor = connection.execute(
        """
        INSERT INTO messages
        (source, event_type, severity, title, message, details, trace_id,
         error_type, traceback, occurred_at, occurred_unix, payload_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            str(source),
            str(event_type),
            str(severity),
            str(title),
            str(message),
            str(details),
            str(trace_id),
            str(error_type),
            str(traceback_text),
            str(occurred_at),
            occurred_unix,
            json.dumps(payload or {}, ensure_ascii=False, default=str),
        ),
    )
    return int(cursor.lastrowid)


def _mirror_brush_log(connection: sqlite3.Connection, row: dict[str, Any]) -> int:
    event_type = str(row.get("event_type", ""))
    source = str(row.get("source", "刷流"))
    status = str(row.get("status", "success"))
    message = str(row.get("message", ""))
    name = str(row.get("name", ""))
    occurred_unix = float(row.get("occurred_unix", time.time()) or time.time())
    occurred_at = str(row.get("occurred_at", ""))
    if event_type == "cycle":
        title = "刷流周期"
        if status == "running":
            message = "刷流周期开始"
        elif status == "error":
            message = message or "刷流周期失败"
        else:
            message = message or (
                f"刷流周期完成：新增 {int(row.get('added_count', 0) or 0)} 个，"
                f"删除 {int(row.get('deleted_count', 0) or 0)} 个"
            )
        if status != "running" and row.get("finished_unix"):
            occurred_unix = float(row["finished_unix"])
            occurred_at = str(row.get("finished_at", "") or occurred_at)
    elif event_type == "added":
        title = "新增种子"
        message = message or f"已添加种子：{name or row.get('mteam_id', '未知任务')}"
    elif event_type == "deleted":
        title = f"{source}：删除任务"
        reason = str(row.get("reason", "") or message or "已删除任务")
        message = f"{name or row.get('mteam_id') or '未知任务'}：{reason}"
    else:
        title = f"{source}：{event_type or '消息'}"
        message = message or title
    message_id = _insert_message(
        connection,
        source=source,
        event_type=event_type,
        severity="error" if status == "error" else "info",
        title=title,
        message=message,
        occurred_unix=occurred_unix,
        occurred_at=occurred_at,
        details=str(row.get("reason", "") or ""),
        trace_id=str(row.get("trace_id", "") or ""),
        error_type=str(row.get("error_type", "") or ""),
        traceback_text=str(row.get("traceback", "") or ""),
        payload=row,
    )
    if row.get("site_id"):
        connection.execute(
            "UPDATE messages SET site_id = ? WHERE id = ?", (str(row["site_id"]), message_id)
        )
    return message_id


def _backfill_message_history(connection: sqlite3.Connection) -> None:
    migrated = connection.execute(
        "SELECT 1 FROM brush_meta WHERE key = 'message_center_backfilled'"
    ).fetchone()
    if migrated:
        return
    rows = connection.execute("SELECT * FROM brush_logs ORDER BY id").fetchall()
    for row in rows:
        _mirror_brush_log(connection, dict(row))
    connection.execute(
        "INSERT OR REPLACE INTO brush_meta (key, value) VALUES ('message_center_backfilled', ?)",
        (utc_now(),),
    )


def _decode_message(
    row: sqlite3.Row | dict[str, Any], *, include_traceback: bool
) -> dict[str, Any]:
    result = dict(row)
    try:
        payload = json.loads(str(result.pop("payload_json", "{}")))
    except json.JSONDecodeError:
        payload = {}
    if not include_traceback and isinstance(payload, dict):
        payload.pop("traceback", None)
        payload.pop("cycle_report", None)
        payload.pop("task_snapshot", None)
    result["payload"] = payload
    if not include_traceback:
        result.pop("traceback", None)
    return result
