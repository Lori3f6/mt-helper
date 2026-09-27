"""Standalone local HTTP server for the M-Team/qBittorrent web UI."""

from __future__ import annotations

import argparse
import json
import ipaddress
import mimetypes
import os
import signal
import threading
import time
from http.cookies import SimpleCookie
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from .backend import WebAppError, WebBackend
from .settings import SettingsStore
from .process_lock import ProcessLease
from .auth import (
    AuthManager,
    AuthenticationFailed,
    LoginThrottled,
    _host_header_matches_origin,
    _is_secure_context_origin,
    SESSION_COOKIE,
    PREAUTH_COOKIE,
)
from .diagnostics import exception_diagnostics, redact_diagnostics


WEBAPP_ROOT = Path(__file__).resolve().parent
STATIC_ROOT = WEBAPP_ROOT / "static"
TEMPLATE_ROOT = WEBAPP_ROOT / "templates"


class WebRequestHandler(BaseHTTPRequestHandler):
    """Translate browser requests into backend operations."""

    server_version = "MTeamHelperWeb/1.0"
    protocol_version = "HTTP/1.1"

    @property
    def backend(self) -> WebBackend:
        return self.server.backend  # type: ignore[attr-defined]

    @property
    def auth(self) -> AuthManager:
        return self.server.auth  # type: ignore[attr-defined]

    def do_GET(self) -> None:  # noqa: N802 - required by BaseHTTPRequestHandler
        parsed = urlsplit(self.path)
        route = parsed.path.rstrip("/") or "/"
        try:
            if route == "/":
                self._send_file(TEMPLATE_ROOT / "index.html", "text/html; charset=utf-8")
                return
            if parsed.path.startswith("/static/"):
                self._serve_static(parsed.path)
                return
            if route == "/api/health":
                self._send_json({"ok": True})
                return
            if parsed.path.startswith("/api/auth/"):
                self._handle_auth_get(parsed.path)
                return
            if parsed.path.startswith("/api/") and not self._authorize_api_request(
                event_stream=route == "/api/events"
            ):
                return
            if route == "/api/events":
                self._stream_status_events()
                return
            if route == "/api/brush/status":
                self._send_json(self.backend.brush_status())
                return
            if route == "/api/messages":
                query = parse_qs(parsed.query)
                page = self._int_query(query, "page", 1)
                page_size = self._int_query(query, "page_size", 20)
                severity = query.get("severity", ["all"])[0]
                self._send_json(self.backend.messages(page, page_size, severity))
                return
            if parsed.path.startswith("/api/messages/"):
                message_id = self._int_query(
                    {"id": [parsed.path.removeprefix("/api/messages/")]}, "id", 0
                )
                self._send_json(self.backend.message(message_id))
                return
            if route == "/api/magic/status":
                self._send_json(self.backend.magic_status())
                return
            if route == "/api/brush/logs":
                query = parse_qs(parsed.query)
                page = self._int_query(query, "page", 1)
                page_size = self._int_query(query, "page_size", 20)
                hours = self._int_query(query, "hours", 24)
                self._send_json(self.backend.brush_logs(page, page_size, hours))
                return
            if route == "/api/settings":
                self._send_json(self.backend.public_settings())
                return
            if route == "/api/settings/secrets":
                name = parse_qs(parsed.query).get("name", [""])[0]
                self._send_json(self.backend.setting_secret(name))
                return
            if route == "/api/qbit/free-space":
                self._send_json(self.backend.qbit_free_space())
                return
            if route == "/api/categories":
                self._send_json({"items": self.backend.list_categories()})
                return
            if route == "/api/tasks":
                query = parse_qs(parsed.query)
                page = self._int_query(query, "page", 1)
                page_size = self._int_query(query, "page_size", 20)
                group = query.get("group", [""])[0]
                self._send_json(self.backend.list_tasks(page, page_size, group))
                return
            if route == "/api/search":
                query = parse_qs(parsed.query)
                keyword = query.get("keyword", [""])[0]
                page = self._int_query(query, "page", 1)
                self._send_json(self.backend.search(keyword, page))
                return
            if route == "/api/examinations":
                self._send_json(self.backend.active_examinations())
                return
            if route == "/api/account":
                query = parse_qs(parsed.query)
                force_refresh = query.get("refresh", ["0"])[0] == "1"
                self._send_json(self.backend.account_info(force_refresh=force_refresh))
                return
            raise WebAppError(f"接口不存在：{parsed.path}", 404)
        except Exception as exc:
            self._send_exception(exc)

    def do_POST(self) -> None:  # noqa: N802 - required by BaseHTTPRequestHandler
        parsed = urlsplit(self.path)
        try:
            if parsed.path.startswith("/api/auth/"):
                self._handle_auth_post(parsed.path)
                return
            if parsed.path.startswith("/api/") and not self._authorize_api_request(is_write=True):
                return
            payload = self._read_json()
            if parsed.path == "/api/settings":
                self._send_json(self.backend.save_settings(payload))
                return
            if parsed.path == "/api/brush/start":
                self._send_json(self.backend.start_brush())
                return
            if parsed.path == "/api/brush/stop":
                self._send_json(self.backend.stop_brush())
                return
            if parsed.path == "/api/brush/run":
                self._send_json(self.backend.trigger_brush())
                return
            if parsed.path == "/api/brush/migrate-category":
                self._send_json(self.backend.migrate_brush_category(str(payload.get("category", ""))))
                return
            if parsed.path == "/api/magic/start":
                self._send_json(self.backend.start_magic())
                return
            if parsed.path == "/api/magic/stop":
                self._send_json(self.backend.stop_magic())
                return
            if parsed.path == "/api/magic/trigger":
                self._send_json(self.backend.trigger_magic())
                return
            if parsed.path == "/api/magic/refresh":
                self._send_json(self.backend.refresh_magic())
                return
            if parsed.path == "/api/magic/add/preview":
                self._send_json(self.backend.preview_manual_magic(str(payload.get("id", ""))))
                return
            if parsed.path == "/api/magic/add":
                self._send_json(self.backend.add_manual_magic(
                    str(payload.get("id", "")),
                    str(payload.get("confirmation_token", "")),
                    str(payload.get("mode", "keep")),
                ))
                return
            if parsed.path.startswith("/api/test/"):
                service = parsed.path.removeprefix("/api/test/")
                self._send_json(self.backend.test_service(service, payload))
                return
            if parsed.path == "/api/tasks/add":
                self._send_json(self.backend.add_torrent(
                    str(payload.get("id", "")),
                    payload.get("category"),
                ))
                return
            if parsed.path == "/api/tasks/reannounce":
                hashes = payload.get("hashes")
                self._send_json(self.backend.reannounce_tasks(hashes))
                return
            if parsed.path.startswith("/api/tasks/") and parsed.path.endswith("/category"):
                hash_value = unquote(parsed.path[len("/api/tasks/"):-len("/category")]).strip("/")
                self._send_json(self.backend.set_category(hash_value, str(payload.get("category", ""))))
                return
            raise WebAppError(f"接口不存在：{parsed.path}", 404)
        except Exception as exc:
            self._send_exception(exc)

    def do_DELETE(self) -> None:  # noqa: N802 - required by BaseHTTPRequestHandler
        parsed = urlsplit(self.path)
        try:
            if parsed.path.startswith("/api/") and not self._authorize_api_request(is_write=True):
                return
            if not parsed.path.startswith("/api/tasks/"):
                raise WebAppError(f"接口不存在：{parsed.path}", 404)
            hash_value = unquote(parsed.path[len("/api/tasks/"):]).strip("/")
            payload = self._read_json(allow_empty=True)
            self._send_json(self.backend.delete_task(hash_value, bool(payload.get("delete_files", False))))
        except Exception as exc:
            self._send_exception(exc)

    def do_HEAD(self) -> None:  # noqa: N802 - required by BaseHTTPRequestHandler
        if urlsplit(self.path).path == "/":
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
        else:
            self.send_error(HTTPStatus.NOT_FOUND)

    def _read_json(self, allow_empty: bool = False) -> dict[str, object]:
        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise WebAppError("请求体长度无效") from exc
        if content_length > 2 * 1024 * 1024:
            raise WebAppError("请求体过大", 413)
        raw = self.rfile.read(content_length) if content_length else b""
        if not raw and allow_empty:
            return {}
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise WebAppError("请求体必须是有效 JSON") from exc
        if not isinstance(payload, dict):
            raise WebAppError("请求体必须是 JSON 对象")
        return payload

    @staticmethod
    def _int_query(query: dict[str, list[str]], key: str, default: int) -> int:
        try:
            return int(query.get(key, [str(default)])[0])
        except (TypeError, ValueError) as exc:
            raise WebAppError(f"参数 {key} 必须是整数") from exc

    def _serve_static(self, request_path: str) -> None:
        relative = unquote(request_path.removeprefix("/static/")).replace("\\", "/")
        candidate = (STATIC_ROOT / relative).resolve()
        if candidate != STATIC_ROOT and STATIC_ROOT not in candidate.parents:
            raise WebAppError("静态文件路径无效", 404)
        if not candidate.is_file():
            raise WebAppError("静态文件不存在", 404)
        content_type = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
        if content_type.startswith(("text/", "application/javascript")):
            content_type += "; charset=utf-8"
        self._send_file(candidate, content_type)

    def _send_file(self, path: Path, content_type: str) -> None:
        try:
            body = path.read_bytes()
        except OSError as exc:
            raise WebAppError("无法读取页面资源", 500) from exc
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, payload: object, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _cookie(self, name: str) -> str:
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except Exception:
            return ""
        item = cookie.get(name)
        return str(item.value) if item is not None else ""

    def _origin_matches_request(self) -> bool:
        return _host_header_matches_origin(
            self.headers.get("Host", ""), self.headers.get("Origin", "")
        )

    def _client_is_loopback(self) -> bool:
        try:
            address = ipaddress.ip_address(str(self.client_address[0]))
            if getattr(address, "ipv4_mapped", None) is not None:
                address = address.ipv4_mapped
            return address.is_loopback
        except (ValueError, IndexError, AttributeError):
            return False

    def _authorize_api_request(self, *, is_write: bool = False, event_stream: bool = False) -> bool:
        """Require a session key or the persistent service API key when login is on."""
        if not self.auth.enabled:
            return True
        api_key = self.headers.get("X-API-Key", "")
        if event_stream and not api_key:
            # EventSource cannot set request headers. This HttpOnly, same-site
            # cookie carries the session key only on the event-stream endpoint.
            api_key = self._cookie("mt_helper_event_key")
        session_id = self._cookie(SESSION_COOKIE)
        principal = self.auth.authenticate_request(
            session_id=session_id,
            api_key=api_key,
            csrf_token=self.headers.get("X-CSRF-Token", ""),
            is_write=is_write,
            origin_is_same_host=self._origin_matches_request(),
        )
        if principal is not None:
            if event_stream:
                self._event_auth_session_id = session_id
                self._event_auth_api_key = api_key
            return True
        self._send_json({"error": "需要登录或有效的 API key", "auth_required": True}, HTTPStatus.UNAUTHORIZED)
        return False

    def _require_session(self, *, is_write: bool = False) -> tuple[str, dict[str, Any]] | None:
        """Auth-management and passkey ceremonies require a browser session."""
        if not self.auth.enabled:
            self._send_json({"error": "请先启用登录验证"}, HTTPStatus.UNAUTHORIZED)
            return None
        session_id = self._cookie(SESSION_COOKIE)
        tokens = self.auth.get_session(session_id)
        principal = self.auth.authenticate_request(
            session_id=session_id,
            api_key=self.headers.get("X-API-Key", ""),
            csrf_token=self.headers.get("X-CSRF-Token", ""),
            is_write=is_write,
            origin_is_same_host=self._origin_matches_request(),
        )
        if not tokens or principal != "session":
            self._send_json({"error": "需要已登录的浏览器会话", "auth_required": True}, HTTPStatus.UNAUTHORIZED)
            return None
        return session_id, tokens

    def _set_session_cookies(self, session_id: str, tokens: dict[str, Any], origin: str) -> None:
        secure = urlsplit(origin).scheme == "https"
        timeout = int(self.auth.public_settings(authenticated=True)["login_timeout_seconds"])
        parts = ["Path=/", "HttpOnly", "SameSite=Strict"]
        event_parts = ["Path=/api/events", "HttpOnly", "SameSite=Strict"]
        if secure:
            parts.append("Secure")
            event_parts.append("Secure")
        if timeout:
            parts.append(f"Max-Age={timeout}")
            event_parts.append(f"Max-Age={timeout}")
        self.send_header("Set-Cookie", f"{SESSION_COOKIE}={session_id}; " + "; ".join(parts))
        self.send_header(
            "Set-Cookie",
            f"mt_helper_event_key={tokens['api_key']}; " + "; ".join(event_parts),
        )

    def _clear_session_cookies(self, origin: str) -> None:
        secure = urlsplit(origin).scheme == "https"
        suffix = "; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"
        event_suffix = "; Path=/api/events; HttpOnly; SameSite=Strict; Max-Age=0"
        if secure:
            suffix += "; Secure"
            event_suffix += "; Secure"
        self.send_header("Set-Cookie", f"{SESSION_COOKIE}=; " + suffix.lstrip("; "))
        self.send_header("Set-Cookie", "mt_helper_event_key=; " + event_suffix.lstrip("; "))

    def _send_auth_json(
        self,
        payload: object,
        *,
        status: int = 200,
        session: tuple[str, dict[str, Any]] | None = None,
        origin: str = "",
        clear_session: bool = False,
        preauth_cookie: str | None = None,
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if session is not None:
            self._set_session_cookies(session[0], session[1], origin)
        if clear_session:
            self._clear_session_cookies(origin)
        if preauth_cookie is not None:
            secure = urlsplit(origin).scheme == "https"
            cookie = (
                f"{PREAUTH_COOKIE}={preauth_cookie}; Path=/api/auth/passkeys; "
                "HttpOnly; SameSite=Strict; Max-Age="
                + ("300" if preauth_cookie else "0")
            )
            if secure:
                cookie += "; Secure"
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(body)

    def _auth_post_payload(self) -> dict[str, Any] | None:
        if not self._origin_matches_request():
            self._send_json({"error": "请求来源无效"}, HTTPStatus.FORBIDDEN)
            return None
        return self._read_json()

    def _send_login_throttled(self, exc: LoginThrottled) -> None:
        response = {"error": exc.message, "retry_after": exc.retry_after}
        body = json.dumps(response, ensure_ascii=False).encode("utf-8")
        self.send_response(HTTPStatus.TOO_MANY_REQUESTS)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Retry-After", str(exc.retry_after))
        self.end_headers()
        self.wfile.write(body)

    def _handle_auth_get(self, path: str) -> None:
        try:
            if path == "/api/auth/status":
                self._send_json(self.auth.status())
                return
            if path == "/api/auth/session":
                if not self.auth.enabled:
                    self._send_json({"enabled": False, "authenticated": True})
                    return
                tokens = self.auth.get_session(self._cookie(SESSION_COOKIE))
                if tokens is None:
                    self._send_json({"enabled": True, "authenticated": False})
                    return
                self._send_json({
                    "enabled": True,
                    "authenticated": True,
                    **tokens,
                    "settings": self.auth.public_settings(authenticated=True),
                })
                return
            if path == "/api/auth/settings":
                if self.auth.enabled:
                    session = self._require_session()
                    if session is None:
                        return
                self._send_json(self.auth.public_settings(authenticated=True))
                return
            raise WebAppError("接口不存在", 404)
        except Exception as exc:
            self._send_exception(exc)

    def _handle_auth_post(self, path: str) -> None:
        try:
            payload = self._auth_post_payload()
            if payload is None:
                return
            origin = self.headers.get("Origin", "")
            if path == "/api/auth/login":
                try:
                    session_id, tokens = self.auth.login_password(
                        str(payload.get("username", "")),
                        str(payload.get("password", "")),
                        str(self.client_address[0]),
                    )
                except LoginThrottled as exc:
                    self._send_login_throttled(exc)
                    return
                except AuthenticationFailed as exc:
                    self._send_json({"error": exc.message}, HTTPStatus.UNAUTHORIZED)
                    return
                self._send_auth_json(
                    {"authenticated": True, **tokens},
                    session=(session_id, tokens),
                    origin=origin,
                )
                return
            if path == "/api/auth/passkeys/login/options":
                try:
                    preauth_id, options = self.auth.passkey_login_options(
                        str(payload.get("username", "")), origin, str(self.client_address[0])
                    )
                except LoginThrottled as exc:
                    self._send_login_throttled(exc)
                    return
                self._send_auth_json({"options": options}, origin=origin, preauth_cookie=preauth_id)
                return
            if path == "/api/auth/passkeys/login/verify":
                try:
                    session = self.auth.finish_passkey_login(
                        self._cookie(PREAUTH_COOKIE), payload.get("credential", {})
                    )
                except LoginThrottled as exc:
                    self._send_login_throttled(exc)
                    return
                self._send_auth_json(
                    {"authenticated": True, **session[1]},
                    session=session,
                    origin=origin,
                    preauth_cookie="",
                )
                return
            if path == "/api/auth/configure":
                if self.auth.enabled:
                    if self.auth.configured:
                        if self._require_session(is_write=True) is None:
                            return
                    elif not self._client_is_loopback():
                        self._send_json({"error": "请从本机管理登录设置"}, HTTPStatus.UNAUTHORIZED)
                        return
                result = self.auth.configure(payload)
                self._send_auth_json(result, origin=origin, clear_session=not result["settings"]["enabled"])
                return
            if path == "/api/auth/logout":
                session = self._require_session(is_write=True)
                if session is None:
                    return
                self.auth.logout(session[0])
                self._send_auth_json({"authenticated": False}, origin=origin, clear_session=True)
                return
            if path == "/api/auth/api-key/rotate":
                if self._require_session(is_write=True) is None:
                    return
                self._send_auth_json({"api_key": self.auth.rotate_api_key()})
                return
            if path == "/api/auth/passkeys/register/options":
                session = self._require_session(is_write=True)
                if session is None:
                    return
                options = self.auth.passkey_registration_options(session[0], origin)
                self._send_json({"options": options})
                return
            if path == "/api/auth/passkeys/register/verify":
                session = self._require_session(is_write=True)
                if session is None:
                    return
                result = self.auth.finish_passkey_registration(
                    session[0], payload.get("credential", {}), str(payload.get("name", ""))
                )
                self._send_json(result)
                return
            if path == "/api/auth/passkeys/remove":
                if self._require_session(is_write=True) is None:
                    return
                result = self.auth.remove_passkey(str(payload.get("id", "")))
                self._send_json(result)
                return
            raise WebAppError("接口不存在", 404)
        except Exception as exc:
            self._send_exception(exc)

    def _stream_status_events(self) -> None:
        """Stream changed brush/magic status snapshots using Server-Sent Events."""
        last_event_id = self.headers.get("Last-Event-ID", "")
        try:
            # On an EventSource reconnect, replay messages missed during the gap.
            last_message_id = max(0, int(last_event_id)) if last_event_id else self.backend.latest_message_id()
        except (TypeError, ValueError):
            last_message_id = self.backend.latest_message_id()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        last_brush_signature: str | None = None
        last_magic_signature: str | None = None
        last_brush_read_at = 0.0
        last_magic_read_at = 0.0
        last_write_at = time.monotonic()
        try:
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
            while True:
                if self.auth.enabled and not self.auth.validate_event_stream(
                    getattr(self, "_event_auth_session_id", ""),
                    getattr(self, "_event_auth_api_key", ""),
                ):
                    return
                now = time.monotonic()
                update: dict[str, object] = {}

                if now - last_brush_read_at >= 2 or last_brush_signature is None:
                    last_brush_read_at = now
                    try:
                        brush = self.backend.brush_status()
                        brush_signature_data = dict(brush)
                        # The browser renders this countdown locally every second.
                        brush_signature_data.pop("next_run_in_seconds", None)
                        brush_signature = json.dumps(
                            brush_signature_data, ensure_ascii=False, sort_keys=True
                        )
                        if brush_signature != last_brush_signature:
                            update["brush"] = brush
                            last_brush_signature = brush_signature
                    except Exception as exc:
                        self.log_error("SSE brush status read failed: %s", type(exc).__name__)
                        return

                if now - last_magic_read_at >= 3 or last_magic_signature is None:
                    last_magic_read_at = now
                    try:
                        magic = self.backend.magic_status()
                        magic_signature = json.dumps(magic, ensure_ascii=False, sort_keys=True)
                        if magic_signature != last_magic_signature:
                            update["magic"] = magic
                            last_magic_signature = magic_signature
                    except Exception as exc:
                        self.log_error("SSE magic status read failed: %s", type(exc).__name__)
                        return

                if update:
                    body = json.dumps(update, ensure_ascii=False).encode("utf-8")
                    self.wfile.write(b"event: status\ndata: " + body + b"\n\n")
                try:
                    new_messages = self.backend.messages_after(last_message_id)
                except Exception as exc:
                    self.log_error("SSE message read failed: %s", type(exc).__name__)
                    return
                for message in new_messages:
                    body = json.dumps(message, ensure_ascii=False).encode("utf-8")
                    last_message_id = int(message["id"])
                    self.wfile.write(
                        f"id: {last_message_id}\nevent: message\n".encode("ascii")
                        + b"data: " + body + b"\n\n"
                    )
                if update or new_messages:
                    self.wfile.flush()
                    last_write_at = now
                elif now - last_write_at >= 10:
                    self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
                    last_write_at = now
                time.sleep(1)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            # EventSource closes/reconnects this request automatically.
            return

    def _send_exception(self, exc: Exception) -> None:
        diagnostic = exception_diagnostics(exc)
        if isinstance(exc, WebAppError):
            status = exc.status
            message = redact_diagnostics(exc.message)
        else:
            status = 500
            message = "服务内部错误"
        self.log_error(
            "web error trace_id=%s: %s\n%s",
            diagnostic["trace_id"],
            message,
            diagnostic["traceback"],
        )
        message_id = getattr(exc, "message_id", None)
        if status >= 400 and urlsplit(self.path).path != "/api/brush/run":
            try:
                message_id = self.backend.record_message(
                    source="网页 API",
                    event_type="request_error",
                    severity="error",
                    title=f"接口请求失败（HTTP {status}）",
                    message=message,
                    details=f"{self.command} {urlsplit(self.path).path}",
                    trace_id=diagnostic["trace_id"],
                    error_type=diagnostic["error_type"],
                    traceback_text=diagnostic["traceback"],
                    payload={"status": status, "method": self.command, "path": urlsplit(self.path).path},
                )
            except Exception as record_exc:
                self.log_error("message center write failed: %s", type(record_exc).__name__)
        self._send_json({
            "error": message,
            "error_at": diagnostic["error_at"],
            "trace_id": diagnostic["trace_id"],
            "error_type": diagnostic["error_type"],
            "traceback": diagnostic["traceback"],
            "message_id": message_id,
        }, status)

    def log_message(self, format: str, *args: object) -> None:
        # Keep the default access log, but never log request bodies or secrets.
        super().log_message(format, *args)


class WebServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], backend: WebBackend) -> None:
        super().__init__(address, WebRequestHandler)
        self.backend = backend
        auth_path = backend.settings.path.with_name("web_auth.json")
        self.auth = AuthManager(auth_path, record_message=backend.record_message)

    def verify_request(self, request: Any, client_address: tuple[str, int]) -> bool:
        allowed_text = str(
            self.backend.settings.load().get("web_allowed_subnets", "") or ""
        ).strip()
        if not allowed_text:
            return True
        try:
            address = ipaddress.ip_address(str(client_address[0]))
            networks = [
                ipaddress.ip_network(token.strip(), strict=False)
                for token in allowed_text.replace("\n", ",").split(",")
                if token.strip()
            ]
        except ValueError:
            return False
        for network in networks:
            candidate = address
            if getattr(address, "ipv4_mapped", None) is not None and network.version == 4:
                candidate = address.ipv4_mapped
            if candidate.version == network.version and candidate in network:
                return True
        return False


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="M-Team/qBittorrent 本地网页管理服务")
    parser.add_argument("--host", default=None, help="覆盖连接设置中的网页监听地址")
    parser.add_argument("--port", type=int, default=int(os.environ.get("WEB_PORT", "8765")))
    return parser.parse_args(argv)


