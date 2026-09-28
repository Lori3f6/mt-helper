"""Request counters and opt-out domain logging, without credentials or bodies."""

from __future__ import annotations

import contextvars
import json
import logging
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from ..files import atomic_write_json

logger = logging.getLogger("webapp.http")
_scope = contextvars.ContextVar("http_scope", default=None)


class HttpDomainRegistry:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self._domains: dict[str, bool] | None = None

    def _load(self) -> dict[str, bool]:
        if self._domains is None:
            try:
                value = json.loads(self.path.read_text(encoding="utf-8"))
                self._domains = {str(k): v for k, v in value.items() if isinstance(v, bool)}
            except (OSError, ValueError, AttributeError):
                self._domains = {}
        return self._domains

    def enabled(self, domain: str) -> bool:
        with self._lock:
            domains = self._load()
            if domain not in domains:
                domains[domain] = True
                self._save()
            return domains[domain]

    def snapshot(self) -> dict[str, bool]:
        with self._lock:
            return dict(self._load())

    def update(self, changes: dict[str, bool]) -> dict[str, bool]:
        with self._lock:
            domains = dict(self._load())
            for name, enabled in changes.items():
                if not isinstance(enabled, bool):
                    raise ValueError("Domain logging switches must be boolean")
                domain = urlsplit("//" + name).hostname
                if not domain:
                    raise ValueError("Invalid logging domain")
                domains[domain.lower()] = enabled
            self._domains = domains
            self._save()
            return dict(domains)

    def _save(self) -> None:
        try:
            atomic_write_json(self.path, self._domains)
        except OSError:
            # Audit configuration must not turn a completed transfer into a failure.
            logger.warning("Cannot persist HTTP domain logging settings")


@contextmanager
def request_scope(name: str):
    counter = {"name": name, "total": 0, "failed": 0}
    token = _scope.set(counter)
    started = time.monotonic()
    try:
        yield counter
    finally:
        _scope.reset(token)
        parent = _scope.get()
        if parent is not None:
            parent["total"] += counter["total"]
            parent["failed"] += counter["failed"]
        logger.info(
            "http_scope_summary scope=%s total=%d failed=%d elapsed=%.3f",
            name,
            counter["total"],
            counter["failed"],
            time.monotonic() - started,
        )


def record_request(
    registry: HttpDomainRegistry,
    *,
    method: str,
    url: str,
    operation: str,
    status: int | None,
    elapsed: float,
) -> None:
    counter = _scope.get()
    if counter is not None:
        counter["total"] += 1
        counter["failed"] += int(status is None or status >= 400)
    domain = (urlsplit(url).hostname or "unknown").lower()
    if registry.enabled(domain):
        # Only domain and caller-provided operation names; URL paths may contain keys.
        logger.info(
            "http_request scope=%s method=%s domain=%s operation=%s status=%s elapsed=%.3f",
            counter["name"] if counter else "-",
            method,
            domain,
            operation or "-",
            status or "failed",
            elapsed,
        )
