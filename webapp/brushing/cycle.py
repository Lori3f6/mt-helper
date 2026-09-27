"""SQLite-backed M-Team brushing and its background scheduler."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..cancellation import BrushStopped
from ..diagnostics import exception_diagnostics
from ..drivers import MTeamClient, find_added_task
from ..drivers.http_audit import request_scope
from ..errors import ApiError, WebAppError
from ..formatting import format_bytes, format_discount, make_torrent_name
from ..settings_schema import is_qbit_configured
from ..storage.brush import TRACKER_UNREGISTERED_REASON
from .constants import DETAIL_RETRY_COUNT, FREE_DISCOUNTS, ID_IN_NAME, SHANGHAI_TIMEZONE
from .policy import BrushPolicy
from .report import BrushCycleReport
from .retention import BrushRetention
from .rss import parse_datetime
from .runtime import BrushRuntime
from .task_details import task_brief


class BrushCycle:
    def __init__(self, runtime: BrushRuntime, retention: BrushRetention, rss_parser):
        self.runtime = runtime
        self.state = runtime.state
        self.settings = runtime.settings
        self.retention = retention
        self.rss_parser = rss_parser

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
        required = {
            "mt_api_key": "M-Team API key",
            "mt_rss_url_brush": "刷流 RSS 地址",
        }
        missing = [label for key, label in required.items() if not str(values.get(key, "")).strip()]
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
        with self.runtime._reconcile_lock:
            brush_hashes = self.state.reconcile(tasks)
        self.runtime._set_progress(16, "同步刷流任务记录")
        tracked_rows = {
            str(row.get("qbit_hash", "")).lower(): row
            for row in self.state.rows()
            if row.get("qbit_hash")
        }
        cooldown_hours = BrushPolicy._stall_dl_cooldown_hours(values)
        self.state.purge_expired_cooldowns(cooldown_hours=cooldown_hours)
        self.state.purge_expired_rejections()
        unfinished = sum(
            1
            for task in tasks
            if str(task.get("hash", "")).lower() in brush_hashes
            and float(task.get("progress", 0) or 0) < 1
        )
        unfinished_limit = int(values.get("brush_max_unfinished_downloads", 500))
        if unfinished > unfinished_limit:
            return {"added": 0, "message": f"未完成任务数 {unfinished} 超过限制 {unfinished_limit}"}
        total_limit = max(1, int(values.get("common_max_total_tasks", 500) or 500))
        if len(tasks) >= total_limit:
            return {"added": 0, "message": f"qBittorrent 任务数已达到 {total_limit}"}

        self.runtime._set_progress(21, "核算刷流空间")
        current_free = qbit.free_space()
        self.runtime._check_stopped()
        # qBittorrent 的剩余空间是整块磁盘的值。把非刷流任务已经占用的逻辑字节加回去，
        # 这样用户自己的 qBittorrent 任务不会消耗刷流的空间预算；刷流任务还没下载的
        # amount_left 则要扣除，得到的是刷流任务完成后的可用空间。
        brush_hashes_lower = {value.lower() for value in brush_hashes}
        non_brush_used = sum(
            BrushPolicy._task_used_bytes(task)
            for task in tasks
            if str(task.get("hash", "")).lower() not in brush_hashes_lower
        )
        pending_bytes = sum(
            int(task.get("amount_left") or 0)
            for task in tasks
            if str(task.get("hash", "")).lower() in brush_hashes_lower
        )
        available = current_free + non_brush_used - pending_bytes
        brush_size = sum(
            BrushPolicy._task_size_bytes(task)
            for task in tasks
            if str(task.get("hash", "")).lower() in brush_hashes_lower
        )
        evicted, freed = 0, 0
        if BrushPolicy._over_space_budget(brush_size, available, values):
            # 超支了就先按收益分淘汰一批低产出的任务腾空间，再决定这一轮能不能加。
            evicted, freed = self.retention._evict_for_space(
                qbit, tasks, brush_hashes, tracked_rows, brush_size, available, values
            )
            brush_size -= freed
            available += freed
        if BrushPolicy._over_space_budget(brush_size, available, values):
            suffix = f"；已按收益分淘汰 {evicted} 个任务" if evicted else ""
            return {
                "added": 0,
                "message": (
                    f"刷流任务占用 {format_bytes(brush_size)}，扣掉未完成部分的"
                    f" {format_bytes(pending_bytes)} 后剩余空间为 {format_bytes(available)}，"
                    f"已达到设定的空间上限{suffix}"
                ),
            }

        if evicted:
            tasks = qbit.tasks()
            tasks_observed_unix = datetime.now(timezone.utc).timestamp()
        tasks_by_hash = {str(task.get("hash", "")).lower(): task for task in tasks}
        queued_tasks = {
            torrent_id: task
            for task in tasks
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

        self.runtime._set_progress(28, "读取 M-Team RSS")
        mt = self.runtime._mteam_client(values)
        rss_url = str(values["mt_rss_url_brush"]).strip()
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
        rss_response = mt.get_rss(rss_url)
        # Existing tests and third-party integrations may provide a minimal
        # mock with only session.request. Keep that compatibility while real
        # execution always goes through the site driver.
        if isinstance(rss_response, tuple) and len(rss_response) == 2:
            _status, rss_body = rss_response
        else:
            _status, rss_body = mt.session.request(
                "GET", rss_url, headers={"x-api-key": mt.api_key}, timeout=45
            )
        items = self.rss_parser(rss_body)
        report.begin(items)
        self.runtime._check_stopped()
        if not items:
            return {"added": 0, "message": "RSS 中没有可处理的种子"}

        self.runtime._set_progress(33, f"筛选 RSS 候选（0/{len(items)}）")
        min_size_bytes = int(min_size * 1024**3)
        max_size_bytes = int(max_size * 1024**3)
        publish_before = int(values.get("brush_seed_publish_before_hours", 24)) * 3600
        free_time_hours = int(
            values.get("common_free_remaining_hours", values.get("brush_seed_free_time_hours", 8))
            or 0
        )
        ratio_limit = float(values.get("brush_downloaders_to_seeders_ratio", 1.0))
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
        tags = str(values.get("brush_tags", "刷流")).strip()
        save_path = str(
            values.get("common_save_path", values.get("brush_save_path", "/downloads"))
        ).strip()
        torrent_dir = Path(
            str(values.get("common_torrent_dir", values.get("brush_torrent_dir", "")))
        ).expanduser()
        torrent_dir.mkdir(parents=True, exist_ok=True)
        added = 0
        failed_seeds: list[dict[str, str]] = []
        average_wait_seconds = max(0.0, (delay_min + delay_max) / 2)
        completed_indices: set[int] = set()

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
            remaining = len(items) - completed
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
                    f"筛选 RSS 候选（已处理 {completed}/{len(items)}）：{name} · {judgment}"
                ),
                "progress_activity": "cycle",
                "cycle_eta_seconds": round(average_wait_seconds * max(0, remaining), 1),
                "current_candidate": candidate,
            }
            if result != "checking":
                updates["previous_candidate"] = candidate
            self.runtime._set_status(**updates)

        def mark_existing(item_index: int, torrent_id: str, name: str) -> None:
            set_candidate_progress(
                item_index,
                name,
                "已存在：已经在 qBittorrent 任务列表",
                result="existing",
                existing_task=existing_task_details.get(torrent_id)
                or task_brief(
                    {}, tracked_by_id.get(torrent_id, {}), observed_unix=tasks_observed_unix
                ),
            )

        # Classify the entire batch before checking any rejection cache or detail.
        # Keep original positions in the report and RSS order among new candidates.
        report.phase("正在过滤 qBittorrent 已有任务")
        tracked_torrent_ids = {str(row["mteam_id"]) for row in self.state.rows()}
        pending_items: list[tuple[int, dict[str, Any]]] = []
        for item_index, item in enumerate(items):
            self.runtime._check_stopped()
            torrent_id = str(item["id"])
            if torrent_id in queued_torrent_ids or torrent_id in tracked_torrent_ids:
                rss_name = str(item.get("title") or f"种子 {torrent_id}").strip()
                mark_existing(item_index, torrent_id, rss_name)
            else:
                pending_items.append((item_index, item))
        report.phase(f"已过滤 {len(completed_indices)} 项已有任务，筛选其余 RSS 候选")

        for item_index, item in pending_items:
            self.runtime._check_stopped()
            now = prepare_candidate_cache()
            torrent_id = str(item["id"])
            rss_name = str(item.get("title") or f"种子 {torrent_id}").strip()
            # Earlier candidates or concurrent work may have added this ID since
            # the initial pass. Never request details or add the same task again.
            if torrent_id in queued_torrent_ids or self.state.has_id(torrent_id):
                mark_existing(item_index, torrent_id, rss_name)
                continue
            set_candidate_progress(item_index, rss_name, "判断中")
            if self.state.is_in_cooldown(torrent_id, cooldown_hours=cooldown_hours):
                set_candidate_progress(
                    item_index, rss_name, f"不符合：仍在冷却期（删除后 {cooldown_hours:g} 小时）"
                )
                continue
            cached_reason = self.state.cached_rejection(torrent_id)
            if cached_reason and (
                rejection_cache_enabled or cached_reason == TRACKER_UNREGISTERED_REASON
            ):
                set_candidate_progress(
                    item_index, rss_name, f"不符合：{cached_reason}", cached=True
                )
                continue
            if len(tasks) + added >= total_limit:
                set_candidate_progress(
                    item_index,
                    rss_name,
                    f"已跳过：qBittorrent 任务数已达到 {total_limit}",
                    result="skipped",
                )
                continue
            if unfinished + added >= unfinished_limit:
                set_candidate_progress(
                    item_index,
                    rss_name,
                    f"已跳过：未完成任务数已达到 {unfinished_limit}",
                    result="skipped",
                )
                continue
            published = item.get("publish_time")
            if published and (now - published).total_seconds() > publish_before:
                age_hours = (now - published).total_seconds() / 3600
                reason = (
                    f"发布时间超出限制（已发布 {age_hours:.2f} 小时"
                    f" > {publish_before / 3600:g} 小时）"
                )
                cache_candidate_rejection(torrent_id, [("publish_time", reason)])
                set_candidate_progress(item_index, rss_name, f"不符合：{reason}")
                continue
            rss_size = int(item.get("size", -1) or -1)
            if rss_size > 0 and not min_size_bytes <= rss_size <= max_size_bytes:
                reason = BrushPolicy._candidate_size_reason(
                    rss_size, min_size_bytes, max_size_bytes
                )
                cache_candidate_rejection(torrent_id, [("size", reason)])
                set_candidate_progress(item_index, rss_name, f"不符合：{reason}")
                continue
            space_reason = BrushPolicy._space_rejection_reason(
                brush_size, available, values, max(rss_size, 0)
            )
            if space_reason:
                set_candidate_progress(item_index, rss_name, f"不符合：{space_reason}")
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
                set_candidate_progress(item_index, rss_name, request_label, retry_count=retry_count)
                self.runtime._delay(delay_min, delay_max)
                prepare_candidate_cache()
                try:
                    details = mt.detail(torrent_id)
                    break
                except BrushStopped:
                    raise
                except Exception as exc:
                    last_detail_error = exc
            if details is None:
                diagnostic = exception_diagnostics(
                    last_detail_error or RuntimeError("获取种子详情失败")
                )
                failed_seeds.append(
                    {
                        "id": torrent_id,
                        "name": rss_name,
                        "error": diagnostic["message"],
                        "error_type": diagnostic["error_type"],
                        "trace_id": diagnostic["trace_id"],
                        "traceback": diagnostic["traceback"],
                    }
                )
                set_candidate_progress(
                    item_index,
                    rss_name,
                    "获取失败：已跳过",
                    retry_count=DETAIL_RETRY_COUNT,
                    result="failed",
                    reason=diagnostic["message"],
                )
                continue

            self.runtime._check_stopped()
            now = prepare_candidate_cache()
            status = details.get("status") if isinstance(details.get("status"), dict) else {}
            name = str(details.get("name") or details.get("smallDescr") or "未知名称")
            size = int(details.get("size") or 0)
            discount = str(status.get("discount") or details.get("discount") or "").upper()
            seeders = int(status.get("seeders", details.get("seeders", 0)) or 0)
            leechers = int(status.get("leechers", details.get("leechers", 0)) or 0)
            reasons: list[str] = []
            cacheable_reasons: list[tuple[str, str]] = []
            size_reason = BrushPolicy._candidate_size_reason(size, min_size_bytes, max_size_bytes)
            if size_reason:
                reasons.append(size_reason)
                if size > 0:
                    cacheable_reasons.append(("size", size_reason))
            if discount not in FREE_DISCOUNTS:
                reasons.append("非免费")
                cacheable_reasons.append(("free_status", "非免费"))
            free_end = parse_datetime(status.get("discountEndTime"))
            if free_end and free_end <= now:
                free_time_reason = (
                    f"免费期已结束（{free_end.astimezone(SHANGHAI_TIMEZONE):%m-%d %H:%M} GMT+8）"
                )
                reasons.append(free_time_reason)
                cacheable_reasons.append(("free_time", free_time_reason))
            elif free_end and (free_end - now).total_seconds() < free_time_hours * 3600:
                remaining_hours = max(0, (free_end - now).total_seconds() / 3600)
                free_time_reason = (
                    f"剩余免费时间不足（{remaining_hours:.2f} 小时 < {free_time_hours:g} 小时）"
                )
                reasons.append(free_time_reason)
                cacheable_reasons.append(("free_time", free_time_reason))
            swarm_reason = f"{seeders} 做种 / {leechers} 下载"
            if seeders > 0:
                # With no downloaders the download-to-seeder ratio is unbounded,
                # so it must pass the minimum ratio check instead of being cached.
                ratio = float("inf") if leechers == 0 else leechers / seeders
                if ratio < ratio_limit:
                    ratio_reason = (
                        f"下载比例不足（{swarm_reason}；下载/做种 {ratio:.3f} < {ratio_limit:g}）"
                    )
                    reasons.append(ratio_reason)
                    cacheable_reasons.append(("download_ratio", ratio_reason))
                ratio_display = "∞" if leechers == 0 else f"{ratio:.3f}"
                swarm_reason += f"，下载/做种 {ratio_display}（要求 ≥ {ratio_limit:g}）"
            else:
                swarm_reason += "，零做种免检下载比例"

            if reasons:
                reason_text = "、".join(reasons)
                cache_candidate_rejection(torrent_id, cacheable_reasons)
                set_candidate_progress(
                    item_index,
                    name,
                    "不符合：" + reason_text,
                    result="not_qualified",
                    reason=reason_text,
                )
                continue

            self.state.cache_rejection(torrent_id, "", 0)
            space_reason = BrushPolicy._space_rejection_reason(brush_size, available, values, size)
            if space_reason:
                set_candidate_progress(item_index, name, f"不符合：{space_reason}")
                continue
            qualification_reason = (
                f"{format_discount(discount)}，大小 {format_bytes(size)}；"
                f"{swarm_reason}，已通过筛选条件"
            )
            set_candidate_progress(
                item_index,
                name,
                "符合：已通过筛选条件",
                result="qualified",
                reason=qualification_reason,
            )

            # Add each eligible item before fetching the next RSS candidate.
            self.runtime._check_stopped()
            torrent_name = make_torrent_name(torrent_id, details, category)
            set_candidate_progress(
                item_index, name, "符合：正在添加", result="adding", reason=qualification_reason
            )
            try:
                self.runtime._delay(delay_min, delay_max)
                prepare_candidate_cache()
                download_url = mt.download_url(torrent_id)
                self.runtime._check_stopped()
                prepare_candidate_cache()
                torrent_file = self._download_torrent(mt, download_url, torrent_dir, torrent_name)
                self.runtime._check_stopped()
                response = qbit.add_torrent_file(
                    torrent_file, category, tags, torrent_name, save_path
                )
                if not self._add_response_ok(response):
                    raise ApiError("qBittorrent 未确认添加成功")
            except BrushStopped:
                raise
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
            queued_torrent_ids.add(torrent_id)
            available -= size
            brush_size += size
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
                discount_end_unix=free_end.timestamp() if free_end else None,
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
                    error_type="RSS 候选处理失败",
                    traceback_text=traceback_text,
                    payload={
                        "result": result_message,
                        "added": added,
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
        return {"added": added, "message": result_message, "failed_count": len(failed_seeds)}

    @staticmethod
    def _download_torrent(
        mt: MTeamClient,
        url: str,
        target_dir: Path,
        name: str,
    ) -> Path:
        safe_name = re.sub(r'[\\/:*?"<>|]', "_", name).strip(". ")[:180] or "torrent"
        target = target_dir / f"{safe_name}.torrent"
        temporary = target.with_suffix(".torrent.part")
        download = getattr(mt, "download_torrent", None)
        downloaded = download(url, timeout=60) if callable(download) else None
        if isinstance(downloaded, bytes):
            content = downloaded
        else:
            _status, content = mt.session.request_bytes(
                "GET",
                url,
                headers={
                    "Accept": "application/x-bittorrent,application/octet-stream;q=0.9,*/*;q=0.8",
                    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                    "Referer": "https://kp.m-team.cc/",
                },
                timeout=60,
            )
        if not content:
            raise ApiError("M-Team 返回了空的种子文件")
        try:
            temporary.write_bytes(content)
            os.replace(temporary, target)
        finally:
            if temporary.exists():
                temporary.unlink()
        return target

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
