"""HTTP primitives used by external service drivers."""

from __future__ import annotations

import http.client
import json
import logging
import os
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path
from typing import Any

from ..cancellation import BrushStopped, CancellationToken
from ..errors import ApiError
from .retry_after import RETRY_HEADERS, retry_after_seconds
from ..settings_schema import DEFAULT_SETTINGS_PATH
from .http_audit import HttpDomainRegistry, record_request
from .http_audit import request_scope as request_scope
from .http_cancel import _CancellableHTTPHandler, _CancellableHTTPSHandler, _interrupt_response

LOGGER = logging.getLogger(__name__)

_HTTP_DOMAIN_REGISTRY = None
_REGISTRY_LOCK = threading.Lock()


def _domain_registry() -> HttpDomainRegistry:
    global _HTTP_DOMAIN_REGISTRY
    with _REGISTRY_LOCK:
        if _HTTP_DOMAIN_REGISTRY is None:
            settings_path = Path(os.environ.get("WEB_SETTINGS_PATH") or DEFAULT_SETTINGS_PATH)
            _HTTP_DOMAIN_REGISTRY = HttpDomainRegistry(settings_path.with_name("http_domains.json"))
    return _HTTP_DOMAIN_REGISTRY


DEFAULT_USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64; rv:155.0) Gecko/20100101 Firefox/155.0"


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
            handlers.extend(
                [
                    _CancellableHTTPHandler(cancellation),
                    _CancellableHTTPSHandler(
                        cancellation,
                        context=None if verify_cert else ssl._create_unverified_context(),
                    ),
                ]
            )
        elif not verify_cert:
            handlers.append(urllib.request.HTTPSHandler(context=ssl._create_unverified_context()))
        self.opener = urllib.request.build_opener(*handlers)
        self.user_agent = (
            str(user_agent).strip()
            if user_agent and str(user_agent).strip()
            else DEFAULT_USER_AGENT
        )
        self.cancellation = cancellation
        self.download_tls_pins = {}
        self.before_request = None
        self.last_retry_headers = {}

    def _capture_retry_headers(self, headers) -> None:
        self.last_retry_headers = {}
        if headers is not None:
            for name, value in headers.items():
                name = str(name).lower()
                if name in RETRY_HEADERS and isinstance(value, (str, int, float)):
                    self.last_retry_headers[name] = str(value)

    def _read_response(
        self, request: urllib.request.Request, timeout: int, *, decode: bool
    ) -> tuple[int, Any]:
        cancellation = self.cancellation
        if cancellation:
            cancellation.raise_if_cancelled()
        opener = self.opener
        if getattr(request, "_download_tls_compat", False) and self.download_tls_pins:
            from .tls_compat import PinnedExpiryHTTPSHandler
            handlers = [PinnedExpiryHTTPSHandler(self.download_tls_pins, cancellation)]
            if cancellation:
                handlers.append(_CancellableHTTPHandler(cancellation))
            opener = urllib.request.build_opener(*handlers)
        with opener.open(request, timeout=timeout) as response:
            self._capture_retry_headers(getattr(response, "headers", None))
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
        operation: str = "",
        retry_transient: bool = False,
        retry_delay: float = 0.5,
    ) -> tuple[int, str]:
        request_headers = dict(headers or {})
        data = None
        if form is not None:
            data = urllib.parse.urlencode(form).encode("utf-8")
            request_headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif json_body is not None:
            data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        return self._request(
            method,
            url,
            body=data,
            headers=request_headers,
            timeout=timeout,
            decode=True,
            operation=operation,
            retry_transient=retry_transient,
            retry_delay=retry_delay,
        )

    def request_bytes(
        self,
        method: str,
        url: str,
        *,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout: int = 45,
        operation: str = "",
        retry_transient: bool = False,
        retry_delay: float = 0.5,
    ) -> tuple[int, bytes]:
        return self._request(
            method,
            url,
            body=body,
            headers=headers,
            timeout=timeout,
            decode=False,
            operation=operation,
            retry_transient=retry_transient,
            retry_delay=retry_delay,
        )

    def _request(
        self,
        method,
        url,
        *,
        body,
        headers,
        timeout,
        decode,
        operation,
        retry_transient,
        retry_delay,
    ):
        method = method.upper()
        request_headers = {"User-Agent": self.user_agent, **(headers or {})}
        retryable = method in {"GET", "HEAD", "OPTIONS"} or retry_transient
        attempts = 2 if retryable else 1
        label = f"（{operation}）" if operation else ""
        for attempt in range(attempts):
            if self.cancellation:
                self.cancellation.raise_if_cancelled()
            if self.before_request is not None:
                self.before_request(method, url, operation)
            self.last_retry_headers = {}
            started = time.monotonic()
            status = None
            retry = False
            try:
                request = urllib.request.Request(
                    url, data=body, headers=request_headers, method=method
                )
                request._download_tls_compat = operation == "mteam:download"
                status, content = self._read_response(request, timeout, decode=decode)
                return status, content
            except urllib.error.HTTPError as exc:
                status = exc.code
                self._capture_retry_headers(exc.headers)
                try:
                    detail = self._read_http_error(exc)
                finally:
                    exc.close()
                suffix = f": {detail[:300]}" if detail else ""
                try:
                    payload = json.loads(detail)
                except (ValueError, TypeError):
                    payload = {"message": detail}
                raise ApiError(
                    f"上游请求失败{label}：HTTP {exc.code} {exc.reason}{suffix}", 502,
                    upstream_status=exc.code,
                    retry_after=retry_after_seconds(self.last_retry_headers, payload),
                ) from exc
            except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
                if self.cancellation and self.cancellation.cancelled:
                    raise BrushStopped() from exc
                reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
                # Invalid certificates will not recover by retrying.
                retry = attempt + 1 < attempts and not isinstance(
                    reason, ssl.SSLCertVerificationError
                )
                phase = "TLS 握手" if "handshake" in str(reason).lower() else "网络连接或读取"
                evidence = {
                    "host": urllib.parse.urlsplit(url).hostname,
                    "operation": operation,
                    "phase": phase,
                    "timeout_seconds": timeout,
                    "attempt": attempt + 1,
                    "max_attempts": attempts,
                    "elapsed_seconds": round(time.monotonic() - started, 3),
                    "cause_type": type(reason).__name__,
                    "will_retry": retry,
                }
                LOGGER.warning("upstream_transport_failure evidence=%s retry_delay_seconds=%s",
                               evidence, max(0, retry_delay) if retry else None)
                if not retry:
                    if isinstance(reason, ssl.SSLError):
                        raise ApiError(f"上游 TLS 连接失败{label}：{reason}", 502) from exc
                    if isinstance(reason, TimeoutError):
                        error = ApiError(
                            f"上游服务请求超时{label}：{phase}超时"
                            f"（单次上限 {timeout} 秒，第 {attempt + 1}/{attempts} 次尝试，"
                            f"主机 {evidence['host']}）", 504,
                        )
                        error.diagnostic_evidence = evidence
                        raise error from exc
                    raise ApiError(f"无法连接上游服务{label}：{reason}", 502) from exc
            finally:
                record_request(
                    _domain_registry(),
                    method=method,
                    url=url,
                    operation=operation,
                    status=status,
                    elapsed=time.monotonic() - started,
                )
            if retry:
                if self.cancellation:
                    self.cancellation.wait(max(0, retry_delay))
                else:
                    time.sleep(max(0, retry_delay))
        raise ApiError(f"无法连接上游服务{label}", 502)
