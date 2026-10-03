"""Background service that estimates and manages M-Team magic tasks."""

from __future__ import annotations

import math
import time
from datetime import UTC, datetime
from typing import Any, Mapping
from uuid import uuid4

from ..drivers import find_added_task
from ..download_admission import add_site_torrent
from ..errors import ApiError, WebAppError
from ..formatting import format_bytes, format_discount, make_torrent_name
from ..magic_score import BYTES_PER_GIB, parse_size_bytes, torrent_contribution
from .constants import (
    DEFAULT_MAGIC_MAX_DELETE_PER_CYCLE,
    DEFAULT_MAGIC_MIN_FREE_SPACE_GB,
    DEFAULT_MAX_TOTAL_TASKS,
)
from .policy import MagicPolicy


class MagicManual:
    def __init__(self, runtime, budget, run_lock):
        self.runtime = runtime
        self.settings = runtime.settings
        self.state = runtime.state
        self.budget = budget
        self._run_lock = run_lock
        self._manual_previews: dict[str, dict[str, Any]] = {}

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
        mt = self.runtime.site_factory(values)
        qbit = self.runtime.qbit_factory(values)
        qbit.test_connection()
        tasks = qbit.tasks()
        reconciliation = self.state.reconcile(tasks, healthy=True)
        for removed in reconciliation["removed"]:
            if removed.get("qbit_hash"):
                self.runtime.note_removed_hash(str(removed["qbit_hash"]), values)

        prefix = f"[{torrent_id}]"
        for existing in tasks:
            if str(existing.get("name", "")).startswith(prefix):
                raise WebAppError("qBittorrent 中已存在该 M-Team 种子")

        details = self.runtime._api_call(values, mt.detail, torrent_id)
        candidate = mt.torrent_candidate(torrent_id, details)
        size = int(candidate.size_bytes or parse_size_bytes(details.get("size")) or 0)
        if size <= 0:
            raise ApiError("M-Team 种子详情缺少有效大小")
        free_space = MagicPolicy._safe_free_space(qbit)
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

        budget = self.budget._replacement_budget(values)
        used_bytes = int(budget["magic_used_bytes"])
        max_space_bytes = budget["max_space_bytes"]
        used_after = used_bytes + size
        total_limit = max(
            1,
            int(
                values.get("common_max_total_tasks", DEFAULT_MAX_TOTAL_TASKS)
                or DEFAULT_MAX_TOTAL_TASKS
            ),
        )
        min_free = (
            float(
                values.get(
                    "common_min_free_space_gb",
                    values.get("magic_min_free_space_gb", DEFAULT_MAGIC_MIN_FREE_SPACE_GB),
                )
                or 0
            )
            * BYTES_PER_GIB
        )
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
            conflicts.append(
                {
                    "code": "magic_space",
                    "message": f"添加后刷魔任务占用将达到 {format_bytes(used_after)}，超过当前上限 {budget['max_space_display']}",
                }
            )
        if task_count_conflict:
            conflicts.append(
                {
                    "code": "task_count",
                    "message": f"添加后 qBittorrent 任务数将达到 {len(tasks) + 1}，超过上限 {total_limit}",
                }
            )
        if physical_conflict:
            conflicts.append(
                {
                    "code": "physical_space",
                    "message": f"添加后 qBittorrent 剩余空间将为 {format_bytes(max(0, free_after))}，低于安全下限 {format_bytes(min_free)}",
                }
            )
        if physical_data_conflict:
            conflicts.append(
                {
                    "code": "physical_data",
                    "message": "qBittorrent 当前剩余空间不足以容纳该任务大小",
                }
            )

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
            math.ceil(required_max_bytes / BYTES_PER_GIB * 10) / 10 if expand_allowed else None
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
            "expires_at": datetime.fromtimestamp(expires_unix, tz=UTC).isoformat(
                timespec="seconds"
            ),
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
            "|".join(
                str(task.get(key, "")) for key in ("hash", "name", "size", "progress", "state")
            )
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
        budget = self.budget._replacement_budget(values)
        projected_magic = int(budget["magic_used_bytes"]) + int(new_size)
        projected_free = int(free_space) - int(new_size)
        projected_count = len(tasks) + 1
        max_space = budget["max_space_bytes"]
        min_free = (
            float(
                values.get(
                    "common_min_free_space_gb",
                    values.get("magic_min_free_space_gb", DEFAULT_MAGIC_MIN_FREE_SPACE_GB),
                )
                or 0
            )
            * BYTES_PER_GIB
        )
        total_limit = max(
            1,
            int(
                values.get("common_max_total_tasks", DEFAULT_MAX_TOTAL_TASKS)
                or DEFAULT_MAX_TOTAL_TASKS
            ),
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
            if (
                torrent_hash in pending_hashes
                or not task
                or float(task.get("progress", 0) or 0) < 1
            ):
                continue
            contribution = float(row.get("local_a") or row.get("candidate_a") or 0)
            size = max(0, int(row.get("size_bytes", 0) or 0))
            choices.append((contribution, -size, torrent_hash, row, task))
        choices.sort(key=lambda value: (value[0], value[1], str(value[3].get("mteam_id", ""))))
        delete_limit = int(
            values.get("magic_max_delete_per_cycle", DEFAULT_MAGIC_MAX_DELETE_PER_CYCLE) or 0
        )
        selected: list[dict[str, Any]] = []
        for contribution, _negative_size, torrent_hash, row, task in choices:
            if delete_limit > 0 and len(selected) >= delete_limit:
                break
            size = max(0, int(row.get("size_bytes", 0) or 0))
            projected_magic -= size
            projected_free += size
            projected_count -= 1
            selected.append(
                {
                    "hash": str(task.get("hash", torrent_hash)),
                    "mteam_id": str(row.get("mteam_id", "")),
                    "name": str(row.get("name", task.get("name", ""))),
                    "size_bytes": size,
                    "size_display": format_bytes(size),
                    "local_a": contribution,
                    "local_a_display": f"{contribution:.3f}",
                    "reason": "添加手动刷魔任务后释放空间",
                }
            )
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
        url = self.runtime._api_call(values, mt.get_download_url, torrent_id)
        admission_values = dict(values)
        if mode == "expand":
            admission_values["magic_max_space_gb"] = context["new_max_space_gb"]
        elif mode == "cleanup":
            # The user confirmed temporary logical capacity while these owned
            # completed tasks are replaced. Physical and total-task limits
            # remain hard constraints in the shared coordinator.
            admission_values["magic_max_space_gb"] = context["used_after"] / BYTES_PER_GIB
        response = add_site_torrent(
            self.runtime, qbit=qbit, site_driver=mt, values=admission_values,
            torrent_id=torrent_id, size_bytes=context["size_bytes"],
            category=context["category"], tags=context["tags"], name=context["name"],
            save_path=context["save_path"], purpose="magic", url=url,
            check_cancelled=self.runtime._check_stopped,
            size_resolved=lambda actual_size: context.update(size_bytes=actual_size),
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
            snapshot_seq=self.runtime._last_snapshot_seq or None,
            reason="手动添加刷魔任务",
        )
        cleanup_items = context["cleanup"]["items"] if mode == "cleanup" else []
        action_id = self.state.record_action(
            action_type="manual_add",
            snapshot_seq=self.runtime._last_snapshot_seq or None,
            qbit_hashes=[qbit_hash] if qbit_hash else [],
            estimated_delta_a=float(context["estimate"] or 0),
            wait_until_unix=None,
            status="pending_cleanup" if cleanup_items else "success",
            reason="手动添加刷魔任务",
            message=(
                f"{torrent_id}；刷魔空间上限 {context['values'].get('magic_max_space_gb', 0)} GiB -> "
                f"{context['new_max_space_gb']} GiB"
                if mode == "expand"
                else torrent_id
            ),
        )
        if qbit_hash:
            self.state.set_pause_source([qbit_hash], "none", action_id=action_id, reason="手动添加")
        deleted_ids: list[str] = []
        try:
            for item in cleanup_items:
                cleanup_hash = str(item.get("hash", ""))
                current = next(
                    (
                        task
                        for task in refreshed
                        if str(task.get("hash", "")).lower() == cleanup_hash.lower()
                    ),
                    None,
                )
                if current is None:
                    raise WebAppError(f"预计删除的任务已不存在：{item.get('name', cleanup_hash)}")
                qbit.delete_torrent(cleanup_hash, True)
                self.state.remove_hash(cleanup_hash)
                self.runtime.note_removed_hash(cleanup_hash, values)
                deleted_ids.append(str(item.get("mteam_id", "")))
        except Exception as exc:
            self.state.update_action(action_id, status="error", message=str(exc))
            self.runtime._set_status(last_message="手动添加完成，但容量清理失败")
            raise
        if cleanup_items:
            self.state.update_action(
                action_id,
                status="success",
                message=f"{torrent_id}；删除 {', '.join(deleted_ids)}",
            )
        if token:
            self._manual_previews.pop(token, None)
        self.runtime._set_status(last_message=f"已手动添加刷魔任务 {torrent_id}")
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
