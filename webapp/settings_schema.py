"""Setting names, defaults and validation ranges, independent of services."""

from __future__ import annotations

import os
import urllib.parse
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
# Source checkouts keep their established data path. Wheels must not write to
# site-packages; installed commands use a directory owned by the invoking user.
DEFAULT_DATA_PATH = (
    PROJECT_ROOT / "data"
    if (PROJECT_ROOT / "VERSION").is_file()
    else Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "mt-helper"
)
DEFAULT_SETTINGS_PATH = DEFAULT_DATA_PATH / "web_settings.json"
DEFAULT_BRUSH_DATABASE_PATH = DEFAULT_DATA_PATH / "brush_state.sqlite3"
ACCOUNT_CACHE_INTERVAL_SECONDS = 60
ACCOUNT_INFO_RETRY_COUNT = 3
ACCOUNT_INFO_RETRY_DELAY_SECONDS = 1
BARK_NOTIFICATION_LEVELS = frozenset({"critical", "timeSensitive", "active", "passive"})
BARK_NOTIFICATION_LEVEL_SETTINGS = frozenset(
    {
        "bark_seedbox_level",
        "bark_account_info_failure_level",
        "bark_brush_failure_level",
        "bark_download_complete_level",
        "bark_cookie_expired_level",
        "bark_examination_passed_level",
    }
)



def resolve_database_path(settings_path: Path | str | None = None) -> Path:
    settings = Path(settings_path or os.environ.get("WEB_SETTINGS_PATH") or DEFAULT_SETTINGS_PATH)
    return Path(
        os.environ.get("WEB_BRUSH_DATABASE_PATH") or settings.with_name("brush_state.sqlite3")
    ).expanduser()


SECRET_KEYS = frozenset(
    {
        "qbit_username",
        "qbit_password",
        "qbit_api_key",
        "mt_api_key",
        "nexusphp_cookie",
        "bark_api_key",
    }
)

BOOLEAN_SETTINGS = frozenset(
    {
        "qbit_verify_cert",
        "use_ipv6_download",
        "brush_enabled",
        "brush_free_only",
        "magic_enabled",
        "magic_replacement_enabled",
        "magic_allow_2x_free",
        "common_incomplete_timeout_same_as_free_time",
        "common_delete_unfinished_not_free",
        "common_auto_reannounce_enabled",
        "common_update_check_enabled",
        "seedbox_auto_pause_tasks",
        "bark_enabled",
        "bark_seedbox_enabled",
        "bark_account_info_failure_enabled",
        "bark_brush_failure_enabled",
        "bark_download_complete_enabled",
        "bark_cookie_expired_enabled",
        "bark_examination_passed_enabled",
        "brush_incomplete_timeout_same_as_free_time",
        "brush_delete_unfinished_not_free",
        "brush_check_tracker_status",
        "brush_rss_cache_enabled",
        "brush_rss_cache_free_status_enabled",
        "brush_rss_cache_download_ratio_enabled",
        "brush_rss_cache_free_time_enabled",
        "brush_rss_cache_size_enabled",
        "brush_rss_cache_publish_time_enabled",
        "brush_rss_cache_reset_daily",
        "brush_rss_cache_reset_on_start",
    }
)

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
    "common_brush_max_space_gb": (0, 1000000),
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
    return (
        str(Path(configured).expanduser())
        if configured
        else str(DEFAULT_DATA_PATH / "torrent-files")
    )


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


def env_proxy_url() -> str:
    """Return the configured proxy URL from standard environment variables."""
    for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        value = str(os.environ.get(key, "") or "").strip()
        if value:
            return value
    return ""


def is_docker_runtime() -> bool:
    """Return True when running inside a Docker container."""
    flag = str(os.environ.get("MT_HELPER_IN_DOCKER", "") or "").strip().lower()
    if flag in {"1", "true", "yes"}:
        return True
    if flag in {"0", "false", "no"}:
        return False
    return Path("/.dockerenv").exists()


