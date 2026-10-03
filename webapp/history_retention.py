"""Periodic cleanup for expired application history and notifications."""

from __future__ import annotations

import threading

from .magic_farming.policy import MagicPolicy
from .workers import worker_thread

RETENTION_CHECK_INTERVAL_SECONDS = 24 * 60 * 60


class HistoryRetentionService:
    def __init__(self, settings, brush_state, magic_state, *, extra_brush_states=None) -> None:
        self.settings = settings
        self.brush_state = brush_state
        self.magic_state = magic_state
        self.extra_brush_states = extra_brush_states or (lambda: ())
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = worker_thread(
            "history-retention", self._cleanup_loop, self._stop
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5)

    def wake(self) -> None:
        self._wake.set()

    def _cleanup_loop(self) -> None:
        while not self._stop.is_set():
            self._purge_expired()
            self._wake.wait(RETENTION_CHECK_INTERVAL_SECONDS)
            self._wake.clear()

    def _purge_expired(self) -> None:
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
        if retention_days == 0:
            return

        self.brush_state.purge_logs(retention_days)
        for state in self.extra_brush_states():
            state.purge_logs(retention_days)
            state.message_store.purge(retention_days)
        self.magic_state.purge_history(
            MagicPolicy._magic_history_retention_days(values)
        )
