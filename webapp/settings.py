"""Atomic persistence and validation of application settings."""

from __future__ import annotations

import ipaddress
import copy
import json
import os
import re
import threading
import time
from uuid import uuid4
from urllib.parse import urlsplit
from pathlib import Path
from typing import Any

from .errors import WebAppError
from .files import atomic_write_json
from .torrent_directory import TorrentDirectory
from .settings_schema import (
    BOOLEAN_SETTINGS,
    BARK_NOTIFICATION_LEVELS,
    BARK_NOTIFICATION_LEVEL_SETTINGS,
    COMMON_LEGACY_KEYS,
    DEFAULT_SETTINGS,
    DEFAULT_SETTINGS_PATH,
    FLOAT_SETTINGS,
    GENERIC_BRUSH_DEFAULTS,
    GLOBAL_BARK_SETTING_KEYS,
    INTEGER_SETTINGS,
    MTEAM_SITE_SETTING_KEYS,
    NEXUSPHP_DEFAULTS,
    KAMEPT_DEFAULTS,
    SECRET_KEYS,
    env_proxy_url,
    is_docker_runtime,
)

_LOCKS_GUARD = threading.Lock()
_LOCKS: dict[Path, Any] = {}


def _validate_proxy_url(proxy_url: str) -> str:
    cleaned = str(proxy_url or "").strip()
    if not cleaned:
        return ""
    try:
        proxy = urlsplit(cleaned)
        valid_proxy = (
            proxy.scheme in {"http", "socks5"}
            and bool(proxy.hostname)
            and proxy.port is not None
            and 1 <= proxy.port <= 65535
            and proxy.username is None
            and proxy.password is None
            and proxy.path in {"", "/"}
            and not proxy.query
            and not proxy.fragment
            and not any(char.isspace() for char in cleaned)
            and "\\" not in cleaned
        )
    except ValueError:
        valid_proxy = False
    if not valid_proxy:
        raise WebAppError("代理地址须为不含凭据的 HTTP 或 SOCKS5 地址，并指定端口")
    return cleaned.rstrip("/")


def _apply_proxy_env(proxy_url: str) -> None:
    if is_docker_runtime():
        return
    cleaned = str(proxy_url or "").strip()
    if cleaned:
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            os.environ[key] = cleaned
        if not os.environ.get("NO_PROXY") and not os.environ.get("no_proxy"):
            os.environ["NO_PROXY"] = "localhost,127.0.0.1,::1"
            os.environ["no_proxy"] = "localhost,127.0.0.1,::1"
    else:
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            os.environ.pop(key, None)