def main(argv=None) -> None:
    args = parse_args(argv)
    if not 1 <= args.port <= 65535:
        raise SystemExit("端口必须在 1-65535 范围内")
    settings = SettingsStore()
    database_path = os.environ.get("WEB_BRUSH_DATABASE_PATH") or settings.path.parent / "brush_state.sqlite3"
    with ProcessLease(database_path):
        backend = WebBackend(settings)
        server = None
        previous_sigterm = None
        try:
            configured_host = str(settings.load().get("web_host", "0.0.0.0")).strip() or "0.0.0.0"
            host = args.host if args.host is not None else configured_host
            # Bind before starting workers: a failed bind must never launch automation.
            server = WebServer((host, args.port), backend)
            if threading.current_thread() is threading.main_thread():
                previous_sigterm = signal.getsignal(signal.SIGTERM)
                signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown, daemon=True).start())
            backend.start()
            print(f"M-Team 网页管理服务已启动：http://{host}:{args.port}", flush=True)
            server.serve_forever(poll_interval=0.2)
        except KeyboardInterrupt:
            pass
        finally:
            backend.stop()
            if server is not None:
                server.server_close()
            if previous_sigterm is not None:
                signal.signal(signal.SIGTERM, previous_sigterm)



if __name__ == "__main__":
    main()
