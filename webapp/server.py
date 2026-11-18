"""Standalone local HTTP server for the M-Team/qBittorrent web UI."""

from __future__ import annotations

import argparse
import errno
import ipaddress
import json
import logging
import mimetypes
import os
import signal
import socket
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from .auth import AuthManager
from .backend import WebAppError, WebBackend
from .diagnostics import exception_diagnostics, redact_diagnostics
from .http_auth import AuthEndpoints
from .http_events import stream_status_events
from .process_lock import ProcessLease
from .settings import SettingsStore
from .settings_schema import resolve_database_path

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
            if route == "/api/sites":
                self._send_json(self.backend.sites())
                return
            if route.startswith("/api/sites/") and route.endswith("/account"):
                site_id = route[len("/api/sites/"):-len("/account")].strip("/")
                force = parse_qs(parsed.query).get("refresh", ["0"])[0] == "1"
                self._send_json(self.backend.site_account_info(site_id, force_refresh=force))
                return
            if route.startswith("/api/sites/") and route.endswith("/examinations"):
                site_id = route[len("/api/sites/"):-len("/examinations")].strip("/")
                self._send_json(self.backend.site_examinations(site_id))
                return
            if route.startswith("/api/sites/") and route.endswith("/secrets"):
                site_id = route[len("/api/sites/"):-len("/secrets")].strip("/")
                name = parse_qs(parsed.query).get("name", [""])[0]
                self._send_json(self.backend.site_secret(site_id, name))
                return
            if route == "/api/downloads/pending":
                self._send_json(self.backend.pending_downloads())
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
            if parsed.path == "/api/downloads/resolve":
                self._send_json(self.backend.resolve_download(payload))
                return
            if parsed.path == "/api/settings":
                self._send_json(self.backend.save_settings(payload))
                return
            if parsed.path == "/api/sites":
                self._send_json(self.backend.create_site(payload), status=201)
                return
            if parsed.path.startswith("/api/sites/") and "/test/" in parsed.path:
                suffix = parsed.path.removeprefix("/api/sites/")
                site_id, service = suffix.split("/test/", 1)
                self._send_json(self.backend.test_service(service, payload, site_id=site_id))
                return
            if parsed.path.startswith("/api/sites/"):
                site_id = parsed.path.removeprefix("/api/sites/").strip("/")
                self._send_json(self.backend.update_site(site_id, payload))
                return
            if parsed.path == "/api/brush/start":
                self._send_json(self.backend.start_brush(
                    str(payload["site_id"]) if "site_id" in payload else None
                ))
                return
            if parsed.path == "/api/brush/stop":
                self._send_json(self.backend.stop_brush(
                    str(payload["site_id"]) if "site_id" in payload else None
                ))
                return
            if parsed.path == "/api/brush/run":
                self._send_json(self.backend.trigger_brush())
                return
            if parsed.path == "/api/brush/migrate-category":
                self._send_json(
                    self.backend.migrate_brush_category(str(payload.get("category", "")))
                )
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
                self._send_json(
                    self.backend.add_manual_magic(
                        str(payload.get("id", "")),
                        str(payload.get("confirmation_token", "")),
                        str(payload.get("mode", "keep")),
                    )
                )
                return
            if parsed.path.startswith("/api/test/"):
                service = parsed.path.removeprefix("/api/test/")
                self._send_json(self.backend.test_service(service, payload))
                return
            if parsed.path == "/api/tasks/add":
                self._send_json(
                    self.backend.add_torrent(
                        str(payload.get("id", "")),
                        payload.get("category"),
                    )
                )
                return
            if parsed.path == "/api/tasks/protection":
                self._send_json(self.backend.protect_brush_tasks(payload.get("hashes"), payload.get("protected")))
                return
            if parsed.path == "/api/tasks/brush/delete/preview":
                self._send_json(self.backend.preview_delete_brush_tasks(
                    payload.get("site_id"), payload.get("keep_protected", True), payload.get("delete_files", True)))
                return
            if parsed.path == "/api/tasks/brush/delete":
                self._send_json(self.backend.delete_all_brush_tasks(
                    payload.get("confirmation_token"), payload.get("confirmation")))
                return
            if parsed.path == "/api/tasks/reannounce":
                hashes = payload.get("hashes")
                self._send_json(self.backend.reannounce_tasks(hashes))
                return
            if parsed.path == "/api/tasks/reannounce-info":
                hashes = payload.get("hashes")
                self._send_json(self.backend.reannounce_info(hashes))
                return
            if parsed.path == "/api/tasks/peer-stats":
                hashes = payload.get("hashes")
                self._send_json({"peer_stats": self.backend.task_peer_stats(hashes)})
                return
            if parsed.path.startswith("/api/tasks/") and parsed.path.endswith("/category"):
                hash_value = unquote(parsed.path[len("/api/tasks/") : -len("/category")]).strip("/")
                self._send_json(
                    self.backend.set_category(hash_value, str(payload.get("category", "")))
                )
                return
            raise WebAppError(f"接口不存在：{parsed.path}", 404)
        except Exception as exc:
            self._send_exception(exc)

    def do_DELETE(self) -> None:  # noqa: N802 - required by BaseHTTPRequestHandler
        parsed = urlsplit(self.path)
        try:
            if parsed.path.startswith("/api/") and not self._authorize_api_request(is_write=True):
                return
            if parsed.path.startswith("/api/sites/"):
                site_id = unquote(parsed.path.removeprefix("/api/sites/")).strip("/")
                self._send_json(self.backend.delete_site(site_id))
                return
            if not parsed.path.startswith("/api/tasks/"):
                raise WebAppError(f"接口不存在：{parsed.path}", 404)
            hash_value = unquote(parsed.path[len("/api/tasks/") :]).strip("/")
            payload = self._read_json(allow_empty=True)
            self._send_json(
                self.backend.delete_task(hash_value, bool(payload.get("delete_files", False)))
            )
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
        if content_length < 0:
            raise WebAppError("请求体长度无效")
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

    def _authorize_api_request(self, *, is_write: bool = False, event_stream: bool = False) -> bool:
        return AuthEndpoints(self)._authorize_api_request(
            is_write=is_write, event_stream=event_stream
        )

    def _handle_auth_get(self, path: str) -> None:
        AuthEndpoints(self)._handle_auth_get(path)

    def _handle_auth_post(self, path: str) -> None:
        AuthEndpoints(self)._handle_auth_post(path)

    def _stream_status_events(self) -> None:
        stream_status_events(self)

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
                    payload={
                        "status": status,
                        "method": self.command,
                        "path": urlsplit(self.path).path,
                    },
                )
            except Exception as record_exc:
                self.log_error("message center write failed: %s", type(record_exc).__name__)
        self._send_json(
            {
                "error": message,
                "error_at": diagnostic["error_at"],
                "trace_id": diagnostic["trace_id"],
                "error_type": diagnostic["error_type"],
                "traceback": diagnostic["traceback"],
                "message_id": message_id,
            },
            status,
        )

    def log_message(self, format: str, *args: object) -> None:
        # Keep the default access log, but never log request bodies or secrets.
        super().log_message(format, *args)


class WebServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], backend: WebBackend) -> None:
        host, port = address
        if ":" in host:
            self.address_family = socket.AF_INET6
            address = (host, port, 0, 0)
        else:
            self.address_family = socket.AF_INET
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
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if not 1 <= args.port <= 65535:
        raise SystemExit("端口必须在 1-65535 范围内")
    settings = SettingsStore()
    database_path = resolve_database_path(settings.path)
    with ProcessLease(database_path):
        backend = WebBackend(settings)
        server = None
        previous_sigterm = None
        try:
            configured_host = str(settings.load().get("web_host", "0.0.0.0")).strip() or "0.0.0.0"
            host = args.host if args.host is not None else configured_host
            # Bind before starting workers: a failed bind must never launch automation.
            try:
                server = WebServer((host, args.port), backend)
            except OSError as exc:
                if args.host is not None or exc.errno != errno.EADDRNOTAVAIL:
                    raise
                fallback_host = "0.0.0.0"
                logging.warning(
                    "网页监听地址 %r 当前无法绑定（%s），已回退到默认地址 %s。",
                    host,
                    exc,
                    fallback_host,
                )
                try:
                    settings.update({"web_host": fallback_host})
                except OSError as save_error:
                    logging.warning("无法保存回退后的监听地址：%s", save_error)
                host = fallback_host
                server = WebServer((host, args.port), backend)
            if threading.current_thread() is threading.main_thread():
                previous_sigterm = signal.getsignal(signal.SIGTERM)
                signal.signal(
                    signal.SIGTERM,
                    lambda *_: threading.Thread(target=server.shutdown, daemon=True).start(),
                )
            backend.start()
            display_host = f"[{host}]" if ":" in host else host
            print(f"M-Team 网页管理服务已启动：http://{display_host}:{args.port}", flush=True)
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
