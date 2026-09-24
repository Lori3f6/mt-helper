"""Background service that estimates and manages M-Team magic tasks."""

from __future__ import annotations

import math
import os
import random
import threading
import time
from datetime import UTC, datetime
from typing import Any, Mapping
from uuid import uuid4

from .backend import DEFAULT_BRUSH_DATABASE_PATH, format_bytes, format_discount, make_torrent_name
from .diagnostics import exception_diagnostics
from .drivers import MagicDriverFactory, QBitClient, find_added_task
from .errors import ApiError, WebAppError
from .magic_score import (
    BYTES_PER_GIB,
    MagicFormulaParameters,
    SECONDS_PER_WEEK,
    count_bonus,
    final_formula_value,
    formula_base,
    integer,
    local_estimate,
    number,
    parameters_from_mapping,
    parse_datetime,
    parse_size_bytes,
    target_a_for_final_bonus,
    torrent_contribution,
)
from .magic_state import MagicStateStore


ELIGIBLE_DISCOUNTS = {"FREE", "_2X_FREE", "FREE_2X"}
TWO_X_DISCOUNTS = {"_2X_FREE", "FREE_2X"}
MAGIC_SYNC_INTERVAL_SECONDS = 60
DEFAULT_MAGIC_SITE_INTERVAL_SECONDS = 300
DEFAULT_MAGIC_CANDIDATE_INTERVAL_SECONDS = 300
DEFAULT_MAGIC_CANDIDATE_CACHE_SECONDS = 900
DEFAULT_MAGIC_HISTORY_INTERVAL_SECONDS = 900
DEFAULT_MAX_TOTAL_TASKS = 500
DEFAULT_MAGIC_MAX_SPACE_GB = 100.0
DEFAULT_MAGIC_MIN_FREE_SPACE_GB = 80.0
DEFAULT_MAGIC_MAX_DELETE_PER_CYCLE = 5
DEFAULT_MAGIC_REPLACEMENT_RESERVE_GB = 20.0
DEFAULT_MAGIC_REPLACEMENT_MIN_DELTA_B = 0.05
DEFAULT_MAGIC_REPLACEMENT_MIN_DENSITY_GAIN = 0.15
DEFAULT_MAGIC_REPLACEMENT_MAX_SIZE_DELTA_GB = 20.0
DEFAULT_MAGIC_REPLACEMENT_MAX_SIZE_GROWTH_RATIO = 0.5
DEFAULT_MAGIC_REPLACEMENT_COOLDOWN_HOURS = 72
DEFAULT_MAGIC_REPLACEMENT_VERIFY_SNAPSHOTS = 1
DEFAULT_MAGIC_REPLACEMENT_VERIFY_TIMEOUT_SECONDS = 600
MAX_PUBLIC_MAGIC_CANDIDATES = 20
MAX_USER_TORRENT_PAGES = 100


class MagicStopped(Exception):
    """Internal signal used when the service is stopped during a cycle."""


