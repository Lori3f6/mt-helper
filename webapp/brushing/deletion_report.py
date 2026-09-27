"""Capture task statistics before automatic deletion removes their source."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from ..brush_score import swarm_counts
from ..formatting import format_discount
from .rss import parse_datetime


def _number(value: Any) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _timestamp(value: Any) -> datetime | None:
    number = _number(value)
    if not number:
        return None
    try:
        return datetime.fromtimestamp(number, timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


def deletion_snapshot(
    task: dict[str, Any],
    record: dict[str, Any],
    *,
    observed_unix: float,
    delete_files: bool,
    score: float | None = None,
    upload_bytes_per_hour: float | None = None,
) -> dict[str, Any]:
    """Use an explicit field list; missing values stay unknown instead of becoming zero."""
    added_at = _timestamp(task.get("added_on"))
    added_at_source = "qBittorrent" if added_at else "刷流记录"
    if added_at is None:
        added_at = parse_datetime(record.get("added_at"))
    observed_at = datetime.fromtimestamp(observed_unix, timezone.utc)
    progress = _number(task.get("progress"))
    size = _number(task.get("size"))
    if size is None:
        size = _number(record.get("size_bytes"))
    snapshot = {
        "observed_at": observed_at.isoformat(timespec="seconds"),
        "name": str(task.get("name") or record.get("name") or "未知任务"),
        "mteam_id": str(record.get("mteam_id") or ""),
        "qbit_hash": str(task.get("hash") or record.get("qbit_hash") or ""),
        "category": str(task.get("category", record.get("category")) or ""),
        "state": str(task.get("state") or ""),
        "added_at": added_at.isoformat(timespec="seconds") if added_at else None,
        "added_at_source": added_at_source if added_at else "",
        "age_seconds": max(0, (observed_at - added_at).total_seconds()) if added_at else None,
        "progress": min(1, progress) if progress is not None else None,
        "size_bytes": size,
        "discount": format_discount(record.get("discount")) if record.get("discount") else None,
        "delete_files": bool(delete_files),
        "score": _number(score),
        "upload_bytes_per_hour": _number(upload_bytes_per_hour),
    }
    for target, source in {
        "downloaded_bytes": "downloaded",
        "uploaded_bytes": "uploaded",
        "completed_bytes": "completed",
        "remaining_bytes": "amount_left",
        "download_speed": "dlspeed",
        "upload_speed": "upspeed",
        "share_ratio": "ratio",
        "seeding_seconds": "seeding_time",
        "connected_peers": "num_leechs",
        "connected_seeders": "num_seeds",
        "swarm_peers": "num_incomplete",
        "swarm_seeders": "num_complete",
    }.items():
        snapshot[target] = _number(task.get(source))
    snapshot["swarm_counts_available"] = (
        snapshot["swarm_peers"] is not None
        and snapshot["swarm_seeders"] is not None
        and swarm_counts(task) is not None
    )
    return snapshot
