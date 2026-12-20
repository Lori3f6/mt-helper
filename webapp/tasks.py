"""User task operations and read models; scheduling belongs to feature workers."""

from __future__ import annotations

import secrets
import time
from datetime import UTC, datetime
from typing import Any

from .download_admission import DownloadAdmission, add_site_torrent
from .diagnostics import exception_diagnostics
from .brushing.existing import sync_existing_task
from .sites import MTEAM_SITE
from .errors import ApiError, TorrentAlreadyExists, WebAppError
from .formatting import format_bytes, format_discount, make_torrent_name, to_int
from .settings_schema import is_qbit_configured
from .storage.brush import BRUSH_MANAGEMENT_LOCK
from .task_snapshot import TaskSnapshot


class TaskService:
    def __init__(
        self,
        settings,
        bt_client,
        site_driver,
        brush_state,
        magic_state,
        on_magic_removed,
        record_info,
        brush_states=None,
        on_qbit_connected=None,
    ):
        self.settings = settings
        self._bt_client = bt_client
        self._site_driver = site_driver
        self.brush_state = brush_state
        self._brush_states = brush_states or (lambda: {"mteam-default": brush_state})
        self.magic_state = magic_state
        self._on_magic_removed = on_magic_removed
        self._record_info_message = record_info
        self._on_qbit_connected = on_qbit_connected or (lambda values: None)
        self.snapshot = TaskSnapshot(bt_client)
        self.download_admission = None
        self._bulk_delete_previews = {}

    def preview_delete_brush_tasks(self, site_id, keep_protected=True, delete_files=True):
        if not isinstance(site_id, str) or not isinstance(keep_protected, bool) or not isinstance(delete_files, bool):
            raise WebAppError("请指定站点及有效的删除选项")
        with BRUSH_MANAGEMENT_LOCK:
            site = self.settings.load().get("site_configs", {}).get(site_id)
            store = self._brush_states().get(site_id)
            if not site or site.get("deleted") or store is None:
                raise WebAppError("站点不存在", 404)
            client = self._bt_client()
            client.test_connection()
            tasks = {str(t.get("hash", "")).lower(): t for t in client.list_tasks()}
            store.refresh_protection(list(tasks.values()))
            rows = [r for r in store.rows() if str(r.get("qbit_hash", "")).lower() in tasks]
            selected = [r for r in rows if not keep_protected or not r.get("protected")]
            token = secrets.token_urlsafe(32)
            now = time.monotonic()
            self._bulk_delete_previews = {k: v for k, v in self._bulk_delete_previews.items() if v["expires"] > now}
            if len(self._bulk_delete_previews) >= 50:
                self._bulk_delete_previews.pop(next(iter(self._bulk_delete_previews)))
            self._bulk_delete_previews[token] = {
                "site_id": site_id, "hashes": [str(r["qbit_hash"]).lower() for r in selected],
                "keep_protected": keep_protected, "delete_files": delete_files, "expires": now + 300,
                "client_id": DownloadAdmission.client_id(self.settings.load()),
            }
            return {"confirmation_token": token, "site_id": site_id, "site_name": site.get("name", site_id),
                    "count": len(selected), "protected_count": sum(bool(r.get("protected")) for r in rows),
                    "skipped_count": len(rows) - len(selected), "delete_files": delete_files,
                    "keep_protected": keep_protected}

    def delete_all_brush_tasks(self, token, confirmation, *, stop_site):
        if not isinstance(token, str) or confirmation != "删除":
            raise WebAppError("请输入“删除”进行二次确认")
        with BRUSH_MANAGEMENT_LOCK:
            plan = self._bulk_delete_previews.pop(token, None)
            if not plan or plan["expires"] <= time.monotonic():
                raise WebAppError("删除确认已失效，请重新选择站点并确认", 409)
            if plan["client_id"] != DownloadAdmission.client_id(self.settings.load()):
                raise WebAppError("qBittorrent 连接配置已变化，请重新确认删除范围", 409)
        # Stop outside the management lock: cancellation must be able to release
        # a running brush operation before deletion acquires that lock.
        stop_site(plan["site_id"])
        deleted, skipped, failures = [], [], []
        try:
            with BRUSH_MANAGEMENT_LOCK:
                store = self._brush_states().get(plan["site_id"])
                if store is None:
                    raise WebAppError("站点不存在", 404)
                client = self._bt_client()
                client.test_connection()
                for torrent_hash in plan["hashes"]:
                    # Never expand the confirmed snapshot to newly added tasks.
                    # Recheck external category changes before each request.
                    tasks = {str(t.get("hash", "")).lower(): t for t in client.list_tasks()}
                    store.refresh_protection(list(tasks.values()))
                    row = next((r for r in store.rows() if str(r.get("qbit_hash", "")).lower() == torrent_hash), None)
                    if (torrent_hash not in tasks or row is None
                            or plan["keep_protected"] and row.get("protected")):
                        skipped.append(torrent_hash)
                        continue
                    try:
                        client.delete_torrent(torrent_hash, plan["delete_files"])
                    except Exception as exc:
                        diagnostic = exception_diagnostics(exc)
                        failures.append({"hash": torrent_hash, "error": diagnostic["message"],
                                         "diagnostic": diagnostic})
                        break
                    deleted.append(torrent_hash)
                    store.remove_hash(torrent_hash)
        finally:
            self.snapshot.invalidate()
        message = f"已停用本站刷流，已发送 {len(deleted)} 个任务的删除请求"
        if skipped:
            message += f"，跳过 {len(skipped)} 个已保留、已移除或不再归属本站的任务"
        if failures:
            message += "；删除遇到错误已停止：" + failures[0]["error"]
        self._record_info_message(source="任务管理", event_type="bulk_deleted", title="本站刷流任务批量删除",
                                  message=message, payload={"site_id": plan["site_id"], "hashes": deleted,
                                  "delete_files": plan["delete_files"], "keep_protected": plan["keep_protected"],
                                  "skipped": skipped, "failures": failures})
        return {"message": message, "deleted_count": len(deleted), "skipped_count": len(skipped), "failures": failures}

    def qbit_free_space(self) -> dict[str, Any]:
        values = self.settings.load()
        if not is_qbit_configured(values):
            return {"available": False}
        try:
            client = self._bt_client(values)
            client.test_connection()
            self._on_qbit_connected(values)
            free_space = int(client.free_space())
        except Exception:
            return {"available": False}
        return {"available": True, "free_space_bytes": max(0, free_space)}

    def reannounce_tasks(self, hashes: list[Any]) -> dict[str, Any]:
        if not isinstance(hashes, list) or not hashes:
            raise WebAppError("请至少选择一个任务")
        selected = list(
            dict.fromkeys(str(value).strip().lower() for value in hashes if str(value).strip())
        )
        if not selected or len(selected) > 1000:
            raise WebAppError("一次最多可选择 1000 个任务")
        values = self.settings.load()
        if not is_qbit_configured(values):
            raise WebAppError("请先配置 qBittorrent")
        client = self._bt_client(values)
        client.test_connection()
        task_names = {
            str(task.get("hash", "")).strip().lower(): str(task.get("name", ""))
            for task in client.list_tasks()
            if str(task.get("hash", "")).strip()
        }
        missing = [torrent_hash for torrent_hash in selected if torrent_hash not in task_names]
        if missing:
            raise WebAppError("部分任务已不在 qBittorrent 列表中，请刷新后重试", 404)
        client.reannounce_torrents(selected)
        self.snapshot.invalidate()
        task_names_text = "、".join(
            task_names[torrent_hash] or torrent_hash[:12] for torrent_hash in selected
        )
        self._record_info_message(
            source="任务管理",
            event_type="manual_reannounce",
            title="已发送 tracker reannounce 请求",
            message=f"已为 {len(selected)} 个任务重新汇报 tracker：{task_names_text}",
            payload={
                "hashes": selected,
                "task_names": [task_names[torrent_hash] for torrent_hash in selected],
            },
        )
        return {"message": f"已为 {len(selected)} 个任务发送 reannounce 请求", "hashes": selected}

    def reannounce_info(self, hashes: list[Any]) -> dict[str, Any]:
        if not isinstance(hashes, list):
            raise WebAppError("任务 hash 列表格式无效")
        selected = list(
            dict.fromkeys(str(value).strip().lower() for value in hashes if str(value).strip())
        )
        if len(selected) > 100:
            raise WebAppError("一次最多读取 100 个任务的 reannounce 间隔")
        values = self.settings.load()
        if not is_qbit_configured(values):
            raise WebAppError("请先配置 qBittorrent")
        client = self._bt_client(values)
        client.test_connection()
        properties = getattr(client, "torrent_properties", None)
        result: dict[str, int | None] = {}
        for torrent_hash in selected:
            seconds = None
            if callable(properties):
                try:
                    raw = properties(torrent_hash).get("reannounce")
                    parsed = int(raw)
                    if parsed >= 0:
                        seconds = parsed
                except Exception:
                    pass
            result[torrent_hash] = seconds
        return {"reannounce_seconds": result}

    def task_peer_stats(self, hashes: list[Any]) -> dict[str, dict[str, int]]:
        if not isinstance(hashes, list):
            raise WebAppError("任务 hash 列表格式无效")
        if any(str(value).strip().lower() == "all" or "|" in str(value) for value in hashes):
            raise WebAppError("任务 hash 列表包含无效值")
        selected = list(
            dict.fromkeys(
                str(value).strip().lower()
                for value in hashes
                if str(value).strip()
            )
        )
        if len(selected) > 100:
            raise WebAppError("一次最多读取 100 个任务的 peer 状态")
        if not selected:
            return {}
        values = self.settings.load()
        if not is_qbit_configured(values):
            raise WebAppError("请先配置 qBittorrent")
        client = self._bt_client(values)
        client.test_connection()
        read_stats = getattr(client, "task_peer_stats", None)
        if callable(read_stats):
            return read_stats(selected)
        # Compatibility fallback for clients that expose only the task list.
        requested = set(selected)
        return {
            torrent_hash: {
                "seeders": max(0, to_int(task.get("num_seeds"))),
                "peers": max(0, to_int(task.get("num_leechs"))),
            }
            for task in client.list_tasks()
            if (torrent_hash := str(task.get("hash", "")).strip().lower()) in requested
        }

    def list_tasks(
        self, page: int = 1, page_size: int = 20, group: str | None = None
    ) -> dict[str, Any]:
        page = max(1, int(page))
        page_size = min(100, max(1, int(page_size)))
        values = self.settings.load()
        if not is_qbit_configured(values):
            group_name = str(group or "").strip().lower()
            return {
                "items": [],
                "brush_items": [],
                "magic_items": [],
                "other_items": [],
                "brush_total": 0,
                "magic_total": 0,
                "other_total": 0,
                "page": page,
                "page_size": page_size,
                "total": 0,
                "total_pages": 0,
                "group": group_name or "all",
                "qbit_status": {"configured": False, "connected": False, "stats_available": False},
            }
        tasks, qbit_status = self.snapshot.get(values)
        self._on_qbit_connected(values)
        # Classify brush tasks directly from qBittorrent tags/category per site,
        # while enriching with tracked brush_torrents metadata when present.
        tracked_brush_records = {}
        site_names = {
            site_id: site.get("name", site_id)
            for site_id, site in values.get("site_configs", {}).items()
        }
        for site_id, store in self._brush_states().items():
            store.refresh_protection(tasks)
            for row in store.rows():
                torrent_hash = str(row.get("qbit_hash", "")).lower()
                if torrent_hash:
                    tracked_brush_records[torrent_hash] = {
                        **row, "site_id": site_id, "site_name": site_names.get(site_id, site_id),
                        "site_deleted": bool(values.get("site_configs", {}).get(site_id, {}).get("deleted"))
                    }
        magic_records = self.magic_state.record_map()
        magic_hashes = set(magic_records)
        site_rules = self._qbit_site_brush_rules(values)
        brush_records = {}
        for item in tasks:
            torrent_hash = str(item.get("hash", "")).lower()
            if not torrent_hash or torrent_hash in magic_hashes:
                continue
            matched = self._classify_qbit_brush_site(
                item, site_rules, tracked_brush_records.get(torrent_hash)
            )
            if matched is not None:
                brush_records[torrent_hash] = matched
        brush_hashes = set(brush_records)
        replacement_records = self.magic_state.replacement_rows(limit=500)
        replacements_by_hash: dict[str, dict[str, Any]] = {}
        for replacement in replacement_records:
            for key in ("old_hash", "new_hash"):
                torrent_hash = str(replacement.get(key, "") or "").strip().lower()
                if torrent_hash:
                    replacements_by_hash.setdefault(torrent_hash, replacement)

        def view(item: dict[str, Any], origin: str) -> dict[str, Any]:
            torrent_hash = str(item.get("hash", "")).lower()
            record = (
                magic_records.get(torrent_hash)
                if origin == "magic"
                else brush_records.get(torrent_hash)
            )
            replacement = replacements_by_hash.get(torrent_hash) if origin == "magic" else None
            return self._task_view(
                item,
                origin == "brush",
                record,
                origin == "magic",
                replacement,
            )

        brush_tasks = [item for item in tasks if str(item.get("hash", "")).lower() in brush_hashes]
        magic_tasks = [item for item in tasks if str(item.get("hash", "")).lower() in magic_hashes]
        managed_hashes = brush_hashes | magic_hashes
        other_tasks = [
            item for item in tasks if str(item.get("hash", "")).lower() not in managed_hashes
        ]
        group_name = str(group or "").strip().lower()
        grouped_tasks = {
            "brush": brush_tasks,
            "magic": magic_tasks,
            "other": other_tasks,
        }
        selected_tasks = grouped_tasks.get(group_name, tasks)
        total = len(selected_tasks)
        start = (page - 1) * page_size
        items = [
            view(
                item,
                "magic"
                if str(item.get("hash", "")).lower() in magic_hashes
                else "brush"
                if str(item.get("hash", "")).lower() in brush_hashes
                else "other",
            )
            for item in selected_tasks[start : start + page_size]
        ]
        return {
            "items": items,
            "brush_items": [view(item, "brush") for item in brush_tasks],
            "magic_items": [view(item, "magic") for item in magic_tasks],
            "other_items": [view(item, "other") for item in other_tasks],
            "brush_total": len(brush_tasks),
            "magic_total": len(magic_tasks),
            "other_total": len(other_tasks),
            "page": page,
            "page_size": page_size,
            "total": total,
            "total_pages": (total + page_size - 1) // page_size if total else 0,
            "group": group_name or "all",
            "qbit_status": qbit_status,
        }

    def list_categories(self) -> list[dict[str, Any]]:
        values = self.settings.load()
        if not is_qbit_configured(values):
            return []
        client = self._bt_client(values)
        client.test_connection()
        categories = client.list_categories()
        return [
            {
                "name": name,
                "save_path": value.get("savePath", "") if isinstance(value, dict) else "",
            }
            for name, value in sorted(categories.items())
        ]

    def search(self, keyword: str, page: int = 1) -> dict[str, Any]:
        keyword = keyword.strip()
        if not keyword:
            raise WebAppError("搜索关键词不能为空")
        result = self._site_driver().search(keyword, max(1, int(page)))
        for item in result["items"]:
            item["size_display"] = format_bytes(item.get("size"))
            item["discount_display"] = format_discount(item.get("discount"))
        return result

    def add_torrent(self, torrent_id: str, category: str | None = None) -> dict[str, Any]:
        torrent_id = torrent_id.strip()
        if not torrent_id.isdigit():
            raise WebAppError("M-Team 种子 ID 必须是数字")
        values = self.settings.load()
        selected_category = (
            category if category is not None else values["qbit_default_category"]
        ).strip()
        tags = str(values.get("qbit_default_tags", "")).strip()
        mt = self._site_driver(values)
        details = mt.detail(torrent_id)
        name = make_torrent_name(torrent_id, details, selected_category)
        qbit = self._bt_client(values)
        qbit.test_connection()
        def existing_result(existing: dict[str, Any]) -> dict[str, Any]:
            candidate = MTEAM_SITE.normalize_candidate(torrent_id, details)
            if self.download_admission is not None:
                synced = self.download_admission.sync_existing_brush_task(
                    self.brush_state, existing, torrent_id, candidate=candidate,
                )
            else:
                owners = [row for state in self._brush_states().values() for row in state.rows()]
                owners.extend(self.magic_state.rows())
                synced = sync_existing_task(self.brush_state, existing, torrent_id, candidate=candidate, owners=owners)
            self.snapshot.invalidate()
            existing_name = existing.get("name", name)
            self._record_info_message(
                source="任务管理", event_type="add_existing", title="任务已存在",
                message="已有任务已同步到刷流记录" if synced else f"qBittorrent 中已存在种子 {torrent_id}",
                payload={"mteam_id": torrent_id, "name": existing_name, "synced_to_brush": synced},
            )
            return {"already_exists": True, "synced_to_brush": synced,
                    "name": existing_name, "hash": existing.get("hash", "")}

        known_hashes = {str(row.get("qbit_hash") or "").lower() for row in self.brush_state.rows()
                        if str(row.get("mteam_id")) == torrent_id and row.get("qbit_hash")}
        for existing in qbit.list_tasks():
            if (str(existing.get("hash") or "").lower() in known_hashes or
                    str(existing.get("name", "")).startswith(f"[{torrent_id}]")
                    and MTEAM_SITE.matches_task(existing, values)):
                return existing_result(existing)
        url = mt.get_download_url(torrent_id)
        try:
            response = add_site_torrent(
                self, qbit=qbit, site_driver=mt, values=values, torrent_id=torrent_id,
                size_bytes=to_int(details.get("size")), category=selected_category,
                tags=tags, name=name, purpose="manual", url=url,
            )
        except TorrentAlreadyExists as exc:
            return existing_result(exc.task)
        self.snapshot.invalidate()
        if response and response.lower() not in {"ok.", "ok"} and not response.startswith("{"):
            raise ApiError(f"qBittorrent 添加任务返回异常：{response}")
        self._record_info_message(
            source="任务管理",
            event_type="added",
            title="添加任务",
            message=f"已将种子 {name} 添加到 qBittorrent",
            payload={"mteam_id": torrent_id, "name": name, "category": selected_category},
        )
        return {
            "already_exists": False,
            "id": torrent_id,
            "name": name,
            "category": selected_category,
            "size_display": format_bytes(details.get("size")),
            "discount_display": format_discount(
                (details.get("status") or {}).get("discount")
                if isinstance(details.get("status"), dict)
                else details.get("discount")
            ),
        }

    def protect_brush_tasks(self, hashes: list[Any], protected: bool) -> dict[str, Any]:
        if not isinstance(hashes, list) or not hashes or len(hashes) > 1000 or not isinstance(protected, bool):
            raise WebAppError("请选择 1 至 1000 个刷流任务，并指定保留状态")
        selected = {str(value).strip().lower() for value in hashes}
        with BRUSH_MANAGEMENT_LOCK:
            client = self._bt_client()
            client.test_connection()
            tasks = {str(task.get("hash", "")).lower(): task for task in client.list_tasks()}
            owners = {str(row.get("qbit_hash", "")).lower(): store
                      for store in self._brush_states().values() for row in store.rows()}
            if any(value not in tasks or value not in owners for value in selected):
                raise WebAppError("部分刷流任务不存在，请刷新后重试", 404)
            for value in selected:
                owners[value].set_protected(value, protected, str(tasks[value].get("category", "")))
        self.snapshot.invalidate()
        return {"message": "已保留所选任务，退出自动清理和刷流空间统计" if protected else "已恢复所选任务的刷流管理"}

    def set_category(self, torrent_hash: str, category: str) -> dict[str, Any]:
        if not torrent_hash.strip():
            raise WebAppError("任务 hash 不能为空")
        client = self._bt_client()
        client.test_connection()
        with BRUSH_MANAGEMENT_LOCK:
            client.set_category(torrent_hash.strip(), category.strip())
            for store in self._brush_states().values():
                store.update_category(torrent_hash.strip(), category.strip(), user_initiated=True)
        self.snapshot.invalidate()
        self.magic_state.update_category(torrent_hash.strip(), category.strip())
        self._record_info_message(
            source="任务管理",
            event_type="category_changed",
            title="任务分类已更新",
            message=f"已将任务 {torrent_hash} 的分类更新为 {category.strip() or '无分类'}",
            payload={"qbit_hash": torrent_hash.strip(), "category": category.strip()},
        )
        return {"message": "分类更新成功", "hash": torrent_hash, "category": category.strip()}

    def delete_task(self, torrent_hash: str, delete_files: bool) -> dict[str, Any]:
        if not torrent_hash.strip():
            raise WebAppError("任务 hash 不能为空")
        client = self._bt_client()
        client.test_connection()
        client.delete_torrent(torrent_hash.strip(), bool(delete_files))
        self.snapshot.invalidate()
        for store in self._brush_states().values():
            store.remove_hash(torrent_hash.strip())
        self.magic_state.remove_hash(torrent_hash.strip())
        self._on_magic_removed(torrent_hash.strip())
        self._record_info_message(
            source="任务管理",
            event_type="deleted",
            title="任务已删除",
            message=f"已发送删除任务请求：{torrent_hash}",
            payload={"qbit_hash": torrent_hash.strip(), "delete_files": bool(delete_files)},
        )
        return {
            "message": "任务删除请求已发送",
            "hash": torrent_hash,
            "delete_files": bool(delete_files),
        }

    @staticmethod
    def _qbit_site_brush_rules(values: dict[str, Any]) -> list[dict[str, Any]]:
        rules: list[dict[str, Any]] = []
        site_configs = values.get("site_configs") or {}
        if not isinstance(site_configs, dict) or not site_configs:
            site_configs = {
                "mteam-default": {
                    "site_id": "mteam-default",
                    "name": "M-Team",
                    "deleted": False,
                    "settings": {
                        "brush_category": values.get("brush_category", "刷流"),
                        "brush_tags": values.get("brush_tags", "brush"),
                    },
                }
            }
        for site_id, site in site_configs.items():
            if not isinstance(site, dict) or site.get("deleted"):
                continue
            settings = site.get("settings") if isinstance(site.get("settings"), dict) else {}
            is_default = site_id == "mteam-default"
            raw_category = (
                settings.get("qbit_category")
                or settings.get("brush_category")
                or (values.get("brush_category") if is_default else "")
                or ("刷流" if is_default else "")
            )
            raw_tags = (
                settings.get("qbit_tag")
                or settings.get("brush_tags")
                or (values.get("brush_tags") if is_default else "")
                or ("brush" if is_default else "")
            )
            tags = {tag.strip() for tag in str(raw_tags).split(",") if tag.strip()}
            rules.append({
                "site_id": site_id,
                "site_name": str(site.get("name") or site_id),
                "site_deleted": False,
                "category": str(raw_category).strip(),
                "tags": tags,
            })
        return rules

    @staticmethod
    def _classify_qbit_brush_site(
        task: dict[str, Any],
        rules: list[dict[str, Any]],
        existing: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        task_tags = {tag.strip() for tag in str(task.get("tags") or "").split(",") if tag.strip()}
        task_category = str(task.get("category") or "").strip()
        existing_site = existing.get("site_id") if existing else None

        def pick_rule(candidates: list[dict[str, Any]]) -> dict[str, Any]:
            if len(candidates) == 1:
                return candidates[0]
            if task_category:
                cat_matched = [r for r in candidates if r["category"] == task_category]
                if len(cat_matched) == 1:
                    return cat_matched[0]
                if cat_matched:
                    candidates = cat_matched
            if existing_site:
                for rule in candidates:
                    if rule["site_id"] == existing_site:
                        return rule
            for rule in candidates:
                if rule["site_id"] == "mteam-default":
                    return rule
            return candidates[0]

        source_matches = [rule for rule in rules if f"site:{rule['site_id']}" in task_tags]
        if source_matches:
            matched = pick_rule(source_matches)
            return {
                **(existing or {}),
                "site_id": matched["site_id"],
                "site_name": matched["site_name"],
                "site_deleted": matched["site_deleted"],
            }

        tag_matches = [rule for rule in rules if rule["tags"] and (task_tags & rule["tags"])]
        if tag_matches:
            matched = pick_rule(tag_matches)
            return {
                **(existing or {}),
                "site_id": matched["site_id"],
                "site_name": matched["site_name"],
                "site_deleted": matched["site_deleted"],
            }

        if task_category:
            cat_matches = [rule for rule in rules if rule["category"] and rule["category"] == task_category]
            if cat_matches:
                matched = pick_rule(cat_matches)
                return {
                    **(existing or {}),
                    "site_id": matched["site_id"],
                    "site_name": matched["site_name"],
                    "site_deleted": matched["site_deleted"],
                }

        return existing

    @staticmethod
    def _task_view(
        task: dict[str, Any],
        is_brush: bool = False,
        record: dict[str, Any] | None = None,
        is_magic: bool = False,
        replacement: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        stored = record or {}
        discount = str(stored.get("discount", "") or "").upper()
        end_unix = TaskService._discount_end_unix(stored)
        discount_expired = bool(
            discount and end_unix is not None and end_unix > 0 and time.time() > end_unix
        )
        result = {
            "hash": task.get("hash", ""),
            "is_brush": is_brush,
            "protected": bool(stored.get("protected")) if is_brush else False,
            "is_magic": is_magic,
            "origin": "magic" if is_magic else "brush" if is_brush else "other",
            "site_id": stored.get("site_id", ""),
            "site_name": stored.get("site_name", ""),
            "site_deleted": stored.get("site_deleted", False),
            "discount": discount,
            "discount_display": format_discount(discount) if discount else "",
            "discount_expired": discount_expired,
            # 存量分由实测上传效率算出，只有刷流服务追踪的任务才有；其它任务显示为空。
            # 候选用的 swarm 预测分和它不是同一个刻度，混进同一列会误导。
            "score": stored.get("score"),
            "local_a": stored.get("local_a") if is_magic else None,
            "magic_a_estimate": stored.get("candidate_a") if is_magic else None,
            "name": task.get("name", ""),
            "category": task.get("category", ""),
            "tags": task.get("tags", ""),
            "state": task.get("state", ""),
            "progress": round(float(task.get("progress", 0) or 0) * 100, 1),
            "size": task.get("size", 0),
            "size_display": format_bytes(task.get("size", 0)),
            "dlspeed": to_int(task.get("dlspeed")),
            "upspeed": to_int(task.get("upspeed")),
            "uploaded": to_int(task.get("uploaded")),
            "downloaded": to_int(task.get("downloaded")),
            "added_on": task.get("added_on", 0),
            "content_path": task.get("content_path", ""),
        }
        if is_magic and replacement:
            current_hash = str(task.get("hash", "") or "").strip().lower()
            old_hash = str(replacement.get("old_hash", "") or "").strip().lower()
            result.update(
                {
                    "replacement_id": replacement.get("replacement_id"),
                    "replacement_status": replacement.get("status", ""),
                    "replacement_role": "old" if current_hash == old_hash else "new",
                    "replacement_peer_mteam_id": (
                        replacement.get("new_mteam_id")
                        if current_hash == old_hash
                        else replacement.get("old_mteam_id")
                    ),
                    "replacement_failure_reason": replacement.get("failure_reason", ""),
                    "replacement_old_local_a": replacement.get("old_local_a"),
                    "replacement_new_local_a": replacement.get("new_local_a"),
                    "replacement_verified_old_local_a": replacement.get("verified_old_local_a"),
                    "replacement_verified_new_local_a": replacement.get("verified_new_local_a"),
                    "replacement_delta_b_formula": replacement.get("delta_b_formula"),
                    "replacement_density_gain_ratio": replacement.get("density_gain_ratio"),
                    "replacement_size_delta_bytes": (
                        int(replacement.get("new_size_bytes", 0) or 0)
                        - int(replacement.get("old_size_bytes", 0) or 0)
                    ),
                    "replacement_validation_success_count": replacement.get(
                        "validation_success_count", 0
                    ),
                }
            )
        return result

    @staticmethod
    def _discount_end_unix(stored: dict[str, Any]) -> float | None:
        value = stored.get("discount_end_unix")
        try:
            if value is not None and str(value).strip():
                return float(value)
        except (TypeError, ValueError):
            pass

        text = str(stored.get("free_end_at", "") or "").strip()
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.timestamp()
