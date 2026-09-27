"""Background service that estimates and manages M-Team magic tasks."""

from __future__ import annotations

import math
from typing import Any, Mapping

from ..magic_score import BYTES_PER_GIB, parse_datetime
from .constants import (
    DEFAULT_MAGIC_REPLACEMENT_MAX_SIZE_DELTA_GB,
    DEFAULT_MAGIC_REPLACEMENT_MAX_SIZE_GROWTH_RATIO,
    ELIGIBLE_DISCOUNTS,
)


class MagicPolicy:
    @staticmethod
    def _magic_history_retention_days(values: Mapping[str, Any]) -> int:
        """Keep enough local samples for stallDL detection and configured history."""

        configured = max(0, int(values.get("common_log_retention_days", 30) or 0))
        if configured == 0:
            return 0
        stall_minutes = max(0, int(values.get("common_stall_dl_timeout_minutes", 0) or 0))
        stall_days = math.ceil((stall_minutes * 60 * 2) / (24 * 60 * 60))
        return max(configured, 8, stall_days)

    @staticmethod
    def _safe_free_space(qbit: Any) -> int | None:
        try:
            return int(qbit.free_space())
        except Exception:
            return None

    @classmethod
    def _magic_retention_reason(
        cls,
        task: Mapping[str, Any],
        record: Mapping[str, Any],
        history: list[Mapping[str, Any]],
        values: Mapping[str, Any],
        now: float,
    ) -> str:
        if float(task.get("progress", 0) or 0) >= 1:
            return ""

        if bool(values.get("common_delete_unfinished_not_free", True)):
            free_end = parse_datetime(record.get("free_end_at", ""))
            if free_end and now >= free_end.timestamp():
                return "未完成任务的免费期已结束"
            discount = str(record.get("discount", "")).upper()
            if discount and discount not in ELIGIBLE_DISCOUNTS:
                return "未完成任务已失去免费优惠"

        same_as_free = bool(values.get("common_incomplete_timeout_same_as_free_time", True))
        free_end = parse_datetime(record.get("free_end_at", ""))
        if same_as_free and free_end:
            if now >= free_end.timestamp():
                return "未完成时间达到免费期结束时间"
        else:
            timeout_hours = int(
                values.get(
                    "common_free_remaining_hours"
                    if same_as_free
                    else "common_incomplete_timeout_hours",
                    0,
                )
                or 0
            )
            if (
                timeout_hours > 0
                and now - cls._magic_task_added_at(task, record, now) >= timeout_hours * 3600
            ):
                return f"未完成时间达到上限 {timeout_hours} 小时"

        stall_minutes = int(values.get("common_stall_dl_timeout_minutes", 0) or 0)
        stalled_seconds = cls._magic_stalled_seconds(history)
        if stall_minutes > 0 and stalled_seconds >= stall_minutes * 60:
            return f"stallDL 已持续 {stalled_seconds / 60:.1f} 分钟"
        return ""

    @staticmethod
    def _magic_task_added_at(
        task: Mapping[str, Any], record: Mapping[str, Any], now: float
    ) -> float:
        try:
            added_on = float(task.get("added_on", 0) or 0)
        except (TypeError, ValueError):
            added_on = 0
        if added_on > 0:
            return added_on
        added_at = parse_datetime(record.get("added_at", ""))
        return added_at.timestamp() if added_at else now

    @staticmethod
    def _magic_stalled_seconds(history: list[Mapping[str, Any]]) -> float:
        if not history:
            return 0.0
        ordered = sorted(
            history,
            key=lambda item: float(item.get("observed_unix", 0) or 0),
            reverse=True,
        )
        first = ordered[0]
        if str(first.get("state", "")).lower() not in {"stalleddl", "stalled_dl"}:
            return 0.0
        downloaded = first.get("downloaded_bytes")
        if downloaded is None:
            return 0.0
        latest_time = float(first.get("observed_unix", 0) or 0)
        oldest_time = latest_time
        baseline = int(downloaded)
        for item in ordered[1:]:
            if str(item.get("state", "")).lower() not in {"stalleddl", "stalled_dl"}:
                break
            value = item.get("downloaded_bytes")
            if value is None or int(value) != baseline:
                break
            oldest_time = float(item.get("observed_unix", oldest_time) or oldest_time)
        return max(0.0, latest_time - oldest_time)

    @staticmethod
    def _replacement_size_delta_limit(
        old_size_bytes: int,
        values: Mapping[str, Any],
        budget: Mapping[str, Any],
    ) -> int:
        limits = [
            int(
                float(
                    values.get(
                        "magic_replacement_max_size_delta_gb",
                        DEFAULT_MAGIC_REPLACEMENT_MAX_SIZE_DELTA_GB,
                    )
                    or 0
                )
                * BYTES_PER_GIB
            ),
            int(
                max(0.0, float(old_size_bytes))
                * max(
                    0.0,
                    float(
                        values.get(
                            "magic_replacement_max_size_growth_ratio",
                            DEFAULT_MAGIC_REPLACEMENT_MAX_SIZE_GROWTH_RATIO,
                        )
                        or 0
                    ),
                )
            ),
        ]
        reserve = budget.get("replacement_capacity_bytes")
        if reserve is not None:
            limits.append(max(0, int(reserve)))
        return max(0, min(limits))
