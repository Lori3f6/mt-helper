"""Background service that estimates and manages M-Team magic tasks."""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from typing import Any, Mapping

from .cancellation import CancellationToken
from .diagnostics import exception_diagnostics as exception_diagnostics
from .drivers import MagicDriverFactory, QBitClient
from .drivers import find_added_task as find_added_task
from .errors import ApiError as ApiError
from .errors import WebAppError
from .formatting import format_bytes
from .formatting import format_discount as format_discount
from .formatting import make_torrent_name as make_torrent_name
from .magic_farming.budget import MagicBudget
from .magic_farming.candidates import MagicCandidates
from .magic_farming.constants import (
    DEFAULT_MAGIC_CANDIDATE_CACHE_SECONDS as DEFAULT_MAGIC_CANDIDATE_CACHE_SECONDS,
)
from .magic_farming.constants import (
    DEFAULT_MAGIC_CANDIDATE_INTERVAL_SECONDS as DEFAULT_MAGIC_CANDIDATE_INTERVAL_SECONDS,
)
from .magic_farming.constants import (
    DEFAULT_MAGIC_HISTORY_INTERVAL_SECONDS as DEFAULT_MAGIC_HISTORY_INTERVAL_SECONDS,
)
from .magic_farming.constants import (
    DEFAULT_MAGIC_MAX_DELETE_PER_CYCLE as DEFAULT_MAGIC_MAX_DELETE_PER_CYCLE,
)
from .magic_farming.constants import (
    DEFAULT_MAGIC_MAX_SPACE_GB,
    DEFAULT_MAGIC_MIN_FREE_SPACE_GB,
    DEFAULT_MAGIC_REPLACEMENT_MIN_DELTA_B,
    DEFAULT_MAGIC_REPLACEMENT_MIN_DENSITY_GAIN,
    DEFAULT_MAGIC_REPLACEMENT_RESERVE_GB,
    DEFAULT_MAGIC_SITE_INTERVAL_SECONDS,
    MAGIC_SYNC_INTERVAL_SECONDS,
)
from .magic_farming.constants import (
    DEFAULT_MAGIC_REPLACEMENT_COOLDOWN_HOURS as DEFAULT_MAGIC_REPLACEMENT_COOLDOWN_HOURS,
)
from .magic_farming.constants import (
    DEFAULT_MAGIC_REPLACEMENT_MAX_SIZE_DELTA_GB as DEFAULT_MAGIC_REPLACEMENT_MAX_SIZE_DELTA_GB,
)
from .magic_farming.constants import (
    DEFAULT_MAGIC_REPLACEMENT_MAX_SIZE_GROWTH_RATIO as DEFAULT_MAGIC_REPLACEMENT_MAX_SIZE_GROWTH_RATIO,
)
from .magic_farming.constants import (
    DEFAULT_MAGIC_REPLACEMENT_VERIFY_SNAPSHOTS as DEFAULT_MAGIC_REPLACEMENT_VERIFY_SNAPSHOTS,
)
from .magic_farming.constants import (
    DEFAULT_MAGIC_REPLACEMENT_VERIFY_TIMEOUT_SECONDS as DEFAULT_MAGIC_REPLACEMENT_VERIFY_TIMEOUT_SECONDS,
)
from .magic_farming.constants import DEFAULT_MAX_TOTAL_TASKS as DEFAULT_MAX_TOTAL_TASKS
from .magic_farming.constants import ELIGIBLE_DISCOUNTS as ELIGIBLE_DISCOUNTS
from .magic_farming.constants import MAX_PUBLIC_MAGIC_CANDIDATES as MAX_PUBLIC_MAGIC_CANDIDATES
from .magic_farming.constants import MAX_USER_TORRENT_PAGES as MAX_USER_TORRENT_PAGES
from .magic_farming.constants import TWO_X_DISCOUNTS as TWO_X_DISCOUNTS
from .magic_farming.data import MagicData
from .magic_farming.exceptions import MagicStopped
from .magic_farming.manual import MagicManual
from .magic_farming.policy import MagicPolicy
from .magic_farming.replacements import MagicReplacements
from .magic_farming.retention import MagicRetention
from .magic_farming.runtime import MagicRuntime
from .magic_farming.site import MagicSite
from .magic_score import BYTES_PER_GIB as BYTES_PER_GIB
from .magic_score import SECONDS_PER_WEEK as SECONDS_PER_WEEK
from .magic_score import MagicFormulaParameters
from .magic_score import count_bonus as count_bonus
from .magic_score import final_formula_value as final_formula_value
from .magic_score import formula_base as formula_base
from .magic_score import integer as integer
from .magic_score import local_estimate as local_estimate
from .magic_score import number as number
from .magic_score import parameters_from_mapping as parameters_from_mapping
from .magic_score import parse_datetime as parse_datetime
from .magic_score import parse_size_bytes as parse_size_bytes
from .magic_score import target_a_for_final_bonus as target_a_for_final_bonus
from .magic_score import torrent_contribution as torrent_contribution
from .settings_schema import DEFAULT_BRUSH_DATABASE_PATH as DEFAULT_BRUSH_DATABASE_PATH
from .settings_schema import is_qbit_configured, resolve_database_path
from .sites import MTEAM_SITE
from .storage.magic import MagicStateStore
from .workers import worker_thread


