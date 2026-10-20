"""Per-site brush scheduler and worker composition."""

from __future__ import annotations

import threading
import time
from typing import Any

from .brush_score import efficiency_reference as efficiency_reference
from .brush_score import efficiency_score as efficiency_score
from .brush_score import swarm_counts as swarm_counts
from .brush_score import torrent_efficiency as torrent_efficiency
from .brushing.constants import (
    AUTO_REANNOUNCE_SCAN_INTERVAL_SECONDS as AUTO_REANNOUNCE_SCAN_INTERVAL_SECONDS,
)
from .brushing.constants import DETAIL_RETRY_COUNT as DETAIL_RETRY_COUNT
from .brushing.constants import DISCOUNT_REFRESH_BATCH_SIZE as DISCOUNT_REFRESH_BATCH_SIZE
from .brushing.constants import DISCOUNT_REFRESH_INTERVAL_SECONDS, RETENTION_INTERVAL_SECONDS
from .brushing.constants import EFFICIENCY_MIN_SAMPLE_TASKS as EFFICIENCY_MIN_SAMPLE_TASKS
from .brushing.constants import EVICT_REASON_PREFIX as EVICT_REASON_PREFIX
from .brushing.constants import FREE_DISCOUNTS as FREE_DISCOUNTS
from .brushing.constants import ID_IN_NAME as ID_IN_NAME
from .brushing.constants import NOT_FREE_REASON_PREFIX as NOT_FREE_REASON_PREFIX
from .brushing.constants import SCORE_REASON_PREFIX as SCORE_REASON_PREFIX
from .brushing.constants import SHANGHAI_TIMEZONE as SHANGHAI_TIMEZONE
from .brushing.constants import UPLOAD_RATE_WINDOW_SECONDS as UPLOAD_RATE_WINDOW_SECONDS
from .brushing.cycle import BrushCycle
from .brushing.discounts import DiscountRefresh
from .brushing.policy import BrushPolicy
from .brushing.retention import BrushRetention
from .brushing.rss import parse_datetime as parse_datetime
from .brushing.rss import parse_rss_items as parse_rss_items
from .brushing.rss import utc_now
from .brushing.runtime import BrushRuntime
from .cancellation import BrushStopped, CancellationToken
from .diagnostics import exception_diagnostics
from .drivers import MTeamClient, QBitClient, SiteFactory
from .drivers import find_added_task as find_added_task
from .errors import ApiError, WebAppError
from .formatting import format_bytes as format_bytes
from .formatting import format_discount as format_discount
from .formatting import make_torrent_name as make_torrent_name
from .settings import SettingsStore
from .settings_schema import DEFAULT_BRUSH_DATABASE_PATH as DEFAULT_BRUSH_DATABASE_PATH
from .settings_schema import is_qbit_configured, resolve_database_path
from .sites import MTEAM_SITE
from .sites.base import SitePolicy
from .storage.brush import BrushStateStore
from .workers import worker_thread


