"""Atomic persistence and validation of application settings."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import threading
from pathlib import Path
from typing import Any

from .errors import WebAppError
from .files import atomic_write_json
from .settings_schema import (
    BOOLEAN_SETTINGS,
    BARK_NOTIFICATION_LEVELS,
    BARK_NOTIFICATION_LEVEL_SETTINGS,
    COMMON_LEGACY_KEYS,
    DEFAULT_SETTINGS,
    DEFAULT_SETTINGS_PATH,
    FLOAT_SETTINGS,
    INTEGER_SETTINGS,
    SECRET_KEYS,
)

_LOCKS_GUARD = threading.Lock()
_LOCKS: dict[Path, Any] = {}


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

    def load(self) -> dict[str, Any]:
        with self._lock:
            try:
                stat = self.path.stat()
                signature = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
            except FileNotFoundError:
                signature = None
            if self._cached is not None and signature == self._signature:
                return dict(self._cached)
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
            self._apply_legacy_common_values(values, loaded)
            self._cached = values
            self._signature = signature
            return dict(values)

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
        with self._lock:
            return self._update_locked(payload)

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

        if values != previous or not self.path.is_file():
            self._save(values)
        return self.public()

    def _save(self, values: dict[str, Any]) -> None:
        with self._lock:
            atomic_write_json(self.path, values)
            self._cached = None
