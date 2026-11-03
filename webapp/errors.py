"""Errors shared by the web application and service drivers."""

from __future__ import annotations


class WebAppError(Exception):
    """An expected error that can be returned to the browser."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


class ApiError(WebAppError):
    """An upstream HTTP/API failure."""

    def __init__(self, message: str, status: int = 502, *, upstream_status: int | None = None,
                 retry_after: float | None = None) -> None:
        super().__init__(message, status)
        self.upstream_status = upstream_status
        self.retry_after = retry_after


class TorrentAlreadyExists(WebAppError):
    """A matching torrent already exists, including outside this site's tasks."""

    def __init__(self, task: dict) -> None:
        super().__init__("相同种子哈希已存在于 qBittorrent", 409)
        self.task = task
