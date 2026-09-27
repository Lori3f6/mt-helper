"""Optional password, API-key, and WebAuthn authentication for the web UI."""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from .errors import WebAppError

PASSWORD_ITERATIONS = 600_000
LOGIN_LOCK_SECONDS = 30
CHALLENGE_TTL_SECONDS = 300
MAX_SESSIONS = 512
MAX_LOGIN_TRACKERS = 4096
SESSION_COOKIE = "mt_helper_session"
PREAUTH_COOKIE = "mt_helper_preauth"


def _b64url_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _password_hash(password: str, salt: bytes) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS).hex()


def _api_key_hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _is_secure_context_origin(origin: str) -> bool:
    try:
        parsed = urlsplit(origin)
        if parsed.scheme == "https" and parsed.hostname:
            return True
        if parsed.scheme == "http" and parsed.hostname:
            host = parsed.hostname.rstrip(".").casefold()
            if host == "localhost":
                return True
            return ipaddress.ip_address(host).is_loopback
    except (ValueError, TypeError):
        pass
    return False


def _host_header_matches_origin(host_header: str, origin: str) -> bool:
    """Require an Origin to identify the same host and port as the request."""
    try:
        parsed = urlsplit(origin)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            return False
        request_host = urlsplit("//" + host_header)
        if not request_host.hostname:
            return False
        origin_port = parsed.port or (443 if parsed.scheme == "https" else 80)
        request_port = request_host.port or (443 if parsed.scheme == "https" else 80)
        return (
            parsed.hostname.casefold() == request_host.hostname.casefold()
            and origin_port == request_port
        )
    except (TypeError, ValueError):
        return False


class AuthConfigurationError(WebAppError):
    """Authentication settings failed validation."""


class WebAuthnUnavailable(WebAppError):
    """The optional py_webauthn dependency is not installed."""

    def __init__(self) -> None:
        super().__init__(
            "通行密钥功能需要安装 requirements-web.txt 中的 WebAuthn 依赖",
            503,
        )


class AuthenticationFailed(WebAppError):
    """A generic authentication failure that does not expose credential details."""

    def __init__(self) -> None:
        super().__init__("用户名、密码或通行密钥无效", 401)


@dataclass
class _Session:
    api_key_hash: str
    api_key: str
    csrf_token: str
    created_at: float
    last_activity: float