DEFAULT_SETTINGS: dict[str, Any] = {
    "brush_free_only": True,
    "common_user_agent": os.environ.get("COMMON_USER_AGENT", DEFAULT_USER_AGENT),
    "common_proxy_url": env_proxy_url(),
    "common_update_check_enabled": (
        os.environ.get("WEB_COMMON_UPDATE_CHECK_ENABLED", "true").lower() == "true"
    ),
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
    "bark_seedbox_level": "timeSensitive",
    "bark_account_info_failure_enabled": False,
    "bark_account_info_failure_level": "active",
    "bark_brush_failure_enabled": False,
    "bark_brush_failure_level": "active",
    "bark_download_complete_enabled": False,
    "bark_download_complete_level": "passive",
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
    "brush_check_tracker_status": os.environ.get("WEB_BRUSH_CHECK_TRACKER_STATUS", "false").lower()
    == "true",
    "brush_candidate_reject_cache_minutes": int(
        os.environ.get("WEB_BRUSH_CANDIDATE_REJECT_CACHE_MINUTES", "480")
    ),
    "brush_rss_cache_enabled": os.environ.get("WEB_BRUSH_RSS_CACHE_ENABLED", "true").lower()
    != "false",
    "brush_rss_cache_free_status_enabled": os.environ.get(
        "WEB_BRUSH_RSS_CACHE_FREE_STATUS", "true"
    ).lower()
    != "false",
    "brush_rss_cache_download_ratio_enabled": os.environ.get(
        "WEB_BRUSH_RSS_CACHE_DOWNLOAD_RATIO", "false"
    ).lower()
    == "true",
    "brush_rss_cache_free_time_enabled": os.environ.get(
        "WEB_BRUSH_RSS_CACHE_FREE_TIME", "true"
    ).lower()
    != "false",
    "brush_rss_cache_size_enabled": os.environ.get(
        "WEB_BRUSH_RSS_CACHE_SIZE", "true"
    ).lower()
    != "false",
    "brush_rss_cache_publish_time_enabled": os.environ.get(
        "WEB_BRUSH_RSS_CACHE_PUBLISH_TIME", "false"
    ).lower()
    == "true",
    "brush_rss_cache_reset_daily": os.environ.get("WEB_BRUSH_RSS_CACHE_RESET_DAILY", "false").lower()
    != "false",
    "brush_rss_cache_reset_on_start": os.environ.get(
        "WEB_BRUSH_RSS_CACHE_RESET_ON_START", "true"
    ).lower()
    != "false",
    "brush_incomplete_timeout_same_as_free_time": os.environ.get(
        "WEB_BRUSH_INCOMPLETE_TIMEOUT_SAME_AS_FREE_TIME", "true"
    ).lower()
    == "true",
    "brush_delete_unfinished_not_free": os.environ.get(
        "WEB_BRUSH_DELETE_UNFINISHED_NOT_FREE", "true"
    ).lower()
    == "true",
    "brush_interval_seconds": int(os.environ.get("WEB_BRUSH_INTERVAL_SECONDS", "900")),
    "brush_category": os.environ.get("QBIT_CATEGORY", "刷流"),
    "brush_tags": os.environ.get("QBIT_TAGS", "M-Team"),
    "brush_save_path": os.environ.get("QBIT_SAVE_PATH", "/downloads"),
    "brush_torrent_dir": default_brush_torrent_dir(),
    "brush_min_torrent_size_gb": float(os.environ.get("MIN_TORRENT_SIZE_GB", "0.1")),
    "brush_max_torrent_size_gb": float(os.environ.get("MAX_TORRENT_SIZE_GB", "50")),
    "brush_seed_free_time_hours": int(os.environ.get("SEED_FREE_TIME_HOURS", "8")),
    "brush_seed_publish_before_hours": int(os.environ.get("SEED_PUBLISH_BEFORE_HOURS", "24")),
    "brush_incomplete_timeout_hours": int(
        os.environ.get("WEB_BRUSH_INCOMPLETE_TIMEOUT_HOURS", "8")
    ),
    "brush_downloaders_to_seeders_ratio": float(
        os.environ.get("DOWNLOADERS_TO_SEEDERS_RATIO", "1.0")
    ),
    "brush_disk_space_limit_gb": float(os.environ.get("DISK_SPACE_LIMIT_GB", "60")),
    "brush_max_space_gb": float(os.environ.get("WEB_BRUSH_MAX_SPACE_GB", "100")),
    "brush_max_unfinished_downloads": int(os.environ.get("MAX_UNFINISHED_DOWNLOADS", "50")),
    "brush_api_request_delay_min": float(os.environ.get("API_REQUEST_DELAY_MIN", "90")),
    "brush_api_request_delay_max": float(os.environ.get("API_REQUEST_DELAY_MAX", "120")),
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
    "brush_log_retention_days": int(os.environ.get("WEB_BRUSH_LOG_RETENTION_DAYS", "30")),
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
    "magic_max_site_snapshot_age_seconds": int(
        os.environ.get("WEB_MAGIC_MAX_SITE_SNAPSHOT_AGE", "600")
    ),
    "magic_transient_failure_retry_seconds": int(os.environ.get("WEB_MAGIC_RETRY_SECONDS", "300")),
    "magic_candidate_failure_cooldown_seconds": int(
        os.environ.get("WEB_MAGIC_CANDIDATE_COOLDOWN", "86400")
    ),
    "magic_stop_margin_bonus": float(os.environ.get("WEB_MAGIC_STOP_MARGIN", "0.5")),
    "magic_resume_gap_bonus": float(os.environ.get("WEB_MAGIC_RESUME_GAP", "1.0")),
    "magic_excess_pause_margin_bonus": float(os.environ.get("WEB_MAGIC_EXCESS_MARGIN", "1.0")),
    "magic_snapshot_interval_seconds": int(os.environ.get("WEB_MAGIC_SNAPSHOT_INTERVAL", "300")),
    "magic_candidate_refresh_seconds": int(os.environ.get("WEB_MAGIC_CANDIDATE_INTERVAL", "300")),
    "magic_history_candidate_interval_seconds": int(
        os.environ.get("WEB_MAGIC_HISTORY_INTERVAL", "900")
    ),
    "magic_max_space_gb": float(os.environ.get("WEB_MAGIC_MAX_SPACE_GB", "150")),
    "magic_min_free_space_gb": float(os.environ.get("WEB_MAGIC_MIN_FREE_SPACE_GB", "60")),
    "magic_replacement_enabled": os.environ.get("WEB_MAGIC_REPLACEMENT_ENABLED", "true").lower()
    == "true",
    "magic_replacement_reserve_gb": float(os.environ.get("WEB_MAGIC_REPLACEMENT_RESERVE_GB", "20")),
    "magic_replacement_min_delta_b": float(
        os.environ.get("WEB_MAGIC_REPLACEMENT_MIN_DELTA_B", "0.05")
    ),
    "magic_replacement_min_density_gain": float(
        os.environ.get("WEB_MAGIC_REPLACEMENT_MIN_DENSITY_GAIN", "0.15")
    ),
    "magic_replacement_max_size_delta_gb": float(
        os.environ.get("WEB_MAGIC_REPLACEMENT_MAX_SIZE_DELTA_GB", "20")
    ),
    "magic_replacement_max_size_growth_ratio": float(
        os.environ.get("WEB_MAGIC_REPLACEMENT_MAX_SIZE_GROWTH_RATIO", "0.5")
    ),
    "magic_replacement_cooldown_hours": int(
        os.environ.get("WEB_MAGIC_REPLACEMENT_COOLDOWN_HOURS", "72")
    ),
    "magic_replacement_verify_snapshots": int(
        os.environ.get("WEB_MAGIC_REPLACEMENT_VERIFY_SNAPSHOTS", "1")
    ),
    "magic_replacement_verify_timeout_seconds": int(
        os.environ.get("WEB_MAGIC_REPLACEMENT_VERIFY_TIMEOUT_SECONDS", "600")
    ),
    "common_max_total_tasks": int(os.environ.get("WEB_COMMON_MAX_TOTAL_TASKS", "500")),
    "common_brush_max_space_gb": float(os.environ.get("WEB_COMMON_BRUSH_MAX_SPACE_GB", "0")),
    "common_qbit_healthy_empty_confirmations": int(
        os.environ.get("WEB_COMMON_EMPTY_CONFIRMATIONS", "3")
    ),
    "common_api_delay_min_seconds": float(os.environ.get("WEB_COMMON_API_DELAY_MIN", "90")),
    "common_api_delay_max_seconds": float(os.environ.get("WEB_COMMON_API_DELAY_MAX", "120")),
    "common_min_free_space_gb": float(os.environ.get("WEB_COMMON_MIN_FREE_SPACE_GB", "60")),
    "common_save_path": os.environ.get(
        "WEB_COMMON_SAVE_PATH", os.environ.get("QBIT_SAVE_PATH", "/downloads")
    ),
    "common_torrent_dir": os.environ.get("WEB_COMMON_TORRENT_DIR", default_brush_torrent_dir()),
    "common_free_remaining_hours": int(os.environ.get("WEB_COMMON_FREE_REMAINING_HOURS", "8")),
    "common_incomplete_timeout_hours": int(
        os.environ.get("WEB_COMMON_INCOMPLETE_TIMEOUT_HOURS", "8")
    ),
    "common_incomplete_timeout_same_as_free_time": os.environ.get(
        "WEB_COMMON_INCOMPLETE_TIMEOUT_SAME_AS_FREE_TIME", "true"
    ).lower()
    == "true",
    "common_delete_unfinished_not_free": os.environ.get(
        "WEB_COMMON_DELETE_UNFINISHED_NOT_FREE", "true"
    ).lower()
    == "true",
    "common_stall_dl_timeout_minutes": int(
        os.environ.get("WEB_COMMON_STALL_DL_TIMEOUT_MINUTES", "10")
    ),
    "common_stall_dl_cooldown_hours": int(
        os.environ.get("WEB_COMMON_STALL_DL_COOLDOWN_HOURS", "8")
    ),
    "common_log_retention_days": int(os.environ.get("WEB_COMMON_LOG_RETENTION_DAYS", "30")),
}

