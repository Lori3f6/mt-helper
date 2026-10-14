"""SQLite-backed M-Team brushing and its background scheduler."""

from __future__ import annotations

import time
from typing import Any

from ..brush_score import efficiency_reference, torrent_efficiency
from ..drivers import QBitClient
from ..errors import WebAppError
from ..settings_schema import is_qbit_configured
from ..storage.brush import TRACKER_UNREGISTERED_REASON
from .constants import EFFICIENCY_MIN_SAMPLE_TASKS, EVICT_REASON_PREFIX
from .deletion_report import deletion_snapshot
from .policy import BrushPolicy
from .runtime import BrushRuntime
from .rss import parse_datetime


class BrushRetention:
    def __init__(self, runtime: BrushRuntime):
        self.runtime = runtime
        self.state = runtime.state
        self.settings = runtime.settings

    def _check_retention(self, values: dict[str, Any]) -> dict[str, Any]:
        with self.runtime._http_cancellation_scope():
            return self._check_retention_inner(values)

    def _check_retention_inner(self, values: dict[str, Any]) -> dict[str, Any]:
        self.runtime._check_stopped()
        if not is_qbit_configured(values):
            raise WebAppError("请先设置 qBittorrent WebUI 地址")

        qbit = self.runtime._qbit_client(values)
        qbit.login()
        tasks = qbit.tasks()
        self.runtime._check_stopped()
        # 这里不调 reconcile。它只由刷流周期（和停用时的 _sync_only）调用：保种线程手上
        # 是一份可能更旧的任务列表，用它去对账会把刷流周期刚加进来的任务当成「已消失」
        # 删掉。追踪记录直接读数据库，对不上的记录留给下一轮刷流周期清理。
        by_hash = {str(task.get("hash", "")).lower(): task for task in tasks if task.get("hash")}
        tracked_rows = {
            str(row.get("qbit_hash", "")).lower(): row
            for row in self.state.rows()
            if row.get("qbit_hash")
        }
        tracked_hashes = set(tracked_rows)
        history_window = max(
            3600 + 180,
            int(
                values.get(
                    "common_stall_dl_timeout_minutes",
                    values.get("brush_retention_stall_dl_minutes", 0),
                )
                or 0
            )
            * 60
            + 180,
            int(values.get("brush_score_min_minutes", 30) or 0) * 60 + 180,
        )
        now = time.time()
        self.state.purge_logs(BrushPolicy._log_retention_days(values), now)
        self.state.purge_expired_cooldowns(
            now,
            BrushPolicy._stall_dl_cooldown_hours(values),
        )
        self.runtime._set_progress(10, f"读取已追踪任务（{len(tracked_hashes)} 个）", "retention")
        # 先量一遍每个任务的实测上传效率，参照值是这些效率的中位数，得先收集齐。
        histories: dict[str, list[dict[str, Any]]] = {}
        upload_rates: dict[str, float | None] = {}
        efficiencies: list[float | None] = []
        tracked_total = len(tracked_hashes)
        for index, torrent_hash in enumerate(tracked_hashes):
            self.runtime._check_stopped()
            self.runtime._set_progress(
                10 + 32 * index / max(1, tracked_total),
                f"统计上传效率（{index + 1}/{tracked_total}）",
                "retention",
            )
            task = by_hash.get(torrent_hash)
            if not task:
                continue
            history = self.state.metrics(torrent_hash, now - history_window)
            histories[torrent_hash] = history
            upload_rate = BrushPolicy._upload_rate_bytes_per_hour(history, now)
            upload_rates[torrent_hash] = upload_rate
            record = tracked_rows.get(torrent_hash) or {}
            efficiencies.append(
                torrent_efficiency(upload_rate, record.get("size_bytes") or task.get("size"))
            )

        reference = efficiency_reference(efficiencies, EFFICIENCY_MIN_SAMPLE_TASKS)

        scores: dict[str, float | None] = {}
        for index, torrent_hash in enumerate(tracked_hashes):
            self.runtime._check_stopped()
            self.runtime._set_progress(
                42 + 16 * index / max(1, tracked_total),
                f"记录任务指标（{index + 1}/{tracked_total}）",
                "retention",
            )
            task = by_hash.get(torrent_hash)
            if not task:
                continue
            record = tracked_rows.get(torrent_hash)
            score = BrushPolicy._task_score(task, record, upload_rates.get(torrent_hash), reference)
            scores[torrent_hash] = score
            self.state.record_metric(task, record, score)

        deleted = 0
        retention_total = len(tracked_rows)
        self.runtime._set_progress(60, f"检查保种条件（{retention_total} 个任务）", "retention")
        check_tracker_status = bool(values.get("brush_check_tracker_status", False))
        for index, (torrent_hash, record) in enumerate(tracked_rows.items()):
            self.runtime._check_stopped()
            self.runtime._set_progress(
                60 + 39 * index / max(1, retention_total),
                f"检查保种条件（{index + 1}/{retention_total}）",
                "retention",
            )
            task = by_hash.get(torrent_hash)
            if not task:
                continue
            history = histories.get(torrent_hash) or self.state.metrics(
                torrent_hash, now - history_window
            )
            reason = ""
            if check_tracker_status:
                trackers = qbit.torrent_trackers(str(task.get("hash", torrent_hash)))
                if any(
                    "not registered" in str(tracker.get("msg", "")).casefold()
                    for tracker in trackers
                ):
                    reason = "Tracker 报告 Not registered"
            if not reason:
                reason = BrushPolicy._retention_reason(
                    task, record, history, values, now, self.runtime.site_policy
                )
            if not reason:
                continue
            self.runtime._check_stopped()
            delete_files = reason != "Tracker 报告 Not registered"
            snapshot = deletion_snapshot(
                task,
                record,
                observed_unix=now,
                delete_files=delete_files,
                score=scores.get(torrent_hash),
                upload_bytes_per_hour=upload_rates.get(torrent_hash),
            )
            qbit.delete(
                str(task.get("hash", "")),
                delete_files=delete_files,
            )
            self.state.record_log_event(
                "deleted",
                source="保种检查",
                mteam_id=str(record.get("mteam_id", "")),
                qbit_hash=str(task.get("hash", "")),
                name=str(task.get("name", record.get("name", ""))),
                category=str(task.get("category", record.get("category", ""))),
                size_bytes=task.get("size", record.get("size_bytes", 0)),
                discount=str(record.get("discount", "")),
                reason=reason,
                message=(
                    "Tracker 报告 Not registered，已删除任务并保留文件"
                    if reason == "Tracker 报告 Not registered"
                    else "删除刷流任务"
                ),
                task_snapshot=snapshot,
            )
            # 自动删除后写冷却，避免下一轮 RSS 立即重新添加。
            if reason.startswith("stallDL "):
                self.state.record_deletion_cooldown(
                    str(record.get("mteam_id", "")),
                    BrushPolicy._stall_dl_cooldown_hours(values),
                    "stallDL",
                    now,
                )
            elif reason == TRACKER_UNREGISTERED_REASON and values.get(
                "brush_rss_cache_enabled", True
            ):
                self.state.cache_rejection(
                    str(record.get("mteam_id", "")),
                    TRACKER_UNREGISTERED_REASON,
                    int(values.get("brush_candidate_reject_cache_minutes", 480) or 0),
                    now,
                )
            self.state.remove_hash(str(task.get("hash", "")))
            deleted += 1

        # 独立保种线程也执行空间回收；否则刷流因空间不足停下来后无法自行恢复。
        tasks = qbit.tasks()
        brush_hashes = set(tracked_hashes)
        provider = self.runtime.global_hash_provider
        all_hashes = (
            {str(value).lower() for value in provider(tasks)} | brush_hashes
            if provider else brush_hashes
        )
        brush_size = sum(
            BrushPolicy._task_size_bytes(task) for task in tasks
            if str(task.get("hash", "")).lower() in brush_hashes
        )
        global_size = sum(
            BrushPolicy._task_size_bytes(task) for task in tasks
            if str(task.get("hash", "")).lower() in all_hashes
        )
        available = qbit.free_space() - sum(BrushPolicy._task_pending_bytes(task) for task in tasks)
        if BrushPolicy._over_space_budget(brush_size, available, values, global_size=global_size):
            evicted, _ = self._evict_for_space(
                qbit, tasks, brush_hashes, tracked_rows, brush_size, available, values,
                global_size=global_size,
            )
            deleted += evicted
        return {"deleted": deleted, "message": f"保种检查完成，删除 {deleted} 个刷流任务"}

    def _evict_for_space(
        self,
        qbit: QBitClient,
        tasks: list[dict[str, Any]],
        brush_hashes: set[str],
        tracked_rows: dict[str, dict[str, Any]],
        brush_size: int,
        available: int,
        values: dict[str, Any],
        *,
        global_size: int | None = None,
    ) -> tuple[int, int]:
        """空间不足时逐个删除最早加入的已完成刷流任务，每次重新读取 qBittorrent。"""
        # 刷流和保种线程都可能触发清理。串行化并在锁内重读，避免用旧快照
        # 重复删除同一任务或在空间已恢复后继续删除。
        with self.runtime._reconcile_lock:
            tasks = qbit.tasks()
            tracked_rows = {
                str(row.get("qbit_hash", "")).lower(): row
                for row in self.state.rows() if row.get("qbit_hash")
            }
            brush_hashes = set(tracked_rows)
            brush_size = sum(
                BrushPolicy._task_size_bytes(task) for task in tasks
                if str(task.get("hash", "")).lower() in brush_hashes
            )
            provider = self.runtime.global_hash_provider
            all_hashes = (
                {str(value).lower() for value in provider(tasks)} | brush_hashes
                if provider else brush_hashes
            )
            global_size = sum(
                BrushPolicy._task_size_bytes(task) for task in tasks
                if str(task.get("hash", "")).lower() in all_hashes
            )
            available = qbit.free_space() - sum(
                BrushPolicy._task_pending_bytes(task) for task in tasks
            )
            return self._evict_for_space_inner(
                qbit, tasks, brush_hashes, tracked_rows, brush_size, available, values,
                global_size=global_size,
            )

    def _evict_for_space_inner(
        self,
        qbit: QBitClient,
        tasks: list[dict[str, Any]],
        brush_hashes: set[str],
        tracked_rows: dict[str, dict[str, Any]],
        brush_size: int,
        available: int,
        values: dict[str, Any],
        *,
        global_size: int | None = None,
    ) -> tuple[int, int]:
        now = time.time()
        candidates: list[dict[str, Any]] = []
        for task in tasks:
            torrent_hash = str(task.get("hash", "")).lower()
            if torrent_hash not in brush_hashes or torrent_hash not in tracked_rows:
                continue
            if float(task.get("progress", 0) or 0) < 1:
                continue
            candidates.append(task)

        def added_at(task: dict[str, Any]) -> float:
            torrent_hash = str(task.get("hash", "")).lower()
            try:
                timestamp = float(task.get("added_on") or 0)
            except (TypeError, ValueError, OverflowError):
                timestamp = 0
            if timestamp > 0:
                return timestamp
            recorded = parse_datetime(tracked_rows[torrent_hash].get("added_at"))
            return recorded.timestamp() if recorded else float("inf")

        candidates.sort(key=added_at)

        deleted = 0
        freed = 0
        for task in candidates:
            self.runtime._check_stopped()
            if not BrushPolicy._over_space_budget(
                brush_size - freed, available, values,
                global_size=None if global_size is None else global_size - freed,
            ):
                break
            torrent_hash = str(task.get("hash", ""))
            record = tracked_rows.get(torrent_hash.lower(), {})
            size = BrushPolicy._task_size_bytes(task)
            reason = f"{EVICT_REASON_PREFIX}(空间不足，优先清理最早加入的任务)"
            snapshot = deletion_snapshot(
                task, record, observed_unix=now, delete_files=True,
            )
            qbit.delete(torrent_hash, delete_files=True)
            # 删除和文件释放可能异步完成。每次都重新读取实际剩余空间；
            # 至多等待 10 秒，再用最新值决定是否继续清理。
            previous_available = available
            minimum_free = int(float(values.get("common_min_free_space_gb", 0) or 0) * 1024**3)
            needs_disk_recovery = available < minimum_free
            removed = False
            for _ in range(20):
                self.runtime._check_stopped()
                remaining_tasks = qbit.tasks()
                removed = not any(
                    str(item.get("hash", "")).lower() == torrent_hash.lower()
                    for item in remaining_tasks
                )
                available = qbit.free_space() - sum(
                    BrushPolicy._task_pending_bytes(item) for item in remaining_tasks
                )
                if removed and (not needs_disk_recovery or available > previous_available):
                    break
                time.sleep(0.5)
            if not removed:
                break
            self.state.record_log_event(
                "deleted",
                source="磁盘超限",
                mteam_id=str(record.get("mteam_id", "")),
                qbit_hash=torrent_hash,
                name=str(task.get("name", record.get("name", ""))),
                category=str(task.get("category", record.get("category", ""))),
                size_bytes=size,
                discount=str(record.get("discount", "")),
                reason=reason,
                message="空间不足，已删除最早加入的已完成刷流任务",
                task_snapshot=snapshot,
            )
            # 和另外两种自动删除一样写冷却，否则下一轮 RSS 又会把它加回来。
            self.state.record_deletion_cooldown(
                str(record.get("mteam_id", "")),
                BrushPolicy._stall_dl_cooldown_hours(values),
                "evict",
                now,
            )
            self.state.remove_hash(torrent_hash)
            freed += size
            deleted += 1
        return deleted, freed

    def _sync_only(self) -> None:
        with self.runtime._http_cancellation_scope():
            self._sync_only_inner()

    def _sync_only_inner(self) -> None:
        values = self.settings.load()
        if not self.state.count() or not is_qbit_configured(values):
            return
        try:
            qbit = self.runtime._qbit_client(values)
            qbit.login()
            cancellation = self.runtime._current_http_cancellation()
            if cancellation:
                cancellation.raise_if_cancelled()
            with self.runtime._reconcile_lock:
                self.state.reconcile(qbit.tasks())
        except Exception:
            # The next task refresh or brush cycle will retry.  A transient
            # qBittorrent failure must not stop the web service.
            return
