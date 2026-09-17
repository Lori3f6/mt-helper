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

    def __init__(self, message: str, status: int = 502) -> None:
        super().__init__(message, status)
