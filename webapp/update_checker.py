"""Daily GitHub version update checker with Bark notifications."""

from __future__ import annotations

import logging
import os
import re
import threading
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from .drivers.bark import send_bark_notification
from .workers import worker_thread

logger = logging.getLogger(__name__)

DEFAULT_UPDATE_VERSION_URL = "https://raw.githubusercontent.com/Lori3f6/mt-helper/main/VERSION"
VERSION_FILE = Path(__file__).resolve().parent.parent / "VERSION"


def read_local_version(version_file: Path = VERSION_FILE) -> str:
    """Read the local application version from VERSION."""
    try:
        return version_file.read_text(encoding="utf-8").strip()
    except OSError:
        return "0.0.0"


def parse_version(text: str) -> tuple[int, ...]:
    """Parse a semantic version string into an integer tuple for comparison."""
    cleaned = str(text or "").strip().lstrip("vV")
    parts = re.findall(r"\d+", cleaned)
    return tuple(int(part) for part in parts) if parts else (0,)


def seconds_until_next_8am(now: datetime | None = None) -> float:
    """Return seconds remaining until the next 08:00:00 local time."""
    current = now or datetime.now().astimezone()
    target = current.replace(hour=8, minute=0, second=0, microsecond=0)
    if current >= target:
        target += timedelta(days=1)
    return max(1.0, (target - current).total_seconds())


class UpdateCheckerService:
    """Check GitHub VERSION daily at 08:00 and send Bark notification on new releases."""

    def __init__(
        self,
        settings,
        *,
        record_info: Callable[..., None] | None = None,
        version_url: str | None = None,
        version_file: Path = VERSION_FILE,
    ) -> None:
        self.settings = settings
        self._record_info = record_info
        self._version_url = (
            version_url
            or os.environ.get("MT_HELPER_UPDATE_VERSION_URL", "").strip()
            or DEFAULT_UPDATE_VERSION_URL
        )
        self._version_file = version_file
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_notified_version: str = ""

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = worker_thread("update-checker", self._loop, self._stop)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5)

    def _loop(self) -> None:
        while not self._stop.is_set():
            wait_seconds = seconds_until_next_8am()
            woken = self._wake.wait(wait_seconds)
            self._wake.clear()
            if self._stop.is_set():
                break
            if not woken:
                try:
                    self.check_once()
                except Exception:
                    logger.exception("自动更新检测失败")

    def _fetch_remote_version(self, user_agent: str) -> str:
        request = urllib.request.Request(
            self._version_url,
            headers={"User-Agent": user_agent or "mt-helper-web"},
            method="GET",
        )
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.read(256).decode("utf-8").strip()

    def check_once(self) -> dict[str, Any]:
        values = self.settings.load()
        if not values.get("common_update_check_enabled", True):
            return {"checked": False, "reason": "disabled"}

        local_version = read_local_version(self._version_file)
        remote_version = self._fetch_remote_version(str(values.get("common_user_agent", "") or ""))
        has_update = parse_version(remote_version) > parse_version(local_version)
        notified = False

        if has_update and remote_version != self._last_notified_version:
            title = "mt-helper-web 发现新版本"
            body = f"当前版本：{local_version}，GitHub 最新版本：{remote_version}，请及时更新。"
            if self._record_info is not None:
                self._record_info(
                    source="更新检测",
                    event_type="update_available",
                    title=title,
                    message=body,
                    payload={"local_version": local_version, "remote_version": remote_version},
                )
            if values.get("bark_enabled") and str(values.get("bark_api_key", "")).strip():
                send_bark_notification(values, title, body, level="active", group="mt-helper-web")
                notified = True
            self._last_notified_version = remote_version

        return {
            "checked": True,
            "local_version": local_version,
            "remote_version": remote_version,
            "has_update": has_update,
            "notified": notified,
        }
