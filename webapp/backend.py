"""Backend services for the standalone local web interface.

This module deliberately does not import the Telegram bot module.  It talks to
the same M-Team and qBittorrent APIs directly so the web service can run as an
independent local process.
"""

from __future__ import annotations

import ipaddress
import json
import os
import threading
import time
import urllib.parse
import urllib.request
from datetime import UTC, datetime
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
ACCOUNT_CACHE_INTERVAL_SECONDS = 60
ACCOUNT_INFO_RETRY_COUNT = 3
ACCOUNT_INFO_RETRY_DELAY_SECONDS = 1

SECRET_KEYS = frozenset({
    "qbit_username",
    "qbit_password",
    "qbit_api_key",
    "mt_api_key",
    "bark_api_key",
})

BOOLEAN_SETTINGS = frozenset({
    "qbit_verify_cert",
    "use_ipv6_download",
    "brush_enabled",
    "magic_enabled",
    "magic_replacement_enabled",
    "magic_allow_2x_free",
    "common_incomplete_timeout_same_as_free_time",
    "common_delete_unfinished_not_free",
    "common_auto_reannounce_enabled",
    "seedbox_auto_pause_tasks",
    "bark_enabled",
    "bark_seedbox_enabled",
    "bark_account_info_failure_enabled",
    "bark_brush_failure_enabled",
    "bark_download_complete_enabled",
    "brush_incomplete_timeout_same_as_free_time",
    "brush_delete_unfinished_not_free",
    "brush_check_tracker_status",
})

INTEGER_SETTINGS = {
    "brush_interval_seconds": (30, 86400),
    "brush_candidate_reject_cache_minutes": (0, 525600),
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
    "magic_target_bonus": (0, 45),
    "magic_snapshot_interval_seconds": (60, 86400),
    "magic_candidate_refresh_seconds": (60, 86400),
    "magic_history_candidate_interval_seconds": (60, 2592000),
    "magic_max_add_per_cycle": (0, 100),
    "magic_max_delete_per_cycle": (0, 100),
    "magic_max_details_per_cycle": (0, 50),
    "magic_replacement_cooldown_hours": (0, 8760),
    "magic_replacement_verify_snapshots": (1, 3),
    "magic_replacement_verify_timeout_seconds": (60, 86400),
    "magic_max_site_snapshot_age_seconds": (60, 86400),
    "magic_transient_failure_retry_seconds": (0, 86400),
    "magic_candidate_failure_cooldown_seconds": (0, 2592000),
    "common_max_total_tasks": (1, 1000000),
    "common_qbit_healthy_empty_confirmations": (1, 10),
    "common_free_remaining_hours": (0, 720),
    "common_incomplete_timeout_hours": (0, 720),
    "common_stall_dl_timeout_minutes": (0, 10080),
    "common_stall_dl_cooldown_hours": (0, 720),
    "common_log_retention_days": (0, 3650),
    "common_auto_reannounce_age_minutes": (1, 1440),
    "common_auto_reannounce_interval_min_seconds": (15, 3600),
    "common_auto_reannounce_interval_max_seconds": (15, 3600),
    "common_auto_reannounce_peer_growth_percent": (0, 1000),
    "common_auto_reannounce_max_attempts": (1, 100),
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
    "magic_min_torrent_size_gb": (0, 100000),
    "magic_max_torrent_size_gb": (0, 100000),
    "magic_max_space_gb": (0, 1000000),
    "magic_min_free_space_gb": (0, 1000000),
    "magic_replacement_reserve_gb": (0, 1000000),
    "magic_replacement_min_delta_b": (0, 50),
    "magic_replacement_min_density_gain": (0, 10),
    "magic_replacement_max_size_delta_gb": (0, 100000),
    "magic_replacement_max_size_growth_ratio": (0, 5),
    "magic_stop_margin_bonus": (0, 45),
    "magic_resume_gap_bonus": (0, 45),
    "magic_excess_pause_margin_bonus": (0, 45),
    "common_api_delay_min_seconds": (0, 3600),
    "common_api_delay_max_seconds": (0, 3600),
    "common_min_free_space_gb": (0, 1000000),
}


def default_brush_torrent_dir() -> str:
    configured = os.environ.get("BRUSH_TORRENT_DIR")
    return str(Path(configured).expanduser()) if configured else str(DEFAULT_DATA_PATH / "torrent-files")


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


def is_mt_configured(values: dict[str, Any]) -> bool:
    return bool(str(values.get("mt_api_key", "")).strip())


def is_qbit_configured(values: dict[str, Any]) -> bool:
    url = str(values.get("qbit_url", "")).strip()
    # qBittorrent may allow anonymous Web API requests or API-key auth. The
    # WebUI address is the only universally required setting; the connection
    # test determines whether the selected authentication mode is accepted.
    return bool(url)



DEFAULT_USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64; rv:155.0) Gecko/20100101 Firefox/155.0"