class BrushService:
    """Brush scheduling and service control; workers have explicit dependencies."""

    def __init__(
        self,
        settings: SettingsStore,
        *,
        state: BrushStateStore | None = None,
        site_policy: SitePolicy = MTEAM_SITE,
        site_client_factory=None,
    ) -> None:
        self.settings = settings
        self.site_policy = site_policy
        self.state = state or BrushStateStore(
            resolve_database_path(getattr(settings, "path", None))
        )
        if site_client_factory is None:
            if site_policy is MTEAM_SITE:
                site_client_factory = (
                    lambda values, cancellation: MTeamClient(values, cancellation=cancellation)
                )
            else:
                site_client_factory = lambda values, cancellation: SiteFactory.create(
                    values, site_policy.adapter_type, cancellation=cancellation
                )
        self.runtime = BrushRuntime(
            settings,
            self.state,
            lambda values, cancellation: QBitClient(values, cancellation=cancellation),
            site_client_factory,
            site_policy=site_policy,
        )
        self.retention = BrushRetention(self.runtime)
        self.cycle = BrushCycle(self.runtime, self.retention)
        self.discounts = site_policy.create_discount_refresh(self.runtime)
        self._run_lock = threading.Lock()
        self._retention_lock = threading.Lock()
        self._stop = self.runtime._stop
        self._cycle_stop = self.runtime._cycle_stop
        self._wake = threading.Event()
        self._run_requested = threading.Event()
        self._retention_wake = threading.Event()
        self._thread = None
        self._retention_thread = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._cycle_stop.clear()
        worker_name = (
            "web-brush" if self.site_policy.site_id == MTEAM_SITE.site_id
            else f"web-brush-{self.site_policy.site_id}"
        )
        self._thread = worker_thread(worker_name, self._run_loop, self._stop)
        self._retention_thread = (
            worker_thread(f"{self.site_policy.site_id}-retention", self._retention_loop, self._stop)
            if self.site_policy.supports_retention else None
        )
        self._thread.start()
        if self._retention_thread:
            self._retention_thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._cycle_stop.set()
        self._cancel_active_http()
        self._wake.set()
        self._retention_wake.set()
        for thread in (self._thread, self._retention_thread):
            if thread and thread.is_alive():
                thread.join(timeout=5)

    def wake(self) -> None:
        self._wake.set()

    def set_enabled(self, enabled: bool) -> dict[str, Any]:
        previous = self.settings.set_brush_enabled(enabled)
        was_enabled = previous[self.site_policy.site_id]
        return self.apply_enabled(enabled, was_enabled=was_enabled)

    def apply_enabled(self, enabled: bool, *, was_enabled: bool) -> dict[str, Any]:
        """Apply a persisted switch without writing the settings file again."""
        enabled = bool(enabled)
        if was_enabled != bool(enabled):
            try:
                self.state.record_message(
                    source="刷流",
                    event_type="service_state",
                    severity="info",
                    title="刷流服务状态",
                    message="刷流已启用" if enabled else "刷流已停止",
                )
            except Exception:
                pass  # A notification write must not prevent service control.
        if enabled:
            self._cycle_stop.clear()
            self._run_requested.set()
            self._set_next_brush_at(time.monotonic())
            self._wake.set()
            self._retention_wake.set()
            return {"message": "刷流已开始", "enabled": True}
        self._cycle_stop.set()
        self._run_requested.clear()
        self._set_next_brush_at(None)
        self._cancel_active_http()
        self._wake.set()
        self._retention_wake.set()
        return {"message": "已停止刷流，正在中断当前请求并停止继续处理", "enabled": False}

    def start_brush(self) -> dict[str, Any]:
        values = self.settings.load()
        missing = self.missing_required_configuration(values)
        if missing:
            self.set_enabled(False)
            error = WebAppError("开始刷流前请补全以下必填设置：" + "、".join(missing))
            error.missing_fields = missing
            raise error
        try:
            qbit = self._qbit_client(values)
            qbit.test_connection()
        except Exception as exc:
            error = self._qbit_connection_failure(exc, "点击开始刷流时的连接检查")
            self.set_enabled(False)
            raise error from exc
        self._clear_qbit_connection_error()
        return self.set_enabled(True)

    def logs(
        self,
        since_unix: float,
        page: int = 1,
        page_size: int = 20,
        retention_days: int | float = 0,
    ) -> dict[str, Any]:
        self.state.purge_logs(retention_days)
        return self.state.logs(since_unix, page, page_size)

    def trigger(self) -> dict[str, Any]:
        if not self._run_lock.acquire(blocking=False):
            error = WebAppError("刷流任务正在运行", 409)
            try:
                message_id = self.state.record_message(
                    source="刷流",
                    event_type="cycle_rejected",
                    severity="error",
                    title="无法启动刷流",
                    message=error.message,
                    details="收到手动刷流请求时，已有一个刷流周期正在运行。",
                    error_type="WebAppError",
                )
                setattr(error, "message_id", message_id)
            except Exception:
                pass
            raise error
        self._set_activity_active("cycle", True)
        try:
            self._cycle_stop.clear()
            self._set_status(
                running=True,
                last_started=utc_now(),
                progress_percent=0,
                progress_label="准备刷流",
                progress_activity="cycle",
                cycle_eta_seconds=None,
                current_candidate=None,
                previous_candidate=None,
                last_error="",
                last_error_at="",
                last_trace_id="",
                last_error_type="",
                last_traceback="",
            )
            result = self._execute_cycle()
            self._set_status(
                running=False,
                last_finished=utc_now(),
                last_added=result["added"],
                last_message=result["message"],
                progress_percent=100,
                progress_label="本轮刷流完成",
                progress_activity="cycle",
                cycle_eta_seconds=None,
                last_error="",
                last_error_at="",
                last_trace_id="",
                last_error_type="",
                last_traceback="",
            )
            return result
        except Exception as exc:
            if isinstance(exc, BrushStopped):
                result = {"added": 0, "message": "刷流已停止"}
                self._set_status(
                    running=False,
                    last_finished=utc_now(),
                    last_added=0,
                    last_message=result["message"],
                    progress_label="刷流已停止",
                    progress_activity="cycle",
                    cycle_eta_seconds=None,
                    last_error="",
                    last_error_at="",
                    last_trace_id="",
                    last_error_type="",
                    last_traceback="",
                )
                return result
            diagnostic = exception_diagnostics(exc)
            self._set_status(
                running=False,
                last_finished=utc_now(),
                last_added=0,
                progress_label="本轮刷流失败",
                progress_activity="cycle",
                cycle_eta_seconds=None,
                last_error=diagnostic["message"],
                last_error_at=diagnostic["error_at"],
                last_trace_id=diagnostic["trace_id"],
                last_error_type=diagnostic["error_type"],
                last_traceback=diagnostic["traceback"],
            )
            raise
        finally:
            self._set_activity_active("cycle", False)
            self._run_lock.release()

    def migrate_category(self, category: str) -> dict[str, Any]:
        category = category.strip()
        if not category:
            raise WebAppError("刷流分类不能为空")
        if not self._run_lock.acquire(blocking=False):
            raise WebAppError("刷流任务正在运行，请稍后迁移分类", 409)
        values = self.settings.load()
        try:
            qbit = QBitClient(values)
            qbit.login()
            with self.runtime._reconcile_lock:
                tasks = qbit.tasks()
                self.state.reconcile(tasks)
                tracked = {
                    str(row["qbit_hash"]): row for row in self.state.rows()
                    if row.get("qbit_hash") and not row.get("protected")
                }
                migrated = 0
                for torrent_hash in tracked:
                    qbit.set_category(torrent_hash, category)
                    self.state.update_category(torrent_hash, category)
                    migrated += 1
            return {
                "message": f"已迁移 {migrated} 个刷流任务",
                "category": category,
                "count": migrated,
            }
        finally:
            self._run_lock.release()

    def tracked_hashes(self, tasks: list[dict[str, Any]]) -> set[str]:
        return self.state.reconcile(tasks)

    def record_map(self) -> dict[str, dict[str, Any]]:
        """已追踪的刷流任务记录，按 qBittorrent hash（小写）索引。"""
        return {
            str(row.get("qbit_hash", "")).lower(): row
            for row in self.state.rows()
            if row.get("qbit_hash")
        }

    def update_category(self, torrent_hash: str, category: str) -> None:
        self.state.update_category(torrent_hash, category)

    def remove_hash(self, torrent_hash: str) -> None:
        self.state.remove_hash(torrent_hash)

    def _run_loop(self) -> None:
        """刷流周期与本站优惠复查共用一个线程。"""
        next_brush_at = 0.0
        last_discount_refresh_at = time.monotonic()
        while not self._stop.is_set():
            values = self.settings.load()
            config_complete = self._configuration_complete(values)

            if not bool(values.get("brush_enabled", False)) or not config_complete:
                # Only explicit controls own cancellation. A Start request may
                # have arrived after this settings snapshot was read; setting
                # the flag here would cancel every newly requested cycle.
                next_brush_at = 0.0
                self._set_next_brush_at(None)
                last_discount_refresh_at = time.monotonic()
                wait_seconds = 30
            else:
                now = time.monotonic()
                interval = max(30, int(values.get("brush_interval_seconds", 120)))
                if next_brush_at <= 0 or self._run_requested.is_set():
                    next_brush_at = now
                self._set_next_brush_at(next_brush_at)
                if now >= next_brush_at:
                    self._run_requested.clear()
                    ran_cycle = self._run_background_cycle()
                    next_brush_at = time.monotonic() + (interval if ran_cycle else 5)
                    self._set_next_brush_at(next_brush_at)

                now = time.monotonic()
                if (bool(self.settings.load().get("brush_enabled", False))
                        and now - last_discount_refresh_at >= DISCOUNT_REFRESH_INTERVAL_SECONDS):
                    # 必须兜住：这个循环没有外层保护，异常逃出去会让整个刷流线程静默退出。
                    try:
                        self._run_discount_refresh()
                    except BrushStopped:
                        pass
                    except Exception as exc:  # noqa: BLE001
                        self._record_background_error(exc, activity="discount")
                    last_discount_refresh_at = time.monotonic()

                wait_seconds = max(0.5, min(60, next_brush_at - time.monotonic()))
            self._wake.wait(wait_seconds)
            self._wake.clear()

    def _retention_loop(self) -> None:
        """保种检查独立成一个线程。

        刷流周期要按本站 API 间隔逐个拉种子详情，间隔设到
        十几秒时一轮能跑十几分钟。两者原来跑在同一个线程里，这期间保种检查完全不执行，
        指标出现空洞，stallDL 和「持续低分」这类依赖连续采样的判定也跟着失效。
        """
        last_check_at = 0.0
        while not self._stop.is_set():
            values = self.settings.load()
            qbit_ok = is_qbit_configured(values)
            config_complete = qbit_ok and not self.site_policy.missing_brush_configuration(values)

            if not config_complete:
                last_check_at = 0.0
                self._retention_wake.wait(30)
                self._retention_wake.clear()
                continue

            if not bool(values.get("brush_enabled", False)):
                last_check_at = 0.0
                self._retention_wake.wait(30)
                self._retention_wake.clear()
                continue
            if time.monotonic() - last_check_at >= RETENTION_INTERVAL_SECONDS:
                self._run_background_retention(values)
                last_check_at = time.monotonic()
            remaining = RETENTION_INTERVAL_SECONDS - (time.monotonic() - last_check_at)
            self._retention_wake.wait(max(1.0, remaining))
            self._retention_wake.clear()

    def _run_background_cycle(self) -> bool:
        if not self._run_lock.acquire(blocking=False):
            return False
        activity_started = False
        try:
            if not bool(self.settings.load().get("brush_enabled", False)):
                return False
            self._set_activity_active("cycle", True)
            activity_started = True
            self._set_status(
                running=True,
                last_started=utc_now(),
                progress_percent=0,
                progress_label="准备刷流",
                progress_activity="cycle",
                cycle_eta_seconds=None,
                current_candidate=None,
                previous_candidate=None,
                last_error="",
                last_error_at="",
                last_trace_id="",
                last_error_type="",
                last_traceback="",
            )
            result = self._execute_cycle()
            self._set_status(
                running=False,
                last_finished=utc_now(),
                last_added=result["added"],
                last_message=result["message"],
                progress_percent=100,
                progress_label="本轮刷流完成",
                progress_activity="cycle",
                cycle_eta_seconds=None,
                last_error="",
                last_error_at="",
                last_trace_id="",
                last_error_type="",
                last_traceback="",
            )
        except BrushStopped:
            self._set_status(
                running=False,
                last_finished=utc_now(),
                last_added=0,
                last_message="刷流已停止",
                progress_label="刷流已停止",
                progress_activity="cycle",
                cycle_eta_seconds=None,
                last_error="",
                last_error_at="",
                last_trace_id="",
                last_error_type="",
                last_traceback="",
            )
        except Exception as exc:
            # _execute_cycle already persisted the failed cycle and its diagnostic.
            self._record_background_error(exc, activity="cycle", record_message=False)
        finally:
            if activity_started:
                self._set_activity_active("cycle", False)
            self._run_lock.release()
        return True

    def _run_background_retention(self, values: dict[str, Any]) -> None:
        if not self._retention_configured(values):
            return
        if not self._retention_lock.acquire(blocking=False):
            return
        activity_started = False
        try:
            if not bool(self.settings.load().get("brush_enabled", False)):
                return
            self._set_activity_active("retention", True)
            activity_started = True
            self._set_status(
                running=True,
                last_started=utc_now(),
                progress_percent=0,
                progress_label="准备保种检查",
                progress_activity="retention",
                last_error="",
                last_error_at="",
                last_trace_id="",
                last_error_type="",
                last_traceback="",
            )
            result = self._check_retention(values)
            self._set_status(
                running=False,
                last_finished=utc_now(),
                last_message=result["message"],
                progress_percent=100,
                progress_label="保种检查完成",
                progress_activity="retention",
                last_error="",
                last_error_at="",
                last_trace_id="",
                last_error_type="",
                last_traceback="",
            )
        except BrushStopped:
            self._set_status(
                running=False,
                last_finished=utc_now(),
                last_message="刷流已停止",
                progress_label="保种检查已停止",
                progress_activity="retention",
                last_error="",
                last_error_at="",
                last_trace_id="",
                last_error_type="",
                last_traceback="",
            )
        except Exception as exc:
            self._record_background_error(exc, activity="retention")
        finally:
            if activity_started:
                self._set_activity_active("retention", False)
            self._retention_lock.release()

    def _http_cancellation_scope(self):
        return self.runtime._http_cancellation_scope()

    def _current_http_cancellation(self) -> CancellationToken | None:
        return self.runtime._current_http_cancellation()

    def _cancel_active_http(self) -> None:
        return self.runtime._cancel_active_http()

    def _qbit_client(self, values: dict[str, Any]) -> QBitClient:
        return self.runtime._qbit_client(values)

    def _mteam_client(self, values: dict[str, Any]) -> MTeamClient:
        return self.runtime._mteam_client(values)

    def missing_required_configuration(self, values: dict[str, Any]) -> list[str]:
        return self.runtime.missing_required_configuration(values)

    def _qbit_connection_failure(self, exc: Exception, context: str) -> WebAppError:
        return self.runtime._qbit_connection_failure(exc, context)

    def _clear_qbit_connection_error(self) -> None:
        return self.runtime._clear_qbit_connection_error()

    def status(self) -> dict[str, Any]:
        return self.runtime.status()

    def _set_progress(self, percent: float, label: str, activity: str = "cycle") -> None:
        return self.runtime._set_progress(percent, label, activity)

    def _configuration_complete(self, values: dict[str, Any]) -> bool:
        return self.runtime._configuration_complete(values)

    def _set_next_brush_at(self, deadline: float | None) -> None:
        return self.runtime._set_next_brush_at(deadline)

    def _set_activity_active(self, activity: str, active: bool) -> None:
        return self.runtime._set_activity_active(activity, active)

    def _record_background_error(
        self, exc: Exception, activity: str | None = None, *, record_message: bool = True
    ) -> None:
        return self.runtime._record_background_error(exc, activity, record_message=record_message)

    def _set_status(self, **updates: Any) -> None:
        return self.runtime._set_status(**updates)

    def _check_stopped(self) -> None:
        return self.runtime._check_stopped()

    def _delay(self, minimum: float, maximum: float) -> None:
        return self.runtime._delay(minimum, maximum)

    def _check_retention(self, values: dict[str, Any]) -> dict[str, Any]:
        return self.retention._check_retention(values)

    def _check_retention_inner(self, values: dict[str, Any]) -> dict[str, Any]:
        return self.retention._check_retention_inner(values)

    def _evict_for_space(
        self,
        qbit: QBitClient,
        tasks: list[dict[str, Any]],
        brush_hashes: set[str],
        tracked_rows: dict[str, dict[str, Any]],
        brush_size: int,
        available: int,
        values: dict[str, Any],
    ) -> tuple[int, int]:
        return self.retention.reclaim_space(qbit, values)

    def _sync_only(self) -> None:
        return self.retention._sync_only()

    def _sync_only_inner(self) -> None:
        return self.retention._sync_only_inner()

    def _execute_cycle(self) -> dict[str, Any]:
        return self.cycle._execute_cycle()

    def _execute_cycle_inner(self) -> dict[str, Any]:
        return self.cycle._execute_cycle_inner()

    def _execute_cycle_body(self, run_id: int) -> dict[str, Any]:
        return self.cycle._execute_cycle_body(run_id)

    _download_torrent = staticmethod(BrushCycle._download_torrent)

    _add_response_ok = staticmethod(BrushCycle._add_response_ok)

    def _run_discount_refresh(self) -> None:
        if self.discounts is not None:
            return self.discounts._run_discount_refresh()

    def _run_discount_refresh_inner(self) -> None:
        if self.discounts is not None:
            return self.discounts._run_discount_refresh_inner()

    _is_torrent_not_found_error = staticmethod(DiscountRefresh._is_torrent_not_found_error)

    def _record_discount_warning(self, mteam_id: str, exc: ApiError) -> None:
        return self.discounts._record_discount_warning(mteam_id, exc)

    _retention_configured = staticmethod(BrushPolicy._retention_configured)
    _task_score = staticmethod(BrushPolicy._task_score)
    _not_free_reason = staticmethod(BrushPolicy._not_free_reason)
    _incomplete_timeout_hours = staticmethod(BrushPolicy._incomplete_timeout_hours)
    _stall_dl_cooldown_hours = staticmethod(BrushPolicy._stall_dl_cooldown_hours)
    _log_retention_days = staticmethod(BrushPolicy._log_retention_days)
    _retention_reason = staticmethod(BrushPolicy._retention_reason)
    _task_age_seconds = staticmethod(BrushPolicy._task_age_seconds)
    _seeding_seconds = staticmethod(BrushPolicy._seeding_seconds)
    _stalled_seconds = staticmethod(BrushPolicy._stalled_seconds)
    _low_score_seconds = staticmethod(BrushPolicy._low_score_seconds)
    _upload_rate_bytes_per_hour = staticmethod(BrushPolicy._upload_rate_bytes_per_hour)
    _over_space_budget = staticmethod(BrushPolicy._over_space_budget)
    _task_size_bytes = staticmethod(BrushPolicy._task_size_bytes)
    _task_used_bytes = staticmethod(BrushPolicy._task_used_bytes)
    _discount_priority = staticmethod(BrushPolicy._discount_priority)