class MagicService:
    """Run magic farming independently of the brush service."""

    def __init__(self, settings: Any, message_store: Any | None = None) -> None:
        self.settings = settings
        self.message_store = message_store
        database_path = str(DEFAULT_BRUSH_DATABASE_PATH)
        if getattr(settings, "path", None):
            database_path = os.environ.get("WEB_BRUSH_DATABASE_PATH", database_path)
        self.state = MagicStateStore(database_path)
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._run_lock = threading.Lock()
        self._status_lock = threading.RLock()
        self._api_lock = threading.Lock()
        self._last_api_request_at = 0.0
        self._last_site_fetch_monotonic = 0.0
        self._last_candidate_fetch_monotonic = 0.0
        self._last_candidate_history_monotonic = 0.0
        self._candidate_history_index = 0
        self._pending_a = 0.0
        self._controller_state = "HOLD"
        self._last_snapshot_seq = 0
        self._high_snapshot_seq: int | None = None
        self._excess_handled_seq: int | None = None
        self._last_qbit_total = 0
        self._last_qbit_free: int | None = None
        self._empty_confirmations = self.state.empty_confirmation_count()
        self._manual_previews: dict[str, dict[str, Any]] = {}
        latest = self.state.latest_snapshot()
        if latest:
            self._last_snapshot_seq = int(latest.get("snapshot_seq", 0) or 0)
        self._status: dict[str, Any] = {
            "running": False,
            "enabled": bool(self.settings.load().get("magic_enabled", False)),
            "controller_state": self._controller_state,
            "last_started": "",
            "last_finished": "",
            "last_message": "",
            "last_error": "",
            "last_error_at": "",
            "last_trace_id": "",
            "last_error_type": "",
            "last_traceback": "",
            "last_qbit_sync_at": "",
            "last_site_fetch_at": latest.get("fetched_at", "") if latest else "",
            "last_candidate_fetch_at": "",
        }

    def start(self) -> None:
        with self._status_lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._wake.clear()
            self._thread = threading.Thread(target=self._run_loop, name="web-magic", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        thread = self._thread
        self._stop.set()
        self._wake.set()
        if thread and thread.is_alive():
            thread.join(timeout=8)
        with self._status_lock:
            self._thread = None
            self._status["running"] = False

    def wake(self) -> None:
        self._wake.set()

    def set_enabled(self, enabled: bool) -> dict[str, Any]:
        enabled = bool(enabled)
        was_enabled = bool(self.settings.load().get("magic_enabled", False))
        self.settings.update({"magic_enabled": enabled})
        with self._status_lock:
            self._status["enabled"] = enabled
            self._status["last_message"] = "刷魔已启用" if enabled else "刷魔已停止"
        if was_enabled != enabled and self.message_store is not None:
            try:
                self.message_store.record_message(
                    source="刷魔",
                    event_type="service_state",
                    severity="info",
                    title="刷魔服务状态",
                    message="刷魔已启用" if enabled else "刷魔已停止",
                )
            except Exception:
                pass  # A notification write must not prevent service control.
        self.start()
        self.wake()
        return self.status()

    def status(self) -> dict[str, Any]:
        values = self.settings.load()
        latest = self.state.latest_snapshot()
        budget = self._replacement_budget(values)
        with self._status_lock:
            result = dict(self._status)
        result.update({
            "enabled": bool(values.get("magic_enabled", False)),
            "controller_state": self._controller_state,
            "tracked_count": self.state.count(),
            "qbit_total_tasks": self._last_qbit_total,
            "qbit_free_space_bytes": self._last_qbit_free,
            "qbit_free_space_display": format_bytes(self._last_qbit_free) if self._last_qbit_free is not None else "",
            "site_interval_seconds": int(values.get("magic_snapshot_interval_seconds", DEFAULT_MAGIC_SITE_INTERVAL_SECONDS)),
            "target_final_b": float(values.get("magic_target_bonus", 42) or 0),
            "max_space_gb": float(values.get("magic_max_space_gb", DEFAULT_MAGIC_MAX_SPACE_GB) or 0),
            "min_free_space_gb": float(values.get(
                "common_min_free_space_gb",
                values.get("magic_min_free_space_gb", DEFAULT_MAGIC_MIN_FREE_SPACE_GB),
            ) or 0),
            "replacement": {
                "enabled": bool(values.get("magic_replacement_enabled", False)),
                "reserve_gb": float(values.get(
                    "magic_replacement_reserve_gb",
                    DEFAULT_MAGIC_REPLACEMENT_RESERVE_GB,
                ) or 0),
                "min_delta_b": float(values.get(
                    "magic_replacement_min_delta_b",
                    DEFAULT_MAGIC_REPLACEMENT_MIN_DELTA_B,
                ) or 0),
                "min_density_gain": float(values.get(
                    "magic_replacement_min_density_gain",
                    DEFAULT_MAGIC_REPLACEMENT_MIN_DENSITY_GAIN,
                ) or 0),
                "budget": budget,
                "pending": self.state.pending_replacements(10),
                "recent": self.state.replacement_rows(limit=10),
            },
            "snapshot": self._public_snapshot(latest),
            "actions": self.state.recent_actions(10),
            "candidates": self._public_candidates(self.state.candidate_rows(500)),
        })
        return result

    def _replacement_budget(self, values: Mapping[str, Any] | None = None) -> dict[str, Any]:
        active = values or self.settings.load()
        configured_max_gb = max(0.0, float(active.get(
            "magic_max_space_gb",
            DEFAULT_MAGIC_MAX_SPACE_GB,
        ) or 0))
        configured_reserve_gb = max(0.0, float(active.get(
            "magic_replacement_reserve_gb",
            DEFAULT_MAGIC_REPLACEMENT_RESERVE_GB,
        ) or 0))
        replacement_enabled = bool(active.get("magic_replacement_enabled", False))
        used_bytes = sum(
            max(0, int(row.get("size_bytes", 0) or 0))
            for row in self.state.rows()
        )
        if configured_max_gb <= 0:
            max_bytes: int | None = None
            reserve_bytes = 0
            ordinary_limit: int | None = None
            replacement_capacity: int | None = None
            ordinary_remaining: int | None = None
            absolute_remaining: int | None = None
        else:
            max_bytes = int(configured_max_gb * BYTES_PER_GIB)
            reserve_bytes = int(min(configured_reserve_gb, configured_max_gb) * BYTES_PER_GIB)
            applied_reserve = reserve_bytes if replacement_enabled else 0
            ordinary_limit = max(0, max_bytes - applied_reserve)
            replacement_capacity = reserve_bytes if replacement_enabled else 0
            ordinary_remaining = max(0, ordinary_limit - used_bytes)
            absolute_remaining = max(0, max_bytes - used_bytes)

        def display(value: int | None) -> str:
            return "不限" if value is None else format_bytes(value)

        return {
            "magic_used_bytes": used_bytes,
            "magic_used_display": format_bytes(used_bytes),
            "max_space_bytes": max_bytes,
            "max_space_display": display(max_bytes),
            "reserve_bytes": reserve_bytes,
            "reserve_display": format_bytes(reserve_bytes),
            "ordinary_limit_bytes": ordinary_limit,
            "ordinary_limit_display": display(ordinary_limit),
            "replacement_capacity_bytes": replacement_capacity,
            "replacement_capacity_display": display(replacement_capacity),
            "ordinary_remaining_bytes": ordinary_remaining,
            "ordinary_remaining_display": display(ordinary_remaining),
            "absolute_remaining_bytes": absolute_remaining,
            "absolute_remaining_display": display(absolute_remaining),
        }

    def preview_manual(self, torrent_id: str) -> dict[str, Any]:
        if not self._run_lock.acquire(blocking=False):
            raise WebAppError("刷魔任务正在运行", 409)
        try:
            context = self._prepare_manual_context(torrent_id)
            token = uuid4().hex
            expires_unix = time.time() + 300
            self._manual_previews[token] = {
                "torrent_id": str(context["torrent_id"]),
                "expires_unix": expires_unix,
                "fingerprint": context["fingerprint"],
            }
            return self._manual_preview_view(context, token, expires_unix)
        finally:
            self._run_lock.release()

    def add_manual(
        self,
        torrent_id: str,
        confirmation_token: str = "",
        mode: str = "keep",
    ) -> dict[str, Any]:
        if not self._run_lock.acquire(blocking=False):
            raise WebAppError("刷魔任务正在运行", 409)
        try:
            return self._add_manual_locked(torrent_id, confirmation_token, mode)
        finally:
            self._run_lock.release()

    def _prepare_manual_context(self, torrent_id: str) -> dict[str, Any]:
        """Add one explicitly selected M-Team torrent as a magic task.

        Manual selection skips automatic candidate filters such as discount,
        size range, remaining free time, and candidate ranking.  Resource
        limits still apply because the task becomes magic-owned immediately.
        """

        torrent_id = str(torrent_id).strip()
        if not torrent_id.isdigit():
            raise WebAppError("M-Team 种子 ID 必须是数字")
        values = self.settings.load()
        mt = MagicDriverFactory.create(values, "mteams")
        qbit = QBitClient(values)
        qbit.test_connection()
        tasks = qbit.tasks()
        reconciliation = self.state.reconcile(tasks, healthy=True)
        for removed in reconciliation["removed"]:
            if removed.get("qbit_hash"):
                self.note_removed_hash(str(removed["qbit_hash"]), values)

        prefix = f"[{torrent_id}]"
        for existing in tasks:
            if str(existing.get("name", "")).startswith(prefix):
                raise WebAppError("qBittorrent 中已存在该 M-Team 种子")

        details = self._api_call(values, mt.get_torrent, torrent_id)
        candidate = mt.torrent_candidate(torrent_id, details)
        size = int(candidate.size_bytes or parse_size_bytes(details.get("size")) or 0)
        if size <= 0:
            raise ApiError("M-Team 种子详情缺少有效大小")
        free_space = self._safe_free_space(qbit)
        if free_space is None:
            raise WebAppError("无法读取 qBittorrent 剩余空间")

        category = str(values.get("magic_category", "刷魔")).strip()
        tags = str(values.get("magic_tags", "刷魔")).strip()
        save_path = str(values.get("common_save_path", "/downloads")).strip()
        name = make_torrent_name(torrent_id, dict(details), category)
        created = candidate.published_at or str(details.get("createdDate", ""))
        seeders = int(candidate.seeders or 0)
        leechers = int(candidate.leechers or 0)
        predicted = max(1, seeders + 1)
        estimate = torrent_contribution(size, created, predicted)
        size_gib = size / BYTES_PER_GIB
        density = estimate / size_gib if estimate is not None and size_gib > 0 else None

        budget = self._replacement_budget(values)
        used_bytes = int(budget["magic_used_bytes"])
        max_space_bytes = budget["max_space_bytes"]
        used_after = used_bytes + size
        total_limit = max(
            1,
            int(values.get("common_max_total_tasks", DEFAULT_MAX_TOTAL_TASKS) or DEFAULT_MAX_TOTAL_TASKS),
        )
        min_free = float(values.get(
            "common_min_free_space_gb",
            values.get("magic_min_free_space_gb", DEFAULT_MAGIC_MIN_FREE_SPACE_GB),
        ) or 0) * BYTES_PER_GIB
        free_after = free_space - size
        logical_conflict = max_space_bytes is not None and used_after > max_space_bytes
        task_count_conflict = len(tasks) + 1 > total_limit
        physical_conflict = free_after < min_free
        physical_data_conflict = free_after < 0
        cleanup = self._simulate_manual_cleanup(
            tasks,
            size,
            free_space,
            values,
        )
        conflicts: list[dict[str, Any]] = []
        if logical_conflict:
            conflicts.append({
                "code": "magic_space",
                "message": f"添加后刷魔任务占用将达到 {format_bytes(used_after)}，超过当前上限 {budget['max_space_display']}",
            })
        if task_count_conflict:
            conflicts.append({
                "code": "task_count",
                "message": f"添加后 qBittorrent 任务数将达到 {len(tasks) + 1}，超过上限 {total_limit}",
            })
        if physical_conflict:
            conflicts.append({
                "code": "physical_space",
                "message": f"添加后 qBittorrent 剩余空间将为 {format_bytes(max(0, free_after))}，低于安全下限 {format_bytes(min_free)}",
            })
        if physical_data_conflict:
            conflicts.append({
                "code": "physical_data",
                "message": "qBittorrent 当前剩余空间不足以容纳该任务大小",
            })

        cleanup_allowed = bool(cleanup["resolves"] and not physical_data_conflict)
        expand_allowed = bool(
            logical_conflict
            and max_space_bytes is not None
            and not task_count_conflict
            and not physical_conflict
            and not physical_data_conflict
        )
        replacement_enabled = bool(values.get("magic_replacement_enabled", False))
        required_max_bytes = used_after
        if replacement_enabled:
            required_max_bytes += int(budget["reserve_bytes"])
        new_max_space_gb = (
            math.ceil(required_max_bytes / BYTES_PER_GIB * 10) / 10
            if expand_allowed else None
        )
        options: list[str] = []
        if cleanup_allowed:
            options.append("cleanup")
        if expand_allowed:
            options.append("expand")
        blocked = bool(conflicts and not options)
        fingerprint = self._manual_fingerprint(
            torrent_id,
            tasks,
            free_space,
            values,
        )
        return {
            "torrent_id": torrent_id,
            "values": values,
            "mt": mt,
            "qbit": qbit,
            "tasks": tasks,
            "details": details,
            "candidate": candidate,
            "size_bytes": size,
            "created": created,
            "seeders": seeders,
            "leechers": leechers,
            "estimate": estimate,
            "density": density,
            "category": category,
            "tags": tags,
            "save_path": save_path,
            "name": name,
            "free_space": free_space,
            "min_free": min_free,
            "used_bytes": used_bytes,
            "used_after": used_after,
            "budget": budget,
            "total_limit": total_limit,
            "free_after": free_after,
            "conflicts": conflicts,
            "cleanup": cleanup,
            "options": options,
            "blocked": blocked,
            "new_max_space_gb": new_max_space_gb,
            "fingerprint": fingerprint,
        }

    def _manual_preview_view(
        self,
        context: Mapping[str, Any],
        token: str,
        expires_unix: float,
    ) -> dict[str, Any]:
        budget = context["budget"]
        cleanup = context["cleanup"]
        conflicts = list(context["conflicts"])
        if context["blocked"]:
            status = "blocked"
        elif conflicts:
            status = "confirmation_required"
        else:
            status = "ready"
        return {
            "status": status,
            "message": "容量检查完成" if not conflicts else "添加任务前需要确认资源变化",
            "preview_token": token,
            "expires_at": datetime.fromtimestamp(expires_unix, tz=UTC).isoformat(timespec="seconds"),
            "id": context["torrent_id"],
            "name": context["name"],
            "size_bytes": context["size_bytes"],
            "size_display": format_bytes(context["size_bytes"]),
            "candidate_a_estimate": context["estimate"],
            "density": context["density"],
            "current": {
                "qbit_total_tasks": len(context["tasks"]),
                "magic_used_bytes": context["used_bytes"],
                "magic_used_display": budget["magic_used_display"],
                "qbit_free_space_bytes": context["free_space"],
                "qbit_free_space_display": format_bytes(context["free_space"]),
                "magic_max_space_bytes": budget["max_space_bytes"],
                "magic_max_space_display": budget["max_space_display"],
                "common_max_total_tasks": context["total_limit"],
                "common_min_free_space_bytes": context["min_free"],
                "common_min_free_space_display": format_bytes(context["min_free"]),
            },
            "after": {
                "qbit_total_tasks": len(context["tasks"]) + 1,
                "magic_used_bytes": context["used_after"],
                "magic_used_display": format_bytes(context["used_after"]),
                "qbit_free_space_bytes": context["free_after"],
                "qbit_free_space_display": format_bytes(max(0, context["free_after"])),
            },
            "conflicts": conflicts,
            "cleanup": {
                "resolves": bool(cleanup["resolves"]),
                "items": cleanup["items"],
                "required_magic_bytes": cleanup["required_magic_bytes"],
                "required_physical_bytes": cleanup["required_physical_bytes"],
                "required_task_count": cleanup["required_task_count"],
            },
            "options": context["options"],
            "new_max_space_gb": context["new_max_space_gb"],
        }

    @staticmethod
    def _manual_fingerprint(
        torrent_id: str,
        tasks: list[dict[str, Any]],
        free_space: int,
        values: Mapping[str, Any],
    ) -> str:
        task_parts = sorted(
            "|".join(str(task.get(key, "")) for key in ("hash", "name", "size", "progress", "state"))
            for task in tasks
        )
        setting_parts = [
            str(values.get(key, ""))
            for key in (
                "magic_max_space_gb",
                "magic_replacement_enabled",
                "magic_replacement_reserve_gb",
                "common_max_total_tasks",
                "common_min_free_space_gb",
            )
        ]
        return "\n".join([str(torrent_id), str(free_space), *setting_parts, *task_parts])

    def _simulate_manual_cleanup(
        self,
        tasks: list[dict[str, Any]],
        new_size: int,
        free_space: int,
        values: Mapping[str, Any],
    ) -> dict[str, Any]:
        budget = self._replacement_budget(values)
        projected_magic = int(budget["magic_used_bytes"]) + int(new_size)
        projected_free = int(free_space) - int(new_size)
        projected_count = len(tasks) + 1
        max_space = budget["max_space_bytes"]
        min_free = float(values.get(
            "common_min_free_space_gb",
            values.get("magic_min_free_space_gb", DEFAULT_MAGIC_MIN_FREE_SPACE_GB),
        ) or 0) * BYTES_PER_GIB
        total_limit = max(
            1,
            int(values.get("common_max_total_tasks", DEFAULT_MAX_TOTAL_TASKS) or DEFAULT_MAX_TOTAL_TASKS),
        )
        required_magic = max(0, projected_magic - max_space) if max_space is not None else 0
        required_physical = max(0, int(min_free) - projected_free)
        required_count = max(0, projected_count - total_limit)

        def resolves() -> bool:
            return (
                (max_space is None or projected_magic <= max_space)
                and projected_free >= min_free
                and projected_count <= total_limit
            )

        if resolves():
            return {
                "resolves": True,
                "items": [],
                "required_magic_bytes": required_magic,
                "required_physical_bytes": required_physical,
                "required_task_count": required_count,
            }

        by_hash = {
            str(task.get("hash", "")).lower(): task
            for task in tasks
            if str(task.get("hash", "")).strip()
        }
        pending_hashes = self.state.pending_replacement_hashes()
        choices: list[tuple[float, int, str, dict[str, Any], dict[str, Any]]] = []
        for row in self.state.rows():
            torrent_hash = str(row.get("qbit_hash", "")).lower()
            task = by_hash.get(torrent_hash)
            if torrent_hash in pending_hashes or not task or float(task.get("progress", 0) or 0) < 1:
                continue
            contribution = float(row.get("local_a") or row.get("candidate_a") or 0)
            size = max(0, int(row.get("size_bytes", 0) or 0))
            choices.append((contribution, -size, torrent_hash, row, task))
        choices.sort(key=lambda value: (value[0], value[1], str(value[3].get("mteam_id", ""))))
        delete_limit = int(values.get("magic_max_delete_per_cycle", DEFAULT_MAGIC_MAX_DELETE_PER_CYCLE) or 0)
        selected: list[dict[str, Any]] = []
        for contribution, _negative_size, torrent_hash, row, task in choices:
            if delete_limit > 0 and len(selected) >= delete_limit:
                break
            size = max(0, int(row.get("size_bytes", 0) or 0))
            projected_magic -= size
            projected_free += size
            projected_count -= 1
            selected.append({
                "hash": str(task.get("hash", torrent_hash)),
                "mteam_id": str(row.get("mteam_id", "")),
                "name": str(row.get("name", task.get("name", ""))),
                "size_bytes": size,
                "size_display": format_bytes(size),
                "local_a": contribution,
                "local_a_display": f"{contribution:.3f}",
                "reason": "添加手动刷魔任务后释放空间",
            })
            if resolves():
                break
        return {
            "resolves": resolves(),
            "items": selected,
            "required_magic_bytes": required_magic,
            "required_physical_bytes": required_physical,
            "required_task_count": required_count,
        }

    def _add_manual_locked(
        self,
        torrent_id: str,
        confirmation_token: str = "",
        mode: str = "keep",
    ) -> dict[str, Any]:
        context = self._prepare_manual_context(torrent_id)
        token = str(confirmation_token or "").strip()
        mode = str(mode or "keep").strip().lower()
        if token:
            preview = self._manual_previews.get(token)
            if not preview or float(preview.get("expires_unix", 0) or 0) <= time.time():
                self._manual_previews.pop(token, None)
                raise WebAppError("容量预览已过期，请重新预览")
            if str(preview.get("torrent_id", "")) != str(context["torrent_id"]):
                raise WebAppError("容量预览与当前任务不匹配，请重新预览")
            if str(preview.get("fingerprint", "")) != context["fingerprint"]:
                self._manual_previews.pop(token, None)
                raise WebAppError("qBittorrent 状态或设置已变化，请重新预览")
        elif context["conflicts"]:
            raise WebAppError("添加任务前需要完成容量预览确认")

        if context["blocked"]:
            raise WebAppError("当前资源条件无法添加该刷魔任务")
        if context["conflicts"] and mode not in context["options"]:
            raise WebAppError("请选择一种容量处理方式")
        if mode == "expand":
            new_max = context.get("new_max_space_gb")
            if new_max is None or "expand" not in context["options"]:
                raise WebAppError("当前任务不能通过提高刷魔空间上限添加")
        if mode == "cleanup" and "cleanup" not in context["options"]:
            raise WebAppError("当前任务没有可执行的空间清理方案")

        values = context["values"]
        qbit = context["qbit"]
        mt = context["mt"]
        url = self._api_call(values, mt.get_download_url, torrent_id)
        response = qbit.add_torrent_url(
            url,
            context["category"],
            context["tags"],
            context["name"],
            context["save_path"],
        )
        if response and response.lower() not in {"ok.", "ok"} and not response.startswith("{"):
            raise ApiError(f"qBittorrent 添加刷魔任务返回异常：{response}")
        matched = find_added_task(
            qbit,
            context["name"],
            prefix=f"[{torrent_id}]",
        )
        refreshed = list(context["tasks"])
        if matched is not None:
            refreshed.append(matched)
        qbit_hash = str(matched.get("hash", "")) if matched else ""
        if mode == "expand":
            try:
                self.settings.update({"magic_max_space_gb": context["new_max_space_gb"]})
                values = self.settings.load()
            except Exception as exc:
                if qbit_hash:
                    try:
                        qbit.delete_torrent(qbit_hash, True)
                    except Exception:
                        pass
                raise WebAppError(f"提高刷魔空间上限失败：{exc}") from exc
        candidate = context["candidate"]
        self.state.record_added(
            mteam_id=torrent_id,
            qbit_hash=qbit_hash,
            name=context["name"],
            category=context["category"],
            tags=context["tags"],
            size_bytes=context["size_bytes"],
            discount=str(candidate.discount or "").upper(),
            free_end_at=candidate.discount_end_at,
            mteam_created_at=context["created"],
            seeders=context["seeders"],
            leechers=context["leechers"],
            candidate_a=context["estimate"],
            density=context["density"],
            snapshot_seq=self._last_snapshot_seq or None,
            reason="手动添加刷魔任务",
        )
        cleanup_items = context["cleanup"]["items"] if mode == "cleanup" else []
        action_id = self.state.record_action(
            action_type="manual_add",
            snapshot_seq=self._last_snapshot_seq or None,
            qbit_hashes=[qbit_hash] if qbit_hash else [],
            estimated_delta_a=float(context["estimate"] or 0),
            wait_until_unix=None,
            status="pending_cleanup" if cleanup_items else "success",
            reason="手动添加刷魔任务",
            message=(
                f"{torrent_id}；刷魔空间上限 {context['values'].get('magic_max_space_gb', 0)} GiB -> "
                f"{context['new_max_space_gb']} GiB"
                if mode == "expand" else torrent_id
            ),
        )
        if qbit_hash:
            self.state.set_pause_source([qbit_hash], "none", action_id=action_id, reason="手动添加")
        deleted_ids: list[str] = []
        try:
            for item in cleanup_items:
                cleanup_hash = str(item.get("hash", ""))
                current = next(
                    (task for task in refreshed if str(task.get("hash", "")).lower() == cleanup_hash.lower()),
                    None,
                )
                if current is None:
                    raise WebAppError(f"预计删除的任务已不存在：{item.get('name', cleanup_hash)}")
                qbit.delete_torrent(cleanup_hash, True)
                self.state.remove_hash(cleanup_hash)
                self.note_removed_hash(cleanup_hash, values)
                deleted_ids.append(str(item.get("mteam_id", "")))
        except Exception as exc:
            self.state.update_action(action_id, status="error", message=str(exc))
            self._set_status(last_message="手动添加完成，但容量清理失败")
            raise
        if cleanup_items:
            self.state.update_action(
                action_id,
                status="success",
                message=f"{torrent_id}；删除 {', '.join(deleted_ids)}",
            )
        if token:
            self._manual_previews.pop(token, None)
        self._set_status(last_message=f"已手动添加刷魔任务 {torrent_id}")
        return {
            "message": "刷魔任务已添加",
            "id": torrent_id,
            "name": context["name"],
            "hash": qbit_hash,
            "category": context["category"],
            "size_display": format_bytes(context["size_bytes"]),
            "discount_display": format_discount(candidate.discount),
            "deleted_ids": deleted_ids,
            "magic_max_space_gb": context.get("new_max_space_gb"),
        }

    def trigger(self) -> dict[str, Any]:
        if not self._run_lock.acquire(blocking=False):
            raise WebAppError("刷魔任务正在运行", 409)
        try:
            return self._run_locked_cycle(force_site=True, force_candidates=True)
        except Exception as exc:
            # The HTTP handler persists this synchronous request failure.
            self._record_error(exc, record_message=False)
            raise
        finally:
            self._run_lock.release()

    def refresh(self) -> dict[str, Any]:
        if not self._run_lock.acquire(blocking=False):
            raise WebAppError("刷魔任务正在运行", 409)
        try:
            values = self.settings.load()
            snapshot = self._fetch_site_snapshot(values)
            candidates = self._discover_candidates(values)
            message = "已刷新魔力快照和候选"
            self._set_status(last_message=message, last_error="", last_error_at="", last_trace_id="", last_error_type="", last_traceback="")
            return {
                "message": message,
                "snapshot": self._public_snapshot(snapshot),
                "candidate_count": len(candidates),
            }
        except Exception as exc:
            # The HTTP handler persists this synchronous request failure.
            self._record_error(exc, record_message=False)
            raise
        finally:
            self._run_lock.release()

    def _run_loop(self) -> None:
        while not self._stop.is_set():
            values = self.settings.load()
            mt_ok = bool(str(values.get("mt_api_key", "")).strip())
            qbit_ok = (
                bool(str(values.get("qbit_url", "")).strip())
                and bool(str(values.get("qbit_username", "")).strip())
                and bool(str(values.get("qbit_password", "")).strip())
            )
            config_complete = mt_ok and qbit_ok
            enabled = bool(values.get("magic_enabled", False))

            if config_complete and (enabled or self.state.count()):
                if self._run_lock.acquire(blocking=False):
                    try:
                        self._run_locked_cycle(
                            force_site=enabled and self._site_snapshot_due(values),
                            force_candidates=enabled and self._candidate_refresh_due(values),
                        )
                    except MagicStopped:
                        self._set_status(last_message="刷魔已停止")
                    except Exception as exc:
                        self._schedule_retry(values)
                        self._record_error(exc)
                    finally:
                        self._run_lock.release()
            wait_seconds = MAGIC_SYNC_INTERVAL_SECONDS
            if enabled and config_complete:
                site_interval = max(60, int(values.get("magic_snapshot_interval_seconds", DEFAULT_MAGIC_SITE_INTERVAL_SECONDS)))
                wait_seconds = min(wait_seconds, site_interval)
            self._wake.wait(max(1, wait_seconds))
            self._wake.clear()

    def _run_locked_cycle(self, *, force_site: bool, force_candidates: bool) -> dict[str, Any]:
        values = self.settings.load()
        enabled = bool(values.get("magic_enabled", False))
        self._set_status(
            running=True,
            enabled=enabled,
            last_started=datetime.now(UTC).isoformat(timespec="seconds"),
            last_error="",
            last_error_at="",
            last_trace_id="",
            last_error_type="",
            last_traceback="",
        )
        try:
            qbit, tasks = self._sync_qbit(values, enabled=enabled)
            snapshot = self.state.latest_snapshot()
            if enabled and force_site:
                snapshot = self._fetch_site_snapshot(values)
            candidates: list[dict[str, Any]] = []
            if enabled and force_candidates:
                candidates = self._discover_candidates(values)

            added = 0
            paused = 0
            resumed = 0
            deleted = 0
            replacement_started = 0
            replacement_completed = 0
            replacement_failed = 0
            target = float(values.get("magic_target_bonus", 42) or 0)
            if enabled and qbit is not None and tasks is not None:
                if snapshot:
                    if target > 0:
                        deleted += self._check_magic_retention(qbit, tasks, values)
                        paused = self._handle_excess(qbit, tasks, snapshot, values)
                        resumed = self._resume_target_paused(qbit, snapshot, values)
                        deleted += self._enforce_magic_space(qbit, tasks, values)
                pending = self.state.pending_replacements(1)
                if pending:
                    replacement_result = self._process_pending_replacements(
                        qbit,
                        tasks,
                        snapshot,
                        values,
                    )
                    replacement_completed = int(replacement_result.get("completed", 0) or 0)
                    replacement_failed = int(replacement_result.get("failed", 0) or 0)
                elif snapshot and snapshot.get("source_status") == "success":
                    if not candidates:
                        candidates = self.state.candidate_rows(100)
                    if not added:
                        added = self._add_candidates(qbit, tasks, snapshot, candidates, values)
                        if not added and bool(values.get("magic_replacement_enabled", False)):
                            replacement_result = self._start_replacement_if_available(
                                qbit,
                                tasks,
                                snapshot,
                                candidates,
                                values,
                            )
                            replacement_started = int(replacement_result.get("started", 0) or 0)
                if added:
                    self._set_status(last_message=f"已新增 {added} 个刷魔任务，等待网站更新")
                elif replacement_started:
                    self._set_status(last_message="已添加替换任务，等待网站快照验证")
                elif replacement_completed:
                    self._set_status(last_message=f"已完成 {replacement_completed} 个刷魔任务替换")
                elif replacement_failed:
                    self._set_status(last_message=f"有 {replacement_failed} 个替换任务未完成，详情见刷魔状态")
                else:
                    message = self._cycle_message(snapshot, paused, resumed, deleted, enabled)
                    self._set_status(last_message=message)
            elif not enabled:
                self._set_status(last_message="刷魔未启用")
            else:
                self._set_status(last_message="等待 qBittorrent 连接")
            self._set_status(
                running=False,
                last_finished=datetime.now(UTC).isoformat(timespec="seconds"),
                controller_state=self._controller_state,
            )
            return {
                "message": self._status.get("last_message", "刷魔检查完成"),
                "added": added,
                "paused": paused,
                "resumed": resumed,
                "deleted": deleted,
                "replacement_started": replacement_started,
                "replacement_completed": replacement_completed,
                "replacement_failed": replacement_failed,
                "snapshot": self._public_snapshot(snapshot),
            }
        except Exception:
            self._set_status(running=False, last_finished=datetime.now(UTC).isoformat(timespec="seconds"))
            raise

    def _sync_qbit(self, values: dict[str, Any], *, enabled: bool) -> tuple[Any, list[dict[str, Any]] | None]:
        if not enabled and not self.state.count():
            return None, None
        qbit = QBitClient(values)
        qbit.test_connection()
        tasks = qbit.tasks()
        self._last_qbit_total = len(tasks)
        self._last_qbit_free = self._safe_free_space(qbit)
        self._set_status(last_qbit_sync_at=datetime.now(UTC).isoformat(timespec="seconds"))
        if tasks:
            self._empty_confirmations = 0
            self.state.set_empty_confirmation_count(0)
        elif self.state.count():
            self._empty_confirmations += 1
            self.state.set_empty_confirmation_count(self._empty_confirmations)
        confirmation_limit = max(1, int(values.get("common_qbit_healthy_empty_confirmations", 3) or 3))
        result = self.state.reconcile(
            tasks,
            healthy=True,
            empty_confirmed=bool(not tasks and self._empty_confirmations >= confirmation_limit),
        )
        for record in result["removed"]:
            self.state.record_action(
                action_type="reconcile",
                snapshot_seq=self._last_snapshot_seq or None,
                qbit_hashes=[str(record.get("qbit_hash", ""))] if record.get("qbit_hash") else [],
                estimated_delta_a=float(record.get("candidate_a", 0) or 0),
                wait_until_unix=None,
                status="success",
                reason="qBittorrent 中已不存在",
                message=str(record.get("name", "")),
            )
            if record.get("qbit_hash"):
                self.note_removed_hash(str(record["qbit_hash"]), values)
        records = self.state.record_map()
        for task in tasks:
            torrent_hash = str(task.get("hash", "")).lower()
            record = records.get(torrent_hash)
            if record:
                self.state.record_metric(task, record.get("local_a"))
        self.state.purge_history(
            self._magic_history_retention_days(values),
        )
        self.state.purge_expired_cooldowns()
        return qbit, tasks

    def note_removed_hash(self, torrent_hash: str, values: Mapping[str, Any] | None = None) -> None:
        """Cool down a replacement candidate after its new task disappears."""

        normalized = str(torrent_hash or "").strip().lower()
        if not normalized:
            return
        active_values = values or self.settings.load()
        cooldown_hours = max(0, int(active_values.get(
            "magic_replacement_cooldown_hours",
            DEFAULT_MAGIC_REPLACEMENT_COOLDOWN_HOURS,
        ) or 0))
        if cooldown_hours <= 0:
            return
        for replacement in self.state.replacement_rows(limit=500):
            if str(replacement.get("status", "")) != "new_task_missing":
                continue
            if str(replacement.get("new_hash", "")).strip().lower() != normalized:
                continue
            self.state.set_cooldown(
                str(replacement.get("new_mteam_id", "")),
                cooldown_hours,
                "替换新任务已删除",
            )

    @staticmethod
    def _magic_history_retention_days(values: Mapping[str, Any]) -> int:
        """Keep enough local samples for stallDL detection and configured history."""

        configured = max(0, int(values.get("common_log_retention_days", 30) or 0))
        if configured == 0:
            return 0
        stall_minutes = max(0, int(values.get("common_stall_dl_timeout_minutes", 0) or 0))
        stall_days = math.ceil((stall_minutes * 60 * 2) / (24 * 60 * 60))
        return max(configured, 8, stall_days)

    def _safe_free_space(self, qbit: Any) -> int | None:
        try:
            return int(qbit.free_space())
        except Exception:
            return None

    def _fetch_site_snapshot(self, values: dict[str, Any]) -> dict[str, Any]:
        mt = MagicDriverFactory.create(values, "mteams")
        bonus_response = self._api_call(values, mt.get_magic_bonus)
        formula, formula_params, site_a, site_count, site_final = self._parse_formula_response(bonus_response)
        params = parameters_from_mapping(formula_params)
        user_responses: list[Any] = []
        local_error: Exception | None = None
        site_torrents: list[dict[str, Any]] = []
        try:
            first_response = self._api_call(values, mt.get_user_torrents, 1, 200)
            user_responses.append(first_response)
            site_torrents = self._normalize_user_torrents(first_response)
            total_pages = self._response_total_pages(first_response, len(site_torrents))
            for page in range(2, total_pages + 1):
                self._check_stopped()
                page_response = self._api_call(values, mt.get_user_torrents, page, 200)
                user_responses.append(page_response)
                site_torrents.extend(self._normalize_user_torrents(page_response))
        except Exception as exc:  # A remote final value is still useful for display.
            local_error = exc

        local_values: dict[str, Any] | None = None
        if site_torrents or site_count == 0:
            local_values = local_estimate(site_torrents, site_count, params=params)
        elif local_error is None:
            local_error = ApiError("M-Team 做种列表没有可计算的任务")
        current = final_formula_value(site_a, site_count, params)
        target = float(values.get("magic_target_bonus", 42) or 0)
        target_a = target_a_for_final_bonus(target, site_count, params)
        formula_target = max(0.0, target - count_bonus(site_count, params))
        snapshot = {
            "fetched_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "fetched_unix": time.time(),
            "site_a": site_a,
            "site_count": site_count,
            "site_final_bs": site_final,
            "formula_b": current["formula_b"],
            "count_b": current["count_b"],
            "target_final_b": target,
            "formula_target_b_estimate": formula_target,
            "target_a_estimate": target_a,
            "a_gap_estimate": max(0.0, (target_a or 0.0) - site_a) if target_a is not None else None,
            "pending_a": self._pending_a,
            "local_a": local_values.get("a") if local_values else None,
            "local_final_bs": local_values.get("final_b") if local_values else None,
            "a_delta": local_values.get("a") - site_a if local_values else None,
            "final_delta": local_values.get("final_b") - site_final if local_values else None,
            "local_valid_count": local_values.get("valid_count", 0) if local_values else 0,
            "local_invalid_count": local_values.get("invalid_count", 0) if local_values else 0,
            "source_status": "success" if local_error is None else "partial",
            "formula_params": formula_params,
            "raw": {"bonus": bonus_response, "user_torrents": user_responses},
        }
        stored = self.state.record_snapshot(snapshot)
        self._last_snapshot_seq = int(stored["snapshot_seq"])
        self._last_site_fetch_monotonic = time.monotonic()
        self._set_status(last_site_fetch_at=stored["fetched_at"])
        self._update_site_rows(site_torrents, stored["id"], params)
        previous = self.state.snapshots(2)
        previous_before_current = previous[1] if len(previous) > 1 else None
        self._update_controller_state(stored, previous_before_current, values)
        self._pending_a = 0.0
        if local_error is not None:
            self._record_error(local_error, message_prefix="本地魔力估算数据不可用")
        else:
            self._set_status(last_error="", last_error_at="", last_trace_id="", last_error_type="", last_traceback="")
        return stored

    def _update_site_rows(
        self,
        torrents: list[dict[str, Any]],
        snapshot_id: int,
        params: MagicFormulaParameters,
    ) -> None:
        now = datetime.now(UTC)
        for torrent in torrents:
            mteam_id = str(torrent.get("mteam_id", "")).strip()
            if not mteam_id:
                continue
            contribution = torrent_contribution(
                int(torrent.get("size_bytes", 0) or 0),
                torrent.get("created_at", ""),
                int(torrent.get("seeders", 0) or 0),
                now=now,
                params=params,
            )
            if contribution is not None:
                self.state.update_local_a(mteam_id, contribution)
            self.state.update_site_observation(
                mteam_id,
                seeders=integer(torrent.get("seeders")),
                leechers=integer(torrent.get("leechers")),
                snapshot_id=snapshot_id,
            )

    @staticmethod
    def _parse_formula_response(response: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any], float, int, float]:
        data = response.get("data") if isinstance(response.get("data"), dict) else response
        containers: list[Mapping[str, Any]] = []
        if isinstance(data, Mapping):
            containers.append(data)
            nested = data.get("formulaParams") or data.get("formula_params")
            if isinstance(nested, Mapping):
                containers.insert(0, nested)
        if isinstance(response, Mapping):
            containers.append(response)
        formula: dict[str, Any] = {}
        for container in containers:
            formula.update(container)
        params: dict[str, Any] = {}
        for container in containers:
            nested = container.get("formulaParams") or container.get("formula_params")
            if isinstance(nested, Mapping):
                params.update(nested)
        if not params:
            params = {
                key: formula[key]
                for key in (
                    "tzeroBonus", "nzeroBonus", "bzeroBonus", "lbonus",
                    "perseedingBonus", "seedingCountCap",
                )
                if key in formula
            }
        a = MagicService._first_number(formula, "a", "A")
        count = MagicService._first_number(formula, "count", "seedCount", "seedingCount")
        final = MagicService._first_number(formula, "finalBs", "finalBS", "final_b")
        if a is None or count is None or final is None:
            raise ApiError("M-Team 魔力接口缺少 a、count 或 finalBs")
        return formula, params, float(a), max(0, int(count)), float(final)

    @staticmethod
    def _first_number(mapping: Mapping[str, Any], *keys: str) -> float | None:
        for key in keys:
            value = number(mapping.get(key))
            if value is not None:
                return value
        return None

    @staticmethod
    def _normalize_user_torrents(response: Any) -> list[dict[str, Any]]:
        raw_items = MagicService._find_list(response)
        result: list[dict[str, Any]] = []
        for item in raw_items:
            if not isinstance(item, Mapping):
                continue
            torrent = item.get("torrent") if isinstance(item.get("torrent"), Mapping) else item
            status = torrent.get("status") if isinstance(torrent.get("status"), Mapping) else {}
            mteam_id = str(
                torrent.get("torrentId")
                or torrent.get("torrent_id")
                or torrent.get("id")
                or torrent.get("tid")
                or item.get("torrentId")
                or item.get("torrent_id")
                or item.get("id")
                or item.get("tid")
                or ""
            ).strip()
            size = parse_size_bytes(
                torrent.get("sizeBytes")
                or torrent.get("size")
                or torrent.get("torrentSize")
                or torrent.get("length")
                or item.get("sizeBytes")
                or item.get("size")
                or item.get("torrentSize")
                or item.get("length")
            )
            created = (
                torrent.get("createdDate")
                or torrent.get("publishDate")
                or torrent.get("created_at")
                or torrent.get("createdAt")
                or item.get("createdDate")
                or item.get("publishDate")
                or item.get("created_at")
                or item.get("createdAt")
                or ""
            )
            seeders = integer(
                torrent.get(
                    "seeders",
                    status.get("seeders", status.get("seeder", torrent.get("seeder", item.get("seeder", 0)))),
                )
            )
            leechers = integer(
                torrent.get(
                    "leechers",
                    status.get("leechers", status.get("leecher", torrent.get("leecher", item.get("leecher", 0)))),
                )
            )
            result.append({
                "mteam_id": mteam_id,
                "size_bytes": size,
                "created_at": str(created),
                "seeders": seeders or 0,
                "leechers": leechers or 0,
                "raw": dict(item),
            })
        return result

    @staticmethod
    def _find_list(value: Any, depth: int = 0) -> list[Any]:
        if depth > 4:
            return []
        if isinstance(value, list):
            return value
        if not isinstance(value, Mapping):
            return []
        for key in ("data", "rows", "records", "list", "torrentList", "torrents"):
            nested = value.get(key)
            if isinstance(nested, list):
                return nested
            found = MagicService._find_list(nested, depth + 1)
            if found:
                return found
        return []

    @staticmethod
    def _response_total_pages(response: Any, item_count: int) -> int:
        if not isinstance(response, Mapping):
            return 1
        data = response.get("data") if isinstance(response.get("data"), Mapping) else response
        if not isinstance(data, Mapping):
            return 1
        for key in ("totalPages", "pages", "pageCount", "total_pages"):
            parsed = integer(data.get(key))
            if parsed is not None and parsed > 0:
                return min(MAX_USER_TORRENT_PAGES, parsed)
        total = integer(data.get("total", data.get("totalCount")))
        page_size = integer(data.get("pageSize"), 200) or 200
        if total is not None and total > 0 and page_size > 0:
            return min(MAX_USER_TORRENT_PAGES, max(1, math.ceil(total / page_size)))
        return 1 if item_count else 1

    def _discover_candidates(self, values: dict[str, Any]) -> list[dict[str, Any]]:
        mt = MagicDriverFactory.create(values, "mteams")
        discounts = ["FREE"]
        if bool(values.get("magic_allow_2x_free", True)):
            discounts.append("_2X_FREE")
        raw_candidates: list[tuple[str, dict[str, Any], int]] = []
        history_due = self._candidate_history_due(values)
        for discount in discounts:
            self._check_stopped()
            requested_discount = discount
            try:
                result = self._api_call(
                    values,
                    mt.search_magic_candidates,
                    discount,
                    1,
                    200,
                )
            except ApiError:
                if discount != "_2X_FREE":
                    raise
                requested_discount = "FREE_2X"
                result = self._api_call(
                    values,
                    mt.search_magic_candidates,
                    requested_discount,
                    1,
                    200,
                )
            for item in result.get("items", []):
                if isinstance(item, dict):
                    raw_candidates.append((requested_discount, item, int(result.get("page", 1) or 1)))
            if history_due:
                history_page = self._next_history_page(int(result.get("total_pages", 0) or 0))
                if history_page > 1:
                    try:
                        history_result = self._api_call(
                            values,
                            mt.search_magic_candidates,
                            requested_discount,
                            history_page,
                            200,
                        )
                    except ApiError as exc:
                        self._record_error(exc, message_prefix="历史候选页读取失败")
                    else:
                        for item in history_result.get("items", []):
                            if isinstance(item, dict):
                                raw_candidates.append((discount, item, int(history_result.get("page", history_page) or history_page)))

        existing_ids = {str(row.get("mteam_id", "")) for row in self.state.rows()}
        preliminary: list[tuple[float, str, dict[str, Any], int]] = []
        for search_kind, item, page in raw_candidates:
            torrent_id = str(item.get("id", "")).strip()
            if not torrent_id or torrent_id in existing_ids or self.state.is_in_cooldown(torrent_id):
                continue
            discount = str(item.get("discount") or search_kind).upper()
            if discount not in ELIGIBLE_DISCOUNTS:
                continue
            created = item.get("created_at") or item.get("createdDate") or ""
            size = parse_size_bytes(item.get("size"))
            seeders = integer(item.get("seeders"), 0) or 0
            estimate = torrent_contribution(size or 0, created, max(1, seeders + 1)) if size is not None and parse_datetime(created) else None
            preliminary.append((float(estimate or 0), search_kind, item, page))
        preliminary.sort(key=lambda value: (
            -value[0],
            parse_size_bytes(value[2].get("size")) or 0,
        ))
        limit = max(0, int(values.get("magic_max_details_per_cycle", 5) or 0))
        detailed: list[dict[str, Any]] = []
        for _estimate, search_kind, item, page in preliminary[:limit]:
            self._check_stopped()
            torrent_id = str(item.get("id", ""))
            try:
                details = self._api_call(values, mt.get_torrent, torrent_id)
                candidate = mt.torrent_candidate(torrent_id, details)
                discount = str(candidate.discount or search_kind).upper()
                size = candidate.size_bytes or parse_size_bytes(item.get("size")) or 0
                created = candidate.published_at or str(item.get("created_at", ""))
                seeders = candidate.seeders or integer(item.get("seeders"), 0) or 0
                leechers = candidate.leechers or integer(item.get("leechers"), 0) or 0
                predicted = max(1, seeders + 1)
                estimate = torrent_contribution(size, created, predicted)
                if discount not in ELIGIBLE_DISCOUNTS or estimate is None or size <= 0:
                    continue
                size_gib = size / BYTES_PER_GIB
                detailed.append({
                    "mteam_id": torrent_id,
                    "name": candidate.name or str(item.get("name", "")),
                    "created_at": created,
                    "size_bytes": size,
                    "discount": discount,
                    "discount_end_at": candidate.discount_end_at or str(item.get("discount_end_at", "")),
                    "seeders": seeders,
                    "leechers": leechers,
                    "candidate_a_estimate": estimate,
                    "density": estimate / size_gib if size_gib > 0 else 0,
                    "last_checked_at": datetime.now(UTC).isoformat(timespec="seconds"),
                    "last_checked_unix": time.time(),
                    "search_kind": search_kind,
                    "cooldown_until": "",
                    "cooldown_until_unix": None,
                    "failure_reason": "",
                    "source_page": page,
                    "predicted_seeders": predicted,
                    "raw": {"search": item, "details": details},
                })
            except Exception as exc:
                base = {
                    "mteam_id": torrent_id,
                    "name": str(item.get("name", "")),
                    "created_at": str(item.get("created_at", "")),
                    "size_bytes": parse_size_bytes(item.get("size")) or 0,
                    "discount": str(item.get("discount") or search_kind).upper(),
                    "seeders": integer(item.get("seeders")),
                    "leechers": integer(item.get("leechers")),
                    "search_kind": search_kind,
                    "source_page": page,
                    "last_checked_at": datetime.now(UTC).isoformat(timespec="seconds"),
                    "last_checked_unix": time.time(),
                    "failure_reason": str(exc),
                    "raw": {"search": item},
                }
                self.state.upsert_candidate(base)
                cooldown = time.time() + max(0, int(values.get("magic_candidate_failure_cooldown_seconds", 86400) or 0))
                self.state.update_candidate_failure(torrent_id, str(exc), cooldown)
        for candidate in detailed:
            self.state.upsert_candidate(candidate)
        self._last_candidate_fetch_monotonic = time.monotonic()
        if history_due:
            self._last_candidate_history_monotonic = time.monotonic()
        self._set_status(last_candidate_fetch_at=datetime.now(UTC).isoformat(timespec="seconds"))
        return detailed

    def _add_candidates(
        self,
        qbit: Any,
        tasks: list[dict[str, Any]],
        snapshot: dict[str, Any],
        candidates: list[dict[str, Any]],
        values: dict[str, Any],
    ) -> int:
        if self._controller_state != "FILLING":
            return 0
        if snapshot.get("source_status") != "success":
            return 0
        snapshot_age = time.time() - float(snapshot.get("fetched_unix", 0) or 0)
        if snapshot_age > max(60, int(values.get("magic_max_site_snapshot_age_seconds", 600) or 600)):
            self._set_status(last_message="魔力快照已过期，暂停新增")
            return 0
        target_a = snapshot.get("target_a_estimate")
        site_a = number(snapshot.get("site_a"))
        if target_a is None or site_a is None:
            return 0
        gap = max(0.0, float(target_a) - float(site_a))
        if gap <= 0:
            return 0
        selected, selection_message = self._select_candidates(qbit, tasks, candidates, gap, values)
        if not selected:
            self._set_status(last_message=selection_message)
            return 0
        mt = MagicDriverFactory.create(values, "mteams")
        category = str(values.get("magic_category", "刷魔")).strip()
        tags = str(values.get("magic_tags", "刷魔")).strip()
        save_path = str(values.get(
            "common_save_path",
            values.get("magic_save_path", "/downloads"),
        )).strip()
        added_ids: list[str] = []
        added_hashes: list[str] = []
        estimated_delta = 0.0
        for candidate in selected:
            self._check_stopped()
            current_tasks = qbit.tasks()
            total_limit = max(1, int(values.get("common_max_total_tasks", DEFAULT_MAX_TOTAL_TASKS) or DEFAULT_MAX_TOTAL_TASKS))
            if len(current_tasks) >= total_limit:
                break
            torrent_id = str(candidate.get("mteam_id", ""))
            if any(str(task.get("name", "")).startswith(f"[{torrent_id}]") for task in current_tasks):
                continue
            try:
                self._check_candidate_capacity(qbit, current_tasks, candidate, values)
                url = self._api_call(values, mt.get_download_url, torrent_id)
                details = candidate.get("raw", {}).get("details") if isinstance(candidate.get("raw"), Mapping) else {}
                details = details if isinstance(details, Mapping) else {"name": candidate.get("name", "")}
                name = make_torrent_name(torrent_id, dict(details), category)
                response = qbit.add_torrent_url(url, category, tags, name, save_path)
                if response and response.lower() not in {"ok.", "ok"} and not response.startswith("{"):
                    raise ApiError(f"qBittorrent 添加刷魔任务返回异常：{response}")
                matched = find_added_task(qbit, name, prefix=f"[{torrent_id}]")
                qbit_hash = str(matched.get("hash", "")) if matched else ""
            except MagicStopped:
                raise
            except ApiError as exc:
                self._record_candidate_failure(candidate, exc, values)
                continue
            except WebAppError as exc:
                self._set_status(last_message=exc.message)
                break
            except Exception as exc:
                self._record_candidate_failure(candidate, exc, values)
                continue
            self.state.record_added(
                mteam_id=torrent_id,
                qbit_hash=qbit_hash,
                name=name,
                category=category,
                tags=tags,
                size_bytes=int(candidate.get("size_bytes", 0) or 0),
                discount=str(candidate.get("discount", "")),
                free_end_at=str(candidate.get("discount_end_at", "")),
                mteam_created_at=str(candidate.get("created_at", "")),
                seeders=integer(candidate.get("seeders")),
                leechers=integer(candidate.get("leechers")),
                candidate_a=number(candidate.get("candidate_a_estimate")),
                density=number(candidate.get("density")),
                snapshot_seq=int(snapshot.get("snapshot_seq", 0) or 0) or None,
                reason=f"网站 A 缺口 {gap:.3f}",
            )
            added_ids.append(torrent_id)
            if qbit_hash:
                added_hashes.append(qbit_hash)
            estimated_delta += float(candidate.get("candidate_a_estimate", 0) or 0)
            self._pending_a += float(candidate.get("candidate_a_estimate", 0) or 0)
        if added_ids:
            action_id = self.state.record_action(
                action_type="add",
                snapshot_seq=int(snapshot.get("snapshot_seq", 0) or 0) or None,
                qbit_hashes=added_hashes,
                estimated_delta_a=estimated_delta,
                wait_until_unix=time.time() + max(60, int(values.get("magic_snapshot_interval_seconds", 300) or 300)),
                status="pending_site",
                reason="补足网站 A 缺口",
                message=", ".join(added_ids),
            )
            self.state.set_pause_source(added_hashes, "none", action_id=action_id, reason="自动新增")
            self._controller_state = "WAIT_SITE"
            return len(added_ids)
        return 0

    def _record_candidate_failure(
        self,
        candidate: Mapping[str, Any],
        exc: Exception,
        values: Mapping[str, Any],
    ) -> None:
        torrent_id = str(candidate.get("mteam_id", "")).strip()
        if not torrent_id:
            return
        now = time.time()
        self.state.upsert_candidate({
            **dict(candidate),
            "last_checked_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "last_checked_unix": now,
            "failure_reason": str(exc),
        })
        cooldown = now + max(
            0,
            int(values.get("magic_candidate_failure_cooldown_seconds", 86400) or 0),
        )
        self.state.update_candidate_failure(torrent_id, str(exc), cooldown)

    def _eligible_candidate_rows(
        self,
        candidates: list[dict[str, Any]],
        values: Mapping[str, Any],
        existing_ids: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Apply the shared cached-candidate filters used by add and replace."""

        now = time.time()
        known_ids = existing_ids if existing_ids is not None else {
            str(row.get("mteam_id", "")) for row in self.state.rows()
        }
        min_size = float(values.get("magic_min_torrent_size_gb", 0.01) or 0)
        max_size = float(values.get("magic_max_torrent_size_gb", 150) or 0)
        free_remaining_hours = max(0, int(values.get("common_free_remaining_hours", 8) or 0))
        candidate_cache_seconds = max(
            60,
            int(values.get("magic_candidate_refresh_seconds", DEFAULT_MAGIC_CANDIDATE_CACHE_SECONDS) or 0),
            DEFAULT_MAGIC_CANDIDATE_CACHE_SECONDS,
        )
        eligible: list[dict[str, Any]] = []
        for candidate in candidates:
            torrent_id = str(candidate.get("mteam_id", "")).strip()
            discount = str(candidate.get("discount", "")).upper()
            size_gib = float(candidate.get("size_bytes", 0) or 0) / BYTES_PER_GIB
            cooldown = float(candidate.get("cooldown_until_unix", 0) or 0)
            end_at = parse_datetime(candidate.get("discount_end_at", ""))
            checked_at = float(candidate.get("last_checked_unix", 0) or 0)
            if not torrent_id or torrent_id in known_ids or discount not in ELIGIBLE_DISCOUNTS:
                continue
            if bool(candidate.get("cooldown_active")) or cooldown > now:
                continue
            if discount in TWO_X_DISCOUNTS and not bool(values.get("magic_allow_2x_free", True)):
                continue
            if size_gib < min_size or (max_size > 0 and size_gib > max_size):
                continue
            if end_at is not None and end_at.timestamp() <= now:
                continue
            if end_at is not None and end_at.timestamp() - now < free_remaining_hours * 3600:
                continue
            if checked_at <= 0 or now - checked_at > candidate_cache_seconds:
                continue
            if float(candidate.get("candidate_a_estimate", 0) or 0) <= 0:
                continue
            eligible.append(candidate)
        return eligible

    def _select_candidates(
        self,
        qbit: Any,
        tasks: list[dict[str, Any]],
        candidates: list[dict[str, Any]],
        gap: float,
        values: dict[str, Any],
    ) -> tuple[list[dict[str, Any]], str]:
        existing_ids = {str(row.get("mteam_id", "")) for row in self.state.rows()}
        eligible = self._eligible_candidate_rows(candidates, values, existing_ids)
        if not eligible:
            return [], "没有符合条件的免费候选"
        budget = self._replacement_budget(values)
        magic_total_bytes = int(budget["magic_used_bytes"])
        remaining_magic_space = budget["ordinary_remaining_bytes"]
        if remaining_magic_space is None:
            remaining_magic_space = math.inf
        total_limit = max(1, int(values.get("common_max_total_tasks", DEFAULT_MAX_TOTAL_TASKS) or DEFAULT_MAX_TOTAL_TASKS))
        remaining_slots = max(0, total_limit - len(tasks))
        if remaining_slots <= 0:
            return [], f"qBittorrent 任务数已达到 {total_limit}"
        free_space = self._last_qbit_free
        if free_space is None:
            free_space = self._safe_free_space(qbit)
        if free_space is None:
            return [], "无法读取 qBittorrent 剩余空间"
        min_free = float(values.get(
            "common_min_free_space_gb",
            values.get("magic_min_free_space_gb", DEFAULT_MAGIC_MIN_FREE_SPACE_GB),
        ) or 0) * BYTES_PER_GIB
        # qBittorrent 返回的是当前真实剩余空间。刷魔不能把用户任务占用的
        # 空间加回预算，否则新增后可能低于通用安全下限。
        remaining_physical = free_space - min_free
        if remaining_physical <= 0:
            return [], f"可用于刷魔的空间不足，剩余安全空间为 {format_bytes(max(0, remaining_physical))}"

        def order(candidate: dict[str, Any]) -> tuple[Any, ...]:
            return (
                -float(candidate.get("candidate_a_estimate", 0) or 0),
                -float(candidate.get("density", 0) or 0),
                int(candidate.get("size_bytes", 0) or 0),
                str(candidate.get("mteam_id", "")),
            )

        selected: list[dict[str, Any]] = []
        used_space = 0
        estimated = 0.0
        for candidate in sorted(eligible, key=order):
            if len(selected) >= min(remaining_slots, max(0, int(values.get("magic_max_add_per_cycle", 10) or 0))):
                break
            size = int(candidate.get("size_bytes", 0) or 0)
            if size > remaining_magic_space - used_space or size > remaining_physical - used_space:
                continue
            selected.append(candidate)
            used_space += size
            estimated += float(candidate.get("candidate_a_estimate", 0) or 0)
            if estimated >= gap:
                break
        if not selected:
            return [], "候选种子无法满足当前任务数和空间限制"
        if estimated < gap:
            return selected, f"候选不足，先添加 {len(selected)} 个任务"
        return selected, f"预计新增 A {estimated:.3f}，目标缺口 {gap:.3f}"

    def _check_candidate_capacity(
        self,
        qbit: Any,
        tasks: list[dict[str, Any]],
        candidate: dict[str, Any],
        values: dict[str, Any],
    ) -> None:
        total_limit = max(1, int(values.get("common_max_total_tasks", DEFAULT_MAX_TOTAL_TASKS) or DEFAULT_MAX_TOTAL_TASKS))
        if len(tasks) >= total_limit:
            raise WebAppError(f"qBittorrent 任务数已达到 {total_limit}")
        budget = self._replacement_budget(values)
        candidate_size = int(candidate.get("size_bytes", 0) or 0)
        ordinary_remaining = budget["ordinary_remaining_bytes"]
        if ordinary_remaining is not None and candidate_size > ordinary_remaining:
            raise WebAppError("刷魔任务已达到自动新增空间上限")
        free_space = self._safe_free_space(qbit)
        if free_space is None:
            raise WebAppError("无法读取 qBittorrent 剩余空间")
        min_free = float(values.get(
            "common_min_free_space_gb",
            values.get("magic_min_free_space_gb", DEFAULT_MAGIC_MIN_FREE_SPACE_GB),
        ) or 0) * BYTES_PER_GIB
        if free_space - candidate_size < min_free:
            raise WebAppError("qBittorrent 剩余空间低于刷魔安全下限")

    def _replacement_size_delta_limit(
        self,
        old_size_bytes: int,
        values: Mapping[str, Any],
        budget: Mapping[str, Any],
    ) -> int:
        limits = [
            int(float(values.get(
                "magic_replacement_max_size_delta_gb",
                DEFAULT_MAGIC_REPLACEMENT_MAX_SIZE_DELTA_GB,
            ) or 0) * BYTES_PER_GIB),
            int(max(0.0, float(old_size_bytes)) * max(0.0, float(values.get(
                "magic_replacement_max_size_growth_ratio",
                DEFAULT_MAGIC_REPLACEMENT_MAX_SIZE_GROWTH_RATIO,
            ) or 0))),
        ]
        reserve = budget.get("replacement_capacity_bytes")
        if reserve is not None:
            limits.append(max(0, int(reserve)))
        return max(0, min(limits))

    def _replacement_pair(
        self,
        qbit: Any,
        tasks: list[dict[str, Any]],
        snapshot: Mapping[str, Any],
        candidates: list[dict[str, Any]],
        values: Mapping[str, Any],
    ) -> dict[str, Any] | None:
        """Select the best one-for-one replacement pair for one snapshot."""

        if self._controller_state != "FILLING" or snapshot.get("source_status") != "success":
            return None
        snapshot_age = time.time() - float(snapshot.get("fetched_unix", 0) or 0)
        if snapshot_age > max(60, int(values.get("magic_max_site_snapshot_age_seconds", 600) or 600)):
            return None
        site_a = number(snapshot.get("site_a"))
        snapshot_id = int(snapshot.get("id", 0) or 0)
        snapshot_seq = int(snapshot.get("snapshot_seq", 0) or 0)
        if site_a is None or snapshot_id <= 0 or snapshot_seq <= 0:
            return None
        free_space = self._safe_free_space(qbit)
        if free_space is None:
            return None
        min_free = float(values.get(
            "common_min_free_space_gb",
            values.get("magic_min_free_space_gb", DEFAULT_MAGIC_MIN_FREE_SPACE_GB),
        ) or 0) * BYTES_PER_GIB
        total_limit = max(1, int(values.get("common_max_total_tasks", DEFAULT_MAX_TOTAL_TASKS) or DEFAULT_MAX_TOTAL_TASKS))
        if len(tasks) >= total_limit:
            return None
        budget = self._replacement_budget(values)
        max_space = budget.get("max_space_bytes")
        used_bytes = int(budget.get("magic_used_bytes", 0) or 0)
        params = parameters_from_mapping(snapshot.get("formula_params"))
        existing_ids = {str(row.get("mteam_id", "")) for row in self.state.rows()}
        eligible = self._eligible_candidate_rows(candidates, values, existing_ids)
        if not eligible:
            return None

        by_hash = {
            str(task.get("hash", "")).lower(): task
            for task in tasks
            if str(task.get("hash", "")).strip()
        }
        magic_rows = self.state.rows()
        old_items: list[dict[str, Any]] = []
        for row in magic_rows:
            torrent_hash = str(row.get("qbit_hash", "")).strip().lower()
            task = by_hash.get(torrent_hash)
            if not task or float(task.get("progress", 0) or 0) < 1:
                continue
            if str(row.get("pause_source", "none")) in {"manual", "replacement"}:
                continue
            task_state = str(task.get("state", "")).lower().replace("_", "")
            if task_state in {"paused", "pauseddl", "pausedup"}:
                continue
            if self.state.is_in_cooldown(str(row.get("mteam_id", ""))):
                continue
            if int(row.get("last_site_snapshot_id", 0) or 0) != snapshot_id:
                continue
            old_local_a = number(row.get("local_a"))
            old_size = int(row.get("size_bytes", 0) or 0)
            if old_local_a is None or old_local_a <= 0 or old_size <= 0:
                continue
            old_density = old_local_a / (old_size / BYTES_PER_GIB)
            if not math.isfinite(old_density) or old_density <= 0:
                continue
            old_items.append({
                "row": row,
                "task": task,
                "old_hash": str(task.get("hash", "")),
                "old_local_a": old_local_a,
                "old_size_bytes": old_size,
                "old_density": old_density,
            })
        if not old_items:
            return None

        pairs: list[dict[str, Any]] = []
        for candidate in eligible:
            torrent_id = str(candidate.get("mteam_id", "")).strip()
            new_size = int(candidate.get("size_bytes", 0) or 0)
            created_at = candidate.get("created_at", "")
            predicted_seeders = integer(candidate.get("predicted_seeders"), None)
            if predicted_seeders is None:
                predicted_seeders = max(1, (integer(candidate.get("seeders"), 0) or 0) + 1)
            new_local_a = torrent_contribution(
                new_size,
                created_at,
                max(1, predicted_seeders),
                params=params,
            )
            if new_local_a is None or new_local_a <= 0 or new_size <= 0:
                continue
            new_density = new_local_a / (new_size / BYTES_PER_GIB)
            if not math.isfinite(new_density) or new_density <= 0:
                continue
            for old in old_items:
                delta_a = new_local_a - old["old_local_a"]
                if delta_a <= 0:
                    continue
                density_gain = new_density / old["old_density"] - 1.0
                if density_gain < float(values.get(
                    "magic_replacement_min_density_gain",
                    DEFAULT_MAGIC_REPLACEMENT_MIN_DENSITY_GAIN,
                ) or 0):
                    continue
                delta_b = formula_base(site_a + delta_a, params) - formula_base(site_a, params)
                if delta_b < float(values.get(
                    "magic_replacement_min_delta_b",
                    DEFAULT_MAGIC_REPLACEMENT_MIN_DELTA_B,
                ) or 0):
                    continue
                size_delta = new_size - old["old_size_bytes"]
                if size_delta > self._replacement_size_delta_limit(old["old_size_bytes"], values, budget):
                    continue
                if max_space is not None and used_bytes + new_size > int(max_space):
                    continue
                if free_space - new_size < min_free:
                    continue
                pairs.append({
                    "old": old,
                    "candidate": candidate,
                    "new_local_a": new_local_a,
                    "new_density": new_density,
                    "delta_a": delta_a,
                    "density_gain_ratio": density_gain,
                    "delta_b_formula": delta_b,
                    "size_delta_bytes": size_delta,
                    "site_a": site_a,
                    "site_final_b": number(snapshot.get("site_final_bs")),
                    "site_count": integer(snapshot.get("site_count")),
                    "snapshot_id": snapshot_id,
                    "snapshot_seq": snapshot_seq,
                })
        if not pairs:
            return None
        pairs.sort(key=lambda pair: (
            -float(pair["delta_b_formula"]),
            -float(pair["density_gain_ratio"]),
            int(pair["size_delta_bytes"]),
            -float(pair["new_local_a"]),
            int(pair["candidate"].get("size_bytes", 0) or 0),
            str(pair["candidate"].get("mteam_id", "")),
        ))
        return pairs[0]

    def _start_replacement_if_available(
        self,
        qbit: Any,
        tasks: list[dict[str, Any]],
        snapshot: dict[str, Any],
        candidates: list[dict[str, Any]],
        values: dict[str, Any],
    ) -> dict[str, Any]:
        if self.state.pending_replacements(1):
            return {"started": 0}
        pair = self._replacement_pair(qbit, tasks, snapshot, candidates, values)
        if not pair:
            return {"started": 0}
        old = pair["old"]
        candidate = pair["candidate"]
        torrent_id = str(candidate.get("mteam_id", ""))
        category = str(values.get("magic_category", "刷魔")).strip()
        tags = str(values.get("magic_tags", "刷魔")).strip()
        save_path = str(values.get("common_save_path", values.get("magic_save_path", "/downloads"))).strip()
        details = candidate.get("raw", {}).get("details") if isinstance(candidate.get("raw"), Mapping) else {}
        details = details if isinstance(details, Mapping) else {"name": candidate.get("name", "")}
        name = make_torrent_name(torrent_id, dict(details), category)
        action_id = ""
        qbit_hash = ""
        try:
            current_tasks = qbit.tasks()
            if len(current_tasks) >= max(1, int(values.get("common_max_total_tasks", DEFAULT_MAX_TOTAL_TASKS) or DEFAULT_MAX_TOTAL_TASKS)):
                return {"started": 0}
            current_hashes = {str(task.get("hash", "")).lower() for task in current_tasks}
            if str(old["old_hash"]).lower() not in current_hashes:
                return {"started": 0}
            self._check_replacement_capacity(qbit, current_tasks, candidate, values)
            mt = MagicDriverFactory.create(values, "mteams")
            url = self._api_call(values, mt.get_download_url, torrent_id)
            response = qbit.add_torrent_url(url, category, tags, name, save_path)
            if response and response.lower() not in {"ok.", "ok"} and not response.startswith("{"):
                raise ApiError(f"qBittorrent 添加替换任务返回异常：{response}")
            matched = find_added_task(qbit, name, prefix=f"[{torrent_id}]")
            qbit_hash = str(matched.get("hash", "")) if matched else ""
            if not qbit_hash:
                raise ApiError("qBittorrent 添加替换任务后未找到任务 hash")
            now = time.time()
            interval = max(60, int(values.get("magic_snapshot_interval_seconds", DEFAULT_MAGIC_SITE_INTERVAL_SECONDS) or DEFAULT_MAGIC_SITE_INTERVAL_SECONDS))
            timeout = max(60, int(values.get(
                "magic_replacement_verify_timeout_seconds",
                DEFAULT_MAGIC_REPLACEMENT_VERIFY_TIMEOUT_SECONDS,
            ) or DEFAULT_MAGIC_REPLACEMENT_VERIFY_TIMEOUT_SECONDS))
            deadline = now + max(timeout, interval)
            action_id, replacement_id = self.state.record_replacement_start(
                old_mteam_id=str(old["row"].get("mteam_id", "")),
                new_mteam_id=torrent_id,
                old_hash=str(old["old_hash"]),
                new_hash=qbit_hash,
                name=name,
                category=category,
                tags=tags,
                size_bytes=int(candidate.get("size_bytes", 0) or 0),
                discount=str(candidate.get("discount", "")),
                free_end_at=str(candidate.get("discount_end_at", "")),
                mteam_created_at=str(candidate.get("created_at", "")),
                seeders=integer(candidate.get("seeders")),
                leechers=integer(candidate.get("leechers")),
                candidate_a=float(pair["new_local_a"]),
                density=float(pair["new_density"]),
                snapshot_seq=pair["snapshot_seq"],
                old_size_bytes=int(old["old_size_bytes"]),
                old_local_a=float(old["old_local_a"]),
                new_local_a=float(pair["new_local_a"]),
                delta_a=float(pair["delta_a"]),
                old_density=float(old["old_density"]),
                new_density=float(pair["new_density"]),
                density_gain_ratio=float(pair["density_gain_ratio"]),
                site_a_before=pair["site_a"],
                site_final_b_before=pair["site_final_b"],
                site_count_before=pair["site_count"],
                delta_b_formula=float(pair["delta_b_formula"]),
                validate_after_unix=now + interval,
                validation_min_snapshot_seq=pair["snapshot_seq"] + 1,
                validation_deadline_unix=deadline,
                reason=f"替换 {old['row'].get('mteam_id', '')}",
                action_message=f"{old['row'].get('mteam_id', '')} -> {torrent_id}",
            )
            self.state.set_pause_source([qbit_hash], "none", action_id=action_id, reason="替换任务等待验证")
            self._controller_state = "WAIT_SITE"
            return {
                "started": 1,
                "replacement_id": replacement_id,
                "old_mteam_id": str(old["row"].get("mteam_id", "")),
                "new_mteam_id": torrent_id,
            }
        except Exception as exc:
            if qbit_hash:
                try:
                    qbit.delete_torrent(qbit_hash, True)
                except Exception:
                    pass
                self.state.remove_hash(qbit_hash, mark_replacements=False)
            if action_id:
                self.state.update_action(action_id, status="error", message=str(exc))
            self._record_candidate_failure(candidate, exc, values)
            return {"started": 0, "message": str(exc)}

    def _check_replacement_capacity(
        self,
        qbit: Any,
        tasks: list[dict[str, Any]],
        candidate: Mapping[str, Any],
        values: Mapping[str, Any],
    ) -> None:
        total_limit = max(1, int(values.get("common_max_total_tasks", DEFAULT_MAX_TOTAL_TASKS) or DEFAULT_MAX_TOTAL_TASKS))
        if len(tasks) >= total_limit:
            raise WebAppError(f"qBittorrent 任务数已达到 {total_limit}")
        candidate_size = int(candidate.get("size_bytes", 0) or 0)
        budget = self._replacement_budget(values)
        max_space = budget.get("max_space_bytes")
        if max_space is not None and int(budget.get("magic_used_bytes", 0) or 0) + candidate_size > int(max_space):
            raise WebAppError("刷魔任务同时保留新旧任务时会超过空间上限")
        free_space = self._safe_free_space(qbit)
        if free_space is None:
            raise WebAppError("无法读取 qBittorrent 剩余空间")
        min_free = float(values.get(
            "common_min_free_space_gb",
            values.get("magic_min_free_space_gb", DEFAULT_MAGIC_MIN_FREE_SPACE_GB),
        ) or 0) * BYTES_PER_GIB
        if free_space - candidate_size < min_free:
            raise WebAppError("qBittorrent 剩余空间低于刷魔安全下限")

    def _process_pending_replacements(
        self,
        qbit: Any,
        tasks: list[dict[str, Any]],
        snapshot: dict[str, Any] | None,
        values: dict[str, Any],
    ) -> dict[str, int]:
        result = {"completed": 0, "failed": 0}
        pending = self.state.pending_replacements(20)
        if not pending:
            return result
        task_map = {
            str(task.get("hash", "")).lower(): task
            for task in tasks
            if str(task.get("hash", "")).strip()
        }
        snapshot_ok = bool(snapshot and snapshot.get("source_status") == "success")
        now = time.time()
        for replacement in pending:
            replacement_id = int(replacement.get("replacement_id", 0) or 0)
            old_hash = str(replacement.get("old_hash", "")).strip()
            new_hash = str(replacement.get("new_hash", "")).strip()
            old_task = task_map.get(old_hash.lower())
            new_task = task_map.get(new_hash.lower())
            if not old_task or not new_task:
                self._fail_replacement(
                    replacement,
                    qbit,
                    new_task,
                    "替换任务中的 qBittorrent 任务已不存在",
                    values,
                )
                result["failed"] += 1
                continue
            old_state = str(old_task.get("state", "")).lower().replace("_", "")
            old_records = self.state.record_map()
            old_record_for_state = old_records.get(old_hash.lower())
            old_pause_source = str(
                old_record_for_state.get("pause_source", "") if old_record_for_state else ""
            )
            if (
                old_state in {"paused", "pauseddl", "pausedup"}
                and old_pause_source != "target"
            ) or old_pause_source == "manual":
                self._fail_replacement(
                    replacement,
                    qbit,
                    new_task,
                    "旧任务已被用户暂停或改变状态，保留旧任务",
                    values,
                    status="old_task_changed",
                )
                result["failed"] += 1
                continue
            deadline = float(replacement.get("validation_deadline_unix", 0) or 0)
            if deadline and now > deadline:
                self._fail_replacement(
                    replacement,
                    qbit,
                    new_task,
                    "替换验证超时，保留旧任务",
                    values,
                )
                result["failed"] += 1
                continue
            if not snapshot_ok:
                continue
            snapshot_id = int(snapshot.get("id", 0) or 0)
            snapshot_seq = int(snapshot.get("snapshot_seq", 0) or 0)
            if snapshot_id <= 0 or snapshot_seq < int(replacement.get("validation_min_snapshot_seq", 0) or 0):
                continue
            validate_after = float(replacement.get("validate_after_unix", 0) or 0)
            if validate_after and now < validate_after:
                continue
            records = self.state.record_map()
            old_record = records.get(old_hash.lower())
            new_record = records.get(new_hash.lower())
            new_pause_source = str(new_record.get("pause_source", "") if new_record else "")
            if (
                str(new_task.get("state", "")).lower().replace("_", "") in {"paused", "pauseddl", "pausedup"}
                and new_pause_source not in {"target", "replacement"}
            ):
                self._fail_replacement(
                    replacement,
                    qbit,
                    new_task,
                    "新替换任务已被暂停，保留旧任务",
                    values,
                )
                result["failed"] += 1
                continue
            if not old_record or not new_record:
                self._fail_replacement(
                    replacement,
                    qbit,
                    new_task,
                    "替换任务的 SQLite 记录不完整，保留旧任务",
                    values,
                )
                result["failed"] += 1
                continue
            if float(old_task.get("progress", 0) or 0) < 1:
                self._fail_replacement(
                    replacement,
                    qbit,
                    new_task,
                    "旧任务尚未完成，保留旧任务",
                    values,
                    status="old_task_changed",
                )
                result["failed"] += 1
                continue
            if int(old_record.get("last_site_snapshot_id", 0) or 0) != snapshot_id or int(new_record.get("last_site_snapshot_id", 0) or 0) != snapshot_id:
                continue
            old_local_a = number(old_record.get("local_a"))
            new_local_a = number(new_record.get("local_a"))
            site_a = number(snapshot.get("site_a"))
            site_final_b = number(snapshot.get("site_final_bs"))
            if old_local_a is None or new_local_a is None or site_a is None or site_final_b is None:
                self._fail_replacement(
                    replacement,
                    qbit,
                    new_task,
                    "验证快照缺少可计算的魔力数据，保留旧任务",
                    values,
                )
                result["failed"] += 1
                continue
            old_size = int(old_record.get("size_bytes", 0) or 0)
            new_size = int(new_record.get("size_bytes", 0) or 0)
            if old_size <= 0 or new_size <= 0:
                self._fail_replacement(
                    replacement,
                    qbit,
                    new_task,
                    "验证任务缺少有效大小，保留旧任务",
                    values,
                )
                result["failed"] += 1
                continue
            old_density = old_local_a / (old_size / BYTES_PER_GIB)
            new_density = new_local_a / (new_size / BYTES_PER_GIB)
            delta_a = new_local_a - old_local_a
            params = parameters_from_mapping(snapshot.get("formula_params"))
            delta_b = formula_base(site_a + delta_a, params) - formula_base(site_a, params)
            density_gain = new_density / old_density - 1 if old_density > 0 else -1
            if (
                delta_a <= 0
                or delta_b < float(values.get("magic_replacement_min_delta_b", DEFAULT_MAGIC_REPLACEMENT_MIN_DELTA_B) or 0)
                or density_gain < float(values.get("magic_replacement_min_density_gain", DEFAULT_MAGIC_REPLACEMENT_MIN_DENSITY_GAIN) or 0)
            ):
                self._fail_replacement(
                    replacement,
                    qbit,
                    new_task,
                    f"验证后的收益增量或空间效率未达到设置值，ΔA={delta_a:.3f}，ΔB={delta_b:.3f}，效率提升={density_gain:.1%}",
                    values,
                )
                result["failed"] += 1
                continue
            required = max(1, min(3, int(values.get("magic_replacement_verify_snapshots", DEFAULT_MAGIC_REPLACEMENT_VERIFY_SNAPSHOTS) or 1)))
            last_snapshot_id = int(replacement.get("validation_snapshot_id", 0) or 0)
            success_count = int(replacement.get("validation_success_count", 0) or 0)
            if last_snapshot_id != snapshot_id:
                success_count += 1
                self.state.update_replacement(
                    replacement_id,
                    validation_success_count=success_count,
                    verified_old_local_a=old_local_a,
                    verified_new_local_a=new_local_a,
                    verified_delta_a=delta_a,
                    verified_delta_b_formula=delta_b,
                    site_final_b_after=site_final_b,
                    site_count_after=integer(snapshot.get("site_count")),
                    validation_snapshot_id=snapshot_id,
                    validated_at=datetime.now(UTC).isoformat(timespec="seconds"),
                    validated_unix=now,
                )
            if success_count < required:
                continue
            if str(old_record.get("pause_source", "none")) == "manual":
                self._fail_replacement(
                    replacement,
                    qbit,
                    new_task,
                    "旧任务已被用户暂停，保留旧任务",
                    values,
                )
                result["failed"] += 1
                continue
            try:
                qbit.delete_torrent(old_hash, True)
                self.state.remove_hash(old_hash, mark_replacements=False)
            except Exception as exc:
                reason = f"验证通过但删除旧任务失败：{exc}"
                self.state.update_replacement(
                    replacement_id,
                    status="pending_validation",
                    failure_reason=reason,
                )
                if replacement.get("action_id"):
                    self.state.update_action(str(replacement["action_id"]), status="pending_validation", message=reason)
                self._set_status(last_message=reason)
                result["failed"] += 1
                continue
            self.state.set_cooldown(
                str(replacement.get("old_mteam_id", "")),
                int(values.get("magic_replacement_cooldown_hours", DEFAULT_MAGIC_REPLACEMENT_COOLDOWN_HOURS) or 0),
                "质量替换完成",
                now,
            )
            self.state.update_replacement(
                replacement_id,
                status="completed",
                old_deleted_at=datetime.now(UTC).isoformat(timespec="seconds"),
                old_deleted_unix=now,
                failure_reason="",
            )
            if replacement.get("action_id"):
                self.state.update_action(
                    str(replacement["action_id"]),
                    status="success",
                    message=f"已验证并删除旧任务 {replacement.get('old_mteam_id', '')}",
                )
            result["completed"] += 1
        return result

    def _fail_replacement(
        self,
        replacement: Mapping[str, Any],
        qbit: Any,
        new_task: Mapping[str, Any] | None,
        reason: str,
        values: Mapping[str, Any],
        *,
        status: str = "validation_failed",
    ) -> None:
        new_hash = str(replacement.get("new_hash", "")).strip()
        if new_task and new_hash:
            state = str(new_task.get("state", "")).lower().replace("_", "")
            if state not in {"paused", "pauseddl", "pausedup"}:
                try:
                    qbit.pause_torrents([new_hash])
                    self.state.set_pause_source([new_hash], "replacement", reason=reason)
                except Exception as exc:
                    reason = f"{reason}；暂停新任务失败：{exc}"
        replacement_id = int(replacement.get("replacement_id", 0) or 0)
        self.state.update_replacement(
            replacement_id,
            status=status,
            validated_at=datetime.now(UTC).isoformat(timespec="seconds"),
            validated_unix=time.time(),
            failure_reason=reason,
        )
        action_id = str(replacement.get("action_id", "")).strip()
        if action_id:
            self.state.update_action(action_id, status="error", message=reason)
        self._set_status(last_message=reason)

    def _enforce_magic_space(self, qbit: Any, tasks: list[dict[str, Any]], values: dict[str, Any]) -> int:
        rows = self.state.rows()
        if not rows:
            return 0
        by_hash = {str(task.get("hash", "")).lower(): task for task in tasks if task.get("hash")}
        pending_hashes = self.state.pending_replacement_hashes()
        magic_total = sum(int(row.get("size_bytes", 0) or 0) for row in rows)
        max_space = float(values.get("magic_max_space_gb", DEFAULT_MAGIC_MAX_SPACE_GB) or 0) * BYTES_PER_GIB
        free_space = self._safe_free_space(qbit)
        min_free = float(values.get(
            "common_min_free_space_gb",
            values.get("magic_min_free_space_gb", DEFAULT_MAGIC_MIN_FREE_SPACE_GB),
        ) or 0) * BYTES_PER_GIB
        over_space = max_space > 0 and magic_total > max_space
        low_physical = free_space is not None and free_space < min_free
        if not over_space and not low_physical:
            return 0
        completed: list[tuple[float, int, dict[str, Any], dict[str, Any]]] = []
        for row in rows:
            torrent_hash = str(row.get("qbit_hash", "")).lower()
            task = by_hash.get(torrent_hash)
            if torrent_hash in pending_hashes or not task or float(task.get("progress", 0) or 0) < 1:
                continue
            contribution = float(row.get("local_a") or row.get("candidate_a") or 0)
            completed.append((contribution, -int(row.get("size_bytes", 0) or 0), row, task))
        deleted = 0
        for _contribution, _negative_size, row, task in sorted(completed):
            delete_limit = int(values.get(
                "magic_max_delete_per_cycle",
                DEFAULT_MAGIC_MAX_DELETE_PER_CYCLE,
            ) or 0)
            if delete_limit > 0 and deleted >= delete_limit:
                break
            torrent_hash = str(task.get("hash", ""))
            qbit.delete_torrent(torrent_hash, True)
            self.state.remove_hash(torrent_hash)
            action_id = self.state.record_action(
                action_type="delete",
                snapshot_seq=self._last_snapshot_seq or None,
                qbit_hashes=[torrent_hash],
                estimated_delta_a=-float(row.get("local_a") or row.get("candidate_a") or 0),
                wait_until_unix=None,
                status="success",
                reason="刷魔空间达到限制",
                message=str(row.get("name", "")),
            )
            deleted += 1
            self._set_status(last_message=f"已删除 1 个空间超限的刷魔任务，动作 {action_id}")
            magic_total -= int(row.get("size_bytes", 0) or 0)
            if not (max_space > 0 and magic_total > max_space) and not (free_space is not None and free_space < min_free):
                break
        return deleted

    def _check_magic_retention(
        self,
        qbit: Any,
        tasks: list[dict[str, Any]],
        values: dict[str, Any],
    ) -> int:
        """Delete only incomplete magic tasks that meet a common safety rule."""

        rows = self.state.record_map()
        now = time.time()
        history_window = max(
            3600 + 180,
            int(values.get("common_stall_dl_timeout_minutes", 0) or 0) * 60 + 180,
        )
        delete_limit = int(values.get(
            "magic_max_delete_per_cycle",
            DEFAULT_MAGIC_MAX_DELETE_PER_CYCLE,
        ) or 0)
        deleted = 0
        for task in tasks:
            if delete_limit > 0 and deleted >= delete_limit:
                break
            torrent_hash = str(task.get("hash", "")).strip()
            record = rows.get(torrent_hash.lower())
            if not record or float(task.get("progress", 0) or 0) >= 1:
                continue
            history = self.state.metrics_for_hash(torrent_hash, now - history_window)
            reason = self._magic_retention_reason(task, record, history, values, now)
            if not reason:
                continue
            qbit.delete_torrent(torrent_hash, True)
            self.state.record_action(
                action_type="delete",
                snapshot_seq=self._last_snapshot_seq or None,
                qbit_hashes=[torrent_hash],
                estimated_delta_a=-float(record.get("local_a") or record.get("candidate_a") or 0),
                wait_until_unix=None,
                status="success",
                reason=reason,
                message=str(task.get("name", record.get("name", ""))),
            )
            if reason.startswith("stallDL "):
                self.state.set_cooldown(
                    str(record.get("mteam_id", "")),
                    int(values.get("common_stall_dl_cooldown_hours", 0) or 0),
                    "stallDL",
                    now,
                )
            self.state.remove_hash(torrent_hash)
            self.note_removed_hash(torrent_hash, values)
            deleted += 1
        return deleted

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
            timeout_hours = int(values.get(
                "common_free_remaining_hours" if same_as_free else "common_incomplete_timeout_hours",
                0,
            ) or 0)
            if timeout_hours > 0 and now - cls._magic_task_added_at(task, record, now) >= timeout_hours * 3600:
                return f"未完成时间达到上限 {timeout_hours} 小时"

        stall_minutes = int(values.get("common_stall_dl_timeout_minutes", 0) or 0)
        stalled_seconds = cls._magic_stalled_seconds(history)
        if stall_minutes > 0 and stalled_seconds >= stall_minutes * 60:
            return f"stallDL 已持续 {stalled_seconds / 60:.1f} 分钟"
        return ""

    @staticmethod
    def _magic_task_added_at(task: Mapping[str, Any], record: Mapping[str, Any], now: float) -> float:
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

    def _handle_excess(self, qbit: Any, tasks: list[dict[str, Any]], snapshot: dict[str, Any], values: dict[str, Any]) -> int:
        final = number(snapshot.get("site_final_bs"))
        target = float(values.get("magic_target_bonus", 42) or 0)
        margin = float(values.get("magic_excess_pause_margin_bonus", 1.0) or 1.0)
        seq = int(snapshot.get("snapshot_seq", 0) or 0)
        if target <= 0 or final is None or final <= target + margin:
            self._high_snapshot_seq = None
            self._excess_handled_seq = None
            self.state.finish_pending_actions(
                "pause",
                "网站最终值连续超过目标",
                "observed",
            )
            return 0
        if self.state.has_pending_action("pause", "网站最终值连续超过目标"):
            self._controller_state = "HOLD"
            return 0
        if self._high_snapshot_seq is None:
            self._high_snapshot_seq = seq
            self._controller_state = "EXCESS_PENDING"
            return 0
        if self._high_snapshot_seq == seq or self._excess_handled_seq == seq:
            return 0
        rows = {str(row.get("qbit_hash", "")).lower(): row for row in self.state.rows()}
        choices = []
        for task in tasks:
            torrent_hash = str(task.get("hash", "")).lower()
            row = rows.get(torrent_hash)
            if not row or str(task.get("state", "")).lower() in {"paused", "pausedup", "pauseddl"}:
                continue
            contribution = float(row.get("local_a") or row.get("candidate_a") or 0)
            choices.append((contribution, torrent_hash, row))
        if not choices:
            self._excess_handled_seq = seq
            self._controller_state = "HOLD"
            return 0
        choices.sort(key=lambda item: (item[0], -int(item[2].get("size_bytes", 0) or 0)))
        pause_limit = int(values.get(
            "magic_max_delete_per_cycle",
            DEFAULT_MAGIC_MAX_DELETE_PER_CYCLE,
        ) or 0)
        selected = choices if pause_limit <= 0 else choices[:pause_limit]
        hashes = [item[1] for item in selected]
        qbit.pause_torrents(hashes)
        action_id = self.state.record_action(
            action_type="pause",
            snapshot_seq=seq,
            qbit_hashes=hashes,
            estimated_delta_a=-sum(item[0] for item in selected),
            wait_until_unix=time.time() + max(60, int(values.get("magic_snapshot_interval_seconds", 300) or 300)),
            status="pending_site",
            reason="网站最终值连续超过目标",
            message=", ".join(hashes),
        )
        self.state.set_pause_source(hashes, "target", action_id=action_id, reason="网站最终值超出目标")
        self._excess_handled_seq = seq
        self._controller_state = "HOLD"
        self._set_status(last_message=f"已暂停 {len(hashes)} 个超量刷魔任务")
        return len(hashes)

    def _resume_target_paused(self, qbit: Any, snapshot: dict[str, Any], values: dict[str, Any]) -> int:
        if self._controller_state != "FILLING":
            return 0
        hashes = self.state.resume_target_paused()
        if not hashes:
            return 0
        qbit.resume_torrents(hashes)
        self.state.clear_pause_source(hashes)
        self.state.record_action(
            action_type="resume",
            snapshot_seq=int(snapshot.get("snapshot_seq", 0) or 0) or None,
            qbit_hashes=hashes,
            estimated_delta_a=sum(
                float(row.get("local_a") or row.get("candidate_a") or 0)
                for row in self.state.rows()
                if str(row.get("qbit_hash", "")).lower() in {value.lower() for value in hashes}
            ),
            wait_until_unix=None,
            status="success",
            reason="网站最终值低于恢复阈值",
        )
        return len(hashes)

    def _update_controller_state(
        self,
        snapshot: dict[str, Any],
        previous: dict[str, Any] | None,
        values: dict[str, Any],
    ) -> None:
        target = float(values.get("magic_target_bonus", 42) or 0)
        final = number(snapshot.get("site_final_bs"))
        if target <= 0:
            self._controller_state = "OBSERVE"
        elif final is None:
            self._controller_state = "WAIT_SITE"
        elif final >= target + float(values.get("magic_stop_margin_bonus", 0.5) or 0.5):
            self._controller_state = "HOLD"
        elif final < target - float(values.get("magic_resume_gap_bonus", 1.0) or 1.0):
            self._controller_state = "FILLING"
        elif previous is None:
            self._controller_state = "HOLD"
        elif self._controller_state == "WAIT_SITE":
            self._controller_state = "HOLD"
        self._set_status(controller_state=self._controller_state)

    def _cycle_message(
        self,
        snapshot: dict[str, Any] | None,
        paused: int,
        resumed: int,
        deleted: int,
        enabled: bool,
    ) -> str:
        if not enabled:
            return "刷魔未启用"
        if snapshot is None:
            return "等待 M-Team 魔力快照"
        if paused or resumed or deleted:
            return f"检查完成，暂停 {paused} 个，恢复 {resumed} 个，删除 {deleted} 个"
        if self._controller_state == "HOLD":
            return "已达到目标，等待新快照"
        if self._controller_state == "WAIT_SITE":
            return "等待 M-Team 更新魔力值"
        return "检查完成，暂无任务变更"

    def _site_snapshot_due(self, values: dict[str, Any]) -> bool:
        interval = max(60, int(values.get("magic_snapshot_interval_seconds", DEFAULT_MAGIC_SITE_INTERVAL_SECONDS) or DEFAULT_MAGIC_SITE_INTERVAL_SECONDS))
        return self._last_site_fetch_monotonic <= 0 or time.monotonic() - self._last_site_fetch_monotonic >= interval

    def _candidate_refresh_due(self, values: dict[str, Any]) -> bool:
        interval = max(60, int(values.get("magic_candidate_refresh_seconds", DEFAULT_MAGIC_CANDIDATE_INTERVAL_SECONDS) or DEFAULT_MAGIC_CANDIDATE_INTERVAL_SECONDS))
        return self._last_candidate_fetch_monotonic <= 0 or time.monotonic() - self._last_candidate_fetch_monotonic >= interval

    def _candidate_history_due(self, values: dict[str, Any]) -> bool:
        interval = max(60, int(values.get(
            "magic_history_candidate_interval_seconds",
            DEFAULT_MAGIC_HISTORY_INTERVAL_SECONDS,
        ) or DEFAULT_MAGIC_HISTORY_INTERVAL_SECONDS))
        return (
            self._last_candidate_history_monotonic <= 0
            or time.monotonic() - self._last_candidate_history_monotonic >= interval
        )

    def _next_history_page(self, total_pages: int) -> int:
        available = [page for page in (2, 10, 25, 50) if page <= max(0, total_pages)]
        if not available:
            return 0
        page = available[self._candidate_history_index % len(available)]
        self._candidate_history_index += 1
        return page

    def _schedule_retry(self, values: dict[str, Any]) -> None:
        retry = max(0, int(values.get("magic_transient_failure_retry_seconds", 300) or 300))
        if retry <= 0:
            return
        self._last_site_fetch_monotonic = time.monotonic() - max(
            0,
            int(values.get("magic_snapshot_interval_seconds", DEFAULT_MAGIC_SITE_INTERVAL_SECONDS) or DEFAULT_MAGIC_SITE_INTERVAL_SECONDS) - retry,
        )
        self._last_candidate_fetch_monotonic = time.monotonic() - max(
            0,
            int(values.get("magic_candidate_refresh_seconds", DEFAULT_MAGIC_CANDIDATE_INTERVAL_SECONDS) or DEFAULT_MAGIC_CANDIDATE_INTERVAL_SECONDS) - retry,
        )

    def _api_call(self, values: dict[str, Any], method: Any, *args: Any, **kwargs: Any) -> Any:
        with self._api_lock:
            minimum = max(0.0, float(values.get("common_api_delay_min_seconds", values.get("brush_api_request_delay_min", 3)) or 0))
            maximum = max(minimum, float(values.get("common_api_delay_max_seconds", values.get("brush_api_request_delay_max", 5)) or minimum))
            if self._last_api_request_at:
                delay = random.uniform(minimum, maximum)
                remaining = delay - (time.monotonic() - self._last_api_request_at)
                if remaining > 0:
                    self._wait_or_stop(remaining)
            try:
                return method(*args, **kwargs)
            finally:
                self._last_api_request_at = time.monotonic()

    def _wait_or_stop(self, seconds: float) -> None:
        end = time.monotonic() + max(0.0, seconds)
        while True:
            remaining = end - time.monotonic()
            if remaining <= 0:
                return
            if self._stop.wait(min(0.5, remaining)):
                raise MagicStopped()

    def _check_stopped(self) -> None:
        if self._stop.is_set():
            raise MagicStopped()

    def _record_error(
        self,
        exc: Exception,
        message_prefix: str = "",
        *,
        record_message: bool = True,
    ) -> None:
        diagnostic = exception_diagnostics(exc)
        message = diagnostic["message"]
        if message_prefix:
            message = f"{message_prefix}：{message}"
        self._set_status(
            running=False,
            last_finished=datetime.now(UTC).isoformat(timespec="seconds"),
            last_error=message,
            last_error_at=diagnostic["error_at"],
            last_trace_id=diagnostic["trace_id"],
            last_error_type=diagnostic["error_type"],
            last_traceback=diagnostic["traceback"],
        )
        if record_message and self.message_store is not None:
            try:
                self.message_store.record_message(
                    source="刷魔",
                    event_type="background_error",
                    severity="error",
                    title=message_prefix or "刷魔后台错误",
                    message=message,
                    details="刷魔后台任务执行失败",
                    trace_id=diagnostic["trace_id"],
                    error_type=diagnostic["error_type"],
                    traceback_text=diagnostic["traceback"],
                )
            except Exception:
                pass  # Keep the background scheduler alive if message storage is unavailable.

    def _set_status(self, **updates: Any) -> None:
        with self._status_lock:
            previous_message = self._status.get("last_message", "")
            self._status.update(updates)
            new_message = str(updates.get("last_message", "") or "")
        if new_message and new_message != previous_message and self.message_store is not None:
            try:
                self.message_store.record_message(
                    source="刷魔",
                    event_type="status_update",
                    severity="info",
                    title="刷魔状态更新",
                    message=new_message,
                )
            except Exception:
                pass  # Notification storage must not interrupt the automation cycle.

    @staticmethod
    def _public_snapshot(snapshot: dict[str, Any] | None) -> dict[str, Any] | None:
        if not snapshot:
            return None
        return {
            key: value for key, value in snapshot.items()
            if key not in {"raw", "formula_params", "raw_json", "formula_params_json"}
        }

    @staticmethod
    def _public_candidates(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for candidate in candidates:
            item = {
                key: value for key, value in candidate.items()
                if key not in {"raw", "raw_json"}
            }
            discount = str(candidate.get("discount", "") or "").upper()
            end_at = parse_datetime(candidate.get("discount_end_at", ""))
            item["discount_display"] = format_discount(discount) if discount else ""
            item["discount_expired"] = bool(end_at and end_at.timestamp() <= time.time())
            created_at = parse_datetime(candidate.get("created_at", ""))
            item["age_weeks"] = (
                max(0.0, time.time() - created_at.timestamp()) / SECONDS_PER_WEEK
                if created_at else None
            )
            if (
                discount not in ELIGIBLE_DISCOUNTS
                or item.get("failure_reason")
                or item.get("cooldown_active")
                or item.get("discount_expired")
                or float(item.get("candidate_a_estimate", 0) or 0) <= 0
            ):
                continue
            result.append(item)
            if len(result) >= MAX_PUBLIC_MAGIC_CANDIDATES:
                break
        return result
