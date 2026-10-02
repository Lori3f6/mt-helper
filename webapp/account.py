"""Account refresh lifecycle, retry policy and cached account reads."""

from __future__ import annotations

import threading
import time
from typing import Any

from .cancellation import CancellationToken, OperationCancelled
from .errors import WebAppError
from .settings_schema import (
    ACCOUNT_CACHE_INTERVAL_SECONDS,
    ACCOUNT_INFO_RETRY_COUNT,
    ACCOUNT_INFO_RETRY_DELAY_SECONDS,
)
from .sites import MTEAM_SITE
from .sites.base import SitePolicy
from .sites.nexusphp import SiteLoginRequired
from .workers import worker_thread


class AccountRefreshStopped(OperationCancelled):
    pass


class AccountService:
    def __init__(
        self, settings, site_driver, record_message, guard, notifier, snapshot_provider,
        *, site_policy: SitePolicy = MTEAM_SITE,
    ):
        self.cancellation = CancellationToken()
        self.settings = settings
        self._site_driver = site_driver
        self.site_policy = site_policy
        self.record_message = record_message
        self.guard = guard
        self.evaluate = guard.evaluate
        self.account_failure = notifier.account_failure
        self.notifier = notifier
        self._snapshot_provider = snapshot_provider
        self._account_cache_lock = threading.RLock()
        self._account_refresh_lock = threading.Lock()
        self._account_refresh_stop = threading.Event()
        self._account_refresh_thread: threading.Thread | None = None
        self._account_cache: dict[str, Any] | None = None
        self._account_cache_key: tuple[str, ...] | None = None
        self._account_cache_updated_at = 0.0
        self._account_cache_attempted_at = 0.0
        self._account_cache_error: str | None = None
        self._account_cache_error_key: tuple[str, ...] | None = None

    def start(self) -> None:
        if self._account_refresh_thread and self._account_refresh_thread.is_alive():
            return
        self.cancellation = CancellationToken()
        self._account_refresh_stop.clear()
        self._account_refresh_thread = worker_thread(
            f"{self.site_policy.site_id}-account-cache", self._refresh_account_info_loop,
            self._account_refresh_stop
        )
        self._account_refresh_thread.start()

    def stop(self) -> None:
        self._account_refresh_stop.set()
        self.cancellation.cancel()
        if self._account_refresh_thread and self._account_refresh_thread.is_alive():
            self._account_refresh_thread.join(timeout=2)

    def _account_settings_key(self, values: dict[str, Any]) -> tuple[str, ...]:
        # Keep the API key only in memory; it is never sent to the browser.
        return self.site_policy.account_cache_key(values)

    @staticmethod
    def _empty_account_info(hourly: Any = None) -> dict[str, Any]:
        return {
            "username": "",
            "uid": None,
            "share_rate": None,
            "uploaded": None,
            "downloaded": None,
            "bonus": None,
            "hourly_bonus": hourly,
            "configured": False,
        }

    def _refresh_account_info_loop(self) -> None:
        while not self._account_refresh_stop.is_set():
            try:
                values = self.settings.load()
                browser_site = self.site_policy.adapter_type in {"nexusphp", "kamept"}
                interval = max(60, int(values.get("nexusphp_cookie_refresh_minutes", 15)) * 60)
                if not browser_site or (values.get("nexusphp_auto_refresh_cookie", True)
                    and time.monotonic() - self._account_cache_attempted_at >= interval):
                    self._fetch_account_info()
            except OperationCancelled:
                return
            except Exception as exc:
                self._record_account_refresh_error(exc)
            if self._account_refresh_stop.wait(ACCOUNT_CACHE_INTERVAL_SECONDS):
                return

    def _record_account_refresh_error(self, exc: Exception) -> None:
        values = self.settings.load()
        key = self._account_settings_key(values)
        message = str(exc) or type(exc).__name__
        with self._account_cache_lock:
            should_log = (
                self._account_cache_error_key != key or self._account_cache_error != message
            )
            self._account_cache_error = message
            self._account_cache_error_key = key
        if should_log:
            try:
                self.record_message(
                    source=f"{self.site_policy.label} 账号信息",
                    event_type="account_refresh_failed",
                    severity="error",
                    title="账号信息刷新失败",
                    message=message,
                    error_type=type(exc).__name__,
                    payload={"account_cache": True, "site_id": self.site_policy.site_id},
                    site_id=self.site_policy.site_id,
                )
            except Exception:
                pass
            if self.site_policy.adapter_type in {"nexusphp", "kamept"}:
                if isinstance(exc, SiteLoginRequired):
                    self.notifier.cookie_expired(values)
            else:
                self.account_failure(values)

    def _fetch_account_info(self, *, force: bool = True) -> dict[str, Any]:
        values = self.settings.load()
        key = self._account_settings_key(values)
        with self._account_refresh_lock:
            with self._account_cache_lock:
                if (
                    not force
                    and self._account_cache is not None
                    and self._account_cache_key == key
                    and time.monotonic() - self._account_cache_updated_at
                    < ACCOUNT_CACHE_INTERVAL_SECONDS
                ):
                    return dict(self._account_cache)
                self._account_cache_attempted_at = time.monotonic()
            if not self.site_policy.account_configured(values):
                result = self._empty_account_info()
            else:
                site = None
                try:
                    for attempt in range(ACCOUNT_INFO_RETRY_COUNT + 1):
                        try:
                            if site is None:
                                site = self._site_driver(values, cancellation=self.cancellation)
                            if hasattr(site, "cookie_saver"):
                                site.cookie_saver = getattr(self.settings, "save_site_cookie", None)
                            if hasattr(site, "login_failure_callback"):
                                site.login_failure_callback = lambda: self.notifier.cookie_expired(values)
                            result = site.get_account_status()
                            break
                        except (OperationCancelled, SiteLoginRequired):
                            raise
                        except Exception:
                            if attempt >= ACCOUNT_INFO_RETRY_COUNT:
                                raise
                            if self._account_refresh_stop.wait(ACCOUNT_INFO_RETRY_DELAY_SECONDS):
                                raise AccountRefreshStopped()
                finally:
                    if site is not None and callable(getattr(site, "close", None)):
                        site.close()
                        if getattr(site, "saved_cookie", False) is True:
                            # Key this result to the session that produced it, even
                            # if another manual edit lands immediately after rotation.
                            key = self._account_settings_key({
                                **values, "nexusphp_cookie": site.persisted_cookie,
                            })
            self.evaluate(result, values)
            if self.site_policy.adapter_type == "kamept":
                for examination in result.get('site_details', {}).get('kamept', {}).get('examinations', []):
                    if examination.get('status') == 'PASSED':
                        self.notifier.examination_passed(values, result.get('uid'), examination)
            with self._account_cache_lock:
                self._account_cache = dict(result)
                self._account_cache_key = key
                self._account_cache_updated_at = time.monotonic()
                self._account_cache_error = None
                self._account_cache_error_key = None
            return dict(result)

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

        snapshot = self._snapshot_provider() or {}
        info = dict(cached if cached is not None else self._empty_account_info())
        info["site_id"] = self.site_policy.site_id
        info["site_name"] = self.site_policy.label
        if snapshot.get("site_final_bs") is not None:
            info["hourly_bonus"] = snapshot.get("site_final_bs")
        return info

    def active_examinations(self) -> dict[str, Any]:
        values = self.settings.load()
        if not self.site_policy.supports_examinations or not self.site_policy.account_configured(values):
            return {"items": []}
        if self.site_policy.adapter_type == 'kamept':
            account = self.account_info()
            return {"site_id": self.site_policy.site_id,
                    "items": account.get('site_details', {}).get('kamept', {}).get('examinations', [])}
        site = self._site_driver(values, cancellation=self.cancellation)
        try:
            return {"site_id": self.site_policy.site_id, "items": site.get_active_examinations()}
        finally:
            if callable(getattr(site, "close", None)):
                site.close()

    def settings_changed(self, values, payload):
        if values.get("seedbox_auto_pause_tasks") and "seedbox_auto_pause_tasks" in payload:
            with self._account_cache_lock:
                cached = dict(self._account_cache) if self._account_cache else None
            if cached is not None:
                self.guard.evaluate(cached, values, force_pause=True)
