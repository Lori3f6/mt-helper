"""Shared brush eligibility, retention and disk-budget calculations."""

from __future__ import annotations

from typing import Any

from ..brush_score import efficiency_score, swarm_counts
from ..formatting import format_bytes, format_discount
from ..sites import MTEAM_SITE
from ..sites.base import SitePolicy
from .constants import (
    NOT_FREE_REASON_PREFIX,
    SCORE_REASON_PREFIX,
    UPLOAD_RATE_WINDOW_SECONDS,
)
from .rss import parse_datetime


class BrushPolicy:
    """Pure eligibility, retention and disk-budget decisions."""

    @classmethod
    def _retention_configured(cls, values: dict[str, Any]) -> bool:
        timeout_hours = cls._incomplete_timeout_hours(values)
        return any(
            (
                bool(values.get("brush_check_tracker_status", False)),
                timeout_hours > 0,
                float(values.get("brush_retention_downloaders_to_seeders_ratio", 0) or 0) > 0,
                float(values.get("brush_retention_upload_mb_per_hour", 0) or 0) > 0,
                int(
                    values.get(
                        "common_stall_dl_timeout_minutes",
                        values.get("brush_retention_stall_dl_minutes", 0),
                    )
                    or 0
                )
                > 0,
                float(values.get("brush_score_min", 0) or 0) > 0,
            )
        )

    @staticmethod
    def _task_score(
        task: dict[str, Any],
        record: dict[str, Any] | None,
        actual_bytes_per_hour: float | None,
        reference_efficiency: float | None,
    ) -> float | None:
        """存量任务的动态收益分，由实测上传效率决定。

        分数 = 100 × （本任务每小时每字节磁盘的上传量）÷（所有有产出任务的中位效率）。
        100 分表示中位水平，200 分表示两倍。拿不到实测数据或参照值不足时返回 None，
        调用方按「无从判断」处理，既不淘汰也不显示数字。
        """
        stored = record or {}
        size_bytes = stored.get("size_bytes") or task.get("size")
        return efficiency_score(actual_bytes_per_hour, size_bytes, reference_efficiency)

    @staticmethod
    def _not_free_reason(
        record: dict[str, Any], now: float, site_policy: SitePolicy = MTEAM_SITE
    ) -> str:
        """未完成的刷流任务是否已经失去免费优惠。

        `discount_end_unix` 的三种取值：NULL 表示还没回填、不知道；0 表示免费且没有
        到期时间（永久免费）；正数表示免费到该时刻。只有明确知道免费已经结束、或者
        回填时发现优惠已经不是免费档位时才返回原因。
        """
        discount = str(record.get("discount", "") or "").upper()
        end_unix = record.get("discount_end_unix")
        if end_unix is not None and float(end_unix) > 0 and now > float(end_unix):
            return f"{NOT_FREE_REASON_PREFIX}免费期已结束"
        if discount and site_policy.discount_is_free(discount) is False:
            return f"{NOT_FREE_REASON_PREFIX}当前优惠为 {format_discount(discount)}"
        return ""

    @staticmethod
    def _incomplete_timeout_hours(values: dict[str, Any]) -> int:
        same_as_free = bool(
            values.get(
                "common_incomplete_timeout_same_as_free_time",
                values.get("brush_incomplete_timeout_same_as_free_time", True),
            )
        )
        if same_as_free:
            return max(
                0,
                int(
                    values.get(
                        "common_free_remaining_hours",
                        values.get("brush_seed_free_time_hours", 0),
                    )
                    or 0
                ),
            )
        return max(
            0,
            int(
                values.get(
                    "common_incomplete_timeout_hours",
                    values.get("brush_incomplete_timeout_hours", 0),
                )
                or 0
            ),
        )

    @staticmethod
    def _stall_dl_cooldown_hours(values: dict[str, Any]) -> int:
        return max(
            0,
            int(
                values.get(
                    "common_stall_dl_cooldown_hours",
                    values.get("brush_retention_stall_dl_cooldown_hours", 0),
                )
                or 0
            ),
        )

    @staticmethod
    def _log_retention_days(values: dict[str, Any]) -> int:
        return max(
            0,
            int(
                values.get(
                    "common_log_retention_days",
                    values.get("brush_log_retention_days", 30),
                )
                or 0
            ),
        )

    @classmethod
    def _retention_reason(
        cls,
        task: dict[str, Any],
        record: dict[str, Any],
        history: list[dict[str, Any]],
        values: dict[str, Any],
        now: float,
        site_policy: SitePolicy = MTEAM_SITE,
    ) -> str:
        progress = float(task.get("progress", 0) or 0)
        if progress < 1 and bool(
            values.get(
                "common_delete_unfinished_not_free",
                values.get("brush_delete_unfinished_not_free", True),
            )
        ):
            reason = cls._not_free_reason(record, now, site_policy)
            if reason:
                return reason
        timeout_hours = cls._incomplete_timeout_hours(values)
        if progress < 1 and timeout_hours > 0:
            age_seconds = cls._task_age_seconds(task, record, now)
            if age_seconds >= timeout_hours * 3600:
                return f"未完成时间 {age_seconds / 3600:.1f} 小时达到上限 {timeout_hours} 小时"

        stall_minutes = int(
            values.get(
                "common_stall_dl_timeout_minutes",
                values.get("brush_retention_stall_dl_minutes", 0),
            )
            or 0
        )
        stalled_seconds = cls._stalled_seconds(history)
        if stall_minutes > 0 and stalled_seconds >= stall_minutes * 60:
            return f"stallDL 已持续 {stalled_seconds / 60:.1f} 分钟，达到上限 {stall_minutes} 分钟"

        if progress < 1:
            return ""
        seeding_seconds = cls._seeding_seconds(task, now)
        min_seeding_hours = int(values.get("brush_retention_min_seeding_hours", 0) or 0)
        if seeding_seconds < min_seeding_hours * 3600:
            return ""

        ratio_limit = float(values.get("brush_retention_downloaders_to_seeders_ratio", 0) or 0)
        if ratio_limit > 0:
            # 用 tracker 报的 swarm 总数，不用 num_seeds/num_leechs：后者是本地客户端
            # 当前连上的对端数，做种时经常是 0，会把「掉线」误判成「没人要」而误删。
            counts = swarm_counts(task)
            if counts is not None:
                seeders, leechers = counts
                ratio = leechers / max(seeders, 1)
                if ratio < ratio_limit:
                    return (
                        f"Tracker 下载 {leechers} 人 / 做种 {seeders} 人，"
                        f"比值 {ratio:.2f}，低于 {ratio_limit:.2f}"
                    )

        # 设置项的单位是 MB，这里统一换算成字节再比较，避免再引入一层浮点单位。
        upload_limit = float(values.get("brush_retention_upload_mb_per_hour", 0) or 0) * 1024**2
        if upload_limit > 0:
            upload_rate = cls._upload_rate_bytes_per_hour(history, now)
            if upload_rate is not None and upload_rate < upload_limit:
                return (
                    f"最近一小时上传增量为 {format_bytes(upload_rate)}"
                    f"，低于 {format_bytes(upload_limit)}"
                )

        threshold = float(values.get("brush_score_min", 0) or 0)
        if threshold > 0:
            required_seconds = int(values.get("brush_score_min_minutes", 30) or 0) * 60
            low_seconds = cls._low_score_seconds(history, threshold)
            if low_seconds >= required_seconds:
                return f"{SCORE_REASON_PREFIX}持续 {low_seconds / 60:.1f} 分钟低于 {threshold:.1f}"
        return ""

    @staticmethod
    def _task_age_seconds(task: dict[str, Any], record: dict[str, Any], now: float) -> float:
        try:
            added_on = float(task.get("added_on", 0) or 0)
        except (TypeError, ValueError):
            added_on = 0
        if added_on <= 0:
            added_at = parse_datetime(record.get("added_at"))
            added_on = added_at.timestamp() if added_at else now
        return max(0, now - added_on)

    @staticmethod
    def _seeding_seconds(task: dict[str, Any], now: float) -> float:
        try:
            seeding_time = float(task.get("seeding_time", 0) or 0)
        except (TypeError, ValueError):
            seeding_time = 0
        if seeding_time > 0:
            return seeding_time
        try:
            completion_on = float(task.get("completion_on", 0) or 0)
        except (TypeError, ValueError):
            completion_on = 0
        return max(0, now - completion_on) if completion_on > 0 else 0

    @staticmethod
    def _stalled_seconds(history: list[dict[str, Any]]) -> float:
        if not history:
            return 0

        def is_stalled(snapshot: dict[str, Any]) -> bool:
            try:
                progress = float(snapshot.get("progress", 0) or 0)
                speed = int(snapshot.get("download_speed", 0) or 0)
            except (TypeError, ValueError):
                return False
            return (
                progress < 1
                and speed <= 0
                and str(snapshot.get("state", "")).lower() == "stalleddl"
            )

        latest = history[0]
        if not is_stalled(latest):
            return 0
        start = float(latest["observed_unix"])
        previous = latest
        for snapshot in history[1:]:
            current_time = float(snapshot["observed_unix"])
            if start - current_time > 180 or not is_stalled(snapshot):
                break
            latest_downloaded = latest.get("downloaded_bytes")
            previous_downloaded = snapshot.get("downloaded_bytes")
            if (
                latest_downloaded is not None
                and previous_downloaded is not None
                and int(latest_downloaded) != int(previous_downloaded)
            ):
                break
            start = current_time
            previous = snapshot
            latest = previous
        return max(0, float(history[0]["observed_unix"]) - start)

    @staticmethod
    def _low_score_seconds(history: list[dict[str, Any]], threshold: float) -> float:
        """最近一次采样往前，持续低于阈值的时长（秒）。

        和 `_stalled_seconds` 一样按 180 秒的采样间隔判断连续性。score 为 NULL 的快照
        （swarm 数据缺失）既不算低分，也会中断连续段。宁可要求一段没有缺口的低分记录，
        也不拿缺失的数据当淘汰依据。
        """
        if not history:
            return 0

        def is_low(snapshot: dict[str, Any]) -> bool:
            score = snapshot.get("score")
            if score is None:
                return False
            try:
                return float(score) < threshold
            except (TypeError, ValueError):
                return False

        latest = history[0]
        if not is_low(latest):
            return 0
        start = float(latest["observed_unix"])
        for snapshot in history[1:]:
            current_time = float(snapshot["observed_unix"])
            if start - current_time > 180 or not is_low(snapshot):
                break
            start = current_time
        return max(0, float(history[0]["observed_unix"]) - start)

    @staticmethod
    def _upload_rate_bytes_per_hour(history: list[dict[str, Any]], now: float) -> float | None:
        if not history:
            return None
        latest = history[0]
        current_uploaded = latest.get("uploaded_bytes")
        if current_uploaded is None:
            return None
        baseline = next(
            (
                snapshot
                for snapshot in history
                if float(snapshot["observed_unix"]) <= now - UPLOAD_RATE_WINDOW_SECONDS
            ),
            None,
        )
        if baseline is None or baseline.get("uploaded_bytes") is None:
            return None
        elapsed = float(latest["observed_unix"]) - float(baseline["observed_unix"])
        if elapsed <= 0:
            return None
        delta = int(current_uploaded) - int(baseline["uploaded_bytes"])
        if delta < 0:
            return None
        return delta / (elapsed / 3600)

    @staticmethod
    def _over_space_budget(
        brush_size: int,
        available: int,
        values: dict[str, Any],
        extra: int = 0,
        *, global_size: int | None = None,
    ) -> bool:
        """Check configured logical quotas and physical free space after all pending data.

        Site/global quotas count managed brush tasks. Physical availability is
        shared with every downloader task, even when the reserve setting is zero.
        """
        return bool(BrushPolicy._space_rejection_reason(
            brush_size, available, values, extra, global_size=global_size
        ))

    @staticmethod
    def _space_rejection_reason(
        brush_size: int, available: int, values: dict[str, Any], extra: int = 0,
        *, global_size: int | None = None,
    ) -> str:
        site_max_space = int(float(values.get("brush_max_space_gb", 0) or 0) * 1024**3)
        global_max_space = int(float(values.get("common_brush_max_space_gb", 0) or 0) * 1024**3)
        min_free = int(
            float(
                values.get("common_min_free_space_gb", values.get("brush_disk_space_limit_gb", 0))
                or 0
            )
            * 1024**3
        )
        reasons = []
        total_size = brush_size if global_size is None else global_size
        if global_max_space > 0 and total_size + extra > global_max_space:
            reasons.append(
                f"总刷流空间超出上限（添加后 {format_bytes(total_size + extra)}"
                f" > {format_bytes(global_max_space)}）"
            )
        if site_max_space > 0 and brush_size + extra > site_max_space:
            reasons.append(
                f"本站刷流空间超出上限（添加后 {format_bytes(brush_size + extra)}"
                f" > {format_bytes(site_max_space)}）"
            )
        if available - extra < max(0, min_free):
            reasons.append(
                f"磁盘可用空间不足（扣除所有未完成任务后 {format_bytes(available - extra)}"
                f" < {format_bytes(min_free)}）"
            )
        return "；".join(reasons)

    @staticmethod
    def _candidate_size_reason(size: int | None, minimum: int, maximum: int) -> str:
        if size is None:
            return "缺少种子大小信息"
        if size <= 0:
            return f"种子大小无效（{format_bytes(size)}）"
        if size < minimum:
            return f"种子大小低于最低限制（{format_bytes(size)} < {format_bytes(minimum)}）"
        if size > maximum:
            return f"种子大小超过最大限制（{format_bytes(size)} > {format_bytes(maximum)}）"
        return ""

    @staticmethod
    def _task_size_bytes(task: dict[str, Any]) -> int:
        try:
            return max(0, int(task.get("size") or 0))
        except (TypeError, ValueError):
            return 0

    @classmethod
    def _task_pending_bytes(cls, task: dict[str, Any]) -> int:
        remaining = task.get("amount_left")
        try:
            if remaining is not None and int(remaining) >= 0:
                return int(remaining)
        except (TypeError, ValueError, OverflowError):
            pass
        size = cls._task_size_bytes(task)
        try:
            progress = max(0.0, min(1.0, float(task.get("progress") or 0)))
        except (TypeError, ValueError, OverflowError):
            progress = 0.0
        return max(0, round(size * (1 - progress)))

    @classmethod
    def _task_used_bytes(cls, task: dict[str, Any]) -> int:
        size = cls._task_size_bytes(task)
        try:
            amount_left = max(0, int(task.get("amount_left") or 0))
        except (TypeError, ValueError):
            amount_left = 0
        return max(0, size - amount_left)

    @staticmethod
    def _discount_priority(discount: Any) -> int:
        normalized = str(discount or "").upper()
        if normalized in {"FREE_2X", "_2X_FREE"}:
            return 0
        if normalized == "FREE":
            return 1
        return 2