class AuthManager:
    """Persist authentication material and keep sessions/challenges in memory.

    Passwords are stored as PBKDF2-HMAC-SHA256 verifiers in a mode-0600 file.
    Service API keys are high-entropy bearer tokens; only their SHA-256 digest is
    persisted. Each browser session also receives a short-lived in-memory key so
    the UI can authenticate requests without retaining the service key.
    """

    def __init__(
        self,
        path: Path | str,
        record_message: Callable[..., Any] | None = None,
    ) -> None:
        self.path = Path(path).expanduser()
        self._record_message = record_message or (lambda **_values: None)
        self._lock = threading.RLock()
        self._config = self._load()
        self._sessions: dict[str, _Session] = {}
        self._challenges: dict[tuple[str, str], dict[str, Any]] = {}
        self._attempts: dict[tuple[str, str], tuple[int, float, float]] = {}
        self._account_attempts: dict[str, tuple[int, float, float]] = {}
        self._account_locks: dict[str, threading.Lock] = {}
        dummy_salt = b"mt-helper-auth-dummy-salt"
        self._dummy_password_hash = _password_hash("not-a-real-password", dummy_salt)
        self._dummy_salt = dummy_salt

    @staticmethod
    def _empty_config() -> dict[str, Any]:
        return {
            "enabled": False,
            "username": "",
            "password_salt": "",
            "password_hash": "",
            "max_retries": 5,
            "login_timeout_seconds": 0,
            "api_key_hash": "",
            "user_handle": _b64url_encode(secrets.token_bytes(32)),
            "passkeys": [],
        }

    def _load(self) -> dict[str, Any]:
        config = self._empty_config()
        if self.path.exists():
            try:
                parsed = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    for key in config:
                        if key in parsed:
                            config[key] = parsed[key]
            except (OSError, json.JSONDecodeError) as exc:
                # Never turn an unreadable auth file into an unauthenticated server.
                raise AuthConfigurationError(
                    "无法读取网页登录验证配置；请修复或备份 data/web_auth.json 后重启"
                ) from exc
        # Authentication is opt-in: only a literal JSON true from a saved
        # configuration may enable the login gate. Invalid/missing values stay off.
        config["enabled"] = (
            config.get("enabled") is True
            and bool(str(config.get("username", "")).strip())
            and bool(config.get("password_salt"))
            and bool(config.get("password_hash"))
        )
        if not isinstance(config.get("passkeys"), list):
            config["passkeys"] = []
        return config

    def _persist(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = self.path.with_name(f".{self.path.name}.tmp")
        try:
            temporary_path.write_text(
                json.dumps(self._config, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            temporary_path.chmod(0o600)
            os.replace(temporary_path, self.path)
            self.path.chmod(0o600)
        finally:
            if temporary_path.exists():
                temporary_path.unlink()

    @property
    def enabled(self) -> bool:
        with self._lock:
            return bool(self._config.get("enabled"))

    @property
    def configured(self) -> bool:
        with self._lock:
            return bool(
                self._config.get("username")
                and self._config.get("password_salt")
                and self._config.get("password_hash")
            )

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "enabled": bool(self._config.get("enabled")),
                "configured": self.configured,
                "has_passkeys": bool(self._config.get("passkeys")),
                "webauthn_available": self._webauthn_available(),
            }

    def public_settings(self, authenticated: bool = False) -> dict[str, Any]:
        with self._lock:
            result: dict[str, Any] = {
                "enabled": bool(self._config.get("enabled")),
                "configured": self.configured,
                "max_retries": int(self._config.get("max_retries", 5)),
                "login_timeout_seconds": int(self._config.get("login_timeout_seconds", 0)),
                "api_key_configured": bool(self._config.get("api_key_hash")),
                "passkeys": [],
            }
            if authenticated:
                result["username"] = str(self._config.get("username", ""))
                result["passkeys"] = [
                    {"id": str(item.get("id", "")), "name": str(item.get("name", "通行密钥"))}
                    for item in self._config.get("passkeys", [])
                    if isinstance(item, dict)
                ]
            return result

    def configure(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Update login settings, returning a service API key only when generated."""
        if not isinstance(payload, dict):
            raise AuthConfigurationError("登录设置必须是 JSON 对象")
        with self._lock:
            was_enabled = bool(self._config.get("enabled"))
            was_configured = self.configured
            enabled = payload.get("enabled", self._config.get("enabled", False)) is True
            username = str(payload.get("username", self._config.get("username", ""))).strip()
            password = str(payload.get("password", ""))
            if len(username) > 64 or any(ord(char) < 32 for char in username):
                raise AuthConfigurationError("用户名长度不能超过 64 个字符，也不能包含控制字符")
            if enabled and not username:
                raise AuthConfigurationError("启用登录验证前必须填写用户名")
            if len(password.encode("utf-8")) > 1024:
                raise AuthConfigurationError("密码不能超过 1024 字节")
            if password and len(password) < 12:
                raise AuthConfigurationError("密码至少需要 12 个字符")
            if enabled and not was_configured and not password:
                raise AuthConfigurationError("首次启用时必须设置至少 12 个字符的密码")

            try:
                max_retries = int(payload.get("max_retries", self._config.get("max_retries", 5)))
                timeout = int(
                    payload.get(
                        "login_timeout_seconds", self._config.get("login_timeout_seconds", 0)
                    )
                )
            except (TypeError, ValueError) as exc:
                raise AuthConfigurationError("最大重试次数和登录超时必须是整数") from exc
            if not 1 <= max_retries <= 100:
                raise AuthConfigurationError("最大重试次数必须在 1 到 100 之间")
            if not 0 <= timeout <= 2_592_000:
                raise AuthConfigurationError("登录超时必须在 0 到 2592000 秒之间")

            self._config["username"] = username
            self._config["enabled"] = enabled
            self._config["max_retries"] = max_retries
            self._config["login_timeout_seconds"] = timeout
            if password:
                salt = secrets.token_bytes(16)
                self._config["password_salt"] = _b64url_encode(salt)
                self._config["password_hash"] = _password_hash(password, salt)
            generated_key: str | None = None
            if enabled and (not was_enabled or not self._config.get("api_key_hash")):
                generated_key = self._new_service_api_key()
            elif not enabled:
                self._config["api_key_hash"] = ""
                self._sessions.clear()
            self._persist()
            result = {
                "settings": self.public_settings(authenticated=True),
                "api_key": generated_key,
            }
        self._log_auth(
            "auth_settings_changed",
            "登录设置已更新",
            "网页登录验证已启用" if enabled else "网页登录验证已关闭",
        )
        return result

    def rotate_api_key(self) -> str:
        with self._lock:
            if not self._config.get("enabled"):
                raise WebAppError("请先启用登录验证", 400)
            key = self._new_service_api_key()
            self._persist()
        self._log_auth("auth_api_key_rotated", "服务 API key 已轮换", "已生成新的服务 API key")
        return key

    def _new_service_api_key(self) -> str:
        key = "mth_" + secrets.token_urlsafe(36)
        self._config["api_key_hash"] = _api_key_hash(key)
        return key

    def _make_session_locked(self) -> tuple[str, dict[str, Any]]:
        now = time.time()
        session_id = secrets.token_urlsafe(32)
        api_key = secrets.token_urlsafe(32)
        csrf_token = secrets.token_urlsafe(32)
        self._sessions[session_id] = _Session(
            api_key_hash=_api_key_hash(api_key),
            api_key=api_key,
            csrf_token=csrf_token,
            created_at=now,
            last_activity=now,
        )
        while len(self._sessions) > MAX_SESSIONS:
            oldest = min(self._sessions, key=lambda key: self._sessions[key].last_activity)
            self._sessions.pop(oldest, None)
        return session_id, {"api_key": api_key, "csrf_token": csrf_token}

    def login_password(
        self, username: str, password: str, source: str
    ) -> tuple[str, dict[str, Any]]:
        username = str(username or "").strip()
        password = str(password or "")
        if len(username) > 64 or len(password.encode("utf-8")) > 1024:
            self._log_auth("auth_login_failed", "登录失败", "用户名或密码无效", severity="error")
            raise AuthenticationFailed()
        account_key = username.casefold()
        lock = self._get_account_lock(account_key)
        with lock:
            now = time.time()
            with self._lock:
                source_key = (account_key, str(source)[:64])
                account_state = self._account_attempts.get(account_key, (0, 0.0, now))
                source_state = self._attempts.get(source_key, (0, 0.0, now))
                retry_after = max(account_state[1], source_state[1]) - now
                if retry_after > 0:
                    raise LoginThrottled(max(1, int(retry_after + 0.999)))
                matches_user = hmac.compare_digest(
                    username.encode("utf-8"), str(self._config.get("username", "")).encode("utf-8")
                )
                if matches_user and self._config.get("password_salt"):
                    salt = _b64url_decode(str(self._config["password_salt"]))
                    expected_hash = str(self._config.get("password_hash", ""))
                else:
                    salt = self._dummy_salt
                    expected_hash = self._dummy_password_hash
                expected_enabled = bool(self._config.get("enabled"))

            computed = _password_hash(password, salt)
            valid_password = hmac.compare_digest(computed, expected_hash)
            if expected_enabled and matches_user and valid_password:
                with self._lock:
                    self._attempts.pop(source_key, None)
                    self._account_attempts.pop(account_key, None)
                    session_id, tokens = self._make_session_locked()
                self._log_auth("auth_login_success", "登录成功", "密码登录成功")
                return session_id, tokens

            with self._lock:
                attempts, _blocked_until, _old_at = self._attempts.get(source_key, (0, 0.0, now))
                account_attempts, _account_block, _account_at = self._account_attempts.get(
                    account_key, (0, 0.0, now)
                )
                attempts += 1
                account_attempts += 1
                blocked_until = 0.0
                if max(attempts, account_attempts) >= int(self._config.get("max_retries", 5)):
                    blocked_until = now + LOGIN_LOCK_SECONDS
                self._attempts[source_key] = (attempts, blocked_until, now)
                self._account_attempts[account_key] = (account_attempts, blocked_until, now)
                self._prune_attempts_locked(now)
            self._log_auth(
                "auth_login_failed", "登录失败", "用户名或密码验证失败", severity="error"
            )
            raise AuthenticationFailed()

    def _get_account_lock(self, account_key: str) -> threading.Lock:
        with self._lock:
            lock = self._account_locks.get(account_key)
            if lock is None:
                lock = threading.Lock()
                self._account_locks[account_key] = lock
            return lock

    def _prune_attempts_locked(self, now: float) -> None:
        for trackers in (self._attempts, self._account_attempts):
            stale_keys = [
                key
                for key, (_count, blocked, touched) in trackers.items()
                if now - touched > 3600 and blocked <= now
            ]
            for key in stale_keys:
                trackers.pop(key, None)
            if len(trackers) > MAX_LOGIN_TRACKERS:
                oldest = sorted(trackers, key=lambda key: trackers[key][2])
                for key in oldest[: len(trackers) - MAX_LOGIN_TRACKERS]:
                    trackers.pop(key, None)

    def authenticate_request(
        self,
        *,
        session_id: str,
        api_key: str,
        csrf_token: str,
        is_write: bool,
        origin_is_same_host: bool,
    ) -> str | None:
        """Return the auth mechanism (`session` or `api_key`) on success."""
        with self._lock:
            if not self._config.get("enabled"):
                return "disabled"
            now = time.time()
            session = self._sessions.get(str(session_id or ""))
            if session is not None:
                timeout = int(self._config.get("login_timeout_seconds", 0))
                if timeout and now - session.last_activity > timeout:
                    self._sessions.pop(session_id, None)
                    session = None
                elif hmac.compare_digest(session.api_key_hash, _api_key_hash(str(api_key or ""))):
                    if is_write and (
                        not origin_is_same_host
                        or not hmac.compare_digest(session.csrf_token, str(csrf_token or ""))
                    ):
                        return None
                    session.last_activity = now
                    return "session"
            stored_hash = str(self._config.get("api_key_hash", ""))
            candidate = str(api_key or "")
            if stored_hash and candidate:
                candidate_hash = _api_key_hash(candidate)
                if hmac.compare_digest(stored_hash, candidate_hash):
                    return "api_key"
            return None

    def validate_event_stream(self, session_id: str, api_key: str) -> bool:
        """Revalidate an open SSE connection without extending an idle session."""
        with self._lock:
            if not self._config.get("enabled"):
                return True
            now = time.time()
            session = self._sessions.get(str(session_id or ""))
            if session is not None:
                timeout = int(self._config.get("login_timeout_seconds", 0))
                if timeout and now - session.last_activity > timeout:
                    self._sessions.pop(str(session_id), None)
                    session = None
                elif hmac.compare_digest(session.api_key_hash, _api_key_hash(str(api_key or ""))):
                    return True
            stored_hash = str(self._config.get("api_key_hash", ""))
            candidate = str(api_key or "")
            return bool(
                stored_hash
                and candidate
                and hmac.compare_digest(stored_hash, _api_key_hash(candidate))
            )

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            if not self._config.get("enabled"):
                return None
            session = self._sessions.get(str(session_id or ""))
            if session is None:
                return None
            timeout = int(self._config.get("login_timeout_seconds", 0))
            now = time.time()
            if timeout and now - session.last_activity > timeout:
                self._sessions.pop(session_id, None)
                return None
            session.last_activity = now
            return {"api_key": session.api_key, "csrf_token": session.csrf_token}

    def logout(self, session_id: str) -> None:
        with self._lock:
            self._sessions.pop(str(session_id or ""), None)
        self._log_auth("auth_logout", "已退出登录", "浏览器会话已退出")

    def _new_challenge(
        self, kind: str, token: str, *, challenge: bytes, origin: str, rp_id: str
    ) -> None:
        with self._lock:
            now = time.time()
            self._prune_challenges_locked(now)
            self._challenges[(kind, token)] = {
                "challenge": challenge,
                "origin": origin,
                "rp_id": rp_id,
                "expires_at": now + CHALLENGE_TTL_SECONDS,
            }

    def _take_challenge(self, kind: str, token: str) -> dict[str, Any]:
        with self._lock:
            value = self._challenges.pop((kind, token), None)
        if not value or float(value["expires_at"]) < time.time():
            raise AuthenticationFailed()
        return value

    def _prune_challenges_locked(self, now: float) -> None:
        stale = [key for key, value in self._challenges.items() if value["expires_at"] < now]
        for key in stale:
            self._challenges.pop(key, None)
        if len(self._challenges) > 2048:
            oldest = sorted(self._challenges, key=lambda key: self._challenges[key]["expires_at"])
            for key in oldest[: len(self._challenges) - 2048]:
                self._challenges.pop(key, None)

    @staticmethod
    def _webauthn_available() -> bool:
        try:
            import webauthn  # noqa: F401

            return True
        except ImportError:
            return False

    @staticmethod
    def _webauthn_functions() -> tuple[Any, Any, Any, Any, Any, Any, Any, Any]:
        try:
            from webauthn import (
                generate_authentication_options,
                generate_registration_options,
                options_to_json,
                verify_authentication_response,
                verify_registration_response,
            )
            from webauthn.helpers.structs import (
                AuthenticatorSelectionCriteria,
                PublicKeyCredentialDescriptor,
                UserVerificationRequirement,
            )
        except ImportError as exc:
            raise WebAuthnUnavailable() from exc
        return (
            generate_authentication_options,
            generate_registration_options,
            options_to_json,
            verify_authentication_response,
            verify_registration_response,
            AuthenticatorSelectionCriteria,
            PublicKeyCredentialDescriptor,
            UserVerificationRequirement,
        )

    def passkey_registration_options(self, session_id: str, origin: str) -> dict[str, Any]:
        if not _is_secure_context_origin(origin):
            raise WebAppError("通行密钥仅能在 HTTPS 或 localhost 安全上下文中使用", 400)
        (
            _generate_authentication_options,
            generate_registration_options,
            options_to_json,
            _verify_authentication_response,
            _verify_registration_response,
            AuthenticatorSelectionCriteria,
            PublicKeyCredentialDescriptor,
            UserVerificationRequirement,
        ) = self._webauthn_functions()
        parsed = urlsplit(origin)
        rp_id = str(parsed.hostname).rstrip(".").casefold()
        with self._lock:
            username = str(self._config.get("username", ""))
            user_handle = _b64url_decode(str(self._config["user_handle"]))
            existing = list(self._config.get("passkeys", []))
        options = generate_registration_options(
            rp_id=rp_id,
            rp_name="M-Team Helper",
            user_id=user_handle,
            user_name=username,
            user_display_name=username,
            authenticator_selection=AuthenticatorSelectionCriteria(
                user_verification=UserVerificationRequirement.REQUIRED
            ),
            exclude_credentials=[
                PublicKeyCredentialDescriptor(id=_b64url_decode(str(item["id"])))
                for item in existing
                if isinstance(item, dict) and item.get("id")
            ],
        )
        data = json.loads(options_to_json(options))
        token = str(session_id)
        self._new_challenge(
            "registration", token, challenge=bytes(options.challenge), origin=origin, rp_id=rp_id
        )
        return data

    def finish_passkey_registration(
        self, session_id: str, credential: dict[str, Any], name: str
    ) -> dict[str, Any]:
        challenge = self._take_challenge("registration", str(session_id))
        try:
            (
                _generate_authentication_options,
                _generate_registration_options,
                _options_to_json,
                _verify_authentication_response,
                verify_registration_response,
                *_,
            ) = self._webauthn_functions()
            verified = verify_registration_response(
                credential=credential,
                expected_challenge=challenge["challenge"],
                expected_origin=challenge["origin"],
                expected_rp_id=challenge["rp_id"],
                require_user_verification=True,
            )
            credential_id = _b64url_encode(bytes(verified.credential_id))
            credential_key = _b64url_encode(bytes(verified.credential_public_key))
        except WebAppError:
            raise
        except Exception as exc:
            self._log_auth(
                "auth_passkey_registration_failed",
                "通行密钥注册失败",
                "WebAuthn 注册响应未通过验证",
                severity="error",
                error_type=type(exc).__name__,
            )
            raise AuthenticationFailed() from exc
        with self._lock:
            credentials = [
                item
                for item in self._config.get("passkeys", [])
                if isinstance(item, dict) and item.get("id") != credential_id
            ]
            response = credential.get("response", {}) if isinstance(credential, dict) else {}
            transports = response.get("transports", []) if isinstance(response, dict) else []
            credentials.append(
                {
                    "id": credential_id,
                    "public_key": credential_key,
                    "sign_count": int(verified.sign_count),
                    "transports": [str(item) for item in transports if isinstance(item, str)],
                    "name": str(name or "通行密钥").strip()[:64] or "通行密钥",
                }
            )
            self._config["passkeys"] = credentials
            self._persist()
        self._log_auth("auth_passkey_registered", "已添加通行密钥", "已注册新的通行密钥")
        return self.public_settings(authenticated=True)

    def passkey_login_options(
        self, username: str, origin: str, source: str = ""
    ) -> tuple[str, dict[str, Any]]:
        if not _is_secure_context_origin(origin):
            raise WebAppError("通行密钥仅能在 HTTPS 或 localhost 安全上下文中使用", 400)
        (
            generate_authentication_options,
            _generate_registration_options,
            options_to_json,
            _verify_authentication_response,
            _verify_registration_response,
            _AuthenticatorSelectionCriteria,
            PublicKeyCredentialDescriptor,
            UserVerificationRequirement,
        ) = self._webauthn_functions()
        with self._lock:
            expected_user = str(self._config.get("username", ""))
            passkeys = list(self._config.get("passkeys", []))
            enabled = bool(self._config.get("enabled"))
            account_key = expected_user.casefold()
            source_key = (account_key, str(source)[:64])
            now = time.time()
            retry_after = (
                max(
                    self._account_attempts.get(account_key, (0, 0.0, now))[1],
                    self._attempts.get(source_key, (0, 0.0, now))[1],
                )
                - now
            )
        if retry_after > 0:
            raise LoginThrottled(max(1, int(retry_after + 0.999)))
        if (
            not enabled
            or not hmac.compare_digest(
                str(username or "").strip().encode("utf-8"), expected_user.encode("utf-8")
            )
            or not passkeys
        ):
            self._record_failed_login(expected_user.casefold(), source)
            self._log_auth(
                "auth_passkey_login_failed",
                "通行密钥登录失败",
                "没有与此账号匹配的通行密钥",
                severity="error",
            )
            raise AuthenticationFailed()
        rp_id = str(urlsplit(origin).hostname).rstrip(".").casefold()
        options = generate_authentication_options(
            rp_id=rp_id,
            allow_credentials=[
                PublicKeyCredentialDescriptor(id=_b64url_decode(str(item["id"])))
                for item in passkeys
            ],
            user_verification=UserVerificationRequirement.REQUIRED,
        )
        preauth_id = secrets.token_urlsafe(32)
        self._new_challenge(
            "login", preauth_id, challenge=bytes(options.challenge), origin=origin, rp_id=rp_id
        )
        with self._lock:
            self._challenges[("login", preauth_id)]["username"] = expected_user
            self._challenges[("login", preauth_id)]["source"] = str(source)[:64]
        return preauth_id, json.loads(options_to_json(options))

    def finish_passkey_login(
        self, preauth_id: str, credential: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        challenge = self._take_challenge("login", str(preauth_id))
        account_key = str(challenge.get("username", "")).casefold()
        source = str(challenge.get("source", ""))
        with self._lock:
            now = time.time()
            source_key = (account_key, source)
            retry_after = (
                max(
                    self._account_attempts.get(account_key, (0, 0.0, now))[1],
                    self._attempts.get(source_key, (0, 0.0, now))[1],
                )
                - now
            )
        if retry_after > 0:
            raise LoginThrottled(max(1, int(retry_after + 0.999)))
        credential_id = str(credential.get("id", "")) if isinstance(credential, dict) else ""
        with self._lock:
            stored = next(
                (
                    dict(item)
                    for item in self._config.get("passkeys", [])
                    if isinstance(item, dict)
                    and hmac.compare_digest(str(item.get("id", "")), credential_id)
                ),
                None,
            )
        if stored is None:
            self._record_failed_login(account_key, source)
            self._log_auth(
                "auth_passkey_login_failed",
                "通行密钥登录失败",
                "WebAuthn 凭据未通过验证",
                severity="error",
            )
            raise AuthenticationFailed()
        try:
            (
                _generate_authentication_options,
                _generate_registration_options,
                _options_to_json,
                verify_authentication_response,
                _verify_registration_response,
                *_,
            ) = self._webauthn_functions()
            verified = verify_authentication_response(
                credential=credential,
                expected_challenge=challenge["challenge"],
                expected_origin=challenge["origin"],
                expected_rp_id=challenge["rp_id"],
                credential_public_key=_b64url_decode(str(stored["public_key"])),
                credential_current_sign_count=int(stored.get("sign_count", 0)),
                require_user_verification=True,
            )
        except WebAuthnUnavailable:
            raise
        except Exception as exc:
            self._record_failed_login(account_key, source)
            self._log_auth(
                "auth_passkey_login_failed",
                "通行密钥登录失败",
                "WebAuthn 登录响应未通过验证",
                severity="error",
                error_type=type(exc).__name__,
            )
            raise AuthenticationFailed() from exc
        with self._lock:
            self._attempts.pop((account_key, source), None)
            self._account_attempts.pop(account_key, None)
            for item in self._config.get("passkeys", []):
                if isinstance(item, dict) and item.get("id") == credential_id:
                    item["sign_count"] = int(verified.new_sign_count)
                    break
            self._persist()
            session_id, tokens = self._make_session_locked()
        self._log_auth("auth_passkey_login_success", "登录成功", "通行密钥登录成功")
        return session_id, tokens

    def _record_failed_login(self, account_key: str, source: str) -> int:
        now = time.time()
        source_key = (account_key, str(source)[:64])
        with self._lock:
            attempts, _blocked_until, _old_at = self._attempts.get(source_key, (0, 0.0, now))
            account_attempts, _account_block, _account_at = self._account_attempts.get(
                account_key, (0, 0.0, now)
            )
            attempts += 1
            account_attempts += 1
            blocked_until = 0.0
            if max(attempts, account_attempts) >= int(self._config.get("max_retries", 5)):
                blocked_until = now + LOGIN_LOCK_SECONDS
            self._attempts[source_key] = (attempts, blocked_until, now)
            self._account_attempts[account_key] = (account_attempts, blocked_until, now)
            self._prune_attempts_locked(now)
        return max(attempts, account_attempts)

    def remove_passkey(self, credential_id: str) -> dict[str, Any]:
        with self._lock:
            credentials = [
                item
                for item in self._config.get("passkeys", [])
                if isinstance(item, dict) and item.get("id") != credential_id
            ]
            if len(credentials) == len(self._config.get("passkeys", [])):
                raise WebAppError("通行密钥不存在", 404)
            self._config["passkeys"] = credentials
            self._persist()
        self._log_auth("auth_passkey_removed", "已删除通行密钥", "已删除一个通行密钥")
        return self.public_settings(authenticated=True)

    def _log_auth(
        self,
        event_type: str,
        title: str,
        message: str,
        *,
        severity: str = "info",
        error_type: str = "",
    ) -> None:
        try:
            self._record_message(
                source="网页登录验证",
                event_type=event_type,
                severity=severity,
                title=title,
                message=message,
                error_type=error_type,
                # Never attach usernames, passwords, API keys, cookies, or browser payloads.
                payload={"authentication": True},
            )
        except Exception:
            pass


class LoginThrottled(WebAppError):
    def __init__(self, retry_after: int) -> None:
        super().__init__("登录尝试过多，请稍后再试", 429)
        self.retry_after = max(1, int(retry_after))
