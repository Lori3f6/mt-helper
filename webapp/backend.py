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


from .account import AccountService
from .tasks import TaskService
from .notifications import BarkNotifier
from .seedbox import SeedboxGuard
from .drivers.bark import send_bark_notification
from .reannounce import ReannounceService
from .storage.reannounce import ReannounceStateStore

class WebBackend:
    """Composition root and compatibility facade for HTTP and local commands."""

    def __init__(self, settings: SettingsStore | None = None, *, database: Database | None = None) -> None:
        self.settings = settings or SettingsStore()
        self.database = database or Database(os.environ.get("WEB_BRUSH_DATABASE_PATH") or self.settings.path.parent / "brush_state.sqlite3")
        self.message_store = MessageStore(self.database)
        self.brush = BrushService(self.settings, state=BrushStateStore(database=self.database))
        self.magic = MagicService(self.settings, message_store=self.message_store, state=MagicStateStore(database=self.database))
        self.reannounce = ReannounceService(self.settings, ReannounceStateStore(self.database), self.message_store, self._bt_client)
        self.notifier = BarkNotifier(self.record_message)
        self.seedbox = SeedboxGuard(self._bt_client, self.record_message, self.notifier)
        self.account = AccountService(self.settings, self._site_driver, self.record_message,
                                      self.seedbox, self.notifier, self.magic.state.latest_snapshot)
        self.tasks = TaskService(self.settings, self._bt_client, self._site_driver,
                                 self.brush.state, self.magic.state, self.magic.note_removed_hash,
                                 self._record_info_message)

    def start(self) -> None:
        self.brush.start()
        self.magic.start()
        self.reannounce.start()
        self.account.start()

    def stop(self) -> None:
        self.account.stop()
        self.brush.stop()
        self.magic.stop()
        self.reannounce.stop()

    def public_settings(self) -> dict[str, Any]:
        return self.settings.public()


    def save_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        result = self.settings.update(payload)
        self.account.settings_changed(self.settings.load(), payload)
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
        self.reannounce.wake()
        return result


    def setting_secret(self, name: str) -> dict[str, str]:
        if name not in SECRET_KEYS:
            raise WebAppError("未知的凭据字段", 404)
        return {"name": name, "value": str(self.settings.load().get(name, "") or "")}


    def _bt_client(self, values: dict[str, Any] | None = None, *, cancellation=None):
        return ClientFactory.create(values or self.settings.load(), "qbittorrent", cancellation=cancellation)


    def _site_driver(self, values: dict[str, Any] | None = None, *, cancellation=None):
        return SiteFactory.create(values or self.settings.load(), "mteams", cancellation=cancellation)


    def brush_status(self) -> dict[str, Any]:
        return self.brush.status()


    def messages(self, page: int = 1, page_size: int = 20, severity: str = "all") -> dict[str, Any]:
        values = self.settings.load()
        retention_days = max(0, int(values.get(
            "common_log_retention_days",
            values.get("brush_log_retention_days", 30),
        ) or 0))
        self.message_store.purge(retention_days)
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
            send_bark_notification(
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


    def account_info(self, *, force_refresh: bool=False) -> dict[str, Any]:
        return self.account.account_info(force_refresh=force_refresh)

    def active_examinations(self) -> dict[str, Any]:
        return self.account.active_examinations()

    def qbit_free_space(self) -> dict[str, Any]:
        return self.tasks.qbit_free_space()

    def reannounce_tasks(self, hashes: list[Any]) -> dict[str, Any]:
        return self.tasks.reannounce_tasks(hashes)

    def list_tasks(self, page: int=1, page_size: int=20, group: str | None=None) -> dict[str, Any]:
        return self.tasks.list_tasks(page, page_size, group)

    def list_categories(self) -> list[dict[str, Any]]:
        return self.tasks.list_categories()

    def search(self, keyword: str, page: int=1) -> dict[str, Any]:
        return self.tasks.search(keyword, page)

    def add_torrent(self, torrent_id: str, category: str | None=None) -> dict[str, Any]:
        return self.tasks.add_torrent(torrent_id, category)

    def set_category(self, torrent_hash: str, category: str) -> dict[str, Any]:
        return self.tasks.set_category(torrent_hash, category)

    def delete_task(self, torrent_hash: str, delete_files: bool) -> dict[str, Any]:
        return self.tasks.delete_task(torrent_hash, delete_files)

    _task_view = staticmethod(TaskService._task_view)
    _discount_end_unix = staticmethod(TaskService._discount_end_unix)
