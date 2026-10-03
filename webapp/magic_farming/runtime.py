"""Background service that estimates and manages M-Team magic tasks."""

from __future__ import annotations

import random
import threading
import time
from datetime import UTC, datetime
from typing import Any, Mapping

from ..cancellation import CancellationToken
from ..diagnostics import exception_diagnostics
from ..magic_score import number
from .constants import (
    DEFAULT_MAGIC_CANDIDATE_INTERVAL_SECONDS,
    DEFAULT_MAGIC_HISTORY_INTERVAL_SECONDS,
    DEFAULT_MAGIC_REPLACEMENT_COOLDOWN_HOURS,
    DEFAULT_MAGIC_SITE_INTERVAL_SECONDS,
)
from .exceptions import MagicStopped


class MagicRuntime:
    def __init__(
        self, settings, state, messages, qbit_factory, site_factory,
        *, site_id: str = "mteam-default",
    ):
        self.cancellation = CancellationToken()
        self.settings = settings
        self.state = state
        self.message_store = messages
        self.qbit_factory = qbit_factory
        self.site_factory = site_factory
        self.site_id = site_id
        self._stop = threading.Event()
        self._wake = threading.Event()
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

    def note_removed_hash(self, torrent_hash: str, values: Mapping[str, Any] | None = None) -> None:
        """Cool down a replacement candidate after its new task disappears."""

        normalized = str(torrent_hash or "").strip().lower()
        if not normalized:
            return
        active_values = values or self.settings.load()
        cooldown_hours = max(
            0,
            int(
                active_values.get(
                    "magic_replacement_cooldown_hours",
                    DEFAULT_MAGIC_REPLACEMENT_COOLDOWN_HOURS,
                )
                or 0
            ),
        )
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
        interval = max(
            60,
            int(
                values.get("magic_snapshot_interval_seconds", DEFAULT_MAGIC_SITE_INTERVAL_SECONDS)
                or DEFAULT_MAGIC_SITE_INTERVAL_SECONDS
            ),
        )
        return (
            self._last_site_fetch_monotonic <= 0
            or time.monotonic() - self._last_site_fetch_monotonic >= interval
        )

    def _candidate_refresh_due(self, values: dict[str, Any]) -> bool:
        interval = max(
            60,
            int(
                values.get(
                    "magic_candidate_refresh_seconds", DEFAULT_MAGIC_CANDIDATE_INTERVAL_SECONDS
                )
                or DEFAULT_MAGIC_CANDIDATE_INTERVAL_SECONDS
            ),
        )
        return (
            self._last_candidate_fetch_monotonic <= 0
            or time.monotonic() - self._last_candidate_fetch_monotonic >= interval
        )

    def _candidate_history_due(self, values: dict[str, Any]) -> bool:
        interval = max(
            60,
            int(
                values.get(
                    "magic_history_candidate_interval_seconds",
                    DEFAULT_MAGIC_HISTORY_INTERVAL_SECONDS,
                )
                or DEFAULT_MAGIC_HISTORY_INTERVAL_SECONDS
            ),
        )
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
            int(
                values.get("magic_snapshot_interval_seconds", DEFAULT_MAGIC_SITE_INTERVAL_SECONDS)
                or DEFAULT_MAGIC_SITE_INTERVAL_SECONDS
            )
            - retry,
        )
        self._last_candidate_fetch_monotonic = time.monotonic() - max(
            0,
            int(
                values.get(
                    "magic_candidate_refresh_seconds", DEFAULT_MAGIC_CANDIDATE_INTERVAL_SECONDS
                )
                or DEFAULT_MAGIC_CANDIDATE_INTERVAL_SECONDS
            )
            - retry,
        )

    def _api_call(self, values: dict[str, Any], method: Any, *args: Any, **kwargs: Any) -> Any:
        with self._api_lock:
            minimum = max(
                0.0,
                float(
                    values.get(
                        "common_api_delay_min_seconds", values.get("brush_api_request_delay_min", 3)
                    )
                    or 0
                ),
            )
            maximum = max(
                minimum,
                float(
                    values.get(
                        "common_api_delay_max_seconds", values.get("brush_api_request_delay_max", 5)
                    )
                    or minimum
                ),
            )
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
                    site_id=self.site_id,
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
                    site_id=self.site_id,
                )
            except Exception:
                pass  # Notification storage must not interrupt the automation cycle.
