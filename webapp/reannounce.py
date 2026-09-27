"""New stalled-task reannounce worker, independent of brush scheduling."""

from __future__ import annotations

import random
import threading
import time
from typing import Any

from .cancellation import CancellationToken, OperationCancelled
from .settings_schema import is_qbit_configured
from .workers import worker_thread

AUTO_REANNOUNCE_SCAN_INTERVAL_SECONDS = 15


class ReannounceService:
    def __init__(self, settings, state, messages, client_factory):
        self.cancellation = CancellationToken()
        self.settings = settings
        self.state = state
        self.messages = messages
        self.client_factory = client_factory
        self._stop = threading.Event()
        self._reannounce_wake = threading.Event()
        self._thread = None
        self._reannounce_error_signature = ""
        self._reannounce_error_at = 0.0

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self.cancellation = CancellationToken()
        self._stop.clear()
        self._thread = worker_thread("auto-reannounce", self._auto_reannounce_loop, self._stop)
        self._thread.start()

    def stop(self):
        self._stop.set()
        self.cancellation.cancel()
        self.wake()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5)

    def wake(self):
        self._reannounce_wake.set()

    def _auto_reannounce_loop(self) -> None:
        while not self._stop.is_set():
            values = self.settings.load()
            enabled = bool(values.get("common_auto_reannounce_enabled", False))
            if enabled and is_qbit_configured(values):
                try:
                    self._run_auto_reannounce_scan(values)
                    self._reannounce_error_signature = ""
                    wait_seconds = AUTO_REANNOUNCE_SCAN_INTERVAL_SECONDS
                except OperationCancelled:
                    return
                except Exception as exc:  # noqa: BLE001 - this worker must keep running
                    self._record_auto_reannounce_error(exc)
                    wait_seconds = 60
            else:
                wait_seconds = 30
            self._reannounce_wake.wait(wait_seconds)
            self._reannounce_wake.clear()

    def _run_auto_reannounce_scan(
        self,
        values: dict[str, Any],
        *,
        now_unix: float | None = None,
    ) -> None:
        if now_unix is None:
            now_unix = time.time()
        max_age_seconds = (
            max(1, int(values.get("common_auto_reannounce_age_minutes", 60) or 60)) * 60
        )
        max_attempts = max(1, int(values.get("common_auto_reannounce_max_attempts", 10) or 10))
        growth_percent = max(
            0, int(values.get("common_auto_reannounce_peer_growth_percent", 50) or 0)
        )
        min_interval = max(
            15, int(values.get("common_auto_reannounce_interval_min_seconds", 90) or 90)
        )
        max_interval = max(
            min_interval, int(values.get("common_auto_reannounce_interval_max_seconds", 150) or 150)
        )

        qbit = self.client_factory(values, cancellation=self.cancellation)
        qbit.login()
        tasks = qbit.tasks()
        active_hashes = {
            str(task.get("hash", "")).strip().lower()
            for task in tasks
            if str(task.get("hash", "")).strip()
        }
        states = self.state.auto_reannounce_states()
        task_by_hash = {
            str(task.get("hash", "")).strip().lower(): task
            for task in tasks
            if str(task.get("hash", "")).strip()
        }
        self._resolve_auto_reannounce_notifications(task_by_hash, states, now_unix)
        self.state.prune_auto_reannounce_states(active_hashes, now_unix - max_age_seconds)
        states = self.state.auto_reannounce_states()

        for task in tasks:
            torrent_hash = str(task.get("hash", "")).strip().lower()
            if not torrent_hash:
                continue
            state_name = str(task.get("state", "")).strip().lower()
            current = states.get(torrent_hash)
            if self._auto_reannounce_is_downloading(task, state_name):
                if current and not current.get("stopped"):
                    self.state.save_auto_reannounce_state(
                        torrent_hash,
                        added_on=float(current["added_on"]),
                        baseline_peers=current.get("baseline_peers"),
                        attempts=int(current.get("attempts", 0)),
                        next_attempt_at=float(current.get("next_attempt_at", 0) or 0),
                        stopped=True,
                    )
                continue
            if state_name != "stalleddl":
                continue

            try:
                added_on = float(task.get("added_on", 0) or 0)
            except (TypeError, ValueError):
                continue
            age_seconds = now_unix - added_on
            if added_on <= 0 or age_seconds < 0 or age_seconds >= max_age_seconds:
                continue
            peer_count = self._auto_reannounce_peer_count(task)

            if current is None or abs(float(current.get("added_on", 0) or 0) - added_on) > 1:
                next_attempt_at = now_unix + random.uniform(min_interval, max_interval)
                self.state.save_auto_reannounce_state(
                    torrent_hash,
                    added_on=added_on,
                    baseline_peers=peer_count,
                    attempts=0,
                    next_attempt_at=next_attempt_at,
                )
                states[torrent_hash] = {
                    "torrent_hash": torrent_hash,
                    "added_on": added_on,
                    "baseline_peers": peer_count,
                    "attempts": 0,
                    "next_attempt_at": next_attempt_at,
                    "stopped": 0,
                }
                continue

            if current.get("stopped"):
                continue
            attempts = int(current.get("attempts", 0) or 0)
            baseline_peers = current.get("baseline_peers")
            baseline_known = baseline_peers is not None
            if baseline_peers is None and peer_count is not None:
                baseline_peers = peer_count
            if attempts >= max_attempts:
                self.state.save_auto_reannounce_state(
                    torrent_hash,
                    added_on=added_on,
                    baseline_peers=baseline_peers,
                    attempts=attempts,
                    next_attempt_at=float(current.get("next_attempt_at", 0) or 0),
                    stopped=True,
                )
                continue
            if now_unix < float(current.get("next_attempt_at", 0) or 0):
                if baseline_peers != current.get("baseline_peers"):
                    self.state.save_auto_reannounce_state(
                        torrent_hash,
                        added_on=added_on,
                        baseline_peers=baseline_peers,
                        attempts=attempts,
                        next_attempt_at=float(current.get("next_attempt_at", 0) or 0),
                    )
                continue
            if (
                attempts > 0
                and baseline_known
                and peer_count is not None
                and self._auto_reannounce_peer_growth_insufficient(
                    int(baseline_peers), peer_count, growth_percent
                )
            ):
                self.state.save_auto_reannounce_state(
                    torrent_hash,
                    added_on=added_on,
                    baseline_peers=int(baseline_peers),
                    attempts=attempts,
                    next_attempt_at=float(current.get("next_attempt_at", 0) or 0),
                    stopped=True,
                )
                continue

            attempts += 1
            next_attempt_at = now_unix + random.uniform(min_interval, max_interval)
            self.state.save_auto_reannounce_state(
                torrent_hash,
                added_on=added_on,
                baseline_peers=baseline_peers,
                attempts=attempts,
                next_attempt_at=next_attempt_at,
                stopped=attempts >= max_attempts,
            )
            states[torrent_hash] = {
                **current,
                "baseline_peers": baseline_peers,
                "attempts": attempts,
                "next_attempt_at": next_attempt_at,
                "stopped": int(attempts >= max_attempts),
            }
            try:
                qbit.reannounce_torrent(torrent_hash)
                self.state.mark_auto_reannounce_pending(
                    torrent_hash,
                    peer_count=peer_count,
                    attempt=attempts,
                    pending_since=now_unix,
                    task_name=str(task.get("name", "") or torrent_hash[:12]),
                )
            except Exception as exc:  # noqa: BLE001 - one bad tracker must not block other torrents
                self._record_auto_reannounce_task_warning(torrent_hash, attempts, exc)

    def _resolve_auto_reannounce_notifications(
        self,
        task_by_hash: dict[str, dict[str, Any]],
        states: dict[str, dict[str, Any]],
        now_unix: float,
    ) -> None:
        # Give qBittorrent a few scans to refresh tracker peer totals after the accepted request.
        refresh_timeout_seconds = 60
        for torrent_hash, state in states.items():
            attempt = state.get("pending_attempt")
            if attempt is None:
                continue
            task = task_by_hash.get(torrent_hash)
            before = state.get("pending_peer_count")
            after = self._auto_reannounce_peer_count(task) if task else None
            pending_since = float(state.get("pending_since") or now_unix)
            if (
                task is not None
                and after is None
                and now_unix - pending_since < refresh_timeout_seconds
            ):
                continue

            if task is None:
                change_text = "任务已不在活动列表中，无法读取更新后的 peer 数"
            elif after is None:
                change_text = "暂时无法读取更新后的 peer 数"
            elif before is None:
                change_text = f"更新后的 peer 数为 {after}，请求前的 peer 数不可用"
            else:
                delta = after - int(before)
                if delta > 0:
                    change_text = f"peer 数增加了 {delta} 个（{before} → {after}）"
                elif delta < 0:
                    change_text = f"peer 数减少了 {abs(delta)} 个（{before} → {after}）"
                else:
                    change_text = f"peer 数没有变化（{before} → {after}）"

            added_on = float(state.get("added_on", 0) or 0)
            age_seconds = max(0, now_unix - added_on) if added_on > 0 else 0
            task_name = str(state.get("task_name", "") or torrent_hash[:12])
            self.messages.record_message(
                source="自动 reannounce",
                event_type="auto_reannounce_result",
                severity="info",
                title="新任务已完成 reannounce",
                message=(
                    f"任务“{task_name}”第 {int(attempt)} 次 reannounce 完成；"
                    f"{change_text}；任务已加入 {self._format_auto_reannounce_age(age_seconds)}。"
                ),
                payload={
                    "torrent_hash": torrent_hash,
                    "task_name": task_name,
                    "attempt": int(attempt),
                    "peer_count_before": before,
                    "peer_count_after": after,
                    "task_age_seconds": int(age_seconds),
                },
                occurred_unix=now_unix,
            )
            self.state.clear_auto_reannounce_pending(torrent_hash)

    @staticmethod
    def _format_auto_reannounce_age(age_seconds: float) -> str:
        total_minutes = max(0, int(age_seconds // 60))
        if total_minutes < 1:
            return "不足 1 分钟"
        if total_minutes < 60:
            return f"{total_minutes} 分钟"
        total_hours, minutes = divmod(total_minutes, 60)
        if total_hours < 24:
            return f"{total_hours} 小时 {minutes} 分钟" if minutes else f"{total_hours} 小时"
        days, hours = divmod(total_hours, 24)
        return f"{days} 天 {hours} 小时" if hours else f"{days} 天"

    @staticmethod
    def _auto_reannounce_peer_count(task: dict[str, Any]) -> int | None:
        try:
            count = int(task.get("num_incomplete"))
        except (TypeError, ValueError):
            return None
        return count if count >= 0 else None

    @staticmethod
    def _auto_reannounce_is_downloading(task: dict[str, Any], state_name: str) -> bool:
        try:
            download_speed = int(task.get("dlspeed", 0) or 0)
        except (TypeError, ValueError):
            download_speed = 0
        return state_name in {"downloading", "forceddl"} or download_speed > 0

    @staticmethod
    def _auto_reannounce_peer_growth_insufficient(
        baseline_peers: int,
        current_peers: int,
        growth_percent: int,
    ) -> bool:
        if baseline_peers == 0:
            return current_peers == 0
        target = baseline_peers * (1 + growth_percent / 100)
        return current_peers < target

    def _record_auto_reannounce_task_warning(
        self,
        torrent_hash: str,
        attempt: int,
        exc: Exception,
    ) -> None:
        try:
            self.messages.record_message(
                source="自动 reannounce",
                event_type="auto_reannounce_warning",
                severity="warning",
                title="reannounce 请求失败",
                message=f"任务 {torrent_hash[:12]} 第 {attempt} 次 reannounce 请求失败：{exc}",
                payload={"torrent_hash": torrent_hash, "attempt": attempt},
            )
        except Exception:
            pass

    def _record_auto_reannounce_error(self, exc: Exception) -> None:
        now = time.monotonic()
        signature = f"{type(exc).__name__}:{exc}"
        if signature == self._reannounce_error_signature and now - self._reannounce_error_at < 300:
            return
        self._reannounce_error_signature = signature
        self._reannounce_error_at = now
        try:
            self.messages.record_message(
                source="自动 reannounce",
                event_type="auto_reannounce_error",
                severity="error",
                title="新任务自动 reannounce 检查失败",
                message=str(exc) or type(exc).__name__,
                error_type=type(exc).__name__,
            )
        except Exception:
            pass
