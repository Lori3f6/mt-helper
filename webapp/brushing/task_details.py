"""Small qBittorrent task snapshots shared by RSS and deletion reports."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from .rss import parse_datetime


def nonnegative_number(value: Any) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _timestamp(value: Any) -> datetime | None:
    number = nonnegative_number(value)
    if not number:
        return None
    try:
        return datetime.fromtimestamp(number, timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


def task_brief(
    task: dict[str, Any], record: dict[str, Any], *, observed_unix: float
) -> dict[str, Any]:
    added_at = _timestamp(task.get("added_on"))
    added_at_source = "qBittorrent" if added_at else "刷流记录"
    if added_at is None:
        added_at = parse_datetime(record.get("added_at"))
    observed_at = datetime.fromtimestamp(observed_unix, timezone.utc)
    progress = nonnegative_number(task.get("progress"))
    return {
        "observed_at": observed_at.isoformat(timespec="seconds"),
        "name": str(task.get("name") or record.get("name") or "未知任务"),
        "qbit_hash": str(task.get("hash") or record.get("qbit_hash") or ""),
        "state": str(task.get("state") or ""),
        "added_at": added_at.isoformat(timespec="seconds") if added_at else None,
        "added_at_source": added_at_source if added_at else "",
        "age_seconds": max(0, (observed_at - added_at).total_seconds()) if added_at else None,
        "progress": min(1, progress) if progress is not None else None,
        "downloaded_bytes": nonnegative_number(task.get("downloaded")),
        "uploaded_bytes": nonnegative_number(task.get("uploaded")),
    }
