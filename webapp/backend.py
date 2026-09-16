"""Backend services for the standalone local web interface.

This module deliberately does not import the Telegram bot module.  It talks to
the same M-Team and qBittorrent APIs directly so the web service can run as an
independent local process.
"""

from __future__ import annotations

import json
import os
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from http.cookiejar import CookieJar
from pathlib import Path
from typing import Any
from uuid import uuid4

from .brush_score import score_for_task


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SETTINGS_PATH = PROJECT_ROOT / "tmp" / "web_settings.json"
DEFAULT_BRUSH_DATABASE_PATH = PROJECT_ROOT / "tmp" / "brush_state.sqlite3"

SECRET_KEYS = frozenset({
    "qbit_username",
    "qbit_password",
    "qbit_api_key",
    "mt_api_key",
})

BOOLEAN_SETTINGS = frozenset({
    "qbit_verify_cert",
    "use_ipv6_download",
    "brush_enabled",
    "brush_incomplete_timeout_same_as_free_time",
    "brush_delete_unfinished_not_free",
})

INTEGER_SETTINGS = {
    "brush_interval_seconds": (30, 86400),
    "brush_max_unfinished_downloads": (0, 1000000),
    "brush_seed_free_time_hours": (0, 720),
    "brush_seed_publish_before_hours": (1, 720),
    "brush_incomplete_timeout_hours": (0, 720),
    "brush_retention_min_seeding_hours": (0, 8760),
    "brush_retention_stall_dl_minutes": (0, 10080),
    "brush_retention_stall_dl_cooldown_hours": (0, 720),
    "brush_score_min_minutes": (0, 10080),
    "brush_max_score_deletes_per_cycle": (0, 1000),
    "brush_log_retention_days": (0, 3650),
}

FLOAT_SETTINGS = {
    "brush_min_torrent_size_gb": (0, 100000),
    "brush_max_torrent_size_gb": (0, 100000),
    "brush_downloaders_to_seeders_ratio": (0, 100000),
    "brush_disk_space_limit_gb": (0, 1000000),
    "brush_api_request_delay_min": (0, 3600),
    "brush_api_request_delay_max": (0, 3600),
    "brush_retention_downloaders_to_seeders_ratio": (0, 100000),
    "brush_retention_upload_mb_per_hour": (0, 100000),
    "brush_score_min": (0, 1000000),
    "brush_delivery_baseline_percent": (0, 10000),
}


def default_brush_torrent_dir() -> str:
    configured = os.environ.get("BRUSH_TORRENT_DIR")
    return str(Path(configured).expanduser()) if configured else str(Path.home() / "downloads" / "mteam-torrents")


def default_qbit_url() -> str:
    configured_url = os.environ.get("QBIT_URL")
    if configured_url:
        return configured_url.rstrip("/")
    host = os.environ.get("QBIT_HOST", "http://127.0.0.1")
    if "://" not in host:
        host = f"http://{host}"
    port = os.environ.get("QBIT_PORT", "8080")
    parsed = urllib.parse.urlsplit(host)
    if parsed.port is not None:
        return host.rstrip("/")
    return f"{host.rstrip('/')}:{port}"


