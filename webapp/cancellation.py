"""Cancellation primitives shared by the brush service and HTTP drivers."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any


class OperationCancelled(Exception):
    """An operation was stopped by the user or application lifecycle."""


# Compatibility for existing integrations. All services use the same signal.
BrushStopped = OperationCancelled


class CancellationToken:
    """A one-way cancellation signal that can interrupt registered I/O."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._interruptors: dict[int, Callable[[], Any]] = {}

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise BrushStopped()

    def wait(self, timeout: float) -> bool:
        """Wait interruptibly, raising when cancellation arrives."""
        if self._event.wait(max(0.0, timeout)):
            raise BrushStopped()
        return False

    def register(self, resource: object, interrupt: Callable[[], Any]) -> None:
        key = id(resource)
        with self._lock:
            if not self._event.is_set():
                self._interruptors[key] = interrupt
                return
        interrupt()
        raise BrushStopped()

    def unregister(self, resource: object) -> None:
        with self._lock:
            self._interruptors.pop(id(resource), None)

    def cancel(self) -> None:
        self._event.set()
        with self._lock:
            interruptors = list(self._interruptors.values())
            self._interruptors.clear()
        for interrupt in interruptors:
            try:
                interrupt()
            except Exception:
                # Cancellation must continue to other active requests even if
                # closing one response fails.
                continue
