"""Factories for selecting external service drivers."""

from __future__ import annotations

from typing import Any, Type

from ..cancellation import CancellationToken
from ..errors import WebAppError
from .base import BTClient, MagicDriver, SiteDriver
from .mteams import MTeamsDriver
from .qbittorrent import QBittorrentDriver


class ClientFactory:
    """Registry for BT clients. qBittorrent is the current default."""

    _drivers: dict[str, Type[BTClient]] = {
        "qbittorrent": QBittorrentDriver,
        "qbit": QBittorrentDriver,
    }

    @classmethod
    def register(cls, name: str, driver: Type[BTClient]) -> None:
        key = str(name).strip().lower()
        if not key:
            raise ValueError("driver name cannot be empty")
        cls._drivers[key] = driver

    @classmethod
    def create(
        cls,
        settings: dict[str, Any],
        name: str = "qbittorrent",
        *,
        cancellation: CancellationToken | None = None,
    ) -> BTClient:
        driver = cls._drivers.get(str(name).strip().lower())
        if driver is None:
            raise WebAppError(f"不支持的 BT 客户端：{name}")
        return (
            driver(settings, cancellation=cancellation)
            if cancellation is not None
            else driver(settings)
        )


class SiteFactory:
    """Registry for tracker site drivers. M-Team is the current default."""

    _drivers: dict[str, Type[SiteDriver]] = {
        "mteams": MTeamsDriver,
        "mteam": MTeamsDriver,
    }

    @classmethod
    def register(cls, name: str, driver: Type[SiteDriver]) -> None:
        key = str(name).strip().lower()
        if not key:
            raise ValueError("driver name cannot be empty")
        cls._drivers[key] = driver

    @classmethod
    def create(
        cls,
        settings: dict[str, Any],
        name: str = "mteams",
        *,
        cancellation: CancellationToken | None = None,
    ) -> SiteDriver:
        if str(name).strip().lower() == "nexusphp":
            from ..sites.nexusphp import NexusPHPDriver
            cls._drivers["nexusphp"] = NexusPHPDriver
        elif str(name).strip().lower() == "kamept":
            from ..sites.kamept import KamePTDriver
            cls._drivers["kamept"] = KamePTDriver
        elif str(name).strip().lower() == "generic":
            from ..sites.generic import GenericRSSClient
            cls._drivers["generic"] = GenericRSSClient
        driver = cls._drivers.get(str(name).strip().lower())
        if driver is None:
            raise WebAppError(f"不支持的站点驱动：{name}")
        return (
            driver(settings, cancellation=cancellation)
            if cancellation is not None
            else driver(settings)
        )


class MagicDriverFactory:
    """Registry for site-specific magic farming drivers."""

    _drivers: dict[str, Type[MagicDriver]] = {
        "mteams": MTeamsDriver,
        "mteam": MTeamsDriver,
    }

    @classmethod
    def register(cls, name: str, driver: Type[MagicDriver]) -> None:
        key = str(name).strip().lower()
        if not key:
            raise ValueError("driver name cannot be empty")
        cls._drivers[key] = driver

    @classmethod
    def create(
        cls,
        settings: dict[str, Any],
        name: str = "mteams",
        *,
        cancellation: CancellationToken | None = None,
    ) -> MagicDriver:
        driver = cls._drivers.get(str(name).strip().lower())
        if driver is None:
            raise WebAppError(f"不支持的刷魔站点驱动：{name}")
        return (
            driver(settings, cancellation=cancellation)
            if cancellation is not None
            else driver(settings)
        )
