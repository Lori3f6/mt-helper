"""HTTP primitives used by external service drivers."""

from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import os
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from http.cookiejar import CookieJar
from pathlib import Path
from typing import Any, Iterator

from ..errors import ApiError


DEFAULT_USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64; rv:155.0) Gecko/20100101 Firefox/155.0"

_LOGGER = logging.getLogger("webapp.http")
_HTTP_SCOPE: contextvars.ContextVar[str] = contextvars.ContextVar("webapp_http_scope", default="")
_HTTP_AUDIT: contextvars.ContextVar["HttpAudit | None"] = contextvars.ContextVar(
    "webapp_http_audit", default=None
)


def _clean_log_value(value: object, limit: int = 240) -> str:
    text = str(value).replace("\r", " ").replace("\n", " ").strip()
    if len(text) > limit:
        return text[:limit] + "..."
    return text


def _safe_url(url: str) -> str:
    """Keep scheme, host and path while removing query tokens and fragments."""

    try:
        parsed = urllib.parse.urlsplit(str(url))
    except (TypeError, ValueError):
        return "<invalid-url>"
    try:
        hostname = parsed.hostname or ""
    except ValueError:
        return "<invalid-url>"
    if not hostname:
        return urllib.parse.urlunsplit((parsed.scheme, "", parsed.path or "/", "", ""))
    try:
        port = parsed.port
    except ValueError:
        port = None
    try:
        host = hostname
        if port:
            host = f"{host}:{port}"
        return urllib.parse.urlunsplit((parsed.scheme, host, parsed.path or "/", "", ""))
    except (TypeError, ValueError):
        return "<invalid-url>"


def domain_from_url(url: str) -> str:
    """Return only the normalized hostname used by the request log filter."""

    try:
        hostname = urllib.parse.urlsplit(str(url)).hostname or ""
    except (TypeError, ValueError):
        return ""
    return hostname.strip().lower().rstrip(".")


def _default_domain_registry_path() -> Path:
    configured = os.environ.get("WEB_HTTP_LOG_DOMAINS_PATH", "").strip()
    if configured:
        return Path(configured).expanduser()
    settings_path = os.environ.get("WEB_SETTINGS_PATH", "").strip()
    if settings_path:
        return Path(settings_path).expanduser().with_name("http_log_domains.json")
    return Path(__file__).resolve().parents[2] / "data" / "http_log_domains.json"


