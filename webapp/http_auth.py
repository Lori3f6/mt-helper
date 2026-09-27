"""HTTP authentication endpoints and cookie/CSRF boundary."""

from __future__ import annotations

import ipaddress
import json
from http import HTTPStatus
from http.cookies import SimpleCookie
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from .auth import (
    PREAUTH_COOKIE,
    SESSION_COOKIE,
    AuthenticationFailed,
    LoginThrottled,
    _host_header_matches_origin,
)
from .errors import WebAppError

if TYPE_CHECKING:
    from .server import WebRequestHandler


class AuthEndpoints:
    def __init__(self, request: WebRequestHandler) -> None:
        self.request = request

    def _cookie(self, name: str) -> str:
        cookie = SimpleCookie()
        try:
            cookie.load(self.request.headers.get("Cookie", ""))
        except Exception:
            return ""
        item = cookie.get(name)
        return str(item.value) if item is not None else ""

    def _origin_matches_request(self) -> bool:
        return _host_header_matches_origin(
            self.request.headers.get("Host", ""), self.request.headers.get("Origin", "")
        )

    def _client_is_loopback(self) -> bool:
        try:
            address = ipaddress.ip_address(str(self.request.client_address[0]))
            if getattr(address, "ipv4_mapped", None) is not None:
                address = address.ipv4_mapped
            return address.is_loopback
        except (ValueError, IndexError, AttributeError):
            return False

    def _authorize_api_request(self, *, is_write: bool = False, event_stream: bool = False) -> bool:
        """Require a session key or the persistent service API key when login is on."""
        if not self.request.auth.enabled:
            return True
        api_key = self.request.headers.get("X-API-Key", "")
        if event_stream and not api_key:
            # EventSource cannot set request headers. This HttpOnly, same-site
            # cookie carries the session key only on the event-stream endpoint.
            api_key = self._cookie("mt_helper_event_key")
        session_id = self._cookie(SESSION_COOKIE)
        principal = self.request.auth.authenticate_request(
            session_id=session_id,
            api_key=api_key,
            csrf_token=self.request.headers.get("X-CSRF-Token", ""),
            is_write=is_write,
            origin_is_same_host=self._origin_matches_request(),
        )
        if principal is not None:
            if event_stream:
                self.request._event_auth_session_id = session_id
                self.request._event_auth_api_key = api_key
            return True
        self.request._send_json(
            {"error": "需要登录或有效的 API key", "auth_required": True}, HTTPStatus.UNAUTHORIZED
        )
        return False

    def _require_session(self, *, is_write: bool = False) -> tuple[str, dict[str, Any]] | None:
        """Auth-management and passkey ceremonies require a browser session."""
        if not self.request.auth.enabled:
            self.request._send_json({"error": "请先启用登录验证"}, HTTPStatus.UNAUTHORIZED)
            return None
        session_id = self._cookie(SESSION_COOKIE)
        tokens = self.request.auth.get_session(session_id)
        principal = self.request.auth.authenticate_request(
            session_id=session_id,
            api_key=self.request.headers.get("X-API-Key", ""),
            csrf_token=self.request.headers.get("X-CSRF-Token", ""),
            is_write=is_write,
            origin_is_same_host=self._origin_matches_request(),
        )
        if not tokens or principal != "session":
            self.request._send_json(
                {"error": "需要已登录的浏览器会话", "auth_required": True}, HTTPStatus.UNAUTHORIZED
            )
            return None
        return session_id, tokens

    def _set_session_cookies(self, session_id: str, tokens: dict[str, Any], origin: str) -> None:
        secure = urlsplit(origin).scheme == "https"
        timeout = int(
            self.request.auth.public_settings(authenticated=True)["login_timeout_seconds"]
        )
        parts = ["Path=/", "HttpOnly", "SameSite=Strict"]
        event_parts = ["Path=/api/events", "HttpOnly", "SameSite=Strict"]
        if secure:
            parts.append("Secure")
            event_parts.append("Secure")
        if timeout:
            parts.append(f"Max-Age={timeout}")
            event_parts.append(f"Max-Age={timeout}")
        self.request.send_header(
            "Set-Cookie", f"{SESSION_COOKIE}={session_id}; " + "; ".join(parts)
        )
        self.request.send_header(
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
        self.request.send_header("Set-Cookie", f"{SESSION_COOKIE}=; " + suffix.lstrip("; "))
        self.request.send_header("Set-Cookie", "mt_helper_event_key=; " + event_suffix.lstrip("; "))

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
        self.request.send_response(status)
        self.request.send_header("Content-Type", "application/json; charset=utf-8")
        self.request.send_header("Content-Length", str(len(body)))
        self.request.send_header("Cache-Control", "no-store")
        if session is not None:
            self._set_session_cookies(session[0], session[1], origin)
        if clear_session:
            self._clear_session_cookies(origin)
        if preauth_cookie is not None:
            secure = urlsplit(origin).scheme == "https"
            cookie = (
                f"{PREAUTH_COOKIE}={preauth_cookie}; Path=/api/auth/passkeys; "
                "HttpOnly; SameSite=Strict; Max-Age=" + ("300" if preauth_cookie else "0")
            )
            if secure:
                cookie += "; Secure"
            self.request.send_header("Set-Cookie", cookie)
        self.request.end_headers()
        self.request.wfile.write(body)

    def _auth_post_payload(self) -> dict[str, Any] | None:
        if not self._origin_matches_request():
            self.request._send_json({"error": "请求来源无效"}, HTTPStatus.FORBIDDEN)
            return None
        return self.request._read_json()

    def _send_login_throttled(self, exc: LoginThrottled) -> None:
        response = {"error": exc.message, "retry_after": exc.retry_after}
        body = json.dumps(response, ensure_ascii=False).encode("utf-8")
        self.request.send_response(HTTPStatus.TOO_MANY_REQUESTS)
        self.request.send_header("Content-Type", "application/json; charset=utf-8")
        self.request.send_header("Content-Length", str(len(body)))
        self.request.send_header("Cache-Control", "no-store")
        self.request.send_header("Retry-After", str(exc.retry_after))
        self.request.end_headers()
        self.request.wfile.write(body)

    def _handle_auth_get(self, path: str) -> None:
        try:
            if path == "/api/auth/status":
                self.request._send_json(self.request.auth.status())
                return
            if path == "/api/auth/session":
                if not self.request.auth.enabled:
                    self.request._send_json({"enabled": False, "authenticated": True})
                    return
                tokens = self.request.auth.get_session(self._cookie(SESSION_COOKIE))
                if tokens is None:
                    self.request._send_json({"enabled": True, "authenticated": False})
                    return
                self.request._send_json(
                    {
                        "enabled": True,
                        "authenticated": True,
                        **tokens,
                        "settings": self.request.auth.public_settings(authenticated=True),
                    }
                )
                return
            if path == "/api/auth/settings":
                if self.request.auth.enabled:
                    session = self._require_session()
                    if session is None:
                        return
                self.request._send_json(self.request.auth.public_settings(authenticated=True))
                return
            raise WebAppError("接口不存在", 404)
        except Exception as exc:
            self.request._send_exception(exc)

    def _handle_auth_post(self, path: str) -> None:
        try:
            payload = self._auth_post_payload()
            if payload is None:
                return
            origin = self.request.headers.get("Origin", "")
            if path == "/api/auth/login":
                try:
                    session_id, tokens = self.request.auth.login_password(
                        str(payload.get("username", "")),
                        str(payload.get("password", "")),
                        str(self.request.client_address[0]),
                    )
                except LoginThrottled as exc:
                    self._send_login_throttled(exc)
                    return
                except AuthenticationFailed as exc:
                    self.request._send_json({"error": exc.message}, HTTPStatus.UNAUTHORIZED)
                    return
                self._send_auth_json(
                    {"authenticated": True, **tokens},
                    session=(session_id, tokens),
                    origin=origin,
                )
                return
            if path == "/api/auth/passkeys/login/options":
                try:
                    preauth_id, options = self.request.auth.passkey_login_options(
                        str(payload.get("username", "")),
                        origin,
                        str(self.request.client_address[0]),
                    )
                except LoginThrottled as exc:
                    self._send_login_throttled(exc)
                    return
                self._send_auth_json({"options": options}, origin=origin, preauth_cookie=preauth_id)
                return
            if path == "/api/auth/passkeys/login/verify":
                try:
                    session = self.request.auth.finish_passkey_login(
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
                if self.request.auth.enabled:
                    if self.request.auth.configured:
                        if self._require_session(is_write=True) is None:
                            return
                    elif not self._client_is_loopback():
                        self.request._send_json(
                            {"error": "请从本机管理登录设置"}, HTTPStatus.UNAUTHORIZED
                        )
                        return
                result = self.request.auth.configure(payload)
                self._send_auth_json(
                    result, origin=origin, clear_session=not result["settings"]["enabled"]
                )
                return
            if path == "/api/auth/logout":
                session = self._require_session(is_write=True)
                if session is None:
                    return
                self.request.auth.logout(session[0])
                self._send_auth_json({"authenticated": False}, origin=origin, clear_session=True)
                return
            if path == "/api/auth/api-key/rotate":
                if self._require_session(is_write=True) is None:
                    return
                self._send_auth_json({"api_key": self.request.auth.rotate_api_key()})
                return
            if path == "/api/auth/passkeys/register/options":
                session = self._require_session(is_write=True)
                if session is None:
                    return
                options = self.request.auth.passkey_registration_options(session[0], origin)
                self.request._send_json({"options": options})
                return
            if path == "/api/auth/passkeys/register/verify":
                session = self._require_session(is_write=True)
                if session is None:
                    return
                result = self.request.auth.finish_passkey_registration(
                    session[0], payload.get("credential", {}), str(payload.get("name", ""))
                )
                self.request._send_json(result)
                return
            if path == "/api/auth/passkeys/remove":
                if self._require_session(is_write=True) is None:
                    return
                result = self.request.auth.remove_passkey(str(payload.get("id", "")))
                self.request._send_json(result)
                return
            raise WebAppError("接口不存在", 404)
        except Exception as exc:
            self.request._send_exception(exc)