class SettingsStore:
    """Persist web settings locally while never returning secret values."""

    def __init__(self, path: Path | None = None) -> None:
        configured_path = os.environ.get("WEB_SETTINGS_PATH")
        self.path = (
            Path(configured_path).expanduser()
            if configured_path
            else (path or DEFAULT_SETTINGS_PATH)
        )
        with _LOCKS_GUARD:
            self._lock = _LOCKS.setdefault(self.path.resolve(), threading.RLock())
        self._cached = None
        self._signature = None
        self.torrent_directory = TorrentDirectory()

    def load(self) -> dict[str, Any]:
        with self._lock:
            try:
                stat = self.path.stat()
                signature = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
            except FileNotFoundError:
                signature = None
            if self._cached is not None and signature == self._signature:
                return copy.deepcopy(self._cached)
            values = dict(DEFAULT_SETTINGS)
            loaded = {}
            if signature is not None:
                try:
                    loaded = json.loads(self.path.read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    raise WebAppError("设置文件无法读取，已保留原文件，请从备份恢复", 500) from exc
                if not isinstance(loaded, dict):
                    raise WebAppError("设置文件必须是 JSON 对象，已保留原文件", 500)
                values.update(
                    {key: value for key, value in loaded.items() if key in DEFAULT_SETTINGS}
                )
            if is_docker_runtime():
                values["common_proxy_url"] = env_proxy_url()
            elif "common_proxy_url" in loaded:
                _apply_proxy_env(str(values.get("common_proxy_url") or ""))
            else:
                values["common_proxy_url"] = env_proxy_url()
            sites = loaded.get("site_configs")
            migrate_legacy = signature is not None and sites is None
            if sites is None:
                self._apply_legacy_common_values(values, loaded)
            if sites is not None and not isinstance(sites, dict):
                raise WebAppError("站点配置格式无效，已保留原文件", 500)
            if sites is None:
                sites = {
                    "mteam-default": {
                        "site_id": "mteam-default", "adapter_type": "mteams",
                        "name": "M-Team",
                        "settings": {key: values[key] for key in MTEAM_SITE_SETTING_KEYS},
                    }
                }
            else:
                sites = copy.deepcopy(sites)
                mteam = sites.get("mteam-default")
                if not isinstance(mteam, dict):
                    raise WebAppError("M-Team 站点配置缺失，已保留原文件", 500)
                site_settings = mteam.get("settings")
                if not isinstance(site_settings, dict):
                    raise WebAppError("M-Team 设置格式无效，已保留原文件", 500)
                values.update({key: value for key, value in site_settings.items() if key in MTEAM_SITE_SETTING_KEYS})
            migrated_bark = self._migrate_bark_globals(values, loaded, sites)
            migrated_adapter = False
            for site in sites.values():
                if site.get("adapter_type") == "nexusphp" and not site.get("deleted"):
                    host = urlsplit(str(site.get("settings", {}).get("nexusphp_url") or "")).hostname
                    if host and host.lower() in {"kamept.com", "www.kamept.com"}:
                        site["adapter_type"] = "kamept"
                        site["settings"].setdefault("kamept_user_id", "")
                        migrated_adapter = True
            values["site_configs"] = sites
            if sites is not None and not migrate_legacy:
                self._apply_legacy_common_values(values, loaded)
            if migrate_legacy or migrated_adapter or migrated_bark:
                backup = self.path.with_name(f"{self.path.name}.pre-sites-{time.time_ns()}.bak")
                descriptor = os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                with os.fdopen(descriptor, "wb") as handle:
                    handle.write(self.path.read_bytes())
                atomic_write_json(
                    self.path,
                    {key: value for key, value in values.items()
                     if key not in MTEAM_SITE_SETTING_KEYS},
                )
                stat = self.path.stat()
                signature = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
            self._cached = values
            self._signature = signature
            return copy.deepcopy(values)

    @staticmethod
    def _migrate_bark_globals(values, loaded, sites) -> bool:
        """Move the shared Bark transport out of legacy site settings, with a backup."""
        if not any(GLOBAL_BARK_SETTING_KEYS & site.get('settings', {}).keys() for site in sites.values()):
            return False
        active = [site for site in sites.values() if not site.get('deleted')]
        if 'bark_enabled' not in loaded:
            values['bark_enabled'] = any(site['settings'].get('bark_enabled', False) for site in active)
        if 'bark_api_key' not in loaded and not str(values.get('bark_api_key') or '').strip():
            # Prefer the original M-Team key, then a previously enabled site.
            candidates = sorted(active, key=lambda site: (
                site['site_id'] != 'mteam-default', not site['settings'].get('bark_enabled', False),
            ))
            values['bark_api_key'] = next((str(site['settings'].get('bark_api_key') or '').strip()
                                          for site in candidates if str(site['settings'].get('bark_api_key') or '').strip()), '')
        for site in sites.values():
            settings = site['settings']
            if settings.get('bark_enabled') is False:
                # An old disabled parent must not silently enable its children.
                for key in settings:
                    if key.startswith('bark_') and key.endswith('_enabled') and key != 'bark_enabled':
                        settings[key] = False
            for key in GLOBAL_BARK_SETTING_KEYS:
                settings.pop(key, None)
        values.update({key: value for key, value in sites['mteam-default']['settings'].items()
                       if key in MTEAM_SITE_SETTING_KEYS})
        return True

    @staticmethod
    def _apply_legacy_common_values(values: dict[str, Any], loaded: dict[str, Any]) -> None:
        """Expose common settings when an older file only has feature keys."""

        for common_key, legacy_keys in COMMON_LEGACY_KEYS.items():
            if common_key in MTEAM_SITE_SETTING_KEYS and "site_configs" in loaded:
                continue
            if common_key in loaded:
                continue
            for legacy_key in legacy_keys:
                if legacy_key in loaded:
                    values[common_key] = loaded[legacy_key]
                    break

    def public(self) -> dict[str, Any]:
        values = self.load()
        result = {key: value for key, value in values.items() if key not in SECRET_KEYS}
        result.pop("site_configs", None)
        result["secret_status"] = {
            key: bool(str(values.get(key, "")).strip()) for key in sorted(SECRET_KEYS)
        }
        result["torrent_directory_status"] = self.torrent_directory.status(
            str(values.get("common_torrent_dir", values.get("brush_torrent_dir", "")))
        )
        result["runtime_in_docker"] = is_docker_runtime()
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
        with self._lock:
            return self._update_locked(payload)

    def set_brush_enabled(
        self, enabled: bool, *, site_ids: tuple[str, ...] = ("mteam-default",)
    ) -> dict[str, bool]:
        """Persist service switches together without validating unrelated settings."""
        with self._lock:
            values = self.load()
            previous = {}
            for site_id in site_ids:
                site = values["site_configs"].get(site_id)
                if site is None or site.get("deleted", False):
                    raise WebAppError("站点不存在", 404)
                key = "brush_enabled" if site["adapter_type"] == "mteams" else "enabled"
                previous[site_id] = bool(site["settings"].get(key, False))
                site["settings"][key] = bool(enabled)
                if site_id == "mteam-default":
                    values["brush_enabled"] = bool(enabled)
            if any(value != bool(enabled) for value in previous.values()) or not self.path.is_file():
                self._save(values)
            return previous

    def _update_locked(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise WebAppError("设置内容必须是 JSON 对象")
        previous = self.load()
        values = dict(previous)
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
            elif key in BARK_NOTIFICATION_LEVEL_SETTINGS:
                level = str(value).strip()
                if level not in BARK_NOTIFICATION_LEVELS:
                    raise WebAppError(f"{key} 不是有效的 Bark 通知级别")
                values[key] = level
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

        if is_docker_runtime():
            values["common_proxy_url"] = env_proxy_url()
        elif "common_proxy_url" in payload:
            values["common_proxy_url"] = _validate_proxy_url(str(values.get("common_proxy_url") or ""))
            _apply_proxy_env(values["common_proxy_url"])

        web_host = str(values.get("web_host", "")).strip()
        if not web_host:
            raise WebAppError("网页监听地址不能为空")
        if any(char in web_host for char in "\r\n"):
            raise WebAppError("网页监听地址不能包含换行")
        if ":" in web_host:
            try:
                ipaddress.IPv6Address(web_host)
            except ValueError as exc:
                raise WebAppError("IPv6 监听地址格式无效，请填写有效的 IPv6 地址") from exc
        elif all(char in "0123456789." for char in web_host):
            try:
                ipaddress.IPv4Address(web_host)
            except ValueError as exc:
                raise WebAppError(
                    "IPv4 监听地址格式无效，请填写完整地址，例如 192.168.1.10"
                ) from exc
        else:
            hostname = web_host[:-1] if web_host.endswith(".") else web_host
            labels = hostname.split(".")
            valid_hostname = (
                len(hostname) <= 253
                and all(
                    0 < len(label) <= 63
                    and re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?", label)
                    for label in labels
                )
            )
            if not valid_hostname:
                raise WebAppError("网页监听地址格式无效，请填写 IP 地址或有效的主机名")
        values["web_host"] = web_host

        subnet_text = str(values.get("web_allowed_subnets", "")).strip()
        subnet_tokens = [
            token.strip() for token in subnet_text.replace("\n", ",").split(",") if token.strip()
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

        if values["site_configs"]["mteam-default"].get("deleted"):
            values["brush_enabled"] = False
            values["magic_enabled"] = False
            for key in ("mt_api_key", "mt_rss_url_brush", "mt_rss_url_movie"):
                values[key] = ""
        if values != previous or not self.path.is_file():
            values["site_configs"]["mteam-default"]["settings"] = {
                key: values[key] for key in MTEAM_SITE_SETTING_KEYS
            }
            self._save(values)
        return self.public()

    def site_configs(self, *, include_secrets: bool = False) -> list[dict[str, Any]]:
        sites = self.load()["site_configs"]
        return [copy.deepcopy(site) if include_secrets else self._public_site(site)
                for site in sites.values() if not site.get("deleted", False)]

    def create_site(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if not isinstance(payload, dict):
                raise WebAppError("站点内容必须是 JSON 对象")
            adapter_type = str(payload.get("adapter_type") or "nexusphp").strip()
            if adapter_type not in {"mteams", "generic", "nexusphp", "kamept"}:
                raise WebAppError("站点类型只支持 KamePT、NexusPHP、M-Team 或通用 RSS")
            name = self._site_name(payload.get("name"))
            values = self.load()
            if any(not site.get("deleted", False) and site.get("name", "").casefold() == name.casefold()
                   for site in values["site_configs"].values()):
                raise WebAppError("站点名称已存在")
            site_id = f"site-{uuid4().hex[:12]}"
            defaults = (
                {key: DEFAULT_SETTINGS[key] for key in MTEAM_SITE_SETTING_KEYS}
                if adapter_type == "mteams" else dict(
                    KAMEPT_DEFAULTS if adapter_type == "kamept" else NEXUSPHP_DEFAULTS if adapter_type == "nexusphp" else GENERIC_BRUSH_DEFAULTS
                )
            )
            if adapter_type == "mteams":
                defaults["mt_api_key"] = ""
                defaults["mt_rss_url_brush"] = ""
                defaults["mt_rss_url_movie"] = ""
                defaults["brush_enabled"] = False
                defaults["brush_tags"] = name
                defaults["brush_category"] = "刷流"
            else:
                defaults["qbit_tag"] = name
            settings = self._validate_site_settings(adapter_type, defaults, payload.get("settings", {}))
            self._check_site_tag(values["site_configs"], site_id, adapter_type, settings)
            values["site_configs"][site_id] = {
                "site_id": site_id, "adapter_type": adapter_type,
                "name": name, "settings": settings,
            }
            self._save(values)
            return self._public_site(values["site_configs"][site_id])

    def save_site_cookie(self, site_id: str, cookie: str, *, expected_cookie: str, expected_url: str) -> bool:
        """Compare-and-swap session cookies; never overwrite a newer manual edit."""
        if not cookie or any(character in cookie for character in "\r\n"):
            return False
        with self._lock:
            values = self.load()
            site = values["site_configs"].get(site_id)
            if not site or site.get("deleted") or site["adapter_type"] not in {"nexusphp", "kamept"}:
                return False
            settings = site["settings"]
            if (not settings.get("nexusphp_auto_refresh_cookie", True)
                or settings.get("nexusphp_cookie", "") != expected_cookie
                or str(settings.get("nexusphp_url") or "").rstrip("/") != expected_url.rstrip("/")):
                return False
            if cookie != expected_cookie:
                settings["nexusphp_cookie"] = cookie
                self._save(values)
            return True

    def delete_site(self, site_id: str) -> None:
        with self._lock:
            values = self.load()
            site = values["site_configs"].get(site_id)
            if site is None or site.get("deleted", False):
                raise WebAppError("站点不存在", 404)
            # Keep identity for task ownership and historical databases, but
            # remove credentials and all connection settings.
            site["deleted"] = True
            site["settings"] = {}
            if site_id == "mteam-default":
                site["settings"] = {key: DEFAULT_SETTINGS[key] for key in MTEAM_SITE_SETTING_KEYS}
                for key in ("mt_api_key", "mt_rss_url_brush", "mt_rss_url_movie"):
                    site["settings"][key] = ""
                site["settings"].update(brush_enabled=False, magic_enabled=False)
                values.update(site["settings"])
                values["magic_enabled"] = False
            self._save(values)

    def update_site(self, site_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            values = self.load()
            site = values["site_configs"].get(site_id)
            if not isinstance(site, dict) or site.get("deleted", False):
                raise WebAppError("站点不存在", 404)
            if not isinstance(payload, dict):
                raise WebAppError("站点内容必须是 JSON 对象")
            if "name" in payload:
                name = self._site_name(payload["name"])
                if site_id == "mteam-default" and name != "M-Team":
                    raise WebAppError("默认 M-Team 站点不能重命名")
                if any(other_id != site_id and other.get("name", "").casefold() == name.casefold()
                       for other_id, other in values["site_configs"].items()):
                    raise WebAppError("站点名称已存在")
                site["name"] = name
            site["settings"] = self._validate_site_settings(
                site["adapter_type"], site["settings"], payload.get("settings", {})
            )
            self._check_site_tag(values["site_configs"], site_id, site["adapter_type"], site["settings"])
            if site_id == "mteam-default":
                values.update(site["settings"])
            self._save(values)
            return self._public_site(site)

    @staticmethod
    def _site_name(value: Any) -> str:
        name = str(value or "").strip()
        if not name or len(name) > 80 or any(char in name for char in "\r\n"):
            raise WebAppError("站点名称须为 1–80 个字符且不能包含换行")
        return name

    @staticmethod
    def _public_site(site: dict[str, Any]) -> dict[str, Any]:
        item = copy.deepcopy(site)
        defaults = (DEFAULT_SETTINGS if site["adapter_type"] == "mteams" else
                    KAMEPT_DEFAULTS if site["adapter_type"] == "kamept" else
                    NEXUSPHP_DEFAULTS if site["adapter_type"] == "nexusphp" else GENERIC_BRUSH_DEFAULTS)
        visible_defaults = {key: value for key, value in defaults.items()
                            if site["adapter_type"] != "mteams" or key in MTEAM_SITE_SETTING_KEYS}
        item["settings"] = {
            key: value for key, value in {**visible_defaults, **item["settings"]}.items()
            if key not in SECRET_KEYS
        }
        item["secret_status"] = {
            key: bool(str(site["settings"].get(key, "")).strip())
            for key in SECRET_KEYS if key in site["settings"]
        }
        return item

    @staticmethod
    def _check_site_tag(
        sites: dict[str, Any], site_id: str, adapter_type: str, settings: dict[str, Any]
    ) -> None:
        tag = str(settings.get("qbit_tag") if adapter_type != "mteams"
                  else settings.get("brush_tags", "")).strip()
        if site_id != "mteam-default" and (not tag or "," in tag or any(c in tag for c in "\r\n")):
            raise WebAppError("每个站点须使用一个独立的 qBittorrent 标签")
        tags = {value.strip() for value in tag.split(",") if value.strip()}
        for other_id, other in sites.items():
            if other_id == site_id or other.get("deleted", False):
                continue
            other_settings = other.get("settings", {})
            other_tag = str(other_settings.get("qbit_tag") if other.get("adapter_type") != "mteams"
                            else other_settings.get("brush_tags", "")).strip()
            if tags & {value.strip() for value in other_tag.split(",") if value.strip()}:
                raise WebAppError(f"qBittorrent 标签已被站点 {other.get('name')} 使用")

    @staticmethod
    def _validate_site_settings(
        adapter_type: str, previous: dict[str, Any], patch: Any
    ) -> dict[str, Any]:
        if not isinstance(patch, dict):
            raise WebAppError("站点设置必须是 JSON 对象")
        defaults = ({key: DEFAULT_SETTINGS[key] for key in MTEAM_SITE_SETTING_KEYS}
                    if adapter_type == "mteams" else
                    KAMEPT_DEFAULTS if adapter_type == "kamept" else NEXUSPHP_DEFAULTS if adapter_type == "nexusphp" else GENERIC_BRUSH_DEFAULTS)
        allowed = defaults.keys()
        unknown = set(patch) - set(allowed)
        if unknown:
            raise WebAppError(f"未知站点设置：{', '.join(sorted(unknown))}")
        result = {**defaults, **previous}
        for key, value in patch.items():
            if key in BOOLEAN_SETTINGS or key in {"enabled", "free_only", "delete_unfinished_not_free", "nexusphp_auto_refresh_cookie"}:
                result[key] = bool(value)
            elif key in INTEGER_SETTINGS or key in {"interval_seconds", "publish_before_hours", "max_unfinished_downloads", "free_remaining_hours", "nexusphp_timeout_seconds", "nexusphp_cookie_refresh_minutes"}:
                lower, upper = INTEGER_SETTINGS.get(key, {
                    "interval_seconds": (30, 86400),
                    "free_remaining_hours": (0, 720),
                    "nexusphp_timeout_seconds": (5, 120),
                    "nexusphp_cookie_refresh_minutes": (1, 1440),
                    "publish_before_hours": (0, 720),
                    "max_unfinished_downloads": (0, 1_000_000),
                }.get(key, (0, 1_000_000)))
                try:
                    number = int(value)
                except (TypeError, ValueError) as exc:
                    raise WebAppError(f"{key} 必须是整数") from exc
                if not lower <= number <= upper:
                    raise WebAppError(f"{key} 必须在 {lower} 到 {upper} 之间")
                result[key] = number
            elif key in FLOAT_SETTINGS or key in {"min_torrent_size_gb", "max_torrent_size_gb", "max_space_gb", "downloaders_to_seeders_ratio", "nexusphp_request_delay_seconds"}:
                lower, upper = FLOAT_SETTINGS.get(key, (0.1, 3600) if key == "nexusphp_request_delay_seconds" else (0, 1_000_000))
                try:
                    number = float(value)
                except (TypeError, ValueError) as exc:
                    raise WebAppError(f"{key} 必须是数字") from exc
                if not lower <= number <= upper:
                    raise WebAppError(f"{key} 必须在 {lower} 到 {upper} 之间")
                result[key] = number
            elif key in BARK_NOTIFICATION_LEVEL_SETTINGS:
                level = str(value).strip()
                if level not in BARK_NOTIFICATION_LEVELS:
                    raise WebAppError(f"{key} 不是有效的 Bark 通知级别")
                result[key] = level
            else:
                result[key] = str(value or "").strip()
        if adapter_type != "mteams":
            if result["min_torrent_size_gb"] > result["max_torrent_size_gb"]:
                raise WebAppError("最小种子大小不能大于最大种子大小")
            rss = str(result.get("rss_url", ""))
            if adapter_type == "generic" and (rss or result["enabled"]):
                try:
                    parsed = urlsplit(rss)
                    valid_rss = parsed.scheme in {"http", "https"} and bool(parsed.hostname)
                except ValueError:
                    valid_rss = False
                if not valid_rss:
                    raise WebAppError("请填写有效的 HTTP(S) RSS 地址")
            if adapter_type in {"nexusphp", "kamept"}:
                from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

                result["nexusphp_proxy_url"] = _validate_proxy_url(result["nexusphp_proxy_url"])
                url = result["nexusphp_url"]
                if url or result["enabled"]:
                    try:
                        parsed = urlsplit(url)
                        valid = (parsed.scheme in {"http", "https"} and bool(parsed.hostname)
                                 and not parsed.username and not parsed.password and not parsed.query
                                 and not parsed.fragment)
                        parsed.port
                    except ValueError:
                        valid = False
                    if not valid:
                        raise WebAppError("请填写不含凭据或查询参数的 HTTP(S) 站点地址")
                if adapter_type == "kamept":
                    uid = result["kamept_user_id"]
                    if uid and (not uid.isascii() or not uid.isdigit() or int(uid) <= 0):
                        raise WebAppError("KamePT 用户 ID 必须是正整数，留空自动读取本人 UID")
                if result["enabled"] and not result["nexusphp_cookie"]:
                    raise WebAppError("启用 NexusPHP 前请填写登录 Cookie")
                if any(c in result["nexusphp_cookie"] for c in "\r\n"):
                    raise WebAppError("Cookie 不能包含换行")
                path = result["nexusphp_torrents_path"]
                if not path.startswith("/") or path.startswith("//") or "\\" in path:
                    raise WebAppError("种子列表路径须为本站路径，例如 /torrents.php")
                try:
                    ZoneInfo(result["nexusphp_timezone"])
                except (ValueError, ZoneInfoNotFoundError) as exc:
                    raise WebAppError("站点时区无效，请填写 IANA 时区，例如 Asia/Shanghai") from exc
            if not result["qbit_tag"]:
                raise WebAppError("qBittorrent 标签不能为空")
        else:
            for low, high in (
                ("brush_min_torrent_size_gb", "brush_max_torrent_size_gb"),
                ("common_api_delay_min_seconds", "common_api_delay_max_seconds"),
            ):
                if float(result[low]) > float(result[high]):
                    raise WebAppError(f"{low} 不能大于 {high}")
        return result

    def _save(self, values: dict[str, Any]) -> None:
        with self._lock:
            stored = {key: value for key, value in values.items() if key not in MTEAM_SITE_SETTING_KEYS}
            atomic_write_json(self.path, stored)
            self._cached = None
