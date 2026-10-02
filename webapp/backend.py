"""Backend services for the standalone local web interface.

This module deliberately does not import the Telegram bot module.  It talks to
the same M-Team and qBittorrent APIs directly so the web service can run as an
independent local process.
"""

from __future__ import annotations

import threading
import time
from typing import Any

from .account import AccountService
from .brush import BrushService
from .drivers import DEFAULT_MTEAM_WEB_ORIGIN as DEFAULT_MTEAM_WEB_ORIGIN
from .drivers import MTEAM_CATEGORY_DATA as MTEAM_CATEGORY_DATA
from .drivers import ClientFactory, MTeamClient, SiteFactory
from .drivers import QBitClient as QBitClient
from .drivers import UrlSession as UrlSession
from .drivers.bark import send_bark_notification
from .errors import ApiError as ApiError
from .errors import WebAppError
from .formatting import format_bytes, format_discount
from .formatting import make_torrent_name as make_torrent_name
from .formatting import to_int as to_int
from .history_retention import HistoryRetentionService
from .magic import MagicService
from .notifications import BARK_NOTIFICATION_RULES, BarkNotifier, send_bark_rule_notification
from .reannounce import ReannounceService
from .seedbox import SeedboxGuard
from .sites import MTEAM_SITE, SiteRegistry
from .settings import SettingsStore
from .settings_schema import ACCOUNT_CACHE_INTERVAL_SECONDS as ACCOUNT_CACHE_INTERVAL_SECONDS
from .settings_schema import ACCOUNT_INFO_RETRY_COUNT as ACCOUNT_INFO_RETRY_COUNT
from .settings_schema import ACCOUNT_INFO_RETRY_DELAY_SECONDS as ACCOUNT_INFO_RETRY_DELAY_SECONDS
from .settings_schema import DEFAULT_BRUSH_DATABASE_PATH as DEFAULT_BRUSH_DATABASE_PATH
from .settings_schema import DEFAULT_DATA_PATH as DEFAULT_DATA_PATH
from .settings_schema import DEFAULT_SETTINGS as DEFAULT_SETTINGS
from .settings_schema import DEFAULT_SETTINGS_PATH as DEFAULT_SETTINGS_PATH
from .settings_schema import PROJECT_ROOT as PROJECT_ROOT
from .settings_schema import SECRET_KEYS, resolve_database_path
from .settings_schema import default_brush_torrent_dir as default_brush_torrent_dir
from .settings_schema import default_qbit_url as default_qbit_url
from .settings_schema import is_mt_configured as is_mt_configured
from .settings_schema import is_qbit_configured as is_qbit_configured
from .storage.brush import BrushStateStore
from .storage.database import Database
from .storage.magic import MagicStateStore
from .storage.messages import MessageStore
from .storage.reannounce import ReannounceStateStore
from .tasks import TaskService

RSS_CACHE_POLICY_SETTINGS = frozenset(
    {
        "brush_rss_cache_enabled",
        "brush_rss_cache_free_status_enabled",
        "brush_rss_cache_download_ratio_enabled",
        "brush_rss_cache_free_time_enabled",
        "brush_rss_cache_size_enabled",
        "brush_rss_cache_publish_time_enabled",
        "brush_candidate_reject_cache_minutes",
        "brush_seed_publish_before_hours",
        "brush_downloaders_to_seeders_ratio",
        "brush_min_torrent_size_gb",
        "brush_max_torrent_size_gb",
        "common_free_remaining_hours",
    }
)