DEFAULT_SETTINGS: dict[str, Any] = {
    "qbit_url": default_qbit_url(),
    "qbit_username": os.environ.get("QBIT_USERNAME", ""),
    "qbit_password": os.environ.get("QBIT_PASSWORD", ""),
    "qbit_api_key": os.environ.get("QBIT_API_KEY", ""),
    "qbit_default_category": os.environ.get("QBIT_DEFAULT_CATEGORY_FOR_MT", "M-Team-DL"),
    "qbit_default_tags": os.environ.get("QBIT_DEFAULT_TAGS_FOR_MT", ""),
    "qbit_verify_cert": os.environ.get("QBIT_VERIFY_CERT", "true").lower() != "false",
    "mt_host": os.environ.get("MT_HOST", "https://api.m-team.cc"),
    "mt_api_key": os.environ.get("MT_APIKEY", ""),
    "mt_rss_url_brush": os.environ.get("MT_RSS_URL_BRUSH", ""),
    "mt_rss_url_movie": os.environ.get("MT_RSS_URL_MOVIE", ""),
    "use_ipv6_download": os.environ.get("USE_IPV6_DOWNLOAD", "false").lower() == "true",
    "brush_enabled": os.environ.get("WEB_BRUSH_ENABLED", "false").lower() == "true",
    "brush_incomplete_timeout_same_as_free_time": os.environ.get(
        "WEB_BRUSH_INCOMPLETE_TIMEOUT_SAME_AS_FREE_TIME", "true"
    ).lower() == "true",
    "brush_delete_unfinished_not_free": os.environ.get(
        "WEB_BRUSH_DELETE_UNFINISHED_NOT_FREE", "true"
    ).lower() == "true",
    "brush_interval_seconds": int(os.environ.get("WEB_BRUSH_INTERVAL_SECONDS", "120")),
    "brush_category": os.environ.get("QBIT_CATEGORY", "刷流"),
    "brush_tags": os.environ.get("QBIT_TAGS", "刷流"),
    "brush_save_path": os.environ.get("QBIT_SAVE_PATH", "/downloads"),
    "brush_torrent_dir": default_brush_torrent_dir(),
    "brush_min_torrent_size_gb": float(os.environ.get("MIN_TORRENT_SIZE_GB", "0.1")),
    "brush_max_torrent_size_gb": float(os.environ.get("MAX_TORRENT_SIZE_GB", "150")),
    "brush_seed_free_time_hours": int(os.environ.get("SEED_FREE_TIME_HOURS", "8")),
    "brush_seed_publish_before_hours": int(os.environ.get("SEED_PUBLISH_BEFORE_HOURS", "24")),
    "brush_incomplete_timeout_hours": int(
        os.environ.get("WEB_BRUSH_INCOMPLETE_TIMEOUT_HOURS", "8")
    ),
    "brush_downloaders_to_seeders_ratio": float(os.environ.get("DOWNLOADERS_TO_SEEDERS_RATIO", "1.0")),
    "brush_disk_space_limit_gb": float(os.environ.get("DISK_SPACE_LIMIT_GB", "80")),
    "brush_max_unfinished_downloads": int(os.environ.get("MAX_UNFINISHED_DOWNLOADS", "500")),
    "brush_api_request_delay_min": float(os.environ.get("API_REQUEST_DELAY_MIN", "3")),
    "brush_api_request_delay_max": float(os.environ.get("API_REQUEST_DELAY_MAX", "5")),
    "brush_retention_downloaders_to_seeders_ratio": float(
        os.environ.get("WEB_BRUSH_RETENTION_LS_RATIO", "0")
    ),
    "brush_retention_upload_mb_per_hour": float(
        os.environ.get("WEB_BRUSH_RETENTION_UPLOAD_MB_PER_HOUR", "0")
    ),
    "brush_retention_min_seeding_hours": int(
        os.environ.get("WEB_BRUSH_RETENTION_MIN_SEEDING_HOURS", "0")
    ),
    "brush_retention_stall_dl_minutes": int(
        os.environ.get("WEB_BRUSH_RETENTION_STALL_DL_MINUTES", "0")
    ),
    "brush_retention_stall_dl_cooldown_hours": int(
        os.environ.get("WEB_BRUSH_STALL_DL_COOLDOWN_HOURS", "8")
    ),
    "brush_score_min": float(os.environ.get("WEB_BRUSH_SCORE_MIN", "0")),
    "brush_delivery_baseline_percent": float(
        os.environ.get("WEB_BRUSH_DELIVERY_BASELINE_PERCENT", "200")
    ),
    "brush_score_min_minutes": int(os.environ.get("WEB_BRUSH_SCORE_MIN_MINUTES", "30")),
    "brush_max_score_deletes_per_cycle": int(
        os.environ.get("WEB_BRUSH_MAX_SCORE_DELETES_PER_CYCLE", "5")
    ),
    "brush_log_retention_days": int(
        os.environ.get("WEB_BRUSH_LOG_RETENTION_DAYS", "30")
    ),
}

DEFAULT_MTEAM_WEB_ORIGIN = os.environ.get("MT_WEB_ORIGIN", "https://kp.m-team.cc").rstrip("/")


MTEAM_CATEGORY_DATA = {
    "100": "电影", "423": "PC游戏", "427": "电子書", "401": "电影/SD", "434": "Music(无损)",
    "403": "影剧/综艺/SD", "404": "纪录", "405": "动画", "407": "运动", "419": "电影/HD",
    "422": "软件", "402": "影剧/综艺/HD", "448": "TV遊戲", "105": "影剧/综艺", "442": "有聲書",
    "438": "影剧/综艺/BD", "444": "紀錄", "451": "教育影片", "406": "演唱", "420": "电影/DVDiSo",
    "435": "影剧/综艺/DVDiSo", "110": "Music", "409": "Misc(其他)", "421": "电影/Blu-Ray",
    "439": "电影/Remux", "447": "遊戲", "449": "動漫", "450": "其他", "115": "AV(有码)",
    "120": "AV(无码)", "445": "IV", "446": "H-ACG", "410": "AV(有码)/HD Censored",
    "429": "AV(无码)/HD Uncensored", "424": "AV(有码)/SD Censored", "430": "AV(无码)/SD Uncensored",
    "426": "AV(无码)/DVDiSo Uncensored", "437": "AV(有码)/DVDiSo Censored",
    "431": "AV(有码)/Blu-Ray Censored", "432": "AV(无码)/Blu-Ray Uncensored",
    "436": "AV(网站)/0Day", "425": "IV(写真影集)", "433": "IV(写真图集)", "411": "H-游戏",
    "412": "H-动漫", "413": "H-漫画", "440": "AV(Gay)/HD",
}


