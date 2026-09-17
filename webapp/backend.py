"""Backend services for the standalone local web interface.

This module deliberately does not import the Telegram bot module.  It talks to
the same M-Team and qBittorrent APIs directly so the web service can run as an
independent local process.
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

from .drivers import (
    ClientFactory,
    DEFAULT_MTEAM_WEB_ORIGIN,
    MTEAM_CATEGORY_DATA,
    MTeamClient,
    QBitClient,
    SiteFactory,
    UrlSession,
)
from .errors import ApiError, WebAppError


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA_PATH = PROJECT_ROOT / "data"
DEFAULT_SETTINGS_PATH = DEFAULT_DATA_PATH / "web_settings.json"
DEFAULT_BRUSH_DATABASE_PATH = DEFAULT_DATA_PATH / "brush_state.sqlite3"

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
    "brush_max_space_gb": (0, 1000000),
    "brush_api_request_delay_min": (0, 3600),
    "brush_api_request_delay_max": (0, 3600),
    "brush_retention_downloaders_to_seeders_ratio": (0, 100000),
    "brush_retention_upload_mb_per_hour": (0, 100000),
    "brush_score_min": (0, 1000000),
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
    "brush_disk_space_limit_gb": float(os.environ.get("DISK_SPACE_LIMIT_GB", "0")),
    "brush_max_space_gb": float(os.environ.get("WEB_BRUSH_MAX_SPACE_GB", "100")),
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
    "brush_score_min_minutes": int(os.environ.get("WEB_BRUSH_SCORE_MIN_MINUTES", "30")),
    "brush_max_score_deletes_per_cycle": int(
        os.environ.get("WEB_BRUSH_MAX_SCORE_DELETES_PER_CYCLE", "5")
    ),
    "brush_log_retention_days": int(
        os.environ.get("WEB_BRUSH_LOG_RETENTION_DAYS", "30")
    ),
}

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
        "_2X_PERCENT_50": "2X 50% OFF",
        "FREE_2X_PERCENT_50": "2X 50% OFF",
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

    def _bt_client(self, values: dict[str, Any] | None = None):
        return ClientFactory.create(values or self.settings.load(), "qbittorrent")

    def _site_driver(self, values: dict[str, Any] | None = None):
        return SiteFactory.create(values or self.settings.load(), "mteams")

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
            client = self._bt_client(values)
            status = client.test_connection()
            return {"message": "qBittorrent 连接成功", "version": status.version}
        if service == "mteam":
            return self._site_driver(values).test_connection()
        if service == "rss":
            url = str(values.get("mt_rss_url_movie") or values.get("mt_rss_url_brush") or "")
            return MTeamClient.test_rss(url)
        raise WebAppError("未知测试类型")

    def list_tasks(self, page: int = 1, page_size: int = 20) -> dict[str, Any]:
        page = max(1, int(page))
        page_size = min(100, max(1, int(page_size)))
        client = self._bt_client()
        client.test_connection()
        tasks = sorted(client.list_tasks(), key=lambda item: item.get("added_on", 0), reverse=True)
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
        client = self._bt_client()
        client.test_connection()
        categories = client.list_categories()
        return [
            {"name": name, "save_path": value.get("savePath", "") if isinstance(value, dict) else ""}
            for name, value in sorted(categories.items())
        ]

    def search(self, keyword: str, page: int = 1) -> dict[str, Any]:
        keyword = keyword.strip()
        if not keyword:
            raise WebAppError("搜索关键词不能为空")
        result = self._site_driver().search(keyword, max(1, int(page)))
        for item in result["items"]:
            item["size_display"] = format_bytes(item.get("size"))
            item["discount_display"] = format_discount(item.get("discount"))
        return result

    def active_examinations(self) -> dict[str, Any]:
        return {"items": self._site_driver().get_active_examinations()}

    def account_info(self) -> dict[str, Any]:
        return self._site_driver().get_account_status()

    def add_torrent(self, torrent_id: str, category: str | None = None) -> dict[str, Any]:
        torrent_id = torrent_id.strip()
        if not torrent_id.isdigit():
            raise WebAppError("M-Team 种子 ID 必须是数字")
        values = self.settings.load()
        selected_category = (category if category is not None else values["qbit_default_category"]).strip()
        tags = str(values.get("qbit_default_tags", "")).strip()
        mt = self._site_driver(values)
        details = mt.get_torrent(torrent_id)
        name = make_torrent_name(torrent_id, details, selected_category)
        qbit = self._bt_client(values)
        qbit.test_connection()
        for existing in qbit.list_tasks():
            if str(existing.get("name", "")).startswith(f"[{torrent_id}]"):
                return {"already_exists": True, "name": existing.get("name", name), "hash": existing.get("hash", "")}
        url = mt.get_download_url(torrent_id)
        response = qbit.add_torrent_url(url, selected_category, tags, name)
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
        client = self._bt_client()
        client.test_connection()
        client.set_category(torrent_hash.strip(), category.strip())
        self.brush.update_category(torrent_hash.strip(), category.strip())
        return {"message": "分类更新成功", "hash": torrent_hash, "category": category.strip()}

    def delete_task(self, torrent_hash: str, delete_files: bool) -> dict[str, Any]:
        if not torrent_hash.strip():
            raise WebAppError("任务 hash 不能为空")
        client = self._bt_client()
        client.test_connection()
        client.delete_torrent(torrent_hash.strip(), bool(delete_files))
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
            # 存量分由实测上传效率算出，只有刷流服务追踪的任务才有；其它任务显示为空。
            # 候选用的 swarm 预测分和它不是同一个刻度，混进同一列会误导。
            "score": stored.get("score"),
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
