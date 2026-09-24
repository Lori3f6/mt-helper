"""HTTP primitives used by external service drivers."""

from __future__ import annotations

import json
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar
from typing import Any

from ..errors import ApiError


DEFAULT_USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64; rv:155.0) Gecko/20100101 Firefox/155.0"


class UrlSession:
    """Small urllib client with the error format expected by the web app."""

    def __init__(
        self,
        verify_cert: bool = True,
        cookies: bool = False,
        user_agent: str | None = None,
    ) -> None:
        handlers: list[Any] = []
        if cookies:
            handlers.append(urllib.request.HTTPCookieProcessor(CookieJar()))
        if not verify_cert:
            handlers.append(urllib.request.HTTPSHandler(context=ssl._create_unverified_context()))
        self.opener = urllib.request.build_opener(*handlers)
        self.user_agent = str(user_agent).strip() if user_agent and str(user_agent).strip() else DEFAULT_USER_AGENT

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
                request = urllib.request.Request(url, data=data, headers=request_headers, method=method)
                with self.opener.open(request, timeout=timeout) as response:
                    return response.status, response.read().decode("utf-8", errors="replace")
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace").strip()
                suffix = f": {detail[:300]}" if detail else ""
                raise ApiError(f"上游请求失败：HTTP {exc.code} {exc.reason}{suffix}", 502) from exc
            except urllib.error.URLError as exc:
                last_error = exc
                if retryable and attempt == 0:
                    time.sleep(0.5)
                    continue
                raise ApiError(f"无法连接上游服务：{exc.reason}", 502) from exc
            except TimeoutError as exc:
                last_error = exc
                if retryable and attempt == 0:
                    time.sleep(0.5)
                    continue
                raise ApiError("上游服务请求超时", 504) from exc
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
                request = urllib.request.Request(url, data=body, headers=request_headers, method=method)
                with self.opener.open(request, timeout=timeout) as response:
                    return response.status, response.read()
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace").strip()
                suffix = f": {detail[:300]}" if detail else ""
                raise ApiError(f"上游请求失败：HTTP {exc.code} {exc.reason}{suffix}", 502) from exc
            except urllib.error.URLError as exc:
                last_error = exc
                if retryable and attempt == 0:
                    time.sleep(0.5)
                    continue
                raise ApiError(f"无法连接上游服务：{exc.reason}", 502) from exc
            except TimeoutError as exc:
                last_error = exc
                if retryable and attempt == 0:
                    time.sleep(0.5)
                    continue
                raise ApiError("上游服务请求超时", 504) from exc
        if last_error:
            raise ApiError(f"无法连接上游服务：{last_error}", 502) from last_error
        raise ApiError("无法连接上游服务", 502)