class WebAppError(Exception):
    """An expected error that can be returned to the browser."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


class ApiError(WebAppError):
    """An upstream HTTP/API failure."""

    def __init__(self, message: str, status: int = 502) -> None:
        super().__init__(message, status)


class SettingsStore:
    """Persist web settings locally while never returning secret values."""

    def __init__(self, path: Path | None = None) -> None:
        configured_path = os.environ.get("WEB_SETTINGS_PATH")
        self.path = Path(configured_path).expanduser() if configured_path else (path or DEFAULT_SETTINGS_PATH)
        self._lock = threading.RLock()

    def load(self) -> dict[str, Any]:
        with self._lock:
            values = dict(DEFAULT_SETTINGS)
            if self.path.exists():
                try:
                    loaded = json.loads(self.path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        values.update({key: value for key, value in loaded.items() if key in DEFAULT_SETTINGS})
                except (OSError, json.JSONDecodeError):
                    # Keep the service usable with defaults; the next save will
                    # replace an invalid settings file.
                    pass
            return values

    def public(self) -> dict[str, Any]:
        values = self.load()
        result = {key: value for key, value in values.items() if key not in SECRET_KEYS}
        result["secret_status"] = {
            key: bool(str(values.get(key, "")).strip()) for key in sorted(SECRET_KEYS)
        }
        return result

    def resolve_request(self, payload: dict[str, Any] | None) -> dict[str, Any]:
        """Merge a request's non-empty secret fields over the saved settings."""
        values = self.load()
        if not isinstance(payload, dict):
            return values
        for key in DEFAULT_SETTINGS:
            if key not in payload or key in SECRET_KEYS and not str(payload[key] or "").strip():
                continue
            values[key] = payload[key]
        return values

    def update(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise WebAppError("设置内容必须是 JSON 对象")
        values = self.load()
        clear_secrets = payload.get("clear_secrets", [])
        if not isinstance(clear_secrets, list):
            clear_secrets = []

        for key in DEFAULT_SETTINGS:
            if key not in payload:
                continue
            value = payload[key]
            if key in SECRET_KEYS:
                if str(value or "").strip():
                    values[key] = str(value).strip()
            elif key in BOOLEAN_SETTINGS:
                values[key] = bool(value)
            elif key in INTEGER_SETTINGS:
                try:
                    number = int(value)
                except (TypeError, ValueError) as exc:
                    raise WebAppError(f"{key} 必须是整数") from exc
                lower, upper = INTEGER_SETTINGS[key]
                if not lower <= number <= upper:
                    raise WebAppError(f"{key} 必须在 {lower} 到 {upper} 之间")
                values[key] = number
            elif key in FLOAT_SETTINGS:
                try:
                    number = float(value)
                except (TypeError, ValueError) as exc:
                    raise WebAppError(f"{key} 必须是数字") from exc
                lower, upper = FLOAT_SETTINGS[key]
                if not lower <= number <= upper:
                    raise WebAppError(f"{key} 必须在 {lower} 到 {upper} 之间")
                values[key] = number
            elif isinstance(value, str):
                values[key] = value.strip()
            else:
                values[key] = value

        for key in clear_secrets:
            if key in SECRET_KEYS:
                values[key] = ""

        self._save(values)
        return self.public()

    def _save(self, values: dict[str, Any]) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary_path = self.path.with_name(f".{self.path.name}.tmp")
            temporary_path.write_text(
                json.dumps(values, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            try:
                temporary_path.chmod(0o600)
                os.replace(temporary_path, self.path)
                self.path.chmod(0o600)
            finally:
                if temporary_path.exists():
                    temporary_path.unlink()


class UrlSession:
    """Small urllib client shared by qBittorrent and M-Team adapters."""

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


class QBitClient:
    """qBittorrent Web API adapter used by the web interface."""

    def __init__(self, settings: dict[str, Any]) -> None:
        base_url = str(settings.get("qbit_url", "")).strip().rstrip("/")
        if not base_url:
            raise WebAppError("请先设置 qBittorrent WebUI 地址")
        if not urllib.parse.urlparse(base_url).scheme:
            base_url = f"http://{base_url}"
        self.base_url = base_url
        self.username = str(settings.get("qbit_username", ""))
        self.password = str(settings.get("qbit_password", ""))
        self.api_key = str(settings.get("qbit_api_key", ""))
        self.session = UrlSession(bool(settings.get("qbit_verify_cert", True)), cookies=True)

    def _url(self, endpoint: str, query: dict[str, Any] | None = None) -> str:
        result = f"{self.base_url}/api/v2/{endpoint.lstrip('/')}"
        if query:
            result += "?" + urllib.parse.urlencode(query)
        return result

    def _headers(self) -> dict[str, str]:
        headers = {"Referer": f"{self.base_url}/"}
        if self.api_key:
            headers["X-API-Key"] = self.api_key
        return headers

    def _request(
        self,
        method: str,
        endpoint: str,
        *,
        query: dict[str, Any] | None = None,
        form: dict[str, Any] | None = None,
    ) -> str:
        _status, body = self.session.request(
            method,
            self._url(endpoint, query),
            form=form,
            headers=self._headers(),
        )
        return body

    def login(self) -> str:
        try:
            version = self._request("GET", "app/version").strip()
            return version or "已连接"
        except ApiError as exc:
            if exc.status != 502 or "HTTP 401" not in exc.message and "HTTP 403" not in exc.message:
                raise

        result = self._request(
            "POST",
            "auth/login",
            form={"username": self.username, "password": self.password},
        ).strip()
        if result.lower() != "ok.":
            raise ApiError("qBittorrent 登录失败，请检查用户名和密码", 502)
        return self._request("GET", "app/version").strip() or "已连接"

    def tasks(self) -> list[dict[str, Any]]:
        data = self._json(self._request("GET", "torrents/info"))
        if not isinstance(data, list):
            raise ApiError("qBittorrent 返回的任务列表格式无效")
        return [item for item in data if isinstance(item, dict)]

    def categories(self) -> dict[str, Any]:
        data = self._json(self._request("GET", "torrents/categories"))
        if not isinstance(data, dict):
            raise ApiError("qBittorrent 返回的分类格式无效")
        return data

    def add_torrent(self, url: str, category: str, tags: str, rename: str) -> str:
        return self._request(
            "POST",
            "torrents/add",
            form={
                "urls": url,
                "category": category,
                "tags": tags,
                "rename": rename,
                "paused": "false",
                "sequentialDownload": "true",
                "firstLastPiecePrio": "true",
            },
        ).strip()

    def free_space(self) -> int:
        data = self._json(self._request("GET", "sync/maindata"))
        server_state = data.get("server_state") if isinstance(data, dict) else None
        value = server_state.get("free_space_on_disk") if isinstance(server_state, dict) else None
        try:
            return int(value)
        except (TypeError, ValueError) as exc:
            raise ApiError("qBittorrent 未返回有效的剩余空间") from exc

    def add_torrent_file(self, path: Path, category: str, tags: str, rename: str, save_path: str = "") -> str:
        try:
            torrent_bytes = path.read_bytes()
        except OSError as exc:
            raise WebAppError(f"无法读取种子文件：{path}") from exc
        boundary = f"----mteam-helper-{uuid4().hex}".encode("ascii")
        chunks: list[bytes] = []

        def add_field(name: str, value: str) -> None:
            chunks.extend([
                b"--" + boundary + b"\r\n",
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8"),
                value.encode("utf-8"),
                b"\r\n",
            ])

        add_field("category", category)
        add_field("tags", tags)
        if save_path:
            add_field("savepath", save_path)
        add_field("rename", rename)
        add_field("paused", "false")
        add_field("sequentialDownload", "true")
        add_field("firstLastPiecePrio", "true")
        filename = path.name.replace('"', "_")
        chunks.extend([
            b"--" + boundary + b"\r\n",
            f'Content-Disposition: form-data; name="torrents"; filename="{filename}"\r\n'.encode("utf-8"),
            b"Content-Type: application/x-bittorrent\r\n\r\n",
            torrent_bytes,
            b"\r\n--" + boundary + b"--\r\n",
        ])
        _status, response = self.session.request_bytes(
            "POST",
            self._url("torrents/add"),
            body=b"".join(chunks),
            headers={
                **self._headers(),
                "Content-Type": f"multipart/form-data; boundary={boundary.decode('ascii')}",
            },
        )
        return response.decode("utf-8", errors="replace").strip()

    def set_category(self, torrent_hash: str, category: str) -> None:
        self._request(
            "POST",
            "torrents/setCategory",
            form={"hashes": torrent_hash, "category": category},
        )

    def delete(self, torrent_hash: str, delete_files: bool) -> None:
        self._request(
            "POST",
            "torrents/delete",
            form={"hashes": torrent_hash, "deleteFiles": "true" if delete_files else "false"},
        )

    @staticmethod
    def _json(body: str) -> Any:
        try:
            return json.loads(body)
        except json.JSONDecodeError as exc:
            raise ApiError("qBittorrent 返回了无法解析的 JSON") from exc


class MTeamClient:
    """M-Team API and RSS adapter."""

    def __init__(self, settings: dict[str, Any]) -> None:
        host = str(settings.get("mt_host", "")).strip().rstrip("/")
        if not host:
            raise WebAppError("请先设置 M-Team API 地址")
        self.host = host
        self.api_key = str(settings.get("mt_api_key", ""))
        self.use_ipv6 = bool(settings.get("use_ipv6_download", False))
        self.web_origin = DEFAULT_MTEAM_WEB_ORIGIN
        if not self.api_key:
            raise WebAppError("请先设置 M-Team API key")
        self.session = UrlSession()

    def _request(
        self,
        endpoint: str,
        payload: dict[str, Any],
        *,
        form: bool = False,
    ) -> dict[str, Any]:
        _status, body = self.session.request(
            "POST",
            f"{self.host}/{endpoint.lstrip('/')}",
            form=payload if form else None,
            json_body=None if form else payload,
            headers={
                "x-api-key": self.api_key,
                "Origin": self.web_origin,
                "Referer": f"{self.web_origin}/",
            },
        )
        try:
            data = json.loads(body)
        except json.JSONDecodeError as exc:
            raise ApiError("M-Team 返回了无法解析的 JSON") from exc
        if not isinstance(data, dict):
            raise ApiError("M-Team 返回格式无效")
        if str(data.get("message", "")).upper() != "SUCCESS":
            raise ApiError(f"M-Team API {endpoint} 返回错误：{data.get('message', '未知错误')}", 502)
        return data

    def test_api(self) -> dict[str, Any]:
        data = self._request(
            "api/torrent/search",
            {"mode": "normal", "keyword": "test", "categories": [], "pageNumber": 1, "pageSize": 1},
        )
        result_data = data.get("data") if isinstance(data.get("data"), dict) else {}
        return {"message": "M-Team API 连接和 key 验证成功", "total": result_data.get("total", 0)}

    def detail(self, torrent_id: str) -> dict[str, Any]:
        data = self._request("api/torrent/detail", {"id": torrent_id}, form=True)
        details = data.get("data")
        if not isinstance(details, dict):
            raise ApiError("M-Team 种子详情格式无效")
        return details

    def download_url(self, torrent_id: str) -> str:
        data = self._request("api/torrent/genDlToken", {"id": torrent_id}, form=True)
        token_url = data.get("data")
        if not isinstance(token_url, str) or not token_url:
            raise ApiError("M-Team 未返回下载链接")
        parsed = urllib.parse.urlsplit(token_url)
        query = urllib.parse.parse_qs(parsed.query)
        query["useHttps"] = ["true"]
        query["type"] = ["ipv6" if self.use_ipv6 else "ipv4"]
        return urllib.parse.urlunsplit((
            parsed.scheme or urllib.parse.urlsplit(self.host).scheme,
            parsed.netloc or urllib.parse.urlsplit(self.host).netloc,
            parsed.path,
            urllib.parse.urlencode(query, doseq=True),
            parsed.fragment,
        ))

    def search(self, keyword: str, page: int = 1, page_size: int = 10) -> dict[str, Any]:
        data = self._request(
            "api/torrent/search",
            {"mode": "normal", "keyword": keyword, "categories": [], "pageNumber": page, "pageSize": page_size},
        )
        result_data = data.get("data")
        if not isinstance(result_data, dict):
            return {"items": [], "total": 0, "page": page, "total_pages": 0}
        raw_items = result_data.get("data", [])
        items: list[dict[str, Any]] = []
        if isinstance(raw_items, list):
            for item in raw_items:
                if not isinstance(item, dict):
                    continue
                status = item.get("status") if isinstance(item.get("status"), dict) else {}
                category_id = str(item.get("category", ""))
                items.append({
                    "id": str(item.get("id", "")),
                    "name": item.get("name") or item.get("smallDescr") or "未知标题",
                    "small_descr": item.get("smallDescr") or "",
                    "size": item.get("size", 0),
                    "category": MTEAM_CATEGORY_DATA.get(category_id, f"分类ID:{category_id}"),
                    "category_id": category_id,
                    "discount": status.get("discount") or item.get("discount") or "",
                    "seeders": status.get("seeders", item.get("seeders", 0)),
                    "leechers": status.get("leechers", item.get("leechers", 0)),
                })
        return {
            "items": items,
            "total": result_data.get("total", len(items)),
            "page": result_data.get("pageNumber", page),
            "page_size": result_data.get("pageSize", page_size),
            "total_pages": result_data.get("totalPages", 0),
        }

    def active_examinations(self) -> list[dict[str, Any]]:
        data = self._request("api/examine/getMyActiveList", {})
        raw_items = data.get("data")
        if raw_items is None:
            return []
        if not isinstance(raw_items, list):
            raise ApiError("M-Team 考核任务返回格式无效")
        return [self._examination_view(item) for item in raw_items if isinstance(item, dict)]

    def account_info(self) -> dict[str, Any]:
        profile = self._request("api/member/profile", {}).get("data")
        if not isinstance(profile, dict):
            raise ApiError("M-Team 账号资料返回格式无效")
        member_count = profile.get("memberCount")
        if not isinstance(member_count, dict):
            raise ApiError("M-Team 账号统计返回格式无效")

        peer_status = self._request("api/tracker/myPeerStatus", {}).get("data")
        if not isinstance(peer_status, dict):
            raise ApiError("M-Team 当前活动返回格式无效")

        uploaded = self._number_value(member_count, "uploaded")
        downloaded = self._number_value(member_count, "downloaded")
        share_rate = member_count.get("shareRate")
        if downloaded == 0 and uploaded is not None and uploaded > 0:
            share_rate = "inf"
        elif share_rate is not None:
            share_rate = str(share_rate)

        return {
            "username": str(profile.get("username") or ""),
            "bonus": self._number_value(member_count, "bonus"),
            "share_rate": share_rate,
            "uploaded": uploaded,
            "downloaded": downloaded,
            "uploading": self._number_value(peer_status, "seeder", "seeders", "uploading"),
            "downloading": self._number_value(peer_status, "leecher", "leechers", "downloading"),
        }

    @staticmethod
    def _examination_view(item: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": str(item.get("id", "")),
            "title": str(item.get("title") or "新手考核"),
            "description": str(item.get("descr") or item.get("description") or ""),
            "status": str(item.get("status") or ""),
            "created_at": str(item.get("createdDate") or item.get("created_at") or ""),
            "start_at": str(item.get("startDate") or item.get("start_at") or ""),
            "end_at": str(item.get("endDate") or item.get("end_at") or ""),
            "upload_target": MTeamClient._number_value(item, "uploadTarget", "upload_target"),
            "download_target": MTeamClient._number_value(item, "downloadTarget", "download_target"),
            "bonus_target": MTeamClient._number_value(item, "bonusTarget", "bonus_target"),
            "uploaded": MTeamClient._number_value(item, "uploaed", "uploaded", "upload"),
            "downloaded": MTeamClient._number_value(item, "downloaed", "downloaded", "download"),
            "bonuses": MTeamClient._number_value(item, "bonuses", "bonus"),
        }

    @staticmethod
    def _number_value(item: dict[str, Any], *keys: str) -> int | float | None:
        for key in keys:
            value = item.get(key)
            if value is None or value == "":
                continue
            try:
                number = float(value)
            except (TypeError, ValueError):
                continue
            return int(number) if number.is_integer() else number
        return None

    @staticmethod
    def test_rss(url: str) -> dict[str, Any]:
        if not url.strip():
            raise WebAppError("请先填写 RSS 地址")
        session = UrlSession()
        _status, body = session.request("GET", url.strip(), timeout=30)
        try:
            root = ET.fromstring(body)
        except ET.ParseError as exc:
            raise ApiError("RSS 返回内容不是有效 XML") from exc
        count = len(root.findall(".//item"))
        return {"message": "RSS 读取成功", "items": count}


def to_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def format_bytes(value: Any) -> str:
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return str(value)
    if amount == 0:
        return "0 B"
    units = ("B", "KB", "MB", "GB", "TB", "PB")
    index = 0
    while abs(amount) >= 1024 and index < len(units) - 1:
        amount /= 1024
        index += 1
    return f"{amount:.2f} {units[index]}"


def format_discount(value: Any) -> str:
    discount = str(value or "").upper()
    return {
        "FREE": "免费",
        "_2X_FREE": "2X 免费",
        "FREE_2X": "2X 免费",
        "PERCENT_25": "25% OFF",
        "PERCENT_50": "50% OFF",
        "PERCENT_75": "75% OFF",
    }.get(discount, discount or "普通")


def make_torrent_name(torrent_id: str, details: dict[str, Any], category: str) -> str:
    title = str(details.get("smallDescr") or details.get("name") or "M-Team Torrent")
    safe_category = "".join(char if char not in '\\/*?:"<>|' else "_" for char in category).strip(" ._")
    safe_title = "".join(char if char not in '\\/*?:"<>|' else "_" for char in title)
    safe_title = safe_title.replace(" ", ".")[:72].strip(" ._")
    parts = [f"[{torrent_id}]"]
    if safe_category:
        parts.append(f"[{safe_category[:30]}]")
    if safe_title:
        parts.append(f"[{safe_title}]")
    return "".join(parts)[:250]


class WebBackend:
    """Application-level operations exposed by the HTTP API."""

    def __init__(self, settings: SettingsStore | None = None) -> None:
        self.settings = settings or SettingsStore()
        from .brush import BrushService

        self.brush = BrushService(self.settings)

    def start(self) -> None:
        self.brush.start()

    def stop(self) -> None:
        self.brush.stop()

    def public_settings(self) -> dict[str, Any]:
        return self.settings.public()

    def save_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        result = self.settings.update(payload)
        if result.get("brush_enabled"):
            self.brush.set_enabled(True)
        else:
            self.brush.set_enabled(False)
        self.brush.wake()
        return result

    def brush_status(self) -> dict[str, Any]:
        return self.brush.status()

    def brush_logs(self, page: int = 1, page_size: int = 20, hours: int = 24) -> dict[str, Any]:
        page = max(1, int(page))
        page_size = min(100, max(1, int(page_size)))
        hours = min(8760, max(1, int(hours)))
        values = self.settings.load()
        retention_days = max(0, int(values.get("brush_log_retention_days", 30) or 0))
        result = self.brush.logs(
            time.time() - hours * 60 * 60,
            page,
            page_size,
            retention_days,
        )
        for item in result["items"]:
            item["size_display"] = format_bytes(item.get("size_bytes", 0))
            item["discount_display"] = format_discount(item.get("discount", ""))
        result["hours"] = hours
        return result

    def start_brush(self) -> dict[str, Any]:
        return self.brush.set_enabled(True)

    def stop_brush(self) -> dict[str, Any]:
        return self.brush.set_enabled(False)

    def trigger_brush(self) -> dict[str, Any]:
        return self.brush.trigger()

    def migrate_brush_category(self, category: str) -> dict[str, Any]:
        return self.brush.migrate_category(category)

    def test_service(self, service: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        values = self.settings.resolve_request(payload)
        if service == "qbit":
            client = QBitClient(values)
            return {"message": "qBittorrent 连接成功", "version": client.login()}
        if service == "mteam":
            return MTeamClient(values).test_api()
        if service == "rss":
            url = str(values.get("mt_rss_url_movie") or values.get("mt_rss_url_brush") or "")
            return MTeamClient.test_rss(url)
        raise WebAppError("未知测试类型")

    def list_tasks(self, page: int = 1, page_size: int = 20) -> dict[str, Any]:
        page = max(1, int(page))
        page_size = min(100, max(1, int(page_size)))
        client = QBitClient(self.settings.load())
        client.login()
        tasks = sorted(client.tasks(), key=lambda item: item.get("added_on", 0), reverse=True)
        brush_hashes = self.brush.tracked_hashes(tasks)
        records = self.brush.record_map()

        def view(item: dict[str, Any], is_brush: bool) -> dict[str, Any]:
            return self._task_view(item, is_brush, records.get(str(item.get("hash", "")).lower()))

        brush_tasks = [item for item in tasks if str(item.get("hash", "")).lower() in brush_hashes]
        other_tasks = [item for item in tasks if str(item.get("hash", "")).lower() not in brush_hashes]
        total = len(tasks)
        start = (page - 1) * page_size
        items = [view(item, str(item.get("hash", "")).lower() in brush_hashes)
                 for item in tasks[start:start + page_size]]
        return {
            "items": items,
            "brush_items": [view(item, True) for item in brush_tasks],
            "other_items": [view(item, False) for item in other_tasks],
            "brush_total": len(brush_tasks),
            "other_total": len(other_tasks),
            "page": page,
            "page_size": page_size,
            "total": total,
            "total_pages": (total + page_size - 1) // page_size if total else 0,
        }

    def list_categories(self) -> list[dict[str, Any]]:
        client = QBitClient(self.settings.load())
        client.login()
        categories = client.categories()
        return [
            {"name": name, "save_path": value.get("savePath", "") if isinstance(value, dict) else ""}
            for name, value in sorted(categories.items())
        ]

    def search(self, keyword: str, page: int = 1) -> dict[str, Any]:
        keyword = keyword.strip()
        if not keyword:
            raise WebAppError("搜索关键词不能为空")
        result = MTeamClient(self.settings.load()).search(keyword, max(1, int(page)))
        for item in result["items"]:
            item["size_display"] = format_bytes(item.get("size"))
            item["discount_display"] = format_discount(item.get("discount"))
        return result

    def active_examinations(self) -> dict[str, Any]:
        return {"items": MTeamClient(self.settings.load()).active_examinations()}

    def account_info(self) -> dict[str, Any]:
        return MTeamClient(self.settings.load()).account_info()

    def add_torrent(self, torrent_id: str, category: str | None = None) -> dict[str, Any]:
        torrent_id = torrent_id.strip()
        if not torrent_id.isdigit():
            raise WebAppError("M-Team 种子 ID 必须是数字")
        values = self.settings.load()
        selected_category = (category if category is not None else values["qbit_default_category"]).strip()
        tags = str(values.get("qbit_default_tags", "")).strip()
        mt = MTeamClient(values)
        details = mt.detail(torrent_id)
        name = make_torrent_name(torrent_id, details, selected_category)
        qbit = QBitClient(values)
        qbit.login()
        for existing in qbit.tasks():
            if str(existing.get("name", "")).startswith(f"[{torrent_id}]"):
                return {"already_exists": True, "name": existing.get("name", name), "hash": existing.get("hash", "")}
        url = mt.download_url(torrent_id)
        response = qbit.add_torrent(url, selected_category, tags, name)
        if response and response.lower() not in {"ok.", "ok"} and not response.startswith("{"):
            raise ApiError(f"qBittorrent 添加任务返回异常：{response}")
        return {
            "already_exists": False,
            "id": torrent_id,
            "name": name,
            "category": selected_category,
            "size_display": format_bytes(details.get("size")),
            "discount_display": format_discount((details.get("status") or {}).get("discount") if isinstance(details.get("status"), dict) else details.get("discount")),
        }

    def set_category(self, torrent_hash: str, category: str) -> dict[str, Any]:
        if not torrent_hash.strip():
            raise WebAppError("任务 hash 不能为空")
        client = QBitClient(self.settings.load())
        client.login()
        client.set_category(torrent_hash.strip(), category.strip())
        self.brush.update_category(torrent_hash.strip(), category.strip())
        return {"message": "分类更新成功", "hash": torrent_hash, "category": category.strip()}

    def delete_task(self, torrent_hash: str, delete_files: bool) -> dict[str, Any]:
        if not torrent_hash.strip():
            raise WebAppError("任务 hash 不能为空")
        client = QBitClient(self.settings.load())
        client.login()
        client.delete(torrent_hash.strip(), bool(delete_files))
        self.brush.remove_hash(torrent_hash.strip())
        return {"message": "任务删除请求已发送", "hash": torrent_hash, "delete_files": bool(delete_files)}

    @staticmethod
    def _task_view(
        task: dict[str, Any],
        is_brush: bool = False,
        record: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        # 优惠只有刷流服务记录过，非刷流任务没有对应的 record。
        stored = record or {}
        discount = str(stored.get("discount", "") or "").upper()
        end_unix = stored.get("discount_end_unix")
        discount_expired = bool(
            discount and end_unix is not None and float(end_unix) > 0 and time.time() > float(end_unix)
        )
        return {
            "hash": task.get("hash", ""),
            "is_brush": is_brush,
            "discount": discount,
            "discount_display": format_discount(discount) if discount else "",
            "discount_expired": discount_expired,
            # 优先用保种周期写下的动态分（含交付因子），那正是判定用的值；还没算过
            # 就退回纯 swarm 分。两种情况都跟保种判定同一套算法。
            "score": stored.get("score") if stored.get("score") is not None else score_for_task(task, stored),
            "name": task.get("name", ""),
            "category": task.get("category", ""),
            "tags": task.get("tags", ""),
            "state": task.get("state", ""),
            "progress": round(float(task.get("progress", 0) or 0) * 100, 1),
            "size": task.get("size", 0),
            "size_display": format_bytes(task.get("size", 0)),
            "dlspeed": to_int(task.get("dlspeed")),
            "upspeed": to_int(task.get("upspeed")),
            "uploaded": to_int(task.get("uploaded")),
            "downloaded": to_int(task.get("downloaded")),
            "added_on": task.get("added_on", 0),
            "content_path": task.get("content_path", ""),
        }
