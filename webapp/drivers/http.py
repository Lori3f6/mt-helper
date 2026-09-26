"""HTTP primitives used by external service drivers."""

from __future__ import annotations

import json
import http.client
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar
from typing import Any

from ..cancellation import BrushStopped, CancellationToken
from ..errors import ApiError


DEFAULT_USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64; rv:155.0) Gecko/20100101 Firefox/155.0"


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
        return _CancellableHTTPHandler._open(self, request, http.client.HTTPSConnection, context=self._context)


class UrlSession:
    """Small urllib client with the error format expected by the web app."""

    def __init__(
        self,
        verify_cert: bool = True,
        cookies: bool = False,
        user_agent: str | None = None,
        cancellation: CancellationToken | None = None,
    ) -> None:
        handlers: list[Any] = []
        if cookies:
            handlers.append(urllib.request.HTTPCookieProcessor(CookieJar()))
        if cancellation:
            handlers.extend([
                _CancellableHTTPHandler(cancellation),
                _CancellableHTTPSHandler(
                    cancellation,
                    context=None if verify_cert else ssl._create_unverified_context(),
                ),
            ])
        elif not verify_cert:
            handlers.append(urllib.request.HTTPSHandler(context=ssl._create_unverified_context()))
        self.opener = urllib.request.build_opener(*handlers)
        self.user_agent = str(user_agent).strip() if user_agent and str(user_agent).strip() else DEFAULT_USER_AGENT
        self.cancellation = cancellation

    def _read_response(self, request: urllib.request.Request, timeout: int, *, decode: bool) -> tuple[int, Any]:
        cancellation = self.cancellation
        if cancellation:
            cancellation.raise_if_cancelled()
        with self.opener.open(request, timeout=timeout) as response:
            if cancellation:
                cancellation.register(response, lambda: _interrupt_response(response))
            try:
                if cancellation:
                    cancellation.raise_if_cancelled()
                content = response.read()
                if cancellation:
                    cancellation.raise_if_cancelled()
                if decode:
                    content = content.decode("utf-8", errors="replace")
                return response.status, content
            except BrushStopped:
                raise
            except Exception as exc:
                if cancellation and cancellation.cancelled:
                    raise BrushStopped() from exc
                raise
            finally:
                if cancellation:
                    cancellation.unregister(response)

    def _read_http_error(self, exc: urllib.error.HTTPError) -> str:
        cancellation = self.cancellation
        if cancellation:
            cancellation.register(exc, lambda: _interrupt_response(exc))
        try:
            if cancellation:
                cancellation.raise_if_cancelled()
            return exc.read().decode("utf-8", errors="replace").strip()
        except BrushStopped:
            raise
        except Exception as read_error:
            if cancellation and cancellation.cancelled:
                raise BrushStopped() from read_error
            raise
        finally:
            if cancellation:
                cancellation.unregister(exc)

    def request(
        self,
        method: str,
        url: str,
        *,
        form: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: int = 25,
    ) -> tuple[int, str]:
        request_headers = {"User-Agent": self.user_agent}
        if headers:
            request_headers.update(headers)
        data: bytes | None = None
        if form is not None:
            data = urllib.parse.urlencode(form).encode("utf-8")
            request_headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif json_body is not None:
            data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            request_headers["Content-Type"] = "application/json"

        retryable = method.upper() in {"GET", "HEAD", "OPTIONS"}
        last_error: Exception | None = None
        for attempt in range(2):
            try:
                if self.cancellation:
                    self.cancellation.raise_if_cancelled()
                request = urllib.request.Request(url, data=data, headers=request_headers, method=method)
                return self._read_response(request, timeout, decode=True)
            except urllib.error.HTTPError as exc:
                detail = self._read_http_error(exc)
                suffix = f": {detail[:300]}" if detail else ""
                raise ApiError(f"上游请求失败：HTTP {exc.code} {exc.reason}{suffix}", 502) from exc
            except urllib.error.URLError as exc:
                if self.cancellation and self.cancellation.cancelled:
                    raise BrushStopped() from exc
                last_error = exc
                if retryable and attempt == 0:
                    if self.cancellation:
                        self.cancellation.wait(0.5)
                    else:
                        time.sleep(0.5)
                    continue
                raise ApiError(f"无法连接上游服务：{exc.reason}", 502) from exc
            except TimeoutError as exc:
                if self.cancellation and self.cancellation.cancelled:
                    raise BrushStopped() from exc
                last_error = exc
                if retryable and attempt == 0:
                    if self.cancellation:
                        self.cancellation.wait(0.5)
                    else:
                        time.sleep(0.5)
                    continue
                raise ApiError("上游服务请求超时", 504) from exc
            except BrushStopped:
                raise
            except Exception as exc:
                if self.cancellation and self.cancellation.cancelled:
                    raise BrushStopped() from exc
                raise
        if last_error:
            raise ApiError(f"无法连接上游服务：{last_error}", 502) from last_error
        raise ApiError("无法连接上游服务", 502)

    def request_bytes(
        self,
        method: str,
        url: str,
        *,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout: int = 45,
    ) -> tuple[int, bytes]:
        request_headers = {"User-Agent": self.user_agent}
        if headers:
            request_headers.update(headers)
        retryable = method.upper() in {"GET", "HEAD", "OPTIONS"}
        last_error: Exception | None = None
        for attempt in range(2):
            try:
                if self.cancellation:
                    self.cancellation.raise_if_cancelled()
                request = urllib.request.Request(url, data=body, headers=request_headers, method=method)
                return self._read_response(request, timeout, decode=False)
            except urllib.error.HTTPError as exc:
                detail = self._read_http_error(exc)
                suffix = f": {detail[:300]}" if detail else ""
                raise ApiError(f"上游请求失败：HTTP {exc.code} {exc.reason}{suffix}", 502) from exc
            except urllib.error.URLError as exc:
                if self.cancellation and self.cancellation.cancelled:
                    raise BrushStopped() from exc
                last_error = exc
                if retryable and attempt == 0:
                    if self.cancellation:
                        self.cancellation.wait(0.5)
                    else:
                        time.sleep(0.5)
                    continue
                raise ApiError(f"无法连接上游服务：{exc.reason}", 502) from exc
            except TimeoutError as exc:
                if self.cancellation and self.cancellation.cancelled:
                    raise BrushStopped() from exc
                last_error = exc
                if retryable and attempt == 0:
                    if self.cancellation:
                        self.cancellation.wait(0.5)
                    else:
                        time.sleep(0.5)
                    continue
                raise ApiError("上游服务请求超时", 504) from exc
            except BrushStopped:
                raise
            except Exception as exc:
                if self.cancellation and self.cancellation.cancelled:
                    raise BrushStopped() from exc
                raise
        if last_error:
            raise ApiError(f"无法连接上游服务：{last_error}", 502) from last_error
        raise ApiError("无法连接上游服务", 502)
