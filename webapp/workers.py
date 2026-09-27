"""Thread lifecycle helpers; feature services still own scheduling decisions."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from .cancellation import OperationCancelled
from .diagnostics import exception_diagnostics

logger = logging.getLogger("webapp.workers")


def worker_thread(name: str, run: Callable[[], None], stop: threading.Event) -> threading.Thread:
    """Recover an unexpectedly exited loop, with an interruptible backoff."""

    def supervise() -> None:
        while not stop.is_set():
            try:
                run()
                return
            except OperationCancelled:
                return
            except Exception as exc:
                diagnostic = exception_diagnostics(exc)
                logger.error(
                    "Worker %s interrupted; retrying in 30s. trace_id=%s\n%s",
                    name,
                    diagnostic["trace_id"],
                    diagnostic["traceback"],
                )
            if stop.wait(30):
                return

    return threading.Thread(target=supervise, name=name, daemon=True)
