"""Capture task statistics before automatic deletion removes their source."""

from __future__ import annotations

from typing import Any

from ..brush_score import swarm_counts
from ..formatting import format_discount
from .task_details import nonnegative_number, task_brief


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
    size = nonnegative_number(task.get("size"))
    if size is None:
        size = nonnegative_number(record.get("size_bytes"))
    snapshot = {
        **task_brief(task, record, observed_unix=observed_unix),
        "mteam_id": str(record.get("mteam_id") or ""),
        "category": str(task.get("category", record.get("category")) or ""),
        "size_bytes": size,
        "discount": format_discount(record.get("discount")) if record.get("discount") else None,
        "delete_files": bool(delete_files),
        "score": nonnegative_number(score),
        "upload_bytes_per_hour": nonnegative_number(upload_bytes_per_hour),
    }
    for target, source in {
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
        snapshot[target] = nonnegative_number(task.get(source))
    snapshot["swarm_counts_available"] = (
        snapshot["swarm_peers"] is not None
        and snapshot["swarm_seeders"] is not None
        and swarm_counts(task) is not None
    )
    return snapshot
