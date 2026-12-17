"""Backend services for the standalone local web interface.

This module deliberately does not import the Telegram bot module.  It talks to
the same M-Team and qBittorrent APIs directly so the web service can run as an
independent local process.
"""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from typing import Any

from .account import AccountService
from .brush import BrushService
from .drivers import DEFAULT_MTEAM_WEB_ORIGIN as DEFAULT_MTEAM_WEB_ORIGIN
from .drivers import MTEAM_CATEGORY_DATA as MTEAM_CATEGORY_DATA
from .drivers import ClientFactory, MTeamClient, SiteFactory
from .drivers import QBitClient as QBitClient
from .drivers import UrlSession as UrlSession
from .drivers.bark import send_bark_notification
from .download_admission import DownloadAdmission
from .errors import ApiError as ApiError
from .errors import WebAppError
from .formatting import format_bytes, format_discount
from .formatting import make_torrent_name as make_torrent_name
from .formatting import to_int as to_int
from .history_retention import HistoryRetentionService
from .update_checker import UpdateCheckerService
from .magic import MagicService
from .notifications import BARK_NOTIFICATION_RULES, BarkNotifier, send_bark_rule_notification
from .reannounce import ReannounceService
from .seedbox import SeedboxGuard
from .sites import MTEAM_SITE, SiteRegistry
from .sites.settings_view import SiteSettingsView
from .settings import SettingsStore
from .settings_schema import ACCOUNT_CACHE_INTERVAL_SECONDS as ACCOUNT_CACHE_INTERVAL_SECONDS
from .settings_schema import ACCOUNT_INFO_RETRY_COUNT as ACCOUNT_INFO_RETRY_COUNT
from .settings_schema import ACCOUNT_INFO_RETRY_DELAY_SECONDS as ACCOUNT_INFO_RETRY_DELAY_SECONDS
from .settings_schema import DEFAULT_BRUSH_DATABASE_PATH as DEFAULT_BRUSH_DATABASE_PATH
from .settings_schema import DEFAULT_DATA_PATH as DEFAULT_DATA_PATH
from .settings_schema import DEFAULT_SETTINGS as DEFAULT_SETTINGS
from .settings_schema import DEFAULT_SETTINGS_PATH as DEFAULT_SETTINGS_PATH
from .settings_schema import PROJECT_ROOT as PROJECT_ROOT
from .settings_schema import GLOBAL_BARK_SETTING_KEYS, MTEAM_SITE_SETTING_KEYS, SECRET_KEYS, resolve_database_path
from .settings_schema import default_brush_torrent_dir as default_brush_torrent_dir
from .settings_schema import default_qbit_url as default_qbit_url
from .settings_schema import is_mt_configured as is_mt_configured
from .settings_schema import is_qbit_configured as is_qbit_configured
from .storage.brush import BrushStateStore
from .storage.database import Database
from .storage.magic import MagicStateStore
from .storage.message_records import _insert_message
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
        self._site_registry_lock = threading.RLock()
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
            self.settings, self.brush.state, self.magic.state,
            extra_brush_states=lambda: (
                state for site_id, state in self._brush_state_map().items()
                if site_id != MTEAM_SITE.site_id
            ),
        )
        self.update_checker = UpdateCheckerService(
            self.settings,
            record_info=self._record_info_message,
        )
        self.reannounce = ReannounceService(
            self.settings, ReannounceStateStore(self.database), self.message_store, self._bt_client
        )
        self.notifier = BarkNotifier(self.record_message, global_settings=self.settings.load)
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
            brush_states=self._brush_state_map,
            on_qbit_connected=self._qbit_connection_recovered,
        )
        self.site_brushes: dict[str, BrushService] = {}
        self.site_accounts: dict[str, AccountService] = {}
        self.retired_brush_states: dict[str, BrushStateStore] = {}
        self.download_admission = DownloadAdmission(
            ownership_provider=self._download_ownership,
            state_path=self.settings.path.with_name("download_admission.json"),
        )
        self.brush.runtime.download_admission = self.download_admission
        self.magic.runtime.download_admission = self.download_admission
        self.tasks.download_admission = self.download_admission
        self.brush.runtime.global_hash_provider = self._all_brush_hashes
        self.brush.runtime.brush_state_provider = self._brush_state_map
        self._started = False
        for site in self.settings.site_configs(include_secrets=True):
            if site["site_id"] != MTEAM_SITE.site_id:
                self._add_site_brush(site)

        for site_id, site in self.settings.load()["site_configs"].items():
            if site.get("deleted") and site_id != MTEAM_SITE.site_id:
                path = self.settings.path.with_name(f"brush_{site_id}.sqlite3")
                if path.exists():
                    self.retired_brush_states[site_id] = BrushStateStore(database=Database(path), site_id=site_id)

    def _active_brush_services(self) -> dict[str, BrushService]:
        active = {site["site_id"] for site in self.settings.site_configs()}
        with self._site_registry_lock:
            return {site_id: service for site_id, service in
                    {MTEAM_SITE.site_id: self.brush, **self.site_brushes}.items() if site_id in active}

    def _add_site_brush(self, site: dict[str, Any]) -> BrushService:
        site_id = site["site_id"]
        policy = SiteRegistry.create(site)
        view = SiteSettingsView(self.settings, site_id)
        database = Database(self.settings.path.with_name(f"brush_{site_id}.sqlite3"))
        with database.connection() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO site_instances (site_id, adapter_type, display_name) VALUES (?, ?, ?)",
                (site_id, site["adapter_type"], site["name"]),
            )
        service = BrushService(
            view, state=BrushStateStore(database=database, site_id=site_id),
            site_policy=policy,
        )
        service.runtime.global_hash_provider = self._all_brush_hashes
        service.runtime.brush_state_provider = self._brush_state_map
        service.runtime.download_admission = self.download_admission
        with self._site_registry_lock:
            self.site_brushes[site_id] = service
        if SiteRegistry.capabilities(policy)["account"]:
            def site_record_message(**data):
                data.setdefault("site_id", site_id)
                return self.record_message(**data)

            notifier = BarkNotifier(site_record_message, database=database, site_id=site_id,
                                    site_name=policy.label, global_settings=self.settings.load)
            service.runtime.cookie_expired_notifier = notifier.cookie_expired
            guard = SeedboxGuard(self._bt_client, site_record_message, notifier)
            self.site_accounts[site_id] = AccountService(
                view,
                lambda values, cancellation=None: SiteFactory.create(
                    values, policy.adapter_type, cancellation=cancellation
                ),
                site_record_message, guard, notifier, lambda: {},
                site_policy=policy,
            )
        return service

    def _download_ownership(self) -> list[dict[str, Any]]:
        records = [
            {**row, "site_id": site_id, "purpose": "brush"}
            for site_id, state in self._brush_state_map().items() for row in state.rows()
        ]
        records.extend({**row, "site_id": self.site_policy.site_id, "purpose": "magic"}
                       for row in self.magic.state.rows())
        return records

    def _all_brush_hashes(self, tasks: list[dict[str, Any]]) -> set[str]:
        hashes = set()
        tasks_by_name = {str(task.get("name") or ""): str(task.get("hash") or "").lower()
                         for task in tasks if task.get("hash")}
        for state in self._brush_state_map().values():
            state.refresh_protection(tasks)
            hashes.update(
                str(row.get("qbit_hash") or tasks_by_name.get(str(row.get("name") or ""), "")).lower()
                for row in state.rows()
                if not row.get("protected") and (row.get("qbit_hash") or tasks_by_name.get(str(row.get("name") or "")))
            )
        return hashes

    def _brush_state_map(self) -> dict[str, BrushStateStore]:
        with self._site_registry_lock:
            return {
                MTEAM_SITE.site_id: self.brush.state,
                **{site_id: service.state for site_id, service in self.site_brushes.items()},
                **self.retired_brush_states,
            }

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
        if MTEAM_SITE.site_id in self._active_brush_services():
            self.brush.start()
        for service in self.site_brushes.values():
            site_values = service.settings.load()
            if site_values.get("brush_rss_cache_reset_on_start", False):
                service.state.prepare_rss_cache(
                    reset_daily=bool(site_values.get("brush_rss_cache_reset_daily", True)),
                    force_reset=True,
                )
            service.start()
        for account in self.site_accounts.values():
            account.start()
        if MTEAM_SITE.site_id in self._active_brush_services():
            self.magic.start()
            self.account.start()
        self.reannounce.start()
        self.history_retention.start()
        self.update_checker.start()
        self._started = True

    def stop(self) -> None:
        self.update_checker.stop()
        self.history_retention.stop()
        self._started = False
        for service in self.site_brushes.values():
            service.stop()
        for account in self.site_accounts.values():
            account.stop()
        self.account.stop()
        self.brush.stop()
        self.magic.stop()
        self.reannounce.stop()

    def public_settings(self) -> dict[str, Any]:
        return self.settings.public()

    def sites(self) -> dict[str, Any]:
        values = self.settings.load()
        global_limit = float(values.get("common_brush_max_space_gb", 0) or 0)
        items = []
        for site in self.settings.site_configs():
            settings = site["settings"]
            site_limit = float(settings.get(
                "brush_max_space_gb" if site["adapter_type"] == "mteams" else "max_space_gb", 0
            ) or 0)
            policy = SiteRegistry.create(site)
            item = {
                **site,
                "configured": not policy.missing_brush_configuration(
                    SiteSettingsView(self.settings, site["site_id"]).load()
                ),
                "brush_space_limit_gb": site_limit,
                "effective_brush_space_limit_gb": min(
                    [limit for limit in (global_limit, site_limit) if limit > 0], default=0
                ),
                "capabilities": SiteRegistry.capabilities(policy),
            }
            service = self.brush if site["site_id"] == MTEAM_SITE.site_id else self.site_brushes.get(site["site_id"])
            if service:
                item["brush_status"] = service.status()
            items.append(item)
        return {
            "items": items,
            "global_brush_space_limit_gb": global_limit,
            "site_space_limit_sum_gb": sum(item["brush_space_limit_gb"] for item in items),
        }

    def create_site(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._settings_update_lock:
            site = self.settings.create_site(payload)
            service = self._add_site_brush(site)
            if self._started:
                service.start()
                if site["site_id"] in self.site_accounts:
                    self.site_accounts[site["site_id"]].start()
            return site

    def delete_site(self, site_id: str) -> dict[str, Any]:
        with self._settings_update_lock:
            service = self._brush_service(site_id)
            # Save disabled switches first, so even a slow cancellation cannot
            # start another cycle. Keep configuration until workers are stopped.
            service.set_enabled(False)
            service.stop()
            if any(thread is not None and thread.is_alive()
                   for thread in (service._thread, service._retention_thread)):
                raise WebAppError("站点刷流仍在结束，请稍后重试删除", 409)
            account = self.account if site_id == MTEAM_SITE.site_id else self.site_accounts.get(site_id)
            if account is not None:
                account.stop()
            if site_id == MTEAM_SITE.site_id:
                self.magic.set_enabled(False)
                self.magic.stop()
            self.settings.delete_site(site_id)
            with self._site_registry_lock:
                if site_id != MTEAM_SITE.site_id:
                    self.retired_brush_states[site_id] = service.state
                    self.site_brushes.pop(site_id, None)
                    self.site_accounts.pop(site_id, None)
            return {"message": "站点已删除，已有下载任务与历史数据已保留", "site_id": site_id}

    def update_site(self, site_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._settings_update_lock:
            self._brush_service(site_id)
            if site_id == MTEAM_SITE.site_id:
                settings = payload.get("settings", {}) if isinstance(payload, dict) else {}
                if isinstance(settings, dict) and GLOBAL_BARK_SETTING_KEYS & settings.keys():
                    raise WebAppError('Bark 总开关和 API Key 请在通用设置中修改')
                self.save_settings(settings)
                return next(site for site in self.settings.site_configs() if site["site_id"] == site_id)
            service = self.site_brushes.get(site_id)
            if service is None:
                raise WebAppError("站点不存在", 404)
            before = service.settings.load()
            result = self.settings.update_site(site_id, payload)
            after = service.settings.load()
            changes = {key: value for key, value in after.items() if before.get(key) != value}
            if changes.keys() & RSS_CACHE_POLICY_SETTINGS:
                if after.get("brush_rss_cache_enabled", True):
                    service.state.clear_filter_rejections()
                else:
                    service.state.clear_all_rss_rejections()
            if result["name"] != service.site_policy.label:
                service.site_policy = replace(service.site_policy, label=result["name"])
                service.runtime.site_policy = service.site_policy
                if site_id in self.site_accounts:
                    self.site_accounts[site_id].site_policy = service.site_policy
                    self.site_accounts[site_id].notifier.site_name = result['name']
            if site_id in self.site_accounts:
                self.site_accounts[site_id].settings_changed(after, changes)
            if before["brush_enabled"] != after["brush_enabled"]:
                service.apply_enabled(after["brush_enabled"], was_enabled=before["brush_enabled"])
            service.wake()
            return result

    def site_account_info(self, site_id: str, *, force_refresh: bool = False) -> dict[str, Any]:
        self._brush_service(site_id)
        account = self.account if site_id == MTEAM_SITE.site_id else self.site_accounts.get(site_id)
        if account is None:
            raise WebAppError("此站点不支持账号信息", 404)
        return account.account_info(force_refresh=force_refresh)

    def site_examinations(self, site_id: str) -> dict[str, Any]:
        self._brush_service(site_id)
        account = self.account if site_id == MTEAM_SITE.site_id else self.site_accounts.get(site_id)
        if account is None:
            raise WebAppError("此站点不支持考核信息", 404)
        return account.active_examinations()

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
            if shared:
                for service in self.site_brushes.values():
                    service.wake()
            if shared or any(key.startswith("magic_") for key in changed):
                self.magic.wake()
            if any(key.startswith(("common_auto_reannounce_", "qbit_")) for key in changed):
                self.reannounce.wake()
            if "common_log_retention_days" in changed:
                self.history_retention.wake()
            return result

    def pending_downloads(self) -> dict[str, Any]:
        values = self.settings.load()
        client_id = self.download_admission.client_id(values)
        names = {site["site_id"]: site["name"] for site in self.settings.site_configs()}
        return {"items": [
            {key: item[key] for key in ("token", "site_id", "purpose", "name", "size_bytes", "status")}
            | {"site_name": names.get(item["site_id"], item["site_id"])}
            for item in self.download_admission.pending() if item["client_id"] == client_id
        ]}

    def resolve_download(self, payload: dict[str, Any]) -> dict[str, Any]:
        values = self.settings.load()
        qbit = self._bt_client(values)
        qbit.test_connection()
        return self.download_admission.resolve(
            values=values, qbit=qbit, token=str(payload.get("token") or ""),
            confirm_absent=payload.get("confirm_absent") is True,
        )

    def setting_secret(self, name: str) -> dict[str, str]:
        if name not in SECRET_KEYS:
            raise WebAppError("未知的凭据字段", 404)
        return {"name": name, "value": str(self.settings.load().get(name, "") or "")}

    def site_secret(self, site_id: str, name: str) -> dict[str, str]:
        if name not in SECRET_KEYS:
            raise WebAppError("未知的凭据字段", 404)
        site = self.settings.load()["site_configs"].get(site_id)
        if site is None or name not in site.get("settings", {}):
            raise WebAppError("站点凭据不存在", 404)
        return {"name": name, "value": str(site["settings"].get(name) or "")}

    def _bt_client(self, values: dict[str, Any] | None = None, *, cancellation=None):
        return ClientFactory.create(
            values or self.settings.load(), "qbittorrent", cancellation=cancellation
        )

    def _qbit_connection_recovered(self, values: dict[str, Any]) -> None:
        # A successful draft test or an old in-flight request must not clear
        # errors for a different saved connection.
        connection_keys = (
            "qbit_url", "qbit_username", "qbit_password", "qbit_api_key",
            "qbit_verify_cert", "common_user_agent",
        )
        with self._settings_update_lock:
            current = self.settings.load()
            if any(values.get(key) != current.get(key) for key in connection_keys):
                return
            with self._site_registry_lock:
                services = [self.brush, *self.site_brushes.values()]
            for service in services:
                service._clear_qbit_connection_error()

    def _site_driver(self, values: dict[str, Any] | None = None, *, cancellation=None):
        return SiteFactory.create(
            values or self.settings.load(), self.site_policy.adapter_type,
            cancellation=cancellation,
        )

    def brush_status(self) -> dict[str, Any]:
        # Preserve the default site's fields for CLI and existing API clients.
        default_status = self.brush.status()
        with self._site_registry_lock:
            services = self._active_brush_services()
        sites = []
        for site in self.settings.site_configs():
            service = services.get(site["site_id"])
            if service is None:
                continue
            status = default_status if service is self.brush else service.status()
            sites.append({
                **status,
                "site_id": site["site_id"],
                "site_name": site["name"],
                "adapter_type": site["adapter_type"],
                "capabilities": SiteRegistry.capabilities(service.site_policy),
            })
        return {
            **default_status, "sites": sites,
            "global_enabled": any(site["enabled"] for site in sites),
        }

    def messages(self, page: int = 1, page_size: int = 20, severity: str = "all") -> dict[str, Any]:
        self._sync_site_messages()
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
        self._sync_site_messages()
        result = self.message_store.message(message_id)
        if result is None:
            raise WebAppError("消息不存在", 404)
        payload = result.get("payload", {})
        if result.get("event_type") == "cycle" and not payload.get("cycle_report"):
            site_id = result.get("site_id") or MTEAM_SITE.site_id
            service = self.brush if site_id == MTEAM_SITE.site_id else self.site_brushes.get(site_id)
            report = service.status().get("cycle_report") if service else None
            if report and report.get("run_id") == payload.get("run_id"):
                payload["cycle_report"] = report
        return result

    def messages_after(self, message_id: int) -> list[dict[str, Any]]:
        self._sync_site_messages()
        return self.message_store.messages_after(message_id)

    def latest_message_id(self) -> int:
        self._sync_site_messages()
        return self.message_store.latest_message_id()

    def _sync_site_messages(self) -> None:
        with self._site_registry_lock:
            services = tuple(self.site_brushes.items())
        for site_id, service in services:
            source = service.state.message_store
            with self.database.lock, self.database.connection() as connection:
                row = connection.execute(
                    "SELECT COALESCE(MAX(source_id), 0) FROM site_message_imports WHERE site_id = ?",
                    (site_id,),
                ).fetchone()
                cursor = int(row[0])
            while True:
                batch = source.messages_after(cursor, 100)
                if not batch:
                    break
                for summary in batch:
                    source_id = int(summary["id"])
                    item = source.message(source_id)
                    cursor = source_id
                    if item is None:
                        continue
                    with self.database.lock, self.database.connection() as connection:
                        existing = connection.execute(
                            "SELECT 1 FROM site_message_imports WHERE site_id = ? AND source_id = ?",
                            (site_id, source_id),
                        ).fetchone()
                        if existing:
                            continue
                        message_id = _insert_message(
                            connection,
                            source=item["source"], event_type=item["event_type"],
                            severity=item["severity"], title=item["title"],
                            message=item["message"], details=item.get("details", ""),
                            trace_id=item.get("trace_id", ""),
                            error_type=item.get("error_type", ""),
                            traceback_text=item.get("traceback", ""),
                            payload=item.get("payload", {}),
                            occurred_unix=item.get("occurred_unix"),
                            occurred_at=item.get("occurred_at", ""),
                        )
                        connection.execute(
                            "UPDATE messages SET site_id = ? WHERE id = ?", (site_id, message_id)
                        )
                        connection.execute(
                            "INSERT INTO site_message_imports (site_id, source_id, message_id) VALUES (?, ?, ?)",
                            (site_id, source_id, message_id),
                        )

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

    def _brush_service(self, site_id: str) -> BrushService:
        with self._site_registry_lock:
            service = self.brush if site_id == MTEAM_SITE.site_id else self.site_brushes.get(site_id)
        if service is None or site_id not in self._active_brush_services():
            raise WebAppError("站点不存在", 404)
        return service

    def start_brush(self, site_id: str | None = None) -> dict[str, Any]:
        with self._settings_update_lock:
            if site_id is not None:
                return self._brush_service(site_id).start_brush()
            with self._site_registry_lock:
                services = self._active_brush_services()
            started = []
            errors = []
            for service in services.values():
                try:
                    service.start_brush()
                    started.append(service.site_policy.label)
                except Exception as exc:
                    message = exc.message if isinstance(exc, WebAppError) else str(exc)
                    errors.append(f"{service.site_policy.label}：{message}")
            if not started:
                raise WebAppError("没有可启动的刷流站点；" + "；".join(errors))
            message = f"已开始 {len(started)} 个站点刷流，立即执行一轮"
            if errors:
                message += "；未启动：" + "；".join(errors)
            return {"message": message, "enabled": True, "sites": started, "errors": errors}

    def stop_brush(self, site_id: str | None = None) -> dict[str, Any]:
        with self._settings_update_lock:
            if site_id is not None:
                return self._brush_service(site_id).set_enabled(False)
            with self._site_registry_lock:
                services = self._active_brush_services()
            previous = {}
            try:
                previous = self.settings.set_brush_enabled(False, site_ids=tuple(services))
            except Exception as exc:
                raise WebAppError(
                    "所有站点的当前刷流请求已中断，但停止状态保存失败，重启后可能恢复刷流：" + str(exc),
                    500,
                ) from exc
            finally:
                # Cancelling active work must not depend on a writable settings
                # file, or on validation of an unrelated site's parameters.
                for current_site_id, service in services.items():
                    service.apply_enabled(False, was_enabled=previous.get(current_site_id, False))
            return {"message": "已停止所有站点刷流，并中断当前刷流请求", "enabled": False}

    def trigger_brush(self) -> dict[str, Any]:
        try:
            return self._brush_service(MTEAM_SITE.site_id).trigger()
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

    def test_service(
        self, service: str, payload: dict[str, Any] | None = None,
        *, site_id: str = MTEAM_SITE.site_id,
    ) -> dict[str, Any]:
        if site_id == MTEAM_SITE.site_id:
            draft = {key: value for key, value in (payload or {}).items()
                     if not service.startswith('bark-') or key not in GLOBAL_BARK_SETTING_KEYS}
            values = self.settings.resolve_request(draft)
        else:
            if site_id not in self.site_brushes:
                raise WebAppError("站点不存在", 404)
            if service == "nexusphp" and self.site_brushes[site_id].site_policy.adapter_type in {"nexusphp", "kamept"}:
                values = self.site_brushes[site_id].settings.load()
                from .settings_schema import NEXUSPHP_DEFAULTS, KAMEPT_DEFAULTS
                for key, value in (payload or {}).items():
                    if key in (KAMEPT_DEFAULTS if self.site_brushes[site_id].site_policy.adapter_type == "kamept" else NEXUSPHP_DEFAULTS) and (key not in SECRET_KEYS or str(value).strip()):
                        values[key] = value
                driver = SiteFactory.create(values, self.site_brushes[site_id].site_policy.adapter_type)
                try:
                    return driver.test_connection()
                finally:
                    driver.close()
            adapter = self.site_brushes[site_id].site_policy.adapter_type
            if adapter in {"nexusphp", "kamept"} and (service == 'bark' or service.startswith('bark-')):
                from .settings_schema import NEXUSPHP_DEFAULTS, KAMEPT_DEFAULTS
                values = self.site_brushes[site_id].settings.load()
                allowed_rules = {'cookie_expired'} | ({'examination_passed'} if adapter == 'kamept' else set())
                if service.startswith('bark-') and service.removeprefix('bark-') not in allowed_rules:
                    raise WebAppError('此站点不支持该推送规则', 400)
                allowed = KAMEPT_DEFAULTS if adapter == 'kamept' else NEXUSPHP_DEFAULTS
            elif adapter == "mteams":
                values = self.site_brushes[site_id].settings.load()
                allowed = MTEAM_SITE_SETTING_KEYS
            else:
                raise WebAppError("通用 RSS 站点不提供此项测试", 400)
            for key, value in (payload or {}).items():
                if key in allowed and (key not in SECRET_KEYS or str(value).strip()):
                    values[key] = value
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
            self._qbit_connection_recovered(values)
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

    def protect_brush_tasks(self, hashes, protected):
        return self.tasks.protect_brush_tasks(hashes, protected)

    def preview_delete_brush_tasks(self, site_id, keep_protected=True, delete_files=True):
        return self.tasks.preview_delete_brush_tasks(site_id, keep_protected, delete_files)

    def delete_all_brush_tasks(self, token, confirmation):
        with self._settings_update_lock:
            return self.tasks.delete_all_brush_tasks(token, confirmation, stop_site=self.stop_brush)

    def set_category(self, torrent_hash: str, category: str) -> dict[str, Any]:
        return self.tasks.set_category(torrent_hash, category)

    def delete_task(self, torrent_hash: str, delete_files: bool) -> dict[str, Any]:
        return self.tasks.delete_task(torrent_hash, delete_files)

    _task_view = staticmethod(TaskService._task_view)
    _discount_end_unix = staticmethod(TaskService._discount_end_unix)
