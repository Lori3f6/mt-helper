"""Backend services for the standalone local web interface.

This module deliberately does not import the Telegram bot module.  It talks to
the same M-Team and qBittorrent APIs directly so the web service can run as an
independent local process.
"""

from __future__ import annotations

import ipaddress
import json
import os
import threading
import time
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .drivers import (
    ClientFactory,
    DEFAULT_MTEAM_WEB_ORIGIN,
    MTEAM_CATEGORY_DATA,
    MTeamClient,
    QBitClient,
    SiteFactory,
    UrlSession,
)
from .errors import ApiError, WebAppError


from .brush import BrushService
from .magic import MagicService
from .storage.database import Database
from .storage.brush import BrushStateStore
from .storage.magic import MagicStateStore
from .storage.messages import MessageStore
from .settings import SettingsStore
from .settings_schema import (
    PROJECT_ROOT, DEFAULT_DATA_PATH, DEFAULT_SETTINGS_PATH, DEFAULT_BRUSH_DATABASE_PATH,
    DEFAULT_SETTINGS, SECRET_KEYS, ACCOUNT_CACHE_INTERVAL_SECONDS, ACCOUNT_INFO_RETRY_COUNT,
    ACCOUNT_INFO_RETRY_DELAY_SECONDS, default_brush_torrent_dir, default_qbit_url,
    is_mt_configured, is_qbit_configured,
)
from .formatting import to_int, format_bytes, format_discount, make_torrent_name


