"""HTTP primitives used by external service drivers."""

from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar
from typing import Any

from ..errors import ApiError


class UrlSession:
    """Small urllib client with the error format expected by the web app."""

    def __init__(self, verify_cert: bool = True, cookies: bool = False) -> None:
        handlers: list[Any] = []
        if cookies:
            handlers.append(urllib.request.HTTPCookieProcessor(CookieJar()))
        if not verify_cert:
            handlers.append(urllib.request.HTTPSHandler(context=ssl._create_unverified_context()))
        self.opener = urllib.request.build_opener(*handlers)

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
        request_headers = {"User-Agent": "mteam-helper-web/1.0"}
        if headers:
            request_headers.update(headers)
        data: bytes | None = None
        if form is not None:
            data = urllib.parse.urlencode(form).encode("utf-8")
            request_headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif json_body is not None:
            data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            request_headers["Content-Type"] = "application/json"

        request = urllib.request.Request(url, data=data, headers=request_headers, method=method)
        try:
            with self.opener.open(request, timeout=timeout) as response:
                return response.status, response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace").strip()
            suffix = f": {detail[:300]}" if detail else ""
            raise ApiError(f"上游请求失败：HTTP {exc.code} {exc.reason}{suffix}", 502) from exc
        except urllib.error.URLError as exc:
            raise ApiError(f"无法连接上游服务：{exc.reason}", 502) from exc
        except TimeoutError as exc:
            raise ApiError("上游服务请求超时", 504) from exc

    def request_bytes(
        self,
        method: str,
        url: str,
        *,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout: int = 45,
    ) -> tuple[int, bytes]:
        request_headers = {"User-Agent": "mteam-helper-web/1.0"}
        if headers:
            request_headers.update(headers)
        request = urllib.request.Request(url, data=body, headers=request_headers, method=method)
        try:
            with self.opener.open(request, timeout=timeout) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace").strip()
            suffix = f": {detail[:300]}" if detail else ""
            raise ApiError(f"上游请求失败：HTTP {exc.code} {exc.reason}{suffix}", 502) from exc
        except urllib.error.URLError as exc:
            raise ApiError(f"无法连接上游服务：{exc.reason}", 502) from exc
        except TimeoutError as exc:
            raise ApiError("上游服务请求超时", 504) from exc
