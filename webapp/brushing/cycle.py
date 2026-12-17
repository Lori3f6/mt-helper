"""Shared brush cycle over normalized site candidates."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..cancellation import BrushStopped
from ..diagnostics import exception_diagnostics, fact_diagnostics, redact_diagnostics
from ..drivers import find_added_task
from ..drivers.http_audit import request_scope
from ..drivers.base import TorrentCandidate
from ..drivers.torrent_metadata import torrent_info_hashes, torrent_size_bytes
from ..errors import ApiError, TorrentAlreadyExists, WebAppError
from ..formatting import format_bytes, format_discount, make_torrent_name
from ..settings_schema import is_qbit_configured
from ..torrent_directory import TorrentDirectory
from .constants import DETAIL_RETRY_COUNT, ID_IN_NAME, SHANGHAI_TIMEZONE
from .policy import BrushPolicy
from .eta import CandidateETA
from .existing import sync_existing_task
from .report import BrushCycleReport
from .retention import BrushRetention
from .runtime import BrushRuntime
from .rss import parse_datetime
from .task_details import task_brief

LOGGER = logging.getLogger(__name__)


class BrushCycle:
    def __init__(self, runtime: BrushRuntime, retention: BrushRetention):
        self.runtime = runtime
        self.state = runtime.state
        self.settings = runtime.settings
        self.retention = retention

    def _log_diagnostic(self, diagnostic, torrent_id=""):
        log = LOGGER.warning if diagnostic['error_type'] == 'UnknownPromotion' else LOGGER.error
        log(
            "site=%s adapter=%s torrent_id=%s trace_id=%s %s: %s\nevidence=%s\n%s",
            self.runtime.site_policy.site_id, self.runtime.site_policy.adapter_type,
            torrent_id, diagnostic['trace_id'], diagnostic['error_type'], diagnostic['message'],
            redact_diagnostics(json.dumps(diagnostic.get('evidence', {}), ensure_ascii=False)),
            diagnostic['traceback'],
        )

    def _record_unknown_promotion(self, candidate):
        diagnostic = candidate.raw.get('promotion_diagnostics') or fact_diagnostics(
            '缺少免费信息，无法确认种子免费', 'UnknownPromotion', {
                'adapter': self.runtime.site_policy.adapter_type, 'torrent_id': candidate.torrent_id,
                'discount': candidate.discount, 'download_multiplier': candidate.download_multiplier,
                'cause': 'adapter_did_not_supply_promotion', 'session_verified': None,
            },
        )
        self._log_diagnostic(diagnostic, candidate.torrent_id)
        self.state.record_message(
            source=f'{self.runtime.site_policy.label} 刷流', event_type='candidate_promotion_unknown',
            severity='warning', title=f'种子免费状态无法确认（ID {candidate.torrent_id}）',
            message=diagnostic['message'],
            details=redact_diagnostics(json.dumps(diagnostic['evidence'], ensure_ascii=False, indent=2)),
            trace_id=diagnostic['trace_id'], error_type=diagnostic['error_type'],
            traceback_text=diagnostic['traceback'],
            payload={'torrent_id': candidate.torrent_id, 'diagnostic': diagnostic},
        )
        return diagnostic

    def _execute_cycle(self) -> dict[str, Any]:
        with self.runtime._http_cancellation_scope():
            return self._execute_cycle_inner()

    @request_scope("brush.cycle")
    def _execute_cycle_inner(self) -> dict[str, Any]:
        values = self.settings.load()
        self.state.purge_logs(BrushPolicy._log_retention_days(values))
        run_id = self.state.start_brush_run()
        report = BrushCycleReport(self.runtime, run_id)
        try:
            result = self._execute_cycle_body(run_id, report)
        except BrushStopped:
            self.state.finish_brush_run(
                run_id,
                status="stopped",
                message="刷流已停止",
                added_count=report.added_count,
                report=report.finish("stopped", "刷流已停止"),
            )
            raise
        except Exception as exc:
            diagnostic = exception_diagnostics(exc)
            self._log_diagnostic(diagnostic)
            message_id = self.state.finish_brush_run(
                run_id,
                status="error",
                message=diagnostic["message"],
                trace_id=diagnostic["trace_id"],
                error_type=diagnostic["error_type"],
                traceback_text=diagnostic["traceback"],
                added_count=report.added_count,
                report=report.finish("error", diagnostic["message"]),
            )
            if message_id:
                setattr(exc, "message_id", message_id)
            raise
        self.state.finish_brush_run(
            run_id,
            status="success",
            message=str(result.get("message", "")),
            added_count=int(result.get("added", 0) or 0),
            deleted_count=int(result.get("deleted", 0) or 0),
            report=report.finish("success", str(result.get("message", ""))),
        )
        return result

    def _execute_cycle_body(self, run_id: int, report: BrushCycleReport) -> dict[str, Any]:
        self.runtime._check_stopped()
        self.runtime._set_progress(3, "校验刷流配置")
        values = self.settings.load()
        missing = self.runtime.site_policy.missing_brush_configuration(values)
        if not is_qbit_configured(values):
            missing.insert(0, "qBittorrent WebUI 地址")
        if missing:
            raise WebAppError("请先设置：" + "、".join(missing))
        min_size = float(values.get("brush_min_torrent_size_gb", 0.1))
        max_size = float(values.get("brush_max_torrent_size_gb", 150))
        if min_size > max_size:
            raise WebAppError("刷流最小种子大小不能大于最大种子大小")
        delay_min = float(
            values.get("common_api_delay_min_seconds", values.get("brush_api_request_delay_min", 3))
            or 0
        )
        delay_max = float(
            values.get("common_api_delay_max_seconds", values.get("brush_api_request_delay_max", 5))
            or delay_min
        )
        if delay_min > delay_max:
            raise WebAppError("API 最小请求间隔不能大于最大请求间隔")

        self.runtime._set_progress(8, "连接 qBittorrent 并读取任务")
        qbit = self.runtime._qbit_client(values)
        try:
            qbit.test_connection()
            tasks = qbit.tasks()
            tasks_observed_unix = datetime.now(timezone.utc).timestamp()
        except Exception as exc:
            raise self.runtime._qbit_connection_failure(
                exc, "刷流周期启动时的 qBittorrent 连接检查"
            ) from exc
        self.runtime._clear_qbit_connection_error()
        self.runtime._check_stopped()
        owned_rows = self.state.rows()
        owned_hashes = {str(row.get("qbit_hash") or "").lower()
                        for row in owned_rows if row.get("qbit_hash")}
        owned_names = {str(row.get("name") or "") for row in owned_rows if row.get("name")}
        site_tasks = [
            task for task in tasks
            if self.runtime.site_policy.matches_task(task, values)
            or str(task.get("hash") or "").lower() in owned_hashes
            or str(task.get("name") or "") in owned_names
        ]
        with self.runtime._reconcile_lock:
            brush_hashes = self.state.reconcile(site_tasks)
        self.runtime._set_progress(16, "同步刷流任务记录")
        tracked_rows = {
            str(row.get("qbit_hash", "")).lower(): row
            for row in self.state.rows()
            if row.get("qbit_hash") and not row.get("protected")
        }
        cooldown_hours = 24
        self.state.purge_expired_cooldowns(cooldown_hours=cooldown_hours)
        self.state.purge_expired_rejections()
        unfinished = sum(
            1
            for task in tasks
            if str(task.get("hash", "")).lower() in brush_hashes
            and float(task.get("progress", 0) or 0) < 1
        )
        self.runtime._set_progress(21, "核算刷流空间")
        current_free = qbit.free_space()
        self.runtime._check_stopped()
        # Physical free space is a hard limit shared with every downloader task.
        brush_hashes_lower = {value.lower() for value in brush_hashes}
        provider = self.runtime.global_hash_provider
        all_brush_hashes = (
            {str(value).lower() for value in provider(tasks)} | brush_hashes_lower
            if provider else brush_hashes_lower
        )
        pending_bytes = sum(BrushPolicy._task_pending_bytes(task) for task in tasks)
        available = current_free - pending_bytes
        brush_size = sum(
            BrushPolicy._task_size_bytes(task)
            for task in tasks
            if str(task.get("hash", "")).lower() in brush_hashes_lower
        )
        global_size = sum(
            BrushPolicy._task_size_bytes(task)
            for task in tasks if str(task.get("hash", "")).lower() in all_brush_hashes
        )
        evicted = 0
        if (self.runtime.site_policy.supports_retention
                and BrushPolicy._needs_space_recovery(available, values)):
            # 按加入时间逐个回收已完成任务，每删一个就重新核实可用空间。
            evicted, _ = self.retention.reclaim_space(qbit, values)
            # Deletion can be asynchronous; only the downloader confirms reclaimed bytes.
            tasks = qbit.tasks()
            current_free = qbit.free_space()
            pending_bytes = sum(BrushPolicy._task_pending_bytes(task) for task in tasks)
            available = current_free - pending_bytes
            brush_size = sum(
                BrushPolicy._task_size_bytes(task) for task in tasks
                if str(task.get("hash", "")).lower() in brush_hashes_lower
            )
            global_size = sum(
                BrushPolicy._task_size_bytes(task) for task in tasks
                if str(task.get("hash", "")).lower() in all_brush_hashes
            )
        if BrushPolicy._space_rejection_reason(0, available, values, global_size=0):
            suffix = f"；已按加入时间清理 {evicted} 个任务" if evicted else ""
            if self.retention.last_recovery_message:
                suffix += f"；{self.retention.last_recovery_message}"
            return {
                "added": 0,
                "message": (
                    f"刷流任务占用 {format_bytes(brush_size)}，扣掉未完成部分的"
                    f" {format_bytes(pending_bytes)} 后剩余空间为 {format_bytes(available)}，"
                    f"已达到设定的空间上限{suffix}"
                ),
            }

        unfinished_limit = int(values.get("brush_max_unfinished_downloads", 500))
        if unfinished_limit > 0 and unfinished > unfinished_limit:
            return {"added": 0, "message": f"未完成任务数 {unfinished} 超过限制 {unfinished_limit}"}
        total_limit = max(1, int(values.get("common_max_total_tasks", 500) or 500))
        if len(tasks) >= total_limit:
            return {"added": 0, "message": f"qBittorrent 任务数已达到 {total_limit}"}

        if evicted:
            tasks = qbit.tasks()
            tasks_observed_unix = datetime.now(timezone.utc).timestamp()
        tasks_by_hash = {str(task.get("hash", "")).lower(): task for task in tasks}
        queued_tasks = {
            torrent_id: task
            for task in site_tasks
            for torrent_id in ID_IN_NAME.findall(str(task.get("name", "")))
        }
        tracked_by_id = {str(row["mteam_id"]): row for row in tracked_rows.values()}
        for torrent_hash, row in tracked_rows.items():
            if torrent_hash in tasks_by_hash:
                queued_tasks[str(row["mteam_id"])] = tasks_by_hash[torrent_hash]
        queued_torrent_ids = set(queued_tasks)
        existing_task_details = {
            torrent_id: task_brief(
                task, tracked_by_id.get(torrent_id, {}), observed_unix=tasks_observed_unix
            )
            for torrent_id, task in queued_tasks.items()
        }

        self.runtime._set_progress(28, f"读取 {self.runtime.site_policy.label} 候选")
        site = self.runtime._site_client(values)
        cache_day = None

        def prepare_candidate_cache() -> datetime:
            nonlocal cache_day
            current = datetime.now(timezone.utc)
            day = current.astimezone(SHANGHAI_TIMEZONE).date()
            if day != cache_day:
                self.state.prepare_rss_cache(
                    reset_daily=bool(values.get("brush_rss_cache_reset_daily", True)),
                    now_unix=current.timestamp(),
                )
                cache_day = day
            return current

        prepare_candidate_cache()
        items = site.list_candidates()
        report.begin(items)
        self.runtime._check_stopped()
        if not items:
            return {"added": 0, "message": "站点中没有可处理的种子"}

        self.runtime._set_progress(33, f"筛选站点候选（0/{len(items)}）")
        min_size_bytes = int(min_size * 1024**3)
        max_size_bytes = int(max_size * 1024**3)
        publish_before = int(values.get("brush_seed_publish_before_hours", 24)) * 3600
        rejection_cache_minutes = int(values.get("brush_candidate_reject_cache_minutes", 480) or 0)
        rejection_cache_enabled = bool(values.get("brush_rss_cache_enabled", True))
        cache_condition_settings = {
            "free_status": "brush_rss_cache_free_status_enabled",
            "download_ratio": "brush_rss_cache_download_ratio_enabled",
            "free_time": "brush_rss_cache_free_time_enabled",
            "size": "brush_rss_cache_size_enabled",
            "publish_time": "brush_rss_cache_publish_time_enabled",
        }
        cache_conditions = {
            key: bool(values.get(setting, key in {"free_status", "free_time", "size"}))
            for key, setting in cache_condition_settings.items()
        }
        category = str(values.get("brush_category", "刷流")).strip() or "刷流"
        base_tags = [t.strip() for t in str(values.get("brush_tags", "刷流")).split(",") if t.strip()]
        site_id = str(getattr(self.runtime.site_policy, "site_id", "") or "").strip()
        if site_id:
            source_tag = f"site:{site_id}"
            if source_tag not in base_tags:
                base_tags.append(source_tag)
        tags = ",".join(base_tags)
        save_path = str(
            values.get("common_save_path", values.get("brush_save_path", "/downloads"))
        ).strip()
        torrent_dir = str(values.get("common_torrent_dir", values.get("brush_torrent_dir", "")))
        added = 0
        imported = 0
        accepted_candidates: dict[str, tuple[int, set[str]]] = {}
        failed_seeds: list[dict[str, str]] = []
        average_wait_seconds = max(0.0, (delay_min + delay_max) / 2)
        completed_indices: set[int] = set()
        # Preclassify the batch. Cached/existing/cooldown/local rejects do not
        # incur a detail request and must never contribute network time.
        tracked_ids = {str(row["mteam_id"]) for row in self.state.rows()}
        costs = {}
        estimated_now = prepare_candidate_cache()
        for index, item in enumerate(items):
            identifier = str(item["id"])
            size = int(item.get("size", -1) or -1)
            published = parse_datetime(item.get("publish_time"))
            local_skip = (
                identifier in queued_torrent_ids or identifier in tracked_ids
                or self.state.is_in_cooldown(identifier, cooldown_hours=cooldown_hours)
                or (rejection_cache_enabled and self.state.cached_rejection(identifier))
                or (publish_before > 0 and published and (estimated_now - published).total_seconds() > publish_before)
                or (size > 0 and not min_size_bytes <= size <= max_size_bytes)
                or (unfinished_limit > 0 and unfinished >= unfinished_limit)
                or BrushPolicy._space_rejection_reason(
                    0, available, values, max(size, 0), global_size=0, check_physical=False
                )
            )
            costs[index] = None if local_skip else "detail"
        site_delay = float(values.get("nexusphp_request_delay_seconds", 0) or 0) if self.runtime.site_policy.adapter_type in {"nexusphp", "kamept"} else 0
        eta = CandidateETA(costs, max(average_wait_seconds, site_delay) + 2.0)

        def cache_candidate_rejection(
            torrent_id: str, reasons: list[tuple[str, str]]
        ) -> None:
            selected = [
                reason
                for condition, reason in reasons
                if rejection_cache_enabled and cache_conditions.get(condition, False)
            ]
            if selected:
                self.state.cache_rejection(
                    torrent_id, "、".join(selected), rejection_cache_minutes
                )
            else:
                self.state.cache_rejection(torrent_id, "", 0)

        def set_candidate_progress(
            item_index: int,
            name: str,
            judgment: str,
            *,
            retry_count: int | None = None,
            result: str | None = None,
            reason: str | None = None,
            cached: bool = False,
            qualified: bool | None = None,
            existing_task: dict[str, Any] | None = None,
        ) -> None:
            if result is None:
                result = (
                    "qualified"
                    if judgment.startswith("符合")
                    else "not_qualified"
                    if judgment.startswith("不符合")
                    else "checking"
                )
            if reason is None:
                reason = judgment.split("：", 1)[1] if "：" in judgment else judgment
            if qualified is None:
                if result in {"qualified", "adding", "added"}:
                    qualified = True
                elif result == "not_qualified":
                    qualified = False
            processing = result in {"checking", "qualified", "adding"}
            if processing:
                completed_indices.discard(item_index)
            else:
                completed_indices.add(item_index)
            completed = len(completed_indices)
            if not processing:
                eta.complete(item_index)
            candidate = {
                "torrent_id": str(items[item_index].get("id", "")),
                "name": name,
                "position": item_index + 1,
                "total": len(items),
                "result": result,
                "reason": reason,
                "cached": cached,
                "qualified": qualified,
                "retry_count": (
                    report.items[item_index]["retry_count"]
                    if retry_count is None
                    else max(0, int(retry_count))
                ),
                "retry_total": DETAIL_RETRY_COUNT,
            }
            if existing_task is not None:
                candidate["existing_task"] = existing_task
            report.update(item_index, **candidate)
            updates: dict[str, Any] = {
                "progress_percent": max(
                    0, min(98, round(33 + 65 * completed / max(1, len(items))))
                ),
                "progress_label": (
                    f"筛选站点候选（已处理 {completed}/{len(items)}）：{name} · {judgment}"
                ),
                "progress_activity": "cycle",
                "cycle_eta_seconds": eta.remaining(),
                "current_candidate": candidate,
            }
            if result != "checking":
                updates["previous_candidate"] = candidate
            self.runtime._set_status(**updates)

        def unseen_cycle_reservations(latest_tasks):
            visible_names = {str(task.get("name", "")) for task in latest_tasks}
            visible_hashes = {str(task.get(key) or "").lower() for task in latest_tasks
                              for key in ("hash", "infohash_v1", "infohash_v2")}
            return sum(size for task_name, (size, hashes) in accepted_candidates.items()
                       if task_name not in visible_names and not hashes.intersection(visible_hashes))

        def prepare_candidate_space(item_index, name, size, hashes):
            nonlocal available, current_free, pending_bytes, brush_size, global_size, evicted, tasks
            self.runtime._check_stopped()
            recovery_message = ""
            budget = self.retention.space_snapshot(qbit, values, reserved_bytes=unseen_cycle_reservations)
            for task in budget["tasks"]:
                if hashes.intersection(str(task.get(key) or "").lower()
                                       for key in ("hash", "infohash_v1", "infohash_v2")):
                    raise TorrentAlreadyExists(task)
            if (BrushPolicy._needs_space_recovery(
                budget["available_bytes"] - size, values, for_download=True,
            ) or self.retention.quota_reason(budget, values, size)):
                set_candidate_progress(item_index, name, "符合：正在回收最早添加的已完成任务", result="adding")
                removed, _ = self.retention.reclaim_space(
                    qbit, values, required_bytes=size, reserved_bytes=unseen_cycle_reservations,
                    candidate_hashes=hashes,
                )
                evicted += removed
                recovery_message = self.retention.last_recovery_message
                budget = self.retention.space_snapshot(qbit, values, reserved_bytes=unseen_cycle_reservations)
            current_free = budget["free_bytes"]
            pending_bytes = budget["pending_bytes"]
            available = budget["available_bytes"]
            latest_tasks = budget["tasks"]
            latest_hashes = {str(task.get("hash", "")).lower() for task in latest_tasks}
            tasks = [task for task in tasks if str(task.get("hash", "")).lower() in latest_hashes]
            self.state.refresh_protection(latest_tasks)
            own_hashes = {str(row.get("qbit_hash", "")).lower() for row in self.state.rows()
                          if row.get("qbit_hash") and not row.get("protected")}
            provider = self.runtime.global_hash_provider
            global_hashes = set(provider(latest_tasks)) if provider else own_hashes
            local_pending = unseen_cycle_reservations(latest_tasks)
            brush_size = sum(BrushPolicy._task_size_bytes(task) for task in latest_tasks
                             if str(task.get("hash", "")).lower() in own_hashes) + local_pending
            global_size = sum(BrushPolicy._task_size_bytes(task) for task in latest_tasks
                              if str(task.get("hash", "")).lower() in global_hashes) + local_pending
            reason = BrushPolicy._space_rejection_reason(
                brush_size, available, values, size, global_size=global_size, space_snapshot=budget,
            )
            reason = reason or self.retention.quota_reason(budget, values, size)
            report.update(item_index, space_budget={
                key: value for key, value in budget.items() if key != "tasks"
            } | {"candidate_bytes": size, "after_add_bytes": available - size,
                 "minimum_bytes": int(float(values.get("common_min_free_space_gb", 0) or 0) * 1024**3),
                 "observed_at": datetime.now(timezone.utc).isoformat()})
            if reason and recovery_message:
                reason += "；" + recovery_message
            return reason

        def import_existing(torrent_id: str, task: dict[str, Any], candidate=None) -> bool:
            nonlocal imported, brush_size, global_size, available, unfinished
            admission = self.runtime.download_admission
            with self.runtime._reconcile_lock:
                synced = (admission.sync_existing_brush_task(self.state, task, torrent_id, candidate=candidate)
                          if admission is not None else
                          sync_existing_task(self.state, task, torrent_id, candidate=candidate))
            if not synced:
                return False
            imported += 1
            torrent_hash = str(task['hash']).lower()
            task_size = BrushPolicy._task_size_bytes(task)
            if torrent_hash not in tasks_by_hash:
                # This task arrived after the initial snapshot; account for its
                # pending bytes once, without treating it as a new submission.
                tasks.append(task)
                tasks_by_hash[torrent_hash] = task
                available -= BrushPolicy._task_pending_bytes(task)
            if torrent_hash not in brush_hashes_lower:
                brush_size += task_size
                brush_hashes_lower.add(torrent_hash)
                if float(task.get('progress', 0) or 0) < 1:
                    unfinished += 1
            if torrent_hash not in all_brush_hashes:
                global_size += task_size
                all_brush_hashes.add(torrent_hash)
            queued_tasks[torrent_id] = task
            existing_task_details[torrent_id] = task_brief(
                task, {}, observed_unix=datetime.now(timezone.utc).timestamp(),
            )
            self.state.record_log_event(
                'synced_existing', run_id=run_id, source='刷流', mteam_id=torrent_id,
                qbit_hash=torrent_hash, name=str(task.get('name') or ''),
                category=str(task.get('category') or ''), size_bytes=task_size,
                discount=candidate.discount if candidate else '',
                message='qBittorrent 已有任务，已同步到刷流记录',
            )
            return True

        def mark_existing(item_index: int, torrent_id: str, name: str) -> None:
            task = queued_tasks.get(torrent_id)
            synced = import_existing(torrent_id, task) if task is not None else False
            set_candidate_progress(
                item_index,
                name,
                "已存在：已同步到刷流任务" if synced else "已存在：已经在 qBittorrent 任务列表",
                result="existing",
                existing_task=existing_task_details.get(torrent_id)
                or task_brief(
                    {}, tracked_by_id.get(torrent_id, {}), observed_unix=tasks_observed_unix
                ),
            )

        self.runtime._set_status(cycle_eta_seconds=eta.remaining())
        # Classify the entire batch before checking any rejection cache or detail.
        # Keep original positions in the report and discovery order among new candidates.
        report.phase("正在过滤 qBittorrent 已有任务")
        tracked_torrent_ids = {str(row["mteam_id"]) for row in self.state.rows()}
        pending_items: list[tuple[int, dict[str, Any]]] = []
        for item_index, item in enumerate(items):
            self.runtime._check_stopped()
            torrent_id = str(item["id"])
            if torrent_id in queued_torrent_ids or torrent_id in tracked_torrent_ids:
                discovered_name = str(item.get("title") or f"种子 {torrent_id}").strip()
                mark_existing(item_index, torrent_id, discovered_name)
            else:
                pending_items.append((item_index, item))
        report.phase(f"已过滤 {len(completed_indices)} 项已有任务，筛选其余站点候选")

        for item_index, item in pending_items:
            self.runtime._check_stopped()
            now = prepare_candidate_cache()
            torrent_id = str(item["id"])
            discovered_name = str(item.get("title") or f"种子 {torrent_id}").strip()
            # Earlier candidates or concurrent work may have added this ID since
            # the initial pass. Never request details or add the same task again.
            if torrent_id in queued_torrent_ids or self.state.has_id(torrent_id):
                mark_existing(item_index, torrent_id, discovered_name)
                continue
            set_candidate_progress(item_index, discovered_name, "判断中")
            if self.state.is_in_cooldown(torrent_id, cooldown_hours=cooldown_hours):
                set_candidate_progress(
                    item_index, discovered_name, f"不符合：仍在冷却期（删除后 {cooldown_hours:g} 小时）"
                )
                continue
            cached_reason = (
                self.state.cached_rejection(torrent_id) if rejection_cache_enabled else None
            )
            if cached_reason:
                set_candidate_progress(
                    item_index, discovered_name, f"不符合：{cached_reason}", cached=True
                )
                continue
            if len(tasks) + added >= total_limit:
                set_candidate_progress(
                    item_index,
                    discovered_name,
                    f"已跳过：qBittorrent 任务数已达到 {total_limit}",
                    result="skipped",
                )
                continue
            if unfinished_limit > 0 and unfinished + added >= unfinished_limit:
                set_candidate_progress(
                    item_index,
                    discovered_name,
                    f"已跳过：未完成任务数已达到 {unfinished_limit}",
                    result="skipped",
                )
                continue
            published = parse_datetime(item.get("publish_time"))
            if publish_before > 0 and published and (now - published).total_seconds() > publish_before:
                age_hours = (now - published).total_seconds() / 3600
                reason = (
                    f"发布时间超出限制（已发布 {age_hours:.2f} 小时"
                    f" > {publish_before / 3600:g} 小时）"
                )
                cache_candidate_rejection(torrent_id, [("publish_time", reason)])
                set_candidate_progress(item_index, discovered_name, f"不符合：{reason}")
                continue
            discovered_size = int(item.get("size", -1) or -1)
            if discovered_size > 0 and not min_size_bytes <= discovered_size <= max_size_bytes:
                reason = BrushPolicy._candidate_size_reason(
                    discovered_size, min_size_bytes, max_size_bytes
                )
                cache_candidate_rejection(torrent_id, [("size", reason)])
                set_candidate_progress(item_index, discovered_name, f"不符合：{reason}")
                continue
            space_reason = BrushPolicy._space_rejection_reason(
                0, available, values, max(discovered_size, 0), global_size=0, check_physical=False
            )
            if space_reason:
                set_candidate_progress(item_index, discovered_name, f"不符合：{space_reason}")
                continue

            details = None
            last_detail_error: Exception | None = None
            attempts = DETAIL_RETRY_COUNT + 1
            for attempt in range(attempts):
                self.runtime._check_stopped()
                retry_count = attempt
                request_label = (
                    "获取详情" if attempt == 0 else f"重试 {attempt}/{DETAIL_RETRY_COUNT}"
                )
                eta.begin(item_index, "detail")
                set_candidate_progress(item_index, discovered_name, request_label, retry_count=retry_count)
                self.runtime._delay(delay_min, delay_max)
                prepare_candidate_cache()
                try:
                    received = site.get_torrent(torrent_id)
                    if not isinstance(received, TorrentCandidate) or received.torrent_id != torrent_id:
                        raise ApiError("站点适配器没有返回对应的标准种子信息")
                    details = received
                    break
                except BrushStopped:
                    raise
                except Exception as exc:
                    last_detail_error = exc
                finally:
                    eta.finish_request()
            if details is None:
                diagnostic = exception_diagnostics(
                    last_detail_error or RuntimeError("获取种子详情失败")
                )
                self._log_diagnostic(diagnostic, torrent_id)
                failed_seeds.append(
                    {
                        "id": torrent_id,
                        "name": discovered_name,
                        "error": diagnostic["message"],
                        "error_type": diagnostic["error_type"],
                        "trace_id": diagnostic["trace_id"],
                        "traceback": diagnostic["traceback"],
                    }
                )
                set_candidate_progress(
                    item_index,
                    discovered_name,
                    "获取失败：已跳过",
                    retry_count=DETAIL_RETRY_COUNT,
                    result="failed",
                    reason=diagnostic["message"],
                )
                continue

            self.runtime._check_stopped()
            now = prepare_candidate_cache()
            candidate = details
            if not parse_datetime(candidate.published_at) and published is not None:
                candidate = replace(candidate, published_at=published.isoformat())
            decision = self.runtime.site_policy.evaluate_candidate(candidate, values, now)
            name, size, discount = candidate.name, candidate.size_bytes, candidate.discount
            free_end = decision.discount_end

            if decision.reasons:
                reason_text = "、".join(decision.reasons)
                diagnostic = None
                if candidate.download_multiplier is None and values.get('brush_free_only', True):
                    diagnostic = self._record_unknown_promotion(candidate)
                    reason_text += f'；诊断编号：{diagnostic["trace_id"]}'
                cache_candidate_rejection(torrent_id, list(decision.cacheable_reasons))
                set_candidate_progress(
                    item_index,
                    name,
                    "不符合：" + reason_text,
                    result="not_qualified",
                    reason=reason_text,
                )
                if diagnostic:
                    report.update(item_index, diagnostic=diagnostic)
                continue

            self.state.cache_rejection(torrent_id, "", 0)
            space_reason = BrushPolicy._space_rejection_reason(
                0, available, values, size, global_size=0, check_physical=False
            )
            if space_reason:
                set_candidate_progress(item_index, name, f"不符合：{space_reason}")
                continue
            qualification_reason = decision.summary
            set_candidate_progress(
                item_index,
                name,
                "符合：已通过筛选条件",
                result="qualified",
                reason=qualification_reason,
            )

            # Add each eligible item before fetching the next candidate.
            self.runtime._check_stopped()
            torrent_name = make_torrent_name(torrent_id, {"name": candidate.name or "种子"}, category)
            eta.begin(item_index, "download")
            set_candidate_progress(
                item_index, name, "符合：正在添加", result="adding", reason=qualification_reason
            )
            try:
                self.runtime._delay(delay_min, delay_max)
                prepare_candidate_cache()
                self.runtime._check_stopped()
                prepare_candidate_cache()
                torrent_file = self._download_torrent(
                    site, candidate, torrent_dir, torrent_name,
                    directory=self.settings.torrent_directory,
                )
                self.runtime._check_stopped()
                content = torrent_file.read_bytes()
                size = max(size, torrent_size_bytes(content))
                candidate = replace(candidate, size_bytes=size)
                # Site size can be rounded or stale. Recheck the real file and
                # promotion deadline after download, immediately before admission.
                decision = self.runtime.site_policy.evaluate_candidate(candidate, values, prepare_candidate_cache())
                if decision.reasons:
                    reason = "、".join(decision.reasons)
                    cache_candidate_rejection(torrent_id, list(decision.cacheable_reasons))
                    set_candidate_progress(item_index, name, f"不符合：{reason}")
                    continue
                quota_reason = BrushPolicy._space_rejection_reason(
                    0, available, values, size, global_size=0,
                    check_physical=False,
                )
                if quota_reason:
                    set_candidate_progress(item_index, name, "不符合：" + quota_reason)
                    continue
                info_hashes = torrent_info_hashes(content)
                space_reason = prepare_candidate_space(item_index, name, size, info_hashes)
                if space_reason:
                    set_candidate_progress(item_index, name, f"不符合：{space_reason}")
                    continue
                # Reclamation can wait for asynchronous filesystem updates.
                # Revalidate the promotion before actually submitting the download.
                decision = self.runtime.site_policy.evaluate_candidate(candidate, values, prepare_candidate_cache())
                if decision.reasons:
                    set_candidate_progress(item_index, name, "不符合：" + "、".join(decision.reasons))
                    continue
                free_end = decision.discount_end
                add = lambda: qbit.add_torrent_file(torrent_file, category, tags, torrent_name, save_path)
                admission = self.runtime.download_admission
                if admission is None:
                    response = add()
                else:
                    response = admission.submit(
                        values=values, qbit=qbit, site_id=self.runtime.site_policy.site_id,
                        purpose="brush", torrent_id=torrent_id, size_bytes=size,
                        check_cancelled=self.runtime._check_stopped,
                        info_hashes=info_hashes,
                        name=torrent_name, add=add,
                    )
                if not self._add_response_ok(response):
                    raise ApiError("qBittorrent 未确认添加成功")
            except BrushStopped:
                raise
            except TorrentAlreadyExists as exc:
                synced = import_existing(torrent_id, exc.task, candidate)
                queued_torrent_ids.add(torrent_id)
                set_candidate_progress(
                    item_index, name, "已存在：相同种子哈希", result="existing",
                    reason="qBittorrent 已有任务，已同步到刷流记录，不再重复添加" if synced else "相同种子哈希已存在于 qBittorrent，保留已有归属",
                    qualified=None,
                    existing_task=task_brief(
                        exc.task, {}, observed_unix=datetime.now(timezone.utc).timestamp(),
                    ),
                )
                continue
            except Exception as exc:
                diagnostic = exception_diagnostics(exc)
                failed_seeds.append(
                    {
                        "id": torrent_id,
                        "name": name,
                        "error": diagnostic["message"],
                        "error_type": diagnostic["error_type"],
                        "trace_id": diagnostic["trace_id"],
                        "traceback": diagnostic["traceback"],
                    }
                )
                set_candidate_progress(
                    item_index,
                    name,
                    "添加失败：已跳过",
                    result="failed",
                    reason=f"{qualification_reason}；添加失败：{diagnostic['message']}",
                    qualified=True,
                )
                continue
            added += 1
            accepted_candidates[torrent_name] = (size, info_hashes)
            queued_torrent_ids.add(torrent_id)
            available -= size
            brush_size += size
            global_size += size
            set_candidate_progress(
                item_index,
                name,
                "符合：已添加",
                result="added",
                reason=f"{qualification_reason}；qBittorrent 已接受添加",
            )
            matching = find_added_task(qbit, torrent_name, prefix=f"[{torrent_id}]")
            existing_task_details[torrent_id] = task_brief(
                matching or {},
                {"name": torrent_name},
                observed_unix=datetime.now(timezone.utc).timestamp(),
            )
            qbit_hash = str(matching.get("hash", "")) if matching else ""
            self.state.record_added(
                mteam_id=torrent_id,
                qbit_hash=qbit_hash,
                name=torrent_name,
                category=category,
                size_bytes=size,
                discount=discount,
                discount_end_unix=free_end.timestamp() if free_end else (0.0 if candidate.discount_end_status == "unlimited" else None),
            )
            self.state.record_log_event(
                "added",
                run_id=run_id,
                source="刷流",
                mteam_id=torrent_id,
                qbit_hash=qbit_hash,
                name=torrent_name,
                category=category,
                size_bytes=size,
                discount=discount,
                message=f"新增 {format_discount(discount)} 任务",
            )
            self.runtime._check_stopped()

        self.runtime._set_status(progress_activity="cycle", cycle_eta_seconds=None)
        self.runtime._set_progress(99, "整理本轮结果")
        result_message = f"本轮添加 {added} 个刷流任务"
        if evicted:
            result_message += f"；按添加时间回收 {evicted} 个已完成任务"
        if imported:
            result_message += f"；同步 {imported} 个 qBittorrent 已有任务"
        if failed_seeds:
            failure_lines = [
                f"- {seed['name']}（ID {seed['id']}）：{seed['error']}" for seed in failed_seeds
            ]
            traceback_text = "\n\n".join(
                f"{seed['name']}（ID {seed['id']}）\n{seed['traceback']}"
                for seed in failed_seeds
                if seed.get("traceback")
            )
            try:
                self.state.record_message(
                    source="刷流",
                    event_type="candidate_fetch_failures",
                    severity="error",
                    title=f"刷流完成：{len(failed_seeds)} 个候选处理失败",
                    message=(
                        f"{result_message}；{len(failed_seeds)} 个种子获取或添加失败并已跳过，其余候选继续执行。"
                    ),
                    details=(
                        f"本次刷流结果：{result_message}；{len(failed_seeds)} 个种子处理失败并已跳过。\n\n错误种子项：\n"
                        + "\n".join(failure_lines)
                    ),
                    error_type="站点候选处理失败",
                    traceback_text=traceback_text,
                    payload={
                        "result": result_message,
                        "added": added, "imported": imported,
                        "failed_seeds": failed_seeds,
                        "cycle_report": {
                            **report.snapshot(),
                            "status": "success",
                            "reason": result_message,
                        },
                    },
                )
            except Exception:
                # A notification write must not invalidate a completed brush cycle.
                pass
        return {"added": added, "deleted": evicted, "imported": imported, "message": result_message, "failed_count": len(failed_seeds)}

    @staticmethod
    def _download_torrent(
        site: Any,
        candidate: TorrentCandidate,
        target_dir: str | Path,
        name: str,
        *,
        directory: TorrentDirectory | None = None,
    ) -> Path:
        safe_name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name).strip(". ")
        safe_name = safe_name.encode("utf-8")[:180].decode("utf-8", errors="ignore").rstrip(". ") or "torrent"
        # Windows reserves these names even when a file extension is present.
        if re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", safe_name.split(".")[0]):
            safe_name = f"_{safe_name}"
        content = site.fetch_torrent(candidate)
        if not isinstance(content, bytes):
            raise ApiError("站点返回了无效的种子文件")
        if not content:
            raise ApiError("站点返回了空的种子文件")
        return (directory or TorrentDirectory()).write(target_dir, f"{safe_name}.torrent", content)

    @staticmethod
    def _add_response_ok(response: str) -> bool:
        text = str(response or "").strip().lower()
        if text in {"ok", "ok."}:
            return True
        try:
            data = json.loads(response)
        except (TypeError, json.JSONDecodeError):
            return False
        if not isinstance(data, dict):
            return False
        try:
            return (
                int(data.get("success_count", 0) or 0) > 0
                and int(data.get("failure_count", 0) or 0) == 0
            )
        except (TypeError, ValueError):
            return False