class MagicService:
    """Magic scheduler and application interface, composing independent workers."""

    def __init__(
        self,
        settings: Any,
        message_store: Any | None = None,
        *,
        state: MagicStateStore | None = None,
        site_policy=MTEAM_SITE,
    ) -> None:
        self.settings = settings
        self.site_policy = site_policy
        self.message_store = message_store
        self.state = state or MagicStateStore(
            resolve_database_path(getattr(settings, "path", None))
        )
        self._thread = None
        self._run_lock = threading.Lock()
        self.runtime = MagicRuntime(
            settings,
            self.state,
            message_store,
            lambda values: QBitClient(values, cancellation=self.runtime.cancellation),
            lambda values: MagicDriverFactory.create(
                values, self.site_policy.adapter_type, cancellation=self.runtime.cancellation
            ),
            site_id=self.site_policy.site_id,
        )
        self.budget = MagicBudget(self.runtime)
        self.site = MagicSite(self.runtime)
        self.candidates = MagicCandidates(self.runtime, self.budget)
        self.replacements = MagicReplacements(self.runtime, self.budget, self.candidates)
        self.retention = MagicRetention(self.runtime)
        self.manual = MagicManual(self.runtime, self.budget, self._run_lock)

    def start(self) -> None:
        with self.runtime._status_lock:
            if self._thread and self._thread.is_alive():
                return
            self.runtime.cancellation = CancellationToken()
            self.runtime._stop.clear()
            self.runtime._wake.clear()
            self._thread = worker_thread("web-magic", self._run_loop, self.runtime._stop)
            self._thread.start()

    def stop(self) -> None:
        thread = self._thread
        self.runtime._stop.set()
        self.runtime.cancellation.cancel()
        self.runtime._wake.set()
        if thread and thread.is_alive():
            thread.join(timeout=8)
        with self.runtime._status_lock:
            if thread is None or not thread.is_alive():
                self._thread = None
                self.runtime._status["running"] = False

    def wake(self) -> None:
        self.runtime._wake.set()

    def set_enabled(self, enabled: bool) -> dict[str, Any]:
        enabled = bool(enabled)
        was_enabled = bool(self.settings.load().get("magic_enabled", False))
        self.settings.update({"magic_enabled": enabled})
        return self.apply_enabled(enabled, was_enabled=was_enabled)

    def apply_enabled(self, enabled: bool, *, was_enabled: bool) -> dict[str, Any]:
        """Apply a persisted switch without writing the settings file again."""
        enabled = bool(enabled)
        with self.runtime._status_lock:
            self.runtime._status["enabled"] = enabled
            self.runtime._status["last_message"] = "刷魔已启用" if enabled else "刷魔已停止"
        if was_enabled != enabled and self.message_store is not None:
            try:
                self.message_store.record_message(
                    source="刷魔",
                    event_type="service_state",
                    severity="info",
                    title="刷魔服务状态",
                    message="刷魔已启用" if enabled else "刷魔已停止",
                    site_id=self.site_policy.site_id,
                )
            except Exception:
                pass  # A notification write must not prevent service control.
        self.start()
        self.wake()
        return self.status()

    def status(self) -> dict[str, Any]:
        values = self.settings.load()
        latest = self.state.latest_snapshot()
        budget = self.budget._replacement_budget(values)
        with self.runtime._status_lock:
            result = dict(self.runtime._status)
        result.update(
            {
                "site_id": self.site_policy.site_id,
                "enabled": bool(values.get("magic_enabled", False)),
                "controller_state": self.runtime._controller_state,
                "tracked_count": self.state.count(),
                "qbit_total_tasks": self.runtime._last_qbit_total,
                "qbit_free_space_bytes": self.runtime._last_qbit_free,
                "qbit_free_space_display": format_bytes(self.runtime._last_qbit_free)
                if self.runtime._last_qbit_free is not None
                else "",
                "site_interval_seconds": int(
                    values.get(
                        "magic_snapshot_interval_seconds", DEFAULT_MAGIC_SITE_INTERVAL_SECONDS
                    )
                ),
                "target_final_b": float(values.get("magic_target_bonus", 42) or 0),
                "max_space_gb": float(
                    values.get("magic_max_space_gb", DEFAULT_MAGIC_MAX_SPACE_GB) or 0
                ),
                "min_free_space_gb": float(
                    values.get(
                        "common_min_free_space_gb",
                        values.get("magic_min_free_space_gb", DEFAULT_MAGIC_MIN_FREE_SPACE_GB),
                    )
                    or 0
                ),
                "replacement": {
                    "enabled": bool(values.get("magic_replacement_enabled", False)),
                    "reserve_gb": float(
                        values.get(
                            "magic_replacement_reserve_gb",
                            DEFAULT_MAGIC_REPLACEMENT_RESERVE_GB,
                        )
                        or 0
                    ),
                    "min_delta_b": float(
                        values.get(
                            "magic_replacement_min_delta_b",
                            DEFAULT_MAGIC_REPLACEMENT_MIN_DELTA_B,
                        )
                        or 0
                    ),
                    "min_density_gain": float(
                        values.get(
                            "magic_replacement_min_density_gain",
                            DEFAULT_MAGIC_REPLACEMENT_MIN_DENSITY_GAIN,
                        )
                        or 0
                    ),
                    "budget": budget,
                    "pending": self.state.pending_replacements(10),
                    "recent": self.state.replacement_rows(limit=10),
                },
                "snapshot": MagicData._public_snapshot(latest),
                "actions": self.state.recent_actions(10),
                "candidates": MagicData._public_candidates(self.state.candidate_rows(500)),
            }
        )
        return result

    def trigger(self) -> dict[str, Any]:
        if not self._run_lock.acquire(blocking=False):
            raise WebAppError("刷魔任务正在运行", 409)
        try:
            return self._run_locked_cycle(force_site=True, force_candidates=True)
        except Exception as exc:
            # The HTTP handler persists this synchronous request failure.
            self.runtime._record_error(exc, record_message=False)
            raise
        finally:
            self._run_lock.release()

    def refresh(self) -> dict[str, Any]:
        if not self._run_lock.acquire(blocking=False):
            raise WebAppError("刷魔任务正在运行", 409)
        try:
            values = self.settings.load()
            snapshot = self.site._fetch_site_snapshot(values)
            candidates = self.candidates._discover_candidates(values)
            message = "已刷新魔力快照和候选"
            self.runtime._set_status(
                last_message=message,
                last_error="",
                last_error_at="",
                last_trace_id="",
                last_error_type="",
                last_traceback="",
            )
            return {
                "message": message,
                "snapshot": MagicData._public_snapshot(snapshot),
                "candidate_count": len(candidates),
            }
        except Exception as exc:
            # The HTTP handler persists this synchronous request failure.
            self.runtime._record_error(exc, record_message=False)
            raise
        finally:
            self._run_lock.release()

    def _run_loop(self) -> None:
        while not self.runtime._stop.is_set():
            values = self.settings.load()
            mt_ok = bool(str(values.get("mt_api_key", "")).strip())
            qbit_ok = is_qbit_configured(values)
            config_complete = mt_ok and qbit_ok
            enabled = bool(values.get("magic_enabled", False))

            if config_complete and (enabled or self.state.count()):
                if self._run_lock.acquire(blocking=False):
                    try:
                        self._run_locked_cycle(
                            force_site=enabled and self.runtime._site_snapshot_due(values),
                            force_candidates=enabled
                            and self.runtime._candidate_refresh_due(values),
                        )
                    except MagicStopped:
                        self.runtime._set_status(last_message="刷魔已停止")
                    except Exception as exc:
                        self.runtime._schedule_retry(values)
                        self.runtime._record_error(exc)
                    finally:
                        self._run_lock.release()
            wait_seconds = MAGIC_SYNC_INTERVAL_SECONDS
            if enabled and config_complete:
                site_interval = max(
                    60,
                    int(
                        values.get(
                            "magic_snapshot_interval_seconds", DEFAULT_MAGIC_SITE_INTERVAL_SECONDS
                        )
                    ),
                )
                wait_seconds = min(wait_seconds, site_interval)
            self.runtime._wake.wait(max(1, wait_seconds))
            self.runtime._wake.clear()

    def _run_locked_cycle(self, *, force_site: bool, force_candidates: bool) -> dict[str, Any]:
        values = self.settings.load()
        enabled = bool(values.get("magic_enabled", False))
        self.runtime._set_status(
            running=True,
            enabled=enabled,
            last_started=datetime.now(UTC).isoformat(timespec="seconds"),
            last_error="",
            last_error_at="",
            last_trace_id="",
            last_error_type="",
            last_traceback="",
        )
        try:
            qbit, tasks = self._sync_qbit(values, enabled=enabled)
            snapshot = self.state.latest_snapshot()
            if enabled and force_site:
                snapshot = self.site._fetch_site_snapshot(values)
            candidates: list[dict[str, Any]] = []
            if enabled and force_candidates:
                candidates = self.candidates._discover_candidates(values)

            added = 0
            paused = 0
            resumed = 0
            deleted = 0
            replacement_started = 0
            replacement_completed = 0
            replacement_failed = 0
            target = float(values.get("magic_target_bonus", 42) or 0)
            if enabled and qbit is not None and tasks is not None:
                if snapshot:
                    if target > 0:
                        deleted += self.retention._check_magic_retention(qbit, tasks, values)
                        paused = self.retention._handle_excess(qbit, tasks, snapshot, values)
                        resumed = self.retention._resume_target_paused(qbit, snapshot, values)
                        deleted += self.retention._enforce_magic_space(qbit, tasks, values)
                pending = self.state.pending_replacements(1)
                if pending:
                    replacement_result = self.replacements._process_pending_replacements(
                        qbit,
                        tasks,
                        snapshot,
                        values,
                    )
                    replacement_completed = int(replacement_result.get("completed", 0) or 0)
                    replacement_failed = int(replacement_result.get("failed", 0) or 0)
                elif snapshot and snapshot.get("source_status") == "success":
                    if not candidates:
                        candidates = self.state.candidate_rows(100)
                    if not added:
                        added = self.candidates._add_candidates(
                            qbit, tasks, snapshot, candidates, values
                        )
                        if not added and bool(values.get("magic_replacement_enabled", False)):
                            replacement_result = self.replacements._start_replacement_if_available(
                                qbit,
                                tasks,
                                snapshot,
                                candidates,
                                values,
                            )
                            replacement_started = int(replacement_result.get("started", 0) or 0)
                if added:
                    self.runtime._set_status(
                        last_message=f"已新增 {added} 个刷魔任务，等待网站更新"
                    )
                elif replacement_started:
                    self.runtime._set_status(last_message="已添加替换任务，等待网站快照验证")
                elif replacement_completed:
                    self.runtime._set_status(
                        last_message=f"已完成 {replacement_completed} 个刷魔任务替换"
                    )
                elif replacement_failed:
                    self.runtime._set_status(
                        last_message=f"有 {replacement_failed} 个替换任务未完成，详情见刷魔状态"
                    )
                else:
                    message = self.runtime._cycle_message(
                        snapshot, paused, resumed, deleted, enabled
                    )
                    self.runtime._set_status(last_message=message)
            elif not enabled:
                self.runtime._set_status(last_message="刷魔未启用")
            else:
                self.runtime._set_status(last_message="等待 qBittorrent 连接")
            self.runtime._set_status(
                running=False,
                last_finished=datetime.now(UTC).isoformat(timespec="seconds"),
                controller_state=self.runtime._controller_state,
            )
            return {
                "message": self.runtime._status.get("last_message", "刷魔检查完成"),
                "added": added,
                "paused": paused,
                "resumed": resumed,
                "deleted": deleted,
                "replacement_started": replacement_started,
                "replacement_completed": replacement_completed,
                "replacement_failed": replacement_failed,
                "snapshot": MagicData._public_snapshot(snapshot),
            }
        except Exception:
            self.runtime._set_status(
                running=False, last_finished=datetime.now(UTC).isoformat(timespec="seconds")
            )
            raise

    def _sync_qbit(
        self, values: dict[str, Any], *, enabled: bool
    ) -> tuple[Any, list[dict[str, Any]] | None]:
        if not enabled and not self.state.count():
            return None, None
        qbit = self.runtime.qbit_factory(values)
        qbit.test_connection()
        tasks = qbit.tasks()
        self.runtime._last_qbit_total = len(tasks)
        self.runtime._last_qbit_free = MagicPolicy._safe_free_space(qbit)
        self.runtime._set_status(last_qbit_sync_at=datetime.now(UTC).isoformat(timespec="seconds"))
        if tasks:
            self.runtime._empty_confirmations = 0
            self.state.set_empty_confirmation_count(0)
        elif self.state.count():
            self.runtime._empty_confirmations += 1
            self.state.set_empty_confirmation_count(self.runtime._empty_confirmations)
        confirmation_limit = max(
            1, int(values.get("common_qbit_healthy_empty_confirmations", 3) or 3)
        )
        result = self.state.reconcile(
            tasks,
            healthy=True,
            empty_confirmed=bool(
                not tasks and self.runtime._empty_confirmations >= confirmation_limit
            ),
        )
        for record in result["removed"]:
            self.state.record_action(
                action_type="reconcile",
                snapshot_seq=self.runtime._last_snapshot_seq or None,
                qbit_hashes=[str(record.get("qbit_hash", ""))] if record.get("qbit_hash") else [],
                estimated_delta_a=float(record.get("candidate_a", 0) or 0),
                wait_until_unix=None,
                status="success",
                reason="qBittorrent 中已不存在",
                message=str(record.get("name", "")),
            )
            if record.get("qbit_hash"):
                self.runtime.note_removed_hash(str(record["qbit_hash"]), values)
        records = self.state.record_map()
        for task in tasks:
            torrent_hash = str(task.get("hash", "")).lower()
            record = records.get(torrent_hash)
            if record:
                self.state.record_metric(task, record.get("local_a"))
        self.state.purge_history(
            MagicPolicy._magic_history_retention_days(values),
        )
        self.state.purge_expired_cooldowns()
        return qbit, tasks

    _parse_formula_response = staticmethod(MagicData._parse_formula_response)

    _first_number = staticmethod(MagicData._first_number)

    _normalize_user_torrents = staticmethod(MagicData._normalize_user_torrents)

    _find_list = staticmethod(MagicData._find_list)

    _response_total_pages = staticmethod(MagicData._response_total_pages)

    _public_snapshot = staticmethod(MagicData._public_snapshot)

    _public_candidates = staticmethod(MagicData._public_candidates)

    _magic_history_retention_days = staticmethod(MagicPolicy._magic_history_retention_days)

    _safe_free_space = staticmethod(MagicPolicy._safe_free_space)

    _magic_retention_reason = staticmethod(MagicPolicy._magic_retention_reason)

    _magic_task_added_at = staticmethod(MagicPolicy._magic_task_added_at)

    _magic_stalled_seconds = staticmethod(MagicPolicy._magic_stalled_seconds)

    _replacement_size_delta_limit = staticmethod(MagicPolicy._replacement_size_delta_limit)

    def _replacement_budget(self, values: Mapping[str, Any] | None = None) -> dict[str, Any]:
        return self.budget._replacement_budget(values)

    def note_removed_hash(self, torrent_hash: str, values: Mapping[str, Any] | None = None) -> None:
        return self.runtime.note_removed_hash(torrent_hash, values)

    def _update_controller_state(
        self, snapshot: dict[str, Any], previous: dict[str, Any] | None, values: dict[str, Any]
    ) -> None:
        return self.runtime._update_controller_state(snapshot, previous, values)

    def _cycle_message(
        self,
        snapshot: dict[str, Any] | None,
        paused: int,
        resumed: int,
        deleted: int,
        enabled: bool,
    ) -> str:
        return self.runtime._cycle_message(snapshot, paused, resumed, deleted, enabled)

    def _site_snapshot_due(self, values: dict[str, Any]) -> bool:
        return self.runtime._site_snapshot_due(values)

    def _candidate_refresh_due(self, values: dict[str, Any]) -> bool:
        return self.runtime._candidate_refresh_due(values)

    def _candidate_history_due(self, values: dict[str, Any]) -> bool:
        return self.runtime._candidate_history_due(values)

    def _next_history_page(self, total_pages: int) -> int:
        return self.runtime._next_history_page(total_pages)

    def _schedule_retry(self, values: dict[str, Any]) -> None:
        return self.runtime._schedule_retry(values)

    def _api_call(self, values: dict[str, Any], method: Any, *args: Any, **kwargs: Any) -> Any:
        return self.runtime._api_call(values, method, *args, **kwargs)

    def _wait_or_stop(self, seconds: float) -> None:
        return self.runtime._wait_or_stop(seconds)

    def _check_stopped(self) -> None:
        return self.runtime._check_stopped()

    def _record_error(
        self, exc: Exception, message_prefix: str = "", *, record_message: bool = True
    ) -> None:
        return self.runtime._record_error(exc, message_prefix, record_message=record_message)

    def _set_status(self, **updates: Any) -> None:
        return self.runtime._set_status(**updates)

    def _fetch_site_snapshot(self, values: dict[str, Any]) -> dict[str, Any]:
        return self.site._fetch_site_snapshot(values)

    def _update_site_rows(
        self, torrents: list[dict[str, Any]], snapshot_id: int, params: MagicFormulaParameters
    ) -> None:
        return self.site._update_site_rows(torrents, snapshot_id, params)

    def _discover_candidates(self, values: dict[str, Any]) -> list[dict[str, Any]]:
        return self.candidates._discover_candidates(values)

    def _add_candidates(
        self,
        qbit: Any,
        tasks: list[dict[str, Any]],
        snapshot: dict[str, Any],
        candidates: list[dict[str, Any]],
        values: dict[str, Any],
    ) -> int:
        return self.candidates._add_candidates(qbit, tasks, snapshot, candidates, values)

    def _record_candidate_failure(
        self, candidate: Mapping[str, Any], exc: Exception, values: Mapping[str, Any]
    ) -> None:
        return self.candidates._record_candidate_failure(candidate, exc, values)

    def _eligible_candidate_rows(
        self,
        candidates: list[dict[str, Any]],
        values: Mapping[str, Any],
        existing_ids: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        return self.candidates._eligible_candidate_rows(candidates, values, existing_ids)

    def _select_candidates(
        self,
        qbit: Any,
        tasks: list[dict[str, Any]],
        candidates: list[dict[str, Any]],
        gap: float,
        values: dict[str, Any],
    ) -> tuple[list[dict[str, Any]], str]:
        return self.candidates._select_candidates(qbit, tasks, candidates, gap, values)

    def _check_candidate_capacity(
        self,
        qbit: Any,
        tasks: list[dict[str, Any]],
        candidate: dict[str, Any],
        values: dict[str, Any],
    ) -> None:
        return self.candidates._check_candidate_capacity(qbit, tasks, candidate, values)

    def _replacement_pair(
        self,
        qbit: Any,
        tasks: list[dict[str, Any]],
        snapshot: Mapping[str, Any],
        candidates: list[dict[str, Any]],
        values: Mapping[str, Any],
    ) -> dict[str, Any] | None:
        return self.replacements._replacement_pair(qbit, tasks, snapshot, candidates, values)

    def _start_replacement_if_available(
        self,
        qbit: Any,
        tasks: list[dict[str, Any]],
        snapshot: dict[str, Any],
        candidates: list[dict[str, Any]],
        values: dict[str, Any],
    ) -> dict[str, Any]:
        return self.replacements._start_replacement_if_available(
            qbit, tasks, snapshot, candidates, values
        )

    def _check_replacement_capacity(
        self,
        qbit: Any,
        tasks: list[dict[str, Any]],
        candidate: Mapping[str, Any],
        values: Mapping[str, Any],
    ) -> None:
        return self.replacements._check_replacement_capacity(qbit, tasks, candidate, values)

    def _process_pending_replacements(
        self,
        qbit: Any,
        tasks: list[dict[str, Any]],
        snapshot: dict[str, Any] | None,
        values: dict[str, Any],
    ) -> dict[str, int]:
        return self.replacements._process_pending_replacements(qbit, tasks, snapshot, values)

    def _fail_replacement(
        self,
        replacement: Mapping[str, Any],
        qbit: Any,
        new_task: Mapping[str, Any] | None,
        reason: str,
        values: Mapping[str, Any],
        *,
        status: str = "validation_failed",
    ) -> None:
        return self.replacements._fail_replacement(
            replacement, qbit, new_task, reason, values, status=status
        )

    def _enforce_magic_space(
        self, qbit: Any, tasks: list[dict[str, Any]], values: dict[str, Any]
    ) -> int:
        return self.retention._enforce_magic_space(qbit, tasks, values)

    def _check_magic_retention(
        self, qbit: Any, tasks: list[dict[str, Any]], values: dict[str, Any]
    ) -> int:
        return self.retention._check_magic_retention(qbit, tasks, values)

    def _handle_excess(
        self,
        qbit: Any,
        tasks: list[dict[str, Any]],
        snapshot: dict[str, Any],
        values: dict[str, Any],
    ) -> int:
        return self.retention._handle_excess(qbit, tasks, snapshot, values)

    def _resume_target_paused(
        self, qbit: Any, snapshot: dict[str, Any], values: dict[str, Any]
    ) -> int:
        return self.retention._resume_target_paused(qbit, snapshot, values)

    def preview_manual(self, torrent_id: str) -> dict[str, Any]:
        return self.manual.preview_manual(torrent_id)

    def add_manual(
        self, torrent_id: str, confirmation_token: str = "", mode: str = "keep"
    ) -> dict[str, Any]:
        return self.manual.add_manual(torrent_id, confirmation_token, mode)

    def _prepare_manual_context(self, torrent_id: str) -> dict[str, Any]:
        return self.manual._prepare_manual_context(torrent_id)

    def _manual_preview_view(
        self, context: Mapping[str, Any], token: str, expires_unix: float
    ) -> dict[str, Any]:
        return self.manual._manual_preview_view(context, token, expires_unix)

    _manual_fingerprint = staticmethod(MagicManual._manual_fingerprint)

    def _simulate_manual_cleanup(
        self, tasks: list[dict[str, Any]], new_size: int, free_space: int, values: Mapping[str, Any]
    ) -> dict[str, Any]:
        return self.manual._simulate_manual_cleanup(tasks, new_size, free_space, values)

    def _add_manual_locked(
        self, torrent_id: str, confirmation_token: str = "", mode: str = "keep"
    ) -> dict[str, Any]:
        return self.manual._add_manual_locked(torrent_id, confirmation_token, mode)

    @property
    def _last_qbit_free(self):
        return self.runtime._last_qbit_free

    @_last_qbit_free.setter
    def _last_qbit_free(self, value):
        self.runtime._last_qbit_free = value

    @property
    def _controller_state(self):
        return self.runtime._controller_state

    @_controller_state.setter
    def _controller_state(self, value):
        self.runtime._controller_state = value