class WebBackend:
    """Composition root and compatibility facade for HTTP and local commands."""

    def __init__(
        self, settings: SettingsStore | None = None, *, database: Database | None = None
    ) -> None:
        self.settings = settings or SettingsStore()
        self.site_policy = SiteRegistry.get(MTEAM_SITE.site_id)
        self._settings_update_lock = threading.RLock()
        self._startup_cache_prepared = False
        self.database = database or Database(resolve_database_path(self.settings.path))
        self.message_store = MessageStore(self.database)
        self.brush = BrushService(
            self.settings,
            state=BrushStateStore(database=self.database, site_id=self.site_policy.site_id),
            site_policy=self.site_policy,
        )
        self.magic = MagicService(
            self.settings,
            message_store=self.message_store,
            state=MagicStateStore(database=self.database),
            site_policy=self.site_policy,
        )
        self.history_retention = HistoryRetentionService(
            self.settings, self.brush.state, self.magic.state
        )
        self.reannounce = ReannounceService(
            self.settings, ReannounceStateStore(self.database), self.message_store, self._bt_client
        )
        self.notifier = BarkNotifier(self.record_message)
        self.seedbox = SeedboxGuard(self._bt_client, self.record_message, self.notifier)
        self.account = AccountService(
            self.settings,
            self._site_driver,
            self.record_message,
            self.seedbox,
            self.notifier,
            self.magic.state.latest_snapshot,
            site_policy=self.site_policy,
        )
        self.tasks = TaskService(
            self.settings,
            self._bt_client,
            self._site_driver,
            self.brush.state,
            self.magic.state,
            self.magic.note_removed_hash,
            self._record_info_message,
        )

    def start(self) -> None:
        # Reset once for this server instance, before any worker can reuse RSS
        # judgments. Settings saves and brush enable/disable do not reset it.
        with self._settings_update_lock:
            if not self._startup_cache_prepared:
                values = self.settings.load()
                if values.get("brush_rss_cache_reset_on_start", True):
                    self.brush.state.prepare_rss_cache(
                        reset_daily=bool(values.get("brush_rss_cache_reset_daily", True)),
                        force_reset=True,
                    )
                self._startup_cache_prepared = True
        self.brush.start()
        self.magic.start()
        self.reannounce.start()
        self.account.start()
        self.history_retention.start()

    def stop(self) -> None:
        self.history_retention.stop()
        self.account.stop()
        self.brush.stop()
        self.magic.stop()
        self.reannounce.stop()

    def public_settings(self) -> dict[str, Any]:
        return self.settings.public()

    def sites(self) -> dict[str, Any]:
        values = self.settings.load()
        site = self.site_policy
        global_limit = float(values.get("common_brush_max_space_gb", 0) or 0)
        site_limit = float(values.get("brush_max_space_gb", 0) or 0)
        finite_limits = [limit for limit in (global_limit, site_limit) if limit > 0]
        return {
            "items": [{
                "site_id": site.site_id,
                "name": site.label,
                "adapter_type": site.adapter_type,
                "configured": site.account_configured(values),
                "capabilities": {
                    "examinations": site.supports_examinations,
                    "magic": site.supports_magic,
                    "active_clients": site.supports_active_clients,
                },
                "brush_space_limit_gb": site_limit,
            }],
            "global_brush_space_limit_gb": global_limit,
            "effective_brush_space_limit_gb": min(finite_limits) if finite_limits else 0,
        }

    def save_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._settings_update_lock:
            previous = self.settings.load()
            result = self.settings.update(payload)
            values = self.settings.load()
            changed = {key: value for key, value in values.items() if previous.get(key) != value}
            if not changed:
                return result
            if changed.keys() & RSS_CACHE_POLICY_SETTINGS:
                if values.get("brush_rss_cache_enabled", True):
                    self.brush.state.clear_filter_rejections()
                else:
                    self.brush.state.clear_all_rss_rejections()
            self.account.settings_changed(values, changed)
            if "brush_enabled" in changed:
                self.brush.apply_enabled(
                    bool(values["brush_enabled"]), was_enabled=bool(previous["brush_enabled"])
                )
            if "magic_enabled" in changed:
                self.magic.apply_enabled(
                    bool(values["magic_enabled"]), was_enabled=bool(previous["magic_enabled"])
                )
            shared = any(
                key.startswith(("common_", "qbit_", "mt_")) or key == "use_ipv6_download"
                for key in changed
            )
            if shared or any(key.startswith("brush_") for key in changed):
                self.brush.wake()
            if shared or any(key.startswith("magic_") for key in changed):
                self.magic.wake()
            if any(key.startswith(("common_auto_reannounce_", "qbit_")) for key in changed):
                self.reannounce.wake()
            if "common_log_retention_days" in changed:
                self.history_retention.wake()
            return result

    def setting_secret(self, name: str) -> dict[str, str]:
        if name not in SECRET_KEYS:
            raise WebAppError("未知的凭据字段", 404)
        return {"name": name, "value": str(self.settings.load().get(name, "") or "")}

    def _bt_client(self, values: dict[str, Any] | None = None, *, cancellation=None):
        return ClientFactory.create(
            values or self.settings.load(), "qbittorrent", cancellation=cancellation
        )

    def _site_driver(self, values: dict[str, Any] | None = None, *, cancellation=None):
        return SiteFactory.create(
            values or self.settings.load(), self.site_policy.adapter_type,
            cancellation=cancellation,
        )

    def brush_status(self) -> dict[str, Any]:
        return self.brush.status()

    def messages(self, page: int = 1, page_size: int = 20, severity: str = "all") -> dict[str, Any]:
        values = self.settings.load()
        retention_days = max(
            0,
            int(
                values.get(
                    "common_log_retention_days",
                    values.get("brush_log_retention_days", 30),
                )
                or 0
            ),
        )
        self.message_store.purge(retention_days)
        return self.message_store.messages(page, page_size, severity)

    def message(self, message_id: int) -> dict[str, Any]:
        result = self.message_store.message(message_id)
        if result is None:
            raise WebAppError("消息不存在", 404)
        payload = result.get("payload", {})
        if result.get("event_type") == "cycle" and not payload.get("cycle_report"):
            report = self.brush.status().get("cycle_report")
            if report and report.get("run_id") == payload.get("run_id"):
                payload["cycle_report"] = report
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
        if service.startswith("bark-"):
            rule_name = service.removeprefix("bark-")
            rule = BARK_NOTIFICATION_RULES.get(rule_name)
            if rule is None:
                raise WebAppError("未知的 Bark 推送规则", 404)
            send_bark_rule_notification(
                send_bark_notification,
                values,
                rule_name,
                f"{rule['label']}测试",
                rule["test_body"],
            )
            return {"message": f"{rule['label']}测试推送已发送"}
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

    def account_info(self, *, force_refresh: bool = False) -> dict[str, Any]:
        return self.account.account_info(force_refresh=force_refresh)

    def active_examinations(self) -> dict[str, Any]:
        return self.account.active_examinations()

    def qbit_free_space(self) -> dict[str, Any]:
        return self.tasks.qbit_free_space()

    def reannounce_tasks(self, hashes: list[Any]) -> dict[str, Any]:
        return self.tasks.reannounce_tasks(hashes)

    def reannounce_info(self, hashes: list[Any]) -> dict[str, Any]:
        return self.tasks.reannounce_info(hashes)

    def task_peer_stats(self, hashes: list[Any]) -> dict[str, dict[str, int]]:
        return self.tasks.task_peer_stats(hashes)

    def list_tasks(
        self, page: int = 1, page_size: int = 20, group: str | None = None
    ) -> dict[str, Any]:
        return self.tasks.list_tasks(page, page_size, group)

    def list_categories(self) -> list[dict[str, Any]]:
        return self.tasks.list_categories()

    def search(self, keyword: str, page: int = 1) -> dict[str, Any]:
        return self.tasks.search(keyword, page)

    def add_torrent(self, torrent_id: str, category: str | None = None) -> dict[str, Any]:
        return self.tasks.add_torrent(torrent_id, category)

    def set_category(self, torrent_hash: str, category: str) -> dict[str, Any]:
        return self.tasks.set_category(torrent_hash, category)

    def delete_task(self, torrent_hash: str, delete_files: bool) -> dict[str, Any]:
        return self.tasks.delete_task(torrent_hash, delete_files)

    _task_view = staticmethod(TaskService._task_view)
    _discount_end_unix = staticmethod(TaskService._discount_end_unix)
