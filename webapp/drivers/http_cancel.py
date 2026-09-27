"""Cancellation adapters for urllib connections and response streams."""

from __future__ import annotations

import http.client
import socket
import urllib.request
from typing import Any

from ..cancellation import CancellationToken


def _interrupt_response(response: Any) -> None:
    """Shut down urllib's underlying socket so a blocked read wakes promptly."""
    pending = [response]
    seen: set[int] = set()
    while pending:
        value = pending.pop()
        if value is None or id(value) in seen:
            continue
        seen.add(id(value))
        shutdown = getattr(value, "shutdown", None)
        if callable(shutdown):
            try:
                shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        for attribute in ("fp", "raw", "_sock", "sock"):
            try:
                nested = getattr(value, attribute, None)
            except Exception:
                nested = None
            if nested is not None:
                pending.append(nested)
    close = getattr(response, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


def _interrupt_connection(connection: Any) -> None:
    sock = getattr(connection, "sock", None)
    if sock is None:
        try:
            connection.close()
        except Exception:
            pass
        return
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        sock.close()
    except OSError:
        pass


class _CancellableHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, cancellation: CancellationToken) -> None:
        super().__init__()
        self.cancellation = cancellation

    def http_open(self, request: urllib.request.Request) -> Any:
        return self._open(request, http.client.HTTPConnection)

    def _open(self, request: urllib.request.Request, connection_class: Any, **kwargs: Any) -> Any:
        cancellation = self.cancellation
        connections: list[Any] = []

        class TrackedConnection(connection_class):
            def __init__(self, *args: Any, **connection_kwargs: Any) -> None:
                super().__init__(*args, **connection_kwargs)
                connections.append(self)
                cancellation.register(self, lambda: _interrupt_connection(self))

            def connect(self) -> None:
                cancellation.raise_if_cancelled()
                super().connect()
                cancellation.raise_if_cancelled()

            def close(self) -> None:
                cancellation.unregister(self)
                super().close()

        try:
            return self.do_open(TrackedConnection, request, **kwargs)
        finally:
            for connection in connections:
                cancellation.unregister(connection)


class _CancellableHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, cancellation: CancellationToken, context: Any = None) -> None:
        super().__init__(context=context)
        self.cancellation = cancellation

    def https_open(self, request: urllib.request.Request) -> Any:
        return _CancellableHTTPHandler._open(
            self, request, http.client.HTTPSConnection, context=self._context
        )