class HttpDomainRegistry:
    """Persist the per-domain request-log switches used by UrlSession."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path).expanduser() if path else _default_domain_registry_path()
        self._lock = threading.RLock()
        self._domains: dict[str, bool] | None = None

    @staticmethod
    def _coerce_enabled(value: object) -> bool:
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() not in {"", "0", "false", "no", "off"}

    def _load_locked(self) -> dict[str, bool]:
        if self._domains is not None:
            return self._domains
        domains: dict[str, bool] = {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raw = {}
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            _LOGGER.warning("http_log_domain_registry_read_failed path=%s", self.path)
            raw = {}
        if isinstance(raw, dict):
            for key, value in raw.items():
                domain = str(key).strip().lower().rstrip(".")
                if domain:
                    domains[domain] = self._coerce_enabled(value)
        self._domains = domains
        return domains

    def _save_locked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(f".{self.path.name}.tmp")
        try:
            temporary.write_text(
                json.dumps(self._domains or {}, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            os.chmod(temporary, 0o600)
            os.replace(temporary, self.path)
        finally:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass

    def snapshot(self) -> dict[str, bool]:
        with self._lock:
            return dict(self._load_locked())

    def observe(self, domain: str) -> bool:
        normalized = str(domain).strip().lower().rstrip(".")
        if not normalized:
            return True
        with self._lock:
            domains = self._load_locked()
            if normalized not in domains:
                domains[normalized] = True
                try:
                    self._save_locked()
                except OSError:
                    _LOGGER.warning("http_log_domain_registry_write_failed path=%s", self.path)
            return domains[normalized]

    def update(self, values: object) -> dict[str, bool]:
        if not isinstance(values, dict):
            raise ValueError("http log domains must be an object")
        domains: dict[str, bool] = {}
        for key, value in values.items():
            domain = str(key).strip().lower().rstrip(".")
            if domain:
                domains[domain] = self._coerce_enabled(value)
        with self._lock:
            current = self._load_locked()
            current.update(domains)
            self._save_locked()
            return dict(current)


_HTTP_DOMAIN_REGISTRY = HttpDomainRegistry()


def get_http_log_domains() -> dict[str, bool]:
    return _HTTP_DOMAIN_REGISTRY.snapshot()


def update_http_log_domains(values: object) -> dict[str, bool]:
    return _HTTP_DOMAIN_REGISTRY.update(values)


def _operation_label(method: str, url: str, operation: str) -> str:
    if operation:
        return operation
    try:
        path = urllib.parse.urlsplit(url).path or "/"
    except (TypeError, ValueError):
        path = "/"
    return f"{method.lower()}:{path}"


def _should_retry_transport_error(
    method: str,
    reason: object,
    retry_transient: bool,
) -> bool:
    if method.upper() in {"GET", "HEAD", "OPTIONS"}:
        return True
    if not retry_transient:
        return False
    if isinstance(reason, (ssl.SSLError, ConnectionError, TimeoutError)):
        return True
    detail = str(reason).upper()
    return "SSL" in detail or "CONNECTION RESET" in detail or "EOF OCCURRED" in detail


def _transport_error_message(operation: str, reason: object) -> str:
    detail = _clean_log_value(reason)
    if isinstance(reason, ssl.SSLError) or "SSL" in detail.upper():
        return f"上游 TLS 连接失败（{operation}）：{detail}"
    return f"无法连接上游服务（{operation}）：{detail}"


class HttpAudit:
    """Count requests made inside one brush, magic, or web-operation scope."""

    def __init__(self, scope: str) -> None:
        self.scope = _clean_log_value(scope, 120) or "-"
        self.total = 0
        self.operations: Counter[str] = Counter()

    def record(self, operation: str) -> None:
        self.total += 1
        self.operations[_clean_log_value(operation, 120) or "http"] += 1


@contextlib.contextmanager
def request_scope(scope: str) -> Iterator[HttpAudit]:
    """Attach a scope to request logs and emit a request-count summary."""

    audit = HttpAudit(scope)
    scope_token = _HTTP_SCOPE.set(audit.scope)
    audit_token = _HTTP_AUDIT.set(audit)
    try:
        yield audit
    finally:
        _HTTP_SCOPE.reset(scope_token)
        _HTTP_AUDIT.reset(audit_token)
        if audit.total:
            breakdown = ",".join(
                f"{operation}={count}"
                for operation, count in sorted(audit.operations.items())
            )
            _LOGGER.info(
                "http_scope_summary scope=%s total=%d breakdown=%s",
                audit.scope,
                audit.total,
                breakdown or "-",
            )


def current_request_scope() -> str:
    return _HTTP_SCOPE.get()


def _log_request(
    method: str,
    url: str,
    operation: str,
    attempt: int,
    status: object,
    elapsed_ms: float,
    error: object | None = None,
) -> None:
    scope = current_request_scope() or "-"
    safe_operation = _clean_log_value(operation, 120) or "http"
    audit = _HTTP_AUDIT.get()
    if audit is not None:
        audit.record(safe_operation)
    if not _HTTP_DOMAIN_REGISTRY.observe(domain_from_url(url)):
        return
    fields = (
        f"http_request method={_clean_log_value(method, 16).upper()}"
        f" url={_safe_url(url)} operation={safe_operation} scope={scope}"
        f" attempt={attempt} status={_clean_log_value(status, 32)}"
        f" elapsed_ms={elapsed_ms:.0f}"
    )
    if error is not None:
        fields += f" error={_clean_log_value(error)}"
    _LOGGER.info(fields)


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
        operation: str = "",
        retry_transient: bool = False,
        retry_delay: float | None = None,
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

        operation_label = _operation_label(method, url, operation)
        last_error: Exception | None = None
        for attempt in range(2):
            started = time.monotonic()
            try:
                request = urllib.request.Request(url, data=data, headers=request_headers, method=method)
                with self.opener.open(request, timeout=timeout) as response:
                    status = response.status
                    body = response.read().decode("utf-8", errors="replace")
                _log_request(
                    method, url, operation_label,
                    attempt + 1, status, (time.monotonic() - started) * 1000,
                )
                return status, body
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace").strip()
                suffix = f": {detail[:300]}" if detail else ""
                _log_request(
                    method, url, operation_label,
                    attempt + 1, exc.code, (time.monotonic() - started) * 1000,
                    f"HTTP {exc.code} {exc.reason}",
                )
                raise ApiError(f"上游请求失败：HTTP {exc.code} {exc.reason}{suffix}", 502) from exc
            except urllib.error.URLError as exc:
                last_error = exc
                _log_request(
                    method, url, operation_label,
                    attempt + 1, "error", (time.monotonic() - started) * 1000,
                    f"URLError {exc.reason}",
                )
                if _should_retry_transport_error(method, exc.reason, retry_transient) and attempt == 0:
                    time.sleep(
                        max(0.0, float(retry_delay))
                        if retry_delay is not None
                        else (1.0 if retry_transient else 0.5)
                    )
                    continue
                raise ApiError(_transport_error_message(operation_label, exc.reason), 502) from exc
            except TimeoutError as exc:
                last_error = exc
                _log_request(
                    method, url, operation_label,
                    attempt + 1, "timeout", (time.monotonic() - started) * 1000,
                    type(exc).__name__,
                )
                if _should_retry_transport_error(method, exc, retry_transient) and attempt == 0:
                    time.sleep(
                        max(0.0, float(retry_delay))
                        if retry_delay is not None
                        else (1.0 if retry_transient else 0.5)
                    )
                    continue
                raise ApiError(f"上游服务请求超时（{operation_label}）", 504) from exc
        if last_error:
            raise ApiError(_transport_error_message(operation_label, last_error), 502) from last_error
        raise ApiError(f"无法连接上游服务（{operation_label}）", 502)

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
        retry_delay: float | None = None,
    ) -> tuple[int, bytes]:
        request_headers = {"User-Agent": self.user_agent}
        if headers:
            request_headers.update(headers)
        operation_label = _operation_label(method, url, operation)
        last_error: Exception | None = None
        for attempt in range(2):
            started = time.monotonic()
            try:
                request = urllib.request.Request(url, data=body, headers=request_headers, method=method)
                with self.opener.open(request, timeout=timeout) as response:
                    status = response.status
                    content = response.read()
                _log_request(
                    method, url, operation_label,
                    attempt + 1, status, (time.monotonic() - started) * 1000,
                )
                return status, content
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace").strip()
                suffix = f": {detail[:300]}" if detail else ""
                _log_request(
                    method, url, operation_label,
                    attempt + 1, exc.code, (time.monotonic() - started) * 1000,
                    f"HTTP {exc.code} {exc.reason}",
                )
                raise ApiError(f"上游请求失败：HTTP {exc.code} {exc.reason}{suffix}", 502) from exc
            except urllib.error.URLError as exc:
                last_error = exc
                _log_request(
                    method, url, operation_label,
                    attempt + 1, "error", (time.monotonic() - started) * 1000,
                    f"URLError {exc.reason}",
                )
                if _should_retry_transport_error(method, exc.reason, retry_transient) and attempt == 0:
                    time.sleep(
                        max(0.0, float(retry_delay))
                        if retry_delay is not None
                        else (1.0 if retry_transient else 0.5)
                    )
                    continue
                raise ApiError(_transport_error_message(operation_label, exc.reason), 502) from exc
            except TimeoutError as exc:
                last_error = exc
                _log_request(
                    method, url, operation_label,
                    attempt + 1, "timeout", (time.monotonic() - started) * 1000,
                    type(exc).__name__,
                )
                if _should_retry_transport_error(method, exc, retry_transient) and attempt == 0:
                    time.sleep(
                        max(0.0, float(retry_delay))
                        if retry_delay is not None
                        else (1.0 if retry_transient else 0.5)
                    )
                    continue
                raise ApiError(f"上游服务请求超时（{operation_label}）", 504) from exc
        if last_error:
            raise ApiError(_transport_error_message(operation_label, last_error), 502) from last_error
        raise ApiError(f"无法连接上游服务（{operation_label}）", 502)