DEFAULT_SETTINGS: dict[str, Any] = {
    "common_user_agent": os.environ.get("COMMON_USER_AGENT", DEFAULT_USER_AGENT),
    "common_auto_reannounce_enabled": (
        os.environ.get("WEB_COMMON_AUTO_REANNOUNCE_ENABLED", "false").lower() == "true"
    ),
    "common_auto_reannounce_age_minutes": int(
        os.environ.get("WEB_COMMON_AUTO_REANNOUNCE_AGE_MINUTES", "60")
    ),
    "common_auto_reannounce_interval_min_seconds": int(
        os.environ.get("WEB_COMMON_AUTO_REANNOUNCE_INTERVAL_MIN_SECONDS", "90")
    ),
    "common_auto_reannounce_interval_max_seconds": int(
        os.environ.get("WEB_COMMON_AUTO_REANNOUNCE_INTERVAL_MAX_SECONDS", "150")
    ),
    "common_auto_reannounce_peer_growth_percent": int(
        os.environ.get("WEB_COMMON_AUTO_REANNOUNCE_PEER_GROWTH_PERCENT", "50")
    ),
    "common_auto_reannounce_max_attempts": int(
        os.environ.get("WEB_COMMON_AUTO_REANNOUNCE_MAX_ATTEMPTS", "10")
    ),
    "seedbox_auto_pause_tasks": False,
    "bark_enabled": False,
    "bark_api_key": os.environ.get("BARK_API_KEY", ""),
    "bark_seedbox_enabled": False,
    "bark_account_info_failure_enabled": False,
    "bark_brush_failure_enabled": False,
    "bark_download_complete_enabled": False,
    "web_host": os.environ.get("WEB_HOST", "0.0.0.0"),
    "web_allowed_subnets": os.environ.get("WEB_ALLOWED_SUBNETS", ""),
    "qbit_url": os.environ.get("QBIT_URL", default_qbit_url()),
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
    "brush_enabled": os.environ.get("WEB_BRUSH_ENABLED", "true").lower() == "true",
    "brush_check_tracker_status": os.environ.get("WEB_BRUSH_CHECK_TRACKER_STATUS", "false").lower() == "true",
    "brush_candidate_reject_cache_minutes": int(
        os.environ.get("WEB_BRUSH_CANDIDATE_REJECT_CACHE_MINUTES", "480")
    ),
    "brush_incomplete_timeout_same_as_free_time": os.environ.get(
        "WEB_BRUSH_INCOMPLETE_TIMEOUT_SAME_AS_FREE_TIME", "true"
    ).lower() == "true",
    "brush_delete_unfinished_not_free": os.environ.get(
        "WEB_BRUSH_DELETE_UNFINISHED_NOT_FREE", "true"
    ).lower() == "true",
    "brush_interval_seconds": int(os.environ.get("WEB_BRUSH_INTERVAL_SECONDS", "240")),
    "brush_category": os.environ.get("QBIT_CATEGORY", "刷流"),
    "brush_tags": os.environ.get("QBIT_TAGS", "brush"),
    "brush_save_path": os.environ.get("QBIT_SAVE_PATH", "/downloads"),
    "brush_torrent_dir": default_brush_torrent_dir(),
    "brush_min_torrent_size_gb": float(os.environ.get("MIN_TORRENT_SIZE_GB", "0.1")),
    "brush_max_torrent_size_gb": float(os.environ.get("MAX_TORRENT_SIZE_GB", "50")),
    "brush_seed_free_time_hours": int(os.environ.get("SEED_FREE_TIME_HOURS", "8")),
    "brush_seed_publish_before_hours": int(os.environ.get("SEED_PUBLISH_BEFORE_HOURS", "24")),
    "brush_incomplete_timeout_hours": int(
        os.environ.get("WEB_BRUSH_INCOMPLETE_TIMEOUT_HOURS", "8")
    ),
    "brush_downloaders_to_seeders_ratio": float(os.environ.get("DOWNLOADERS_TO_SEEDERS_RATIO", "1.0")),
    "brush_disk_space_limit_gb": float(os.environ.get("DISK_SPACE_LIMIT_GB", "60")),
    "brush_max_space_gb": float(os.environ.get("WEB_BRUSH_MAX_SPACE_GB", "100")),
    "brush_max_unfinished_downloads": int(os.environ.get("MAX_UNFINISHED_DOWNLOADS", "50")),
    "brush_api_request_delay_min": float(os.environ.get("API_REQUEST_DELAY_MIN", "5")),
    "brush_api_request_delay_max": float(os.environ.get("API_REQUEST_DELAY_MAX", "10")),
    "brush_retention_downloaders_to_seeders_ratio": float(
        os.environ.get("WEB_BRUSH_RETENTION_LS_RATIO", "0.01")
    ),
    "brush_retention_upload_mb_per_hour": float(
        os.environ.get("WEB_BRUSH_RETENTION_UPLOAD_MB_PER_HOUR", "1.0")
    ),
    "brush_retention_min_seeding_hours": int(
        os.environ.get("WEB_BRUSH_RETENTION_MIN_SEEDING_HOURS", "0")
    ),
    "brush_retention_stall_dl_minutes": int(
        os.environ.get("WEB_BRUSH_RETENTION_STALL_DL_MINUTES", "10")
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
    "magic_enabled": os.environ.get("WEB_MAGIC_ENABLED", "true").lower() == "true",
    "magic_target_bonus": int(os.environ.get("WEB_MAGIC_TARGET_BONUS", "42")),
    "magic_category": os.environ.get("WEB_MAGIC_CATEGORY", "刷魔"),
    "magic_tags": os.environ.get("WEB_MAGIC_TAGS", "magic"),
    "magic_save_path": os.environ.get("WEB_MAGIC_SAVE_PATH", "/downloads"),
    "magic_min_torrent_size_gb": float(os.environ.get("WEB_MAGIC_MIN_TORRENT_SIZE_GB", "0.01")),
    "magic_max_torrent_size_gb": float(os.environ.get("WEB_MAGIC_MAX_TORRENT_SIZE_GB", "100")),
    "magic_allow_2x_free": os.environ.get("WEB_MAGIC_ALLOW_2X_FREE", "true").lower() != "false",
    "magic_max_add_per_cycle": int(os.environ.get("WEB_MAGIC_MAX_ADD_PER_CYCLE", "10")),
    "magic_max_delete_per_cycle": int(os.environ.get("WEB_MAGIC_MAX_DELETE_PER_CYCLE", "5")),
    "magic_max_details_per_cycle": int(os.environ.get("WEB_MAGIC_MAX_DETAILS_PER_CYCLE", "5")),
    "magic_max_site_snapshot_age_seconds": int(os.environ.get("WEB_MAGIC_MAX_SITE_SNAPSHOT_AGE", "600")),
    "magic_transient_failure_retry_seconds": int(os.environ.get("WEB_MAGIC_RETRY_SECONDS", "300")),
    "magic_candidate_failure_cooldown_seconds": int(os.environ.get("WEB_MAGIC_CANDIDATE_COOLDOWN", "86400")),
    "magic_stop_margin_bonus": float(os.environ.get("WEB_MAGIC_STOP_MARGIN", "0.5")),
    "magic_resume_gap_bonus": float(os.environ.get("WEB_MAGIC_RESUME_GAP", "1.0")),
    "magic_excess_pause_margin_bonus": float(os.environ.get("WEB_MAGIC_EXCESS_MARGIN", "1.0")),
    "magic_snapshot_interval_seconds": int(os.environ.get("WEB_MAGIC_SNAPSHOT_INTERVAL", "300")),
    "magic_candidate_refresh_seconds": int(os.environ.get("WEB_MAGIC_CANDIDATE_INTERVAL", "300")),
    "magic_history_candidate_interval_seconds": int(os.environ.get("WEB_MAGIC_HISTORY_INTERVAL", "900")),
    "magic_max_space_gb": float(os.environ.get("WEB_MAGIC_MAX_SPACE_GB", "150")),
    "magic_min_free_space_gb": float(os.environ.get("WEB_MAGIC_MIN_FREE_SPACE_GB", "60")),
    "magic_replacement_enabled": os.environ.get("WEB_MAGIC_REPLACEMENT_ENABLED", "true").lower() == "true",
    "magic_replacement_reserve_gb": float(os.environ.get("WEB_MAGIC_REPLACEMENT_RESERVE_GB", "20")),
    "magic_replacement_min_delta_b": float(os.environ.get("WEB_MAGIC_REPLACEMENT_MIN_DELTA_B", "0.05")),
    "magic_replacement_min_density_gain": float(os.environ.get("WEB_MAGIC_REPLACEMENT_MIN_DENSITY_GAIN", "0.15")),
    "magic_replacement_max_size_delta_gb": float(os.environ.get("WEB_MAGIC_REPLACEMENT_MAX_SIZE_DELTA_GB", "20")),
    "magic_replacement_max_size_growth_ratio": float(os.environ.get("WEB_MAGIC_REPLACEMENT_MAX_SIZE_GROWTH_RATIO", "0.5")),
    "magic_replacement_cooldown_hours": int(os.environ.get("WEB_MAGIC_REPLACEMENT_COOLDOWN_HOURS", "72")),
    "magic_replacement_verify_snapshots": int(os.environ.get("WEB_MAGIC_REPLACEMENT_VERIFY_SNAPSHOTS", "1")),
    "magic_replacement_verify_timeout_seconds": int(os.environ.get("WEB_MAGIC_REPLACEMENT_VERIFY_TIMEOUT_SECONDS", "600")),
    "common_max_total_tasks": int(os.environ.get("WEB_COMMON_MAX_TOTAL_TASKS", "500")),
    "common_qbit_healthy_empty_confirmations": int(os.environ.get("WEB_COMMON_EMPTY_CONFIRMATIONS", "3")),
    "common_api_delay_min_seconds": float(os.environ.get("WEB_COMMON_API_DELAY_MIN", "5")),
    "common_api_delay_max_seconds": float(os.environ.get("WEB_COMMON_API_DELAY_MAX", "10")),
    "common_min_free_space_gb": float(os.environ.get("WEB_COMMON_MIN_FREE_SPACE_GB", "60")),
    "common_save_path": os.environ.get("WEB_COMMON_SAVE_PATH", os.environ.get("QBIT_SAVE_PATH", "/downloads")),
    "common_torrent_dir": os.environ.get("WEB_COMMON_TORRENT_DIR", default_brush_torrent_dir()),
    "common_free_remaining_hours": int(os.environ.get("WEB_COMMON_FREE_REMAINING_HOURS", "8")),
    "common_incomplete_timeout_hours": int(os.environ.get("WEB_COMMON_INCOMPLETE_TIMEOUT_HOURS", "8")),
    "common_incomplete_timeout_same_as_free_time": os.environ.get(
        "WEB_COMMON_INCOMPLETE_TIMEOUT_SAME_AS_FREE_TIME", "true"
    ).lower() == "true",
    "common_delete_unfinished_not_free": os.environ.get(
        "WEB_COMMON_DELETE_UNFINISHED_NOT_FREE", "true"
    ).lower() == "true",
    "common_stall_dl_timeout_minutes": int(os.environ.get("WEB_COMMON_STALL_DL_TIMEOUT_MINUTES", "10")),
    "common_stall_dl_cooldown_hours": int(os.environ.get("WEB_COMMON_STALL_DL_COOLDOWN_HOURS", "8")),
    "common_log_retention_days": int(os.environ.get("WEB_COMMON_LOG_RETENTION_DAYS", "30")),
}


COMMON_LEGACY_KEYS: dict[str, tuple[str, ...]] = {
    "common_save_path": ("brush_save_path", "magic_save_path"),
    "common_torrent_dir": ("brush_torrent_dir",),
    "common_min_free_space_gb": ("magic_min_free_space_gb", "brush_disk_space_limit_gb"),
    "common_api_delay_min_seconds": ("brush_api_request_delay_min",),
    "common_api_delay_max_seconds": ("brush_api_request_delay_max",),
    "common_free_remaining_hours": ("brush_seed_free_time_hours",),
    "common_incomplete_timeout_hours": ("brush_incomplete_timeout_hours",),
    "common_incomplete_timeout_same_as_free_time": ("brush_incomplete_timeout_same_as_free_time",),
    "common_delete_unfinished_not_free": ("brush_delete_unfinished_not_free",),
    "common_stall_dl_timeout_minutes": ("brush_retention_stall_dl_minutes",),
    "common_stall_dl_cooldown_hours": ("brush_retention_stall_dl_cooldown_hours",),
    "common_log_retention_days": ("brush_log_retention_days",),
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
            loaded: dict[str, Any] = {}
            if self.path.exists():
                try:
                    parsed = json.loads(self.path.read_text(encoding="utf-8"))
                    loaded = parsed if isinstance(parsed, dict) else {}
                    if isinstance(loaded, dict):
                        values.update({key: value for key, value in loaded.items() if key in DEFAULT_SETTINGS})
                except (OSError, json.JSONDecodeError):
                    # Keep the service usable with defaults; the next save will
                    # replace an invalid settings file.
                    pass
            self._apply_legacy_common_values(values, loaded)
            return values

    @staticmethod
    def _apply_legacy_common_values(values: dict[str, Any], loaded: dict[str, Any]) -> None:
        """Expose common settings when an older file only has feature keys."""

        for common_key, legacy_keys in COMMON_LEGACY_KEYS.items():
            if common_key in loaded:
                continue
            for legacy_key in legacy_keys:
                if legacy_key in loaded:
                    values[common_key] = loaded[legacy_key]
                    break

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
                values[key] = str(value or "").strip()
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

        web_host = str(values.get("web_host", "")).strip()
        if not web_host:
            raise WebAppError("网页监听地址不能为空")
        if any(char in web_host for char in "\r\n"):
            raise WebAppError("网页监听地址不能包含换行")
        values["web_host"] = web_host

        subnet_text = str(values.get("web_allowed_subnets", "")).strip()
        subnet_tokens = [
            token.strip()
            for token in subnet_text.replace("\n", ",").split(",")
            if token.strip()
        ]
        networks: list[str] = []
        for token in subnet_tokens:
            try:
                networks.append(str(ipaddress.ip_network(token, strict=False)))
            except ValueError as exc:
                raise WebAppError(f"网页服务允许网段格式无效：{token}（请使用 CIDR）") from exc
        values["web_allowed_subnets"] = ", ".join(dict.fromkeys(networks))

        for common_key, legacy_keys in COMMON_LEGACY_KEYS.items():
            if common_key in payload:
                for legacy_key in legacy_keys:
                    values[legacy_key] = values[common_key]
            elif any(key in payload for key in legacy_keys):
                source_key = next(key for key in legacy_keys if key in payload)
                values[common_key] = values[source_key]

        if float(values.get("common_api_delay_min_seconds", 0) or 0) > float(
            values.get("common_api_delay_max_seconds", 0) or 0
        ):
            raise WebAppError("通用 API 最小请求间隔不能大于最大请求间隔")
        if int(values.get("common_auto_reannounce_interval_min_seconds", 0) or 0) > int(
            values.get("common_auto_reannounce_interval_max_seconds", 0) or 0
        ):
            raise WebAppError("自动 reannounce 最小间隔不能大于最大间隔")
        if float(values.get("brush_min_torrent_size_gb", 0) or 0) > float(
            values.get("brush_max_torrent_size_gb", 0) or 0
        ):
            raise WebAppError("刷流最小种子大小不能大于最大种子大小")
        if float(values.get("magic_min_torrent_size_gb", 0) or 0) > float(
            values.get("magic_max_torrent_size_gb", 0) or 0
        ):
            raise WebAppError("刷魔最小种子大小不能大于最大种子大小")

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
        from .magic import MagicService

        self.brush = BrushService(self.settings)
        self.magic = MagicService(self.settings, message_store=self.brush.state)
        self._account_cache_lock = threading.RLock()
        self._account_refresh_lock = threading.Lock()
        self._account_refresh_stop = threading.Event()
        self._account_refresh_thread: threading.Thread | None = None
        self._account_cache: dict[str, Any] | None = None
        self._account_cache_key: tuple[str, str] | None = None
        self._account_cache_updated_at = 0.0
        self._account_cache_attempted_at = 0.0
        self._account_cache_error: str | None = None
        self._account_cache_error_key: tuple[str, str] | None = None
        self._seedbox_detected: bool | None = None

    def start(self) -> None:
        self.brush.start()
        self.magic.start()
        if self._account_refresh_thread and self._account_refresh_thread.is_alive():
            return
        self._account_refresh_stop.clear()
        self._account_refresh_thread = threading.Thread(
            target=self._refresh_account_info_loop,
            name="mteam-account-cache",
            daemon=True,
        )
        self._account_refresh_thread.start()

    def stop(self) -> None:
        self._account_refresh_stop.set()
        self.brush.stop()
        self.magic.stop()
        if self._account_refresh_thread and self._account_refresh_thread.is_alive():
            self._account_refresh_thread.join(timeout=2)

    @staticmethod
    def _account_settings_key(values: dict[str, Any]) -> tuple[str, str]:
        # Keep the API key only in memory; it is never sent to the browser.
        return str(values.get("mt_host", "")), str(values.get("mt_api_key", ""))

    @staticmethod
    def _empty_account_info(hourly: Any = 0.0) -> dict[str, Any]:
        return {
            "username": "",
            "user_id": "",
            "share_ratio": 0.0,
            "uploaded_bytes": 0,
            "downloaded_bytes": 0,
            "bonus": 0.0,
            "hourly_bonus": hourly,
            "configured": False,
        }

    def _refresh_account_info_loop(self) -> None:
        while not self._account_refresh_stop.is_set():
            try:
                self._fetch_account_info()
            except Exception as exc:
                self._record_account_refresh_error(exc)
            if self._account_refresh_stop.wait(ACCOUNT_CACHE_INTERVAL_SECONDS):
                return

    def _record_account_refresh_error(self, exc: Exception) -> None:
        values = self.settings.load()
        key = self._account_settings_key(values)
        message = str(exc) or type(exc).__name__
        with self._account_cache_lock:
            should_log = self._account_cache_error_key != key or self._account_cache_error != message
            self._account_cache_error = message
            self._account_cache_error_key = key
        if should_log:
            try:
                self.record_message(
                    source="M-Team 账号信息",
                    event_type="account_refresh_failed",
                    severity="error",
                    title="账号信息刷新失败",
                    message=message,
                    error_type=type(exc).__name__,
                    payload={"account_cache": True},
                )
            except Exception:
                pass
            self._notify_bark_account_info_failure(values)

    def _fetch_account_info(self, *, force: bool = True) -> dict[str, Any]:
        values = self.settings.load()
        key = self._account_settings_key(values)
        with self._account_refresh_lock:
            with self._account_cache_lock:
                if (
                    not force
                    and self._account_cache is not None
                    and self._account_cache_key == key
                    and time.monotonic() - self._account_cache_updated_at < ACCOUNT_CACHE_INTERVAL_SECONDS
                ):
                    return dict(self._account_cache)
                self._account_cache_attempted_at = time.monotonic()
            if not is_mt_configured(values):
                result = self._empty_account_info()
            else:
                site = None
                for attempt in range(ACCOUNT_INFO_RETRY_COUNT + 1):
                    try:
                        if site is None:
                            site = self._site_driver(values)
                        result = site.get_account_status()
                        break
                    except Exception:
                        if attempt >= ACCOUNT_INFO_RETRY_COUNT:
                            raise
                        time.sleep(ACCOUNT_INFO_RETRY_DELAY_SECONDS)
            self._handle_seedbox_detection(result, values)
            with self._account_cache_lock:
                self._account_cache = dict(result)
                self._account_cache_key = key
                self._account_cache_updated_at = time.monotonic()
                self._account_cache_error = None
                self._account_cache_error_key = None
            return dict(result)

    def _handle_seedbox_detection(
        self,
        account: dict[str, Any],
        values: dict[str, Any],
        *,
        force_pause: bool = False,
    ) -> None:
        clients = account.get("active_clients")
        if not isinstance(clients, list):
            return
        detected = any(
            bool(client.get("ip_seedbox") or client.get("ipv6_seedbox"))
            for client in clients
            if isinstance(client, dict)
        )
        previous = self._seedbox_detected
        self._seedbox_detected = detected
        if detected and previous is not True:
            self._notify_bark_seedbox(values)
        if detected and values.get("seedbox_auto_pause_tasks") and (previous is not True or force_pause):
            self._pause_all_tasks_for_seedbox(values)

    def _notify_bark_seedbox(self, values: dict[str, Any]) -> None:
        if not (
            values.get("bark_enabled")
            and values.get("bark_seedbox_enabled")
            and str(values.get("bark_api_key", "")).strip()
        ):
            return
        try:
            self._send_bark_notification(
                values,
                "检测到 Seedbox",
                "活动客户端存在 Seedbox 标识，请检查流量统计。",
            )
        except Exception as exc:
            try:
                self.record_message(
                    source="Bark 推送",
                    event_type="bark_seedbox_failed",
                    severity="error",
                    title="Seedbox Bark 推送失败",
                    message=str(exc) or type(exc).__name__,
                    error_type=type(exc).__name__,
                )
            except Exception:
                pass

    @staticmethod
    def _send_bark_notification(
        values: dict[str, Any],
        title: str,
        body_text: str,
    ) -> None:
        api_key = str(values.get("bark_api_key", "")).strip()
        if not api_key:
            raise WebAppError("请先设置 Bark API Key")
        endpoint = f"https://api.day.app/{urllib.parse.quote(api_key, safe='')}"
        body = urllib.parse.urlencode({"title": title, "body": body_text}).encode("utf-8")
        request = urllib.request.Request(
            endpoint,
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            response_body = response.read(4096)
        try:
            result = json.loads(response_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            result = None
        if isinstance(result, dict) and "code" in result and str(result["code"]) != "200":
            raise WebAppError("Bark 返回了失败状态")

    def _notify_bark_account_info_failure(self, values: dict[str, Any]) -> None:
        if not (
            values.get("bark_enabled")
            and values.get("bark_account_info_failure_enabled")
            and str(values.get("bark_api_key", "")).strip()
        ):
            return
        try:
            self._send_bark_notification(
                values,
                "M-Team 账号信息读取失败",
                f"连续 {ACCOUNT_INFO_RETRY_COUNT + 1} 次请求失败，详情请查看网页通知中心。",
            )
        except Exception as exc:
            try:
                self.record_message(
                    source="Bark 推送",
                    event_type="bark_account_info_failure_failed",
                    severity="error",
                    title="账号信息失败通知发送失败",
                    message=str(exc) or type(exc).__name__,
                    error_type=type(exc).__name__,
                )
            except Exception:
                pass

    def _pause_all_tasks_for_seedbox(self, values: dict[str, Any]) -> None:
        try:
            qbit = self._bt_client(values)
            tasks = qbit.list_tasks()
            hashes = [str(task.get("hash") or "").strip() for task in tasks]
            hashes = [torrent_hash for torrent_hash in hashes if torrent_hash]
            if not hashes:
                return
            qbit.pause_torrents(hashes)
            self.record_message(
                source="Seedbox 检测",
                event_type="seedbox_auto_pause",
                severity="warning",
                title="检测到 Seedbox，已暂停全部任务",
                message="为避免下载流量被错误统计，已暂停 qBittorrent 中的全部任务。",
                payload={"paused_task_count": len(hashes)},
            )
        except Exception as exc:
            try:
                self.record_message(
                    source="Seedbox 检测",
                    event_type="seedbox_auto_pause_failed",
                    severity="error",
                    title="Seedbox 自动暂停任务失败",
                    message=str(exc) or type(exc).__name__,
                    error_type=type(exc).__name__,
                )
            except Exception:
                pass

    def public_settings(self) -> dict[str, Any]:
        return self.settings.public()

    def qbit_free_space(self) -> dict[str, Any]:
        values = self.settings.load()
        if not is_qbit_configured(values):
            return {"available": False}
        try:
            client = self._bt_client(values)
            client.test_connection()
            free_space = int(client.free_space())
        except Exception:
            return {"available": False}
        return {"available": True, "free_space_bytes": max(0, free_space)}

    def save_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        result = self.settings.update(payload)
        if result.get("seedbox_auto_pause_tasks") and "seedbox_auto_pause_tasks" in payload:
            with self._account_cache_lock:
                cached_account = dict(self._account_cache) if self._account_cache else None
            if cached_account is not None:
                self._handle_seedbox_detection(cached_account, result, force_pause=True)
        if result.get("brush_enabled"):
            self.brush.set_enabled(True)
        else:
            self.brush.set_enabled(False)
        self.brush.wake()
        if result.get("magic_enabled"):
            self.magic.set_enabled(True)
        else:
            self.magic.set_enabled(False)
        self.magic.wake()
        return result

    def setting_secret(self, name: str) -> dict[str, str]:
        if name not in SECRET_KEYS:
            raise WebAppError("未知的凭据字段", 404)
        return {"name": name, "value": str(self.settings.load().get(name, "") or "")}

    def reannounce_tasks(self, hashes: list[Any]) -> dict[str, Any]:
        if not isinstance(hashes, list) or not hashes:
            raise WebAppError("请至少选择一个任务")
        selected = list(dict.fromkeys(
            str(value).strip().lower() for value in hashes if str(value).strip()
        ))
        if not selected or len(selected) > 1000:
            raise WebAppError("一次最多可选择 1000 个任务")
        values = self.settings.load()
        if not is_qbit_configured(values):
            raise WebAppError("请先配置 qBittorrent")
        client = self._bt_client(values)
        client.test_connection()
        task_names = {
            str(task.get("hash", "")).strip().lower(): str(task.get("name", ""))
            for task in client.list_tasks()
            if str(task.get("hash", "")).strip()
        }
        missing = [torrent_hash for torrent_hash in selected if torrent_hash not in task_names]
        if missing:
            raise WebAppError("部分任务已不在 qBittorrent 列表中，请刷新后重试", 404)
        client.reannounce_torrents(selected)
        task_names_text = "、".join(
            task_names[torrent_hash] or torrent_hash[:12] for torrent_hash in selected
        )
        self._record_info_message(
            source="任务管理",
            event_type="manual_reannounce",
            title="已发送 tracker reannounce 请求",
            message=f"已为 {len(selected)} 个任务重新汇报 tracker：{task_names_text}",
            payload={
                "hashes": selected,
                "task_names": [task_names[torrent_hash] for torrent_hash in selected],
            },
        )
        return {"message": f"已为 {len(selected)} 个任务发送 reannounce 请求", "hashes": selected}

    def _bt_client(self, values: dict[str, Any] | None = None):
        return ClientFactory.create(values or self.settings.load(), "qbittorrent")

    def _site_driver(self, values: dict[str, Any] | None = None):
        return SiteFactory.create(values or self.settings.load(), "mteams")

    def brush_status(self) -> dict[str, Any]:
        return self.brush.status()

    def messages(self, page: int = 1, page_size: int = 20, severity: str = "all") -> dict[str, Any]:
        values = self.settings.load()
        retention_days = max(0, int(values.get(
            "common_log_retention_days",
            values.get("brush_log_retention_days", 30),
        ) or 0))
        self.brush.state.purge_logs(retention_days)
        return self.brush.state.messages(page, page_size, severity)

    def message(self, message_id: int) -> dict[str, Any]:
        result = self.brush.state.message(message_id)
        if result is None:
            raise WebAppError("消息不存在", 404)
        return result

    def messages_after(self, message_id: int) -> list[dict[str, Any]]:
        return self.brush.state.messages_after(message_id)

    def latest_message_id(self) -> int:
        return self.brush.state.latest_message_id()

    def record_message(self, **values: Any) -> int:
        return self.brush.state.record_message(**values)

    def _record_info_message(
        self,
        *,
        source: str,
        event_type: str,
        title: str,
        message: str,
        payload: dict[str, Any] | None = None,
    ) -> None:
        try:
            self.record_message(
                source=source,
                event_type=event_type,
                severity="info",
                title=title,
                message=message,
                payload=payload,
            )
        except Exception:
            pass  # Notification storage must not block a successful user operation.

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
        return self.brush.start_brush()

    def stop_brush(self) -> dict[str, Any]:
        return self.brush.set_enabled(False)

    def trigger_brush(self) -> dict[str, Any]:
        try:
            return self.brush.trigger()
        except WebAppError as exc:
            if exc.status == 409:
                try:
                    self.record_message(
                        source="刷流",
                        event_type="request_error",
                        severity="error",
                        title="刷流无法立即启动",
                        message=exc.message,
                        details="已有刷流任务正在运行",
                    )
                except Exception:
                    pass
            raise

    def magic_status(self) -> dict[str, Any]:
        return self.magic.status()

    def start_magic(self) -> dict[str, Any]:
        return self.magic.set_enabled(True)

    def stop_magic(self) -> dict[str, Any]:
        return self.magic.set_enabled(False)

    def trigger_magic(self) -> dict[str, Any]:
        return self.magic.trigger()

    def refresh_magic(self) -> dict[str, Any]:
        return self.magic.refresh()

    def preview_manual_magic(self, torrent_id: str) -> dict[str, Any]:
        return self.magic.preview_manual(torrent_id)

    def add_manual_magic(
        self,
        torrent_id: str,
        confirmation_token: str = "",
        mode: str = "keep",
    ) -> dict[str, Any]:
        return self.magic.add_manual(torrent_id, confirmation_token, mode)

    def migrate_brush_category(self, category: str) -> dict[str, Any]:
        return self.brush.migrate_category(category)

    def test_service(self, service: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        values = self.settings.resolve_request(payload)
        if service == "bark":
            self._send_bark_notification(
                values,
                "mt-helper Bark 测试推送",
                "Bark 测试推送成功。",
            )
            return {"message": "Bark 测试推送已发送"}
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

    def list_tasks(self, page: int = 1, page_size: int = 20, group: str | None = None) -> dict[str, Any]:
        page = max(1, int(page))
        page_size = min(100, max(1, int(page_size)))
        values = self.settings.load()
        if not is_qbit_configured(values):
            group_name = str(group or "").strip().lower()
            return {
                "items": [],
                "brush_items": [],
                "magic_items": [],
                "other_items": [],
                "brush_total": 0,
                "magic_total": 0,
                "other_total": 0,
                "page": page,
                "page_size": page_size,
                "total": 0,
                "total_pages": 0,
                "group": group_name or "all",
                "qbit_status": {"configured": False, "connected": False, "stats_available": False},
            }
        client = self._bt_client(values)
        connection = client.test_connection()
        tasks = sorted(client.list_tasks(), key=lambda item: item.get("added_on", 0), reverse=True)
        qbit_status: dict[str, Any] = {
            "configured": True,
            "connected": True,
            "version": str(getattr(connection, "version", "") or ""),
            "stats_available": False,
            "task_counts_available": True,
            "seeds": sum(max(0, to_int(task.get("num_seeds"))) for task in tasks),
            "peers": sum(max(0, to_int(task.get("num_leechs"))) for task in tasks),
        }
        transfer_info = getattr(client, "transfer_info", None)
        if callable(transfer_info):
            try:
                transfer = transfer_info()
                qbit_status.update({
                    "stats_available": True,
                    "connection_status": str(transfer.get("connection_status", "") or ""),
                    "upload_speed": to_int(transfer.get("up_info_speed")),
                    "download_speed": to_int(transfer.get("dl_info_speed")),
                    "uploaded": to_int(transfer.get("up_info_data")),
                    "downloaded": to_int(transfer.get("dl_info_data")),
                })
            except Exception:
                # Keep task management available if this qBittorrent version or
                # proxy does not expose global transfer statistics.
                pass
        brush_hashes = self.brush.tracked_hashes(tasks)
        magic_sync = self.magic.state.reconcile(tasks, healthy=True)
        for removed in magic_sync["removed"]:
            if removed.get("qbit_hash"):
                self.magic.note_removed_hash(str(removed["qbit_hash"]))
        magic_hashes = magic_sync["active_hashes"]
        brush_records = self.brush.record_map()
        magic_records = self.magic.state.record_map()
        replacement_records = self.magic.state.replacement_rows(limit=500)
        replacements_by_hash: dict[str, dict[str, Any]] = {}
        for replacement in replacement_records:
            for key in ("old_hash", "new_hash"):
                torrent_hash = str(replacement.get(key, "") or "").strip().lower()
                if torrent_hash:
                    replacements_by_hash.setdefault(torrent_hash, replacement)

        def view(item: dict[str, Any], origin: str) -> dict[str, Any]:
            torrent_hash = str(item.get("hash", "")).lower()
            record = magic_records.get(torrent_hash) if origin == "magic" else brush_records.get(torrent_hash)
            replacement = replacements_by_hash.get(torrent_hash) if origin == "magic" else None
            return self._task_view(
                item,
                origin == "brush",
                record,
                origin == "magic",
                replacement,
            )

        brush_tasks = [item for item in tasks if str(item.get("hash", "")).lower() in brush_hashes]
        magic_tasks = [item for item in tasks if str(item.get("hash", "")).lower() in magic_hashes]
        managed_hashes = brush_hashes | magic_hashes
        other_tasks = [item for item in tasks if str(item.get("hash", "")).lower() not in managed_hashes]
        group_name = str(group or "").strip().lower()
        grouped_tasks = {
            "brush": brush_tasks,
            "magic": magic_tasks,
            "other": other_tasks,
        }
        selected_tasks = grouped_tasks.get(group_name, tasks)
        total = len(selected_tasks)
        start = (page - 1) * page_size
        items = [view(
            item,
            "magic" if str(item.get("hash", "")).lower() in magic_hashes
            else "brush" if str(item.get("hash", "")).lower() in brush_hashes
            else "other",
        )
                 for item in selected_tasks[start:start + page_size]]
        return {
            "items": items,
            "brush_items": [view(item, "brush") for item in brush_tasks],
            "magic_items": [view(item, "magic") for item in magic_tasks],
            "other_items": [view(item, "other") for item in other_tasks],
            "brush_total": len(brush_tasks),
            "magic_total": len(magic_tasks),
            "other_total": len(other_tasks),
            "page": page,
            "page_size": page_size,
            "total": total,
            "total_pages": (total + page_size - 1) // page_size if total else 0,
            "group": group_name or "all",
            "qbit_status": qbit_status,
        }

    def list_categories(self) -> list[dict[str, Any]]:
        values = self.settings.load()
        if not is_qbit_configured(values):
            return []
        client = self._bt_client(values)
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
        values = self.settings.load()
        if not is_mt_configured(values):
            return {"items": []}
        return {"items": self._site_driver(values).get_active_examinations()}

    def account_info(self, *, force_refresh: bool = False) -> dict[str, Any]:
        values = self.settings.load()
        key = self._account_settings_key(values)
        now = time.monotonic()
        with self._account_cache_lock:
            cache_is_current = self._account_cache is not None and self._account_cache_key == key
            cache_is_fresh = (
                cache_is_current
                and now - self._account_cache_updated_at < ACCOUNT_CACHE_INTERVAL_SECONDS
            )
            cached = dict(self._account_cache) if cache_is_current and self._account_cache else None
            recent_error = (
                self._account_cache_error
                if self._account_cache_error_key == key
                and now - self._account_cache_attempted_at < ACCOUNT_CACHE_INTERVAL_SECONDS
                else None
            )
        if force_refresh:
            try:
                cached = self._fetch_account_info(force=True)
            except Exception as exc:
                self._record_account_refresh_error(exc)
                raise
        elif not cache_is_fresh and not recent_error:
            try:
                cached = self._fetch_account_info(force=False)
            except Exception as exc:
                self._record_account_refresh_error(exc)
                if cached is None:
                    raise
        elif cached is None and recent_error:
            raise WebAppError(recent_error, 502)

        magic_status = self.magic.status()
        snapshot = magic_status.get("snapshot") or {}
        hourly = snapshot.get("site_final_bs") if snapshot.get("site_final_bs") is not None else 0.0
        info = dict(cached if cached is not None else self._empty_account_info())
        if snapshot.get("site_final_bs") is not None:
            info["hourly_bonus"] = snapshot.get("site_final_bs")
        return info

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
                existing_name = existing.get("name", name)
                self._record_info_message(
                    source="任务管理",
                    event_type="add_existing",
                    title="任务已存在",
                    message=f"qBittorrent 中已存在种子 {torrent_id}",
                    payload={"mteam_id": torrent_id, "name": existing_name},
                )
                return {"already_exists": True, "name": existing_name, "hash": existing.get("hash", "")}
        url = mt.get_download_url(torrent_id)
        response = qbit.add_torrent_url(url, selected_category, tags, name)
        if response and response.lower() not in {"ok.", "ok"} and not response.startswith("{"):
            raise ApiError(f"qBittorrent 添加任务返回异常：{response}")
        self._record_info_message(
            source="任务管理",
            event_type="added",
            title="添加任务",
            message=f"已将种子 {name} 添加到 qBittorrent",
            payload={"mteam_id": torrent_id, "name": name, "category": selected_category},
        )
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
        self.magic.state.update_category(torrent_hash.strip(), category.strip())
        self._record_info_message(
            source="任务管理",
            event_type="category_changed",
            title="任务分类已更新",
            message=f"已将任务 {torrent_hash} 的分类更新为 {category.strip() or '无分类'}",
            payload={"qbit_hash": torrent_hash.strip(), "category": category.strip()},
        )
        return {"message": "分类更新成功", "hash": torrent_hash, "category": category.strip()}

    def delete_task(self, torrent_hash: str, delete_files: bool) -> dict[str, Any]:
        if not torrent_hash.strip():
            raise WebAppError("任务 hash 不能为空")
        client = self._bt_client()
        client.test_connection()
        client.delete_torrent(torrent_hash.strip(), bool(delete_files))
        self.brush.remove_hash(torrent_hash.strip())
        self.magic.state.remove_hash(torrent_hash.strip())
        self.magic.note_removed_hash(torrent_hash.strip())
        self._record_info_message(
            source="任务管理",
            event_type="deleted",
            title="任务已删除",
            message=f"已发送删除任务请求：{torrent_hash}",
            payload={"qbit_hash": torrent_hash.strip(), "delete_files": bool(delete_files)},
        )
        return {"message": "任务删除请求已发送", "hash": torrent_hash, "delete_files": bool(delete_files)}

    @staticmethod
    def _task_view(
        task: dict[str, Any],
        is_brush: bool = False,
        record: dict[str, Any] | None = None,
        is_magic: bool = False,
        replacement: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        stored = record or {}
        discount = str(stored.get("discount", "") or "").upper()
        end_unix = WebBackend._discount_end_unix(stored)
        discount_expired = bool(
            discount and end_unix is not None and end_unix > 0 and time.time() > end_unix
        )
        result = {
            "hash": task.get("hash", ""),
            "is_brush": is_brush,
            "is_magic": is_magic,
            "origin": "magic" if is_magic else "brush" if is_brush else "other",
            "discount": discount,
            "discount_display": format_discount(discount) if discount else "",
            "discount_expired": discount_expired,
            # 存量分由实测上传效率算出，只有刷流服务追踪的任务才有；其它任务显示为空。
            # 候选用的 swarm 预测分和它不是同一个刻度，混进同一列会误导。
            "score": stored.get("score"),
            "local_a": stored.get("local_a") if is_magic else None,
            "magic_a_estimate": stored.get("candidate_a") if is_magic else None,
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
        if is_magic and replacement:
            current_hash = str(task.get("hash", "") or "").strip().lower()
            old_hash = str(replacement.get("old_hash", "") or "").strip().lower()
            result.update({
                "replacement_id": replacement.get("replacement_id"),
                "replacement_status": replacement.get("status", ""),
                "replacement_role": "old" if current_hash == old_hash else "new",
                "replacement_peer_mteam_id": (
                    replacement.get("new_mteam_id")
                    if current_hash == old_hash
                    else replacement.get("old_mteam_id")
                ),
                "replacement_failure_reason": replacement.get("failure_reason", ""),
                "replacement_old_local_a": replacement.get("old_local_a"),
                "replacement_new_local_a": replacement.get("new_local_a"),
                "replacement_verified_old_local_a": replacement.get("verified_old_local_a"),
                "replacement_verified_new_local_a": replacement.get("verified_new_local_a"),
                "replacement_delta_b_formula": replacement.get("delta_b_formula"),
                "replacement_density_gain_ratio": replacement.get("density_gain_ratio"),
                "replacement_size_delta_bytes": (
                    int(replacement.get("new_size_bytes", 0) or 0)
                    - int(replacement.get("old_size_bytes", 0) or 0)
                ),
                "replacement_validation_success_count": replacement.get("validation_success_count", 0),
            })
        return result

    @staticmethod
    def _discount_end_unix(stored: dict[str, Any]) -> float | None:
        value = stored.get("discount_end_unix")
        try:
            if value is not None and str(value).strip():
                return float(value)
        except (TypeError, ValueError):
            pass

        text = str(stored.get("free_end_at", "") or "").strip()
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.timestamp()