class WebBackend:
    """Application-level operations exposed by the HTTP API."""

    def __init__(self, settings: SettingsStore | None = None, *, database: Database | None = None) -> None:
        self.settings = settings or SettingsStore()
        self.database = database or Database(os.environ.get("WEB_BRUSH_DATABASE_PATH") or self.settings.path.parent / "brush_state.sqlite3")
        self.message_store = MessageStore(self.database)
        self.brush = BrushService(self.settings, state=BrushStateStore(database=self.database))
        self.magic = MagicService(self.settings, message_store=self.message_store, state=MagicStateStore(database=self.database))
        self._account_cache_lock = threading.RLock()
        self._account_refresh_lock = threading.Lock()
        self._account_refresh_stop = threading.Event()
        self._account_refresh_thread: threading.Thread | None = None
        self._account_cache: dict[str, Any] | None = None
        self._account_cache_key: tuple[str, str] | None = None
        self._account_cache_updated_at = 0.0
        self._account_cache_attempted_at = 0.0
        self._account_cache_error: str | None = None
        self._account_cache_error_key: tuple[str, str] | None = None
        self._seedbox_detected: bool | None = None

    def start(self) -> None:
        self.brush.start()
        self.magic.start()
        if self._account_refresh_thread and self._account_refresh_thread.is_alive():
            return
        self._account_refresh_stop.clear()
        self._account_refresh_thread = threading.Thread(
            target=self._refresh_account_info_loop,
            name="mteam-account-cache",
            daemon=True,
        )
        self._account_refresh_thread.start()

    def stop(self) -> None:
        self._account_refresh_stop.set()
        self.brush.stop()
        self.magic.stop()
        if self._account_refresh_thread and self._account_refresh_thread.is_alive():
            self._account_refresh_thread.join(timeout=2)

    @staticmethod
    def _account_settings_key(values: dict[str, Any]) -> tuple[str, str]:
        # Keep the API key only in memory; it is never sent to the browser.
        return str(values.get("mt_host", "")), str(values.get("mt_api_key", ""))

    @staticmethod
    def _empty_account_info(hourly: Any = 0.0) -> dict[str, Any]:
        return {
            "username": "",
            "user_id": "",
            "share_ratio": 0.0,
            "uploaded_bytes": 0,
            "downloaded_bytes": 0,
            "bonus": 0.0,
            "hourly_bonus": hourly,
            "configured": False,
        }

    def _refresh_account_info_loop(self) -> None:
        while not self._account_refresh_stop.is_set():
            try:
                self._fetch_account_info()
            except Exception as exc:
                self._record_account_refresh_error(exc)
            if self._account_refresh_stop.wait(ACCOUNT_CACHE_INTERVAL_SECONDS):
                return

    def _record_account_refresh_error(self, exc: Exception) -> None:
        values = self.settings.load()
        key = self._account_settings_key(values)
        message = str(exc) or type(exc).__name__
        with self._account_cache_lock:
            should_log = self._account_cache_error_key != key or self._account_cache_error != message
            self._account_cache_error = message
            self._account_cache_error_key = key
        if should_log:
            try:
                self.record_message(
                    source="M-Team 账号信息",
                    event_type="account_refresh_failed",
                    severity="error",
                    title="账号信息刷新失败",
                    message=message,
                    error_type=type(exc).__name__,
                    payload={"account_cache": True},
                )
            except Exception:
                pass
            self._notify_bark_account_info_failure(values)

    def _fetch_account_info(self, *, force: bool = True) -> dict[str, Any]:
        values = self.settings.load()
        key = self._account_settings_key(values)
        with self._account_refresh_lock:
            with self._account_cache_lock:
                if (
                    not force
                    and self._account_cache is not None
                    and self._account_cache_key == key
                    and time.monotonic() - self._account_cache_updated_at < ACCOUNT_CACHE_INTERVAL_SECONDS
                ):
                    return dict(self._account_cache)
                self._account_cache_attempted_at = time.monotonic()
            if not is_mt_configured(values):
                result = self._empty_account_info()
            else:
                site = None
                for attempt in range(ACCOUNT_INFO_RETRY_COUNT + 1):
                    try:
                        if site is None:
                            site = self._site_driver(values)
                        result = site.get_account_status()
                        break
                    except Exception:
                        if attempt >= ACCOUNT_INFO_RETRY_COUNT:
                            raise
                        time.sleep(ACCOUNT_INFO_RETRY_DELAY_SECONDS)
            self._handle_seedbox_detection(result, values)
            with self._account_cache_lock:
                self._account_cache = dict(result)
                self._account_cache_key = key
                self._account_cache_updated_at = time.monotonic()
                self._account_cache_error = None
                self._account_cache_error_key = None
            return dict(result)

    def _handle_seedbox_detection(
        self,
        account: dict[str, Any],
        values: dict[str, Any],
        *,
        force_pause: bool = False,
    ) -> None:
        clients = account.get("active_clients")
        if not isinstance(clients, list):
            return
        detected = any(
            bool(client.get("ip_seedbox") or client.get("ipv6_seedbox"))
            for client in clients
            if isinstance(client, dict)
        )
        previous = self._seedbox_detected
        self._seedbox_detected = detected
        if detected and previous is not True:
            self._notify_bark_seedbox(values)
        if detected and values.get("seedbox_auto_pause_tasks") and (previous is not True or force_pause):
            self._pause_all_tasks_for_seedbox(values)

    def _notify_bark_seedbox(self, values: dict[str, Any]) -> None:
        if not (
            values.get("bark_enabled")
            and values.get("bark_seedbox_enabled")
            and str(values.get("bark_api_key", "")).strip()
        ):
            return
        try:
            self._send_bark_notification(
                values,
                "检测到 Seedbox",
                "活动客户端存在 Seedbox 标识，请检查流量统计。",
            )
        except Exception as exc:
            try:
                self.record_message(
                    source="Bark 推送",
                    event_type="bark_seedbox_failed",
                    severity="error",
                    title="Seedbox Bark 推送失败",
                    message=str(exc) or type(exc).__name__,
                    error_type=type(exc).__name__,
                )
            except Exception:
                pass

    @staticmethod
    def _send_bark_notification(
        values: dict[str, Any],
        title: str,
        body_text: str,
    ) -> None:
        api_key = str(values.get("bark_api_key", "")).strip()
        if not api_key:
            raise WebAppError("请先设置 Bark API Key")
        endpoint = f"https://api.day.app/{urllib.parse.quote(api_key, safe='')}"
        body = urllib.parse.urlencode({"title": title, "body": body_text}).encode("utf-8")
        request = urllib.request.Request(
            endpoint,
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            response_body = response.read(4096)
        try:
            result = json.loads(response_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            result = None
        if isinstance(result, dict) and "code" in result and str(result["code"]) != "200":
            raise WebAppError("Bark 返回了失败状态")

    def _notify_bark_account_info_failure(self, values: dict[str, Any]) -> None:
        if not (
            values.get("bark_enabled")
            and values.get("bark_account_info_failure_enabled")
            and str(values.get("bark_api_key", "")).strip()
        ):
            return
        try:
            self._send_bark_notification(
                values,
                "M-Team 账号信息读取失败",
                f"连续 {ACCOUNT_INFO_RETRY_COUNT + 1} 次请求失败，详情请查看网页通知中心。",
            )
        except Exception as exc:
            try:
                self.record_message(
                    source="Bark 推送",
                    event_type="bark_account_info_failure_failed",
                    severity="error",
                    title="账号信息失败通知发送失败",
                    message=str(exc) or type(exc).__name__,
                    error_type=type(exc).__name__,
                )
            except Exception:
                pass

    def _pause_all_tasks_for_seedbox(self, values: dict[str, Any]) -> None:
        try:
            qbit = self._bt_client(values)
            tasks = qbit.list_tasks()
            hashes = [str(task.get("hash") or "").strip() for task in tasks]
            hashes = [torrent_hash for torrent_hash in hashes if torrent_hash]
            if not hashes:
                return
            qbit.pause_torrents(hashes)
            self.record_message(
                source="Seedbox 检测",
                event_type="seedbox_auto_pause",
                severity="warning",
                title="检测到 Seedbox，已暂停全部任务",
                message="为避免下载流量被错误统计，已暂停 qBittorrent 中的全部任务。",
                payload={"paused_task_count": len(hashes)},
            )
        except Exception as exc:
            try:
                self.record_message(
                    source="Seedbox 检测",
                    event_type="seedbox_auto_pause_failed",
                    severity="error",
                    title="Seedbox 自动暂停任务失败",
                    message=str(exc) or type(exc).__name__,
                    error_type=type(exc).__name__,
                )
            except Exception:
                pass

    def public_settings(self) -> dict[str, Any]:
        return self.settings.public()

    def qbit_free_space(self) -> dict[str, Any]:
        values = self.settings.load()
        if not is_qbit_configured(values):
            return {"available": False}
        try:
            client = self._bt_client(values)
            client.test_connection()
            free_space = int(client.free_space())
        except Exception:
            return {"available": False}
        return {"available": True, "free_space_bytes": max(0, free_space)}

    def save_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        result = self.settings.update(payload)
        if result.get("seedbox_auto_pause_tasks") and "seedbox_auto_pause_tasks" in payload:
            with self._account_cache_lock:
                cached_account = dict(self._account_cache) if self._account_cache else None
            if cached_account is not None:
                self._handle_seedbox_detection(cached_account, result, force_pause=True)
        if result.get("brush_enabled"):
            self.brush.set_enabled(True)
        else:
            self.brush.set_enabled(False)
        self.brush.wake()
        if result.get("magic_enabled"):
            self.magic.set_enabled(True)
        else:
            self.magic.set_enabled(False)
        self.magic.wake()
        return result

    def setting_secret(self, name: str) -> dict[str, str]:
        if name not in SECRET_KEYS:
            raise WebAppError("未知的凭据字段", 404)
        return {"name": name, "value": str(self.settings.load().get(name, "") or "")}

    def reannounce_tasks(self, hashes: list[Any]) -> dict[str, Any]:
        if not isinstance(hashes, list) or not hashes:
            raise WebAppError("请至少选择一个任务")
        selected = list(dict.fromkeys(
            str(value).strip().lower() for value in hashes if str(value).strip()
        ))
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

    def _bt_client(self, values: dict[str, Any] | None = None):
        return ClientFactory.create(values or self.settings.load(), "qbittorrent")

    def _site_driver(self, values: dict[str, Any] | None = None):
        return SiteFactory.create(values or self.settings.load(), "mteams")

    def brush_status(self) -> dict[str, Any]:
        return self.brush.status()

    def messages(self, page: int = 1, page_size: int = 20, severity: str = "all") -> dict[str, Any]:
        values = self.settings.load()
        retention_days = max(0, int(values.get(
            "common_log_retention_days",
            values.get("brush_log_retention_days", 30),
        ) or 0))
        self.brush.state.purge_logs(retention_days)
        return self.message_store.messages(page, page_size, severity)

    def message(self, message_id: int) -> dict[str, Any]:
        result = self.message_store.message(message_id)
        if result is None:
            raise WebAppError("消息不存在", 404)
        return result

    def messages_after(self, message_id: int) -> list[dict[str, Any]]:
        return self.message_store.messages_after(message_id)

    def latest_message_id(self) -> int:
        return self.message_store.latest_message_id()

    def record_message(self, **values: Any) -> int:
        return self.message_store.record_message(**values)

    def _record_info_message(
        self,
        *,
        source: str,
        event_type: str,
        title: str,
        message: str,
        payload: dict[str, Any] | None = None,
    ) -> None:
        try:
            self.record_message(
                source=source,
                event_type=event_type,
                severity="info",
                title=title,
                message=message,
                payload=payload,
            )
        except Exception:
            pass  # Notification storage must not block a successful user operation.

    def brush_logs(self, page: int = 1, page_size: int = 20, hours: int = 24) -> dict[str, Any]:
        page = max(1, int(page))
        page_size = min(100, max(1, int(page_size)))
        hours = min(8760, max(1, int(hours)))
        values = self.settings.load()
        retention_days = max(0, int(values.get("brush_log_retention_days", 30) or 0))
        result = self.brush.logs(
            time.time() - hours * 60 * 60,
            page,
            page_size,
            retention_days,
        )
        for item in result["items"]:
            item["size_display"] = format_bytes(item.get("size_bytes", 0))
            item["discount_display"] = format_discount(item.get("discount", ""))
        result["hours"] = hours
        return result

    def start_brush(self) -> dict[str, Any]:
        return self.brush.start_brush()

    def stop_brush(self) -> dict[str, Any]:
        return self.brush.set_enabled(False)

    def trigger_brush(self) -> dict[str, Any]:
        try:
            return self.brush.trigger()
        except WebAppError as exc:
            if exc.status == 409:
                try:
                    self.record_message(
                        source="刷流",
                        event_type="request_error",
                        severity="error",
                        title="刷流无法立即启动",
                        message=exc.message,
                        details="已有刷流任务正在运行",
                    )
                except Exception:
                    pass
            raise

    def magic_status(self) -> dict[str, Any]:
        return self.magic.status()

    def start_magic(self) -> dict[str, Any]:
        return self.magic.set_enabled(True)

    def stop_magic(self) -> dict[str, Any]:
        return self.magic.set_enabled(False)

    def trigger_magic(self) -> dict[str, Any]:
        return self.magic.trigger()

    def refresh_magic(self) -> dict[str, Any]:
        return self.magic.refresh()

    def preview_manual_magic(self, torrent_id: str) -> dict[str, Any]:
        return self.magic.preview_manual(torrent_id)

    def add_manual_magic(
        self,
        torrent_id: str,
        confirmation_token: str = "",
        mode: str = "keep",
    ) -> dict[str, Any]:
        return self.magic.add_manual(torrent_id, confirmation_token, mode)

    def migrate_brush_category(self, category: str) -> dict[str, Any]:
        return self.brush.migrate_category(category)

    def test_service(self, service: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        values = self.settings.resolve_request(payload)
        if service == "bark":
            self._send_bark_notification(
                values,
                "mt-helper Bark 测试推送",
                "Bark 测试推送成功。",
            )
            return {"message": "Bark 测试推送已发送"}
        if service == "qbit":
            client = self._bt_client(values)
            status = client.test_connection()
            return {"message": "qBittorrent 连接成功", "version": status.version}
        if service == "mteam":
            return self._site_driver(values).test_connection()
        if service == "rss":
            url = str(values.get("mt_rss_url_movie") or values.get("mt_rss_url_brush") or "")
            return MTeamClient.test_rss(url)
        raise WebAppError("未知测试类型")

    def list_tasks(self, page: int = 1, page_size: int = 20, group: str | None = None) -> dict[str, Any]:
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
        client = self._bt_client(values)
        connection = client.test_connection()
        tasks = sorted(client.list_tasks(), key=lambda item: item.get("added_on", 0), reverse=True)
        qbit_status: dict[str, Any] = {
            "configured": True,
            "connected": True,
            "version": str(getattr(connection, "version", "") or ""),
            "stats_available": False,
            "task_counts_available": True,
            "seeds": sum(max(0, to_int(task.get("num_seeds"))) for task in tasks),
            "peers": sum(max(0, to_int(task.get("num_leechs"))) for task in tasks),
        }
        transfer_info = getattr(client, "transfer_info", None)
        if callable(transfer_info):
            try:
                transfer = transfer_info()
                qbit_status.update({
                    "stats_available": True,
                    "connection_status": str(transfer.get("connection_status", "") or ""),
                    "upload_speed": to_int(transfer.get("up_info_speed")),
                    "download_speed": to_int(transfer.get("dl_info_speed")),
                    "uploaded": to_int(transfer.get("up_info_data")),
                    "downloaded": to_int(transfer.get("dl_info_data")),
                })
            except Exception:
                # Keep task management available if this qBittorrent version or
                # proxy does not expose global transfer statistics.
                pass
        brush_hashes = self.brush.tracked_hashes(tasks)
        magic_sync = self.magic.state.reconcile(tasks, healthy=True)
        for removed in magic_sync["removed"]:
            if removed.get("qbit_hash"):
                self.magic.note_removed_hash(str(removed["qbit_hash"]))
        magic_hashes = magic_sync["active_hashes"]
        brush_records = self.brush.record_map()
        magic_records = self.magic.state.record_map()
        replacement_records = self.magic.state.replacement_rows(limit=500)
        replacements_by_hash: dict[str, dict[str, Any]] = {}
        for replacement in replacement_records:
            for key in ("old_hash", "new_hash"):
                torrent_hash = str(replacement.get(key, "") or "").strip().lower()
                if torrent_hash:
                    replacements_by_hash.setdefault(torrent_hash, replacement)

        def view(item: dict[str, Any], origin: str) -> dict[str, Any]:
            torrent_hash = str(item.get("hash", "")).lower()
            record = magic_records.get(torrent_hash) if origin == "magic" else brush_records.get(torrent_hash)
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
        other_tasks = [item for item in tasks if str(item.get("hash", "")).lower() not in managed_hashes]
        group_name = str(group or "").strip().lower()
        grouped_tasks = {
            "brush": brush_tasks,
            "magic": magic_tasks,
            "other": other_tasks,
        }
        selected_tasks = grouped_tasks.get(group_name, tasks)
        total = len(selected_tasks)
        start = (page - 1) * page_size
        items = [view(
            item,
            "magic" if str(item.get("hash", "")).lower() in magic_hashes
            else "brush" if str(item.get("hash", "")).lower() in brush_hashes
            else "other",
        )
                 for item in selected_tasks[start:start + page_size]]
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
            {"name": name, "save_path": value.get("savePath", "") if isinstance(value, dict) else ""}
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

    def active_examinations(self) -> dict[str, Any]:
        values = self.settings.load()
        if not is_mt_configured(values):
            return {"items": []}
        return {"items": self._site_driver(values).get_active_examinations()}

    def account_info(self, *, force_refresh: bool = False) -> dict[str, Any]:
        values = self.settings.load()
        key = self._account_settings_key(values)
        now = time.monotonic()
        with self._account_cache_lock:
            cache_is_current = self._account_cache is not None and self._account_cache_key == key
            cache_is_fresh = (
                cache_is_current
                and now - self._account_cache_updated_at < ACCOUNT_CACHE_INTERVAL_SECONDS
            )
            cached = dict(self._account_cache) if cache_is_current and self._account_cache else None
            recent_error = (
                self._account_cache_error
                if self._account_cache_error_key == key
                and now - self._account_cache_attempted_at < ACCOUNT_CACHE_INTERVAL_SECONDS
                else None
            )
        if force_refresh:
            try:
                cached = self._fetch_account_info(force=True)
            except Exception as exc:
                self._record_account_refresh_error(exc)
                raise
        elif not cache_is_fresh and not recent_error:
            try:
                cached = self._fetch_account_info(force=False)
            except Exception as exc:
                self._record_account_refresh_error(exc)
                if cached is None:
                    raise
        elif cached is None and recent_error:
            raise WebAppError(recent_error, 502)

        magic_status = self.magic.status()
        snapshot = magic_status.get("snapshot") or {}
        hourly = snapshot.get("site_final_bs") if snapshot.get("site_final_bs") is not None else 0.0
        info = dict(cached if cached is not None else self._empty_account_info())
        if snapshot.get("site_final_bs") is not None:
            info["hourly_bonus"] = snapshot.get("site_final_bs")
        return info

    def add_torrent(self, torrent_id: str, category: str | None = None) -> dict[str, Any]:
        torrent_id = torrent_id.strip()
        if not torrent_id.isdigit():
            raise WebAppError("M-Team 种子 ID 必须是数字")
        values = self.settings.load()
        selected_category = (category if category is not None else values["qbit_default_category"]).strip()
        tags = str(values.get("qbit_default_tags", "")).strip()
        mt = self._site_driver(values)
        details = mt.get_torrent(torrent_id)
        name = make_torrent_name(torrent_id, details, selected_category)
        qbit = self._bt_client(values)
        qbit.test_connection()
        for existing in qbit.list_tasks():
            if str(existing.get("name", "")).startswith(f"[{torrent_id}]"):
                existing_name = existing.get("name", name)
                self._record_info_message(
                    source="任务管理",
                    event_type="add_existing",
                    title="任务已存在",
                    message=f"qBittorrent 中已存在种子 {torrent_id}",
                    payload={"mteam_id": torrent_id, "name": existing_name},
                )
                return {"already_exists": True, "name": existing_name, "hash": existing.get("hash", "")}
        url = mt.get_download_url(torrent_id)
        response = qbit.add_torrent_url(url, selected_category, tags, name)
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
            "discount_display": format_discount((details.get("status") or {}).get("discount") if isinstance(details.get("status"), dict) else details.get("discount")),
        }

    def set_category(self, torrent_hash: str, category: str) -> dict[str, Any]:
        if not torrent_hash.strip():
            raise WebAppError("任务 hash 不能为空")
        client = self._bt_client()
        client.test_connection()
        client.set_category(torrent_hash.strip(), category.strip())
        self.brush.update_category(torrent_hash.strip(), category.strip())
        self.magic.state.update_category(torrent_hash.strip(), category.strip())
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
        self.brush.remove_hash(torrent_hash.strip())
        self.magic.state.remove_hash(torrent_hash.strip())
        self.magic.note_removed_hash(torrent_hash.strip())
        self._record_info_message(
            source="任务管理",
            event_type="deleted",
            title="任务已删除",
            message=f"已发送删除任务请求：{torrent_hash}",
            payload={"qbit_hash": torrent_hash.strip(), "delete_files": bool(delete_files)},
        )
        return {"message": "任务删除请求已发送", "hash": torrent_hash, "delete_files": bool(delete_files)}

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
        end_unix = WebBackend._discount_end_unix(stored)
        discount_expired = bool(
            discount and end_unix is not None and end_unix > 0 and time.time() > end_unix
        )
        result = {
            "hash": task.get("hash", ""),
            "is_brush": is_brush,
            "is_magic": is_magic,
            "origin": "magic" if is_magic else "brush" if is_brush else "other",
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
            result.update({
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
                "replacement_validation_success_count": replacement.get("validation_success_count", 0),
            })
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
