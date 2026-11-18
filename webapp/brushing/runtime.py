"""Per-site brush runtime, cancellation and resource ownership."""

from __future__ import annotations

import random
import threading
import time
from contextlib import contextmanager
from typing import Any

from ..cancellation import BrushStopped, CancellationToken
from ..diagnostics import exception_diagnostics
from ..drivers import QBitClient, SiteDriver
from ..drivers.mteams import MTeamsDriver
from ..errors import WebAppError
from ..storage.brush import BRUSH_MANAGEMENT_LOCK
from ..settings_schema import is_qbit_configured
from ..sites import MTEAM_SITE
from ..sites.base import SitePolicy
from .rss import utc_now


class BrushRuntime:
    """Shared cancellation and progress state, independent of scheduling."""

    def __init__(
        self, settings, state, qbit_factory, site_factory, *, site_policy: SitePolicy = MTEAM_SITE
    ):
        self.settings = settings
        self.state = state
        self.qbit_factory = qbit_factory
        self.site_factory = site_factory
        self.site_policy = site_policy
        self.global_hash_provider = None
        self.brush_state_provider = None
        self.download_admission = None
        self.cookie_expired_notifier = None
        # reconcile 会对比「当前 qBittorrent 任务列表」和数据库记录，删掉对不上的那
        # 些。两个线程各拿一份快照去调它，就会用旧快照删掉对方刚写入的记录，所以统一
        # 串行化。
        self._reconcile_lock = BRUSH_MANAGEMENT_LOCK
        self._stop = threading.Event()
        self._cycle_stop = threading.Event()
        self._http_cancellation_lock = threading.Lock()
        self._active_http_cancellations: set[CancellationToken] = set()
        self._http_cancellation_local = threading.local()
        self._status_lock = threading.Lock()
        self._status: dict[str, Any] = {
            "running": False,
            "last_started": "",
            "last_finished": "",
            "last_cycle_started": "",
            "last_cycle_finished": "",
            "last_added": 0,
            "last_message": "",
            "progress_percent": 0,
            "progress_label": "尚未运行",
            "progress_activity": "idle",
            "cycle_eta_seconds": None,
            "current_candidate": None,
            "previous_candidate": None,
            "cycle_report": None,
            "last_error": "",
            "last_error_at": "",
            "last_trace_id": "",
            "last_error_type": "",
            "last_traceback": "",
            "qbit_connection_error": "",
            "qbit_connection_error_at": "",
        }
        self._status.update(self.state.latest_brush_cycle_times())
        self._cycle_active = False
        self._retention_active = False
        self._activity_progress: dict[str, dict[str, Any]] = {
            "cycle": {
                "progress_percent": 0,
                "progress_label": "尚未运行",
                "cycle_eta_seconds": None,
                "current_candidate": None,
                "previous_candidate": None,
            },
            "retention": {"progress_percent": 0, "progress_label": "等待保种检查"},
        }
        self._next_brush_at: float | None = None

    @contextmanager
    def _http_cancellation_scope(self):
        current = getattr(self._http_cancellation_local, "token", None)
        if current is not None:
            yield current
            return
        token = CancellationToken()
        with self._http_cancellation_lock:
            self._active_http_cancellations.add(token)
        self._http_cancellation_local.token = token
        self._http_cancellation_local.resources = []
        try:
            yield token
        finally:
            for resource in reversed(self._http_cancellation_local.resources):
                try:
                    resource.close()
                except Exception:
                    pass  # Cleanup must not replace cancellation or the operation's error.
            self._http_cancellation_local.resources = []
            self._http_cancellation_local.token = None
            with self._http_cancellation_lock:
                self._active_http_cancellations.discard(token)

    def _current_http_cancellation(self) -> CancellationToken | None:
        return getattr(self._http_cancellation_local, "token", None)

    def _cancel_active_http(self) -> None:
        with self._http_cancellation_lock:
            cancellations = list(self._active_http_cancellations)
        for cancellation in cancellations:
            cancellation.cancel()

    def _qbit_client(self, values: dict[str, Any]) -> QBitClient:
        return self.qbit_factory(values, self._current_http_cancellation())

    def _site_client(self, values: dict[str, Any]) -> SiteDriver:
        client = self.site_factory(values, self._current_http_cancellation())
        if hasattr(client, "cookie_saver"):
            client.cookie_saver = getattr(self.settings, "save_site_cookie", None)
        if hasattr(client, "login_failure_callback") and self.cookie_expired_notifier:
            client.login_failure_callback = lambda: self.cookie_expired_notifier(values)
        resources = getattr(self._http_cancellation_local, "resources", None)
        if resources is not None:
            resources.append(client)
        return client

    def _mteam_client(self, values: dict[str, Any]) -> SiteDriver:
        return self._site_client(values)

    def missing_required_configuration(self, values: dict[str, Any]) -> list[str]:
        missing = self.site_policy.missing_brush_configuration(values)
        if not is_qbit_configured(values):
            missing.insert(0, "qBittorrent WebUI 地址")
        return missing

    def _qbit_connection_failure(self, exc: Exception, context: str) -> WebAppError:
        diagnostic = exception_diagnostics(exc)
        message = (
            f"{context}失败：无法连接或认证 qBittorrent：{diagnostic['message']}。"
            "请检查 WebUI 地址、API key 或匿名访问设置。"
        )
        self._set_status(
            qbit_connection_error=message,
            qbit_connection_error_at=diagnostic["error_at"],
        )
        return WebAppError(message, 502)

    def _clear_qbit_connection_error(self) -> None:
        with self._status_lock:
            previous = self._status.get("qbit_connection_error", "")
            updates: dict[str, Any] = {
                "qbit_connection_error": "",
                "qbit_connection_error_at": "",
            }
            if previous and self._status.get("last_error") == previous:
                updates.update(
                    {
                        "last_error": "",
                        "last_error_at": "",
                        "last_trace_id": "",
                        "last_error_type": "",
                        "last_traceback": "",
                    }
                )
            self._status.update(updates)

    def status(self) -> dict[str, Any]:
        with self._status_lock:
            result = dict(self._status)
            next_brush_at = self._next_brush_at
            cycle_running = self._cycle_active
            retention_running = self._retention_active
            active_activity = "cycle" if cycle_running else "retention" if retention_running else ""
            if active_activity:
                result.update(self._activity_progress[active_activity])
                result["progress_activity"] = active_activity
            result["running"] = cycle_running or retention_running
            result["cycle_running"] = cycle_running
            result["retention_running"] = retention_running
        values = self.settings.load()
        enabled = bool(values.get("brush_enabled", False))
        scheduler_ready = enabled and self._configuration_complete(values)
        result.update(
            {
                "site_id": self.site_policy.site_id,
                "site_name": self.site_policy.label,
                "enabled": enabled,
                "interval_seconds": int(values.get("brush_interval_seconds", 120)),
                "tracked_count": self.state.count(),
                "scheduler_ready": scheduler_ready,
                "missing_required_configuration": self.missing_required_configuration(values),
                "qbit_connection_error": result.get("qbit_connection_error", ""),
                "qbit_connection_error_at": result.get("qbit_connection_error_at", ""),
                "next_run_in_seconds": (
                    max(0, int(next_brush_at - time.monotonic()))
                    if next_brush_at is not None and scheduler_ready and not cycle_running
                    else None
                ),
            }
        )
        if self.site_policy.adapter_type == "mteams":
            cooldown = MTeamsDriver.cooldown_status(values)
            result.update({"cooldown_remaining_seconds": cooldown["remaining_seconds"],
                           "cooldown_until_unix": cooldown["until_unix"],
                           "cooldown_source": cooldown["source"]})
        return result

    def _set_progress(self, percent: float, label: str, activity: str = "cycle") -> None:
        self._set_status(
            progress_percent=max(0, min(100, round(percent))),
            progress_label=label,
            progress_activity=activity,
        )

    def _configuration_complete(self, values: dict[str, Any]) -> bool:
        return not self.missing_required_configuration(values)

    def _set_next_brush_at(self, deadline: float | None) -> None:
        with self._status_lock:
            self._next_brush_at = deadline

    def _set_activity_active(self, activity: str, active: bool) -> None:
        with self._status_lock:
            if activity == "cycle":
                self._cycle_active = active
                self._status["last_cycle_started" if active else "last_cycle_finished"] = utc_now()
            elif activity == "retention":
                self._retention_active = active

    def _record_background_error(
        self,
        exc: Exception,
        activity: str | None = None,
        *,
        record_message: bool = True,
    ) -> None:
        diagnostic = exception_diagnostics(exc)
        with self._status_lock:
            activity = activity or self._status.get("progress_activity")
        progress_label = {
            "retention": "保种检查失败",
            "discount": "优惠状态复查失败",
        }.get(activity, "本轮刷流失败")
        self._set_status(
            running=False,
            last_finished=utc_now(),
            last_added=0,
            progress_label=progress_label,
            progress_activity=activity or "cycle",
            last_error=diagnostic["message"],
            last_error_at=diagnostic["error_at"],
            last_trace_id=diagnostic["trace_id"],
            last_error_type=diagnostic["error_type"],
            last_traceback=diagnostic["traceback"],
        )
        if record_message:
            try:
                self.state.record_message(
                    source="刷流",
                    event_type="background_error",
                    severity="error",
                    title=progress_label,
                    message=diagnostic["message"],
                    details=f"刷流后台任务：{activity or 'cycle'}",
                    trace_id=diagnostic["trace_id"],
                    error_type=diagnostic["error_type"],
                    traceback_text=diagnostic["traceback"],
                )
            except Exception:
                pass  # Keep the scheduler alive even if notification storage is unavailable.

    def _set_status(self, **updates: Any) -> None:
        with self._status_lock:
            self._status.update(updates)
            activity = updates.get("progress_activity")
            if activity in self._activity_progress and any(
                key in updates
                for key in (
                    "progress_percent",
                    "progress_label",
                    "cycle_eta_seconds",
                    "current_candidate",
                    "previous_candidate",
                )
            ):
                self._activity_progress[activity].update(
                    {
                        key: updates[key]
                        for key in (
                            "progress_percent",
                            "progress_label",
                            "cycle_eta_seconds",
                            "current_candidate",
                            "previous_candidate",
                        )
                        if key in updates
                    }
                )

    def _check_stopped(self) -> None:
        cancellation = self._current_http_cancellation()
        if (
            self._stop.is_set()
            or self._cycle_stop.is_set()
            or (cancellation is not None and cancellation.cancelled)
        ):
            raise BrushStopped()

    def _delay(self, minimum: float, maximum: float) -> None:
        self._check_stopped()
        delay = random.uniform(minimum, maximum)
        if delay > 0:
            if self._cycle_stop.wait(delay):
                raise BrushStopped()
        self._check_stopped()