# Site-owned fields are persisted under site_configs[mteam-default]. The
# runtime still receives flat aliases until its legacy M-Team code is retired.
GLOBAL_BARK_SETTING_KEYS = frozenset({"bark_enabled", "bark_api_key"})
MTEAM_SITE_SETTING_KEYS = frozenset(
    key for key in DEFAULT_SETTINGS
    if key.startswith(("mt_", "brush_", "bark_", "seedbox_"))
    or key in {"use_ipv6_download", "qbit_default_category", "qbit_default_tags"}
    or key in {
        "common_api_delay_min_seconds", "common_api_delay_max_seconds",
        "common_free_remaining_hours", "common_incomplete_timeout_hours",
        "common_incomplete_timeout_same_as_free_time", "common_delete_unfinished_not_free",
        "common_stall_dl_timeout_minutes", "common_stall_dl_cooldown_hours",
    }
) - GLOBAL_BARK_SETTING_KEYS

GENERIC_BRUSH_DEFAULTS: dict[str, Any] = {
    "rss_url": "",
    "qbit_tag": "",
    "qbit_category": "刷流",
    "enabled": False,
    "interval_seconds": 240,
    "min_torrent_size_gb": 0.1,
    "max_torrent_size_gb": 50.0,
    "max_space_gb": 100.0,
    "publish_before_hours": 24,
    "max_unfinished_downloads": 50,
    "free_only": True,
    "delete_unfinished_not_free": False,
    "free_remaining_hours": 0,
    "downloaders_to_seeders_ratio": 0.0,
}


NEXUSPHP_DEFAULTS: dict[str, Any] = {
    **{key: value for key, value in GENERIC_BRUSH_DEFAULTS.items() if key != "rss_url"},
    "delete_unfinished_not_free": True,
    "nexusphp_url": "",
    "nexusphp_cookie": "",
    "nexusphp_auto_refresh_cookie": True,
    "nexusphp_cookie_refresh_minutes": 15,
    "nexusphp_torrents_path": "/torrents.php",
    "nexusphp_timezone": "Asia/Shanghai",
    "nexusphp_proxy_url": "",
    "nexusphp_timeout_seconds": 30,
    "nexusphp_request_delay_seconds": 3.0,
    "bark_cookie_expired_enabled": False,
    "bark_cookie_expired_level": "active",
}

KAMEPT_DEFAULTS: dict[str, Any] = {
    **NEXUSPHP_DEFAULTS, "nexusphp_url": "https://kamept.com", "kamept_user_id": "",
    "bark_examination_passed_enabled": False,
    "bark_examination_passed_level": "active",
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
