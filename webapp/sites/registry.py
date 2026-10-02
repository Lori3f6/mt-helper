"""Registered site policies; instance IDs stay stable across upgrades."""

from __future__ import annotations

from typing import Any

from ..errors import WebAppError
from .base import SitePolicy


class SiteRegistry:
    _sites: dict[str, SitePolicy] = {}

    @classmethod
    def register(cls, site: SitePolicy) -> None:
        site_id = str(site.site_id).strip()
        if not site_id or site_id in cls._sites:
            raise ValueError(f"invalid or duplicate site ID: {site_id}")
        cls._sites[site_id] = site

    @classmethod
    def get(cls, site_id: str) -> SitePolicy:
        site = cls._sites.get(site_id)
        if site is None:
            raise WebAppError(f"未知站点：{site_id}", 404)
        return site

    @classmethod
    def configured(cls, values: dict[str, Any]) -> list[SitePolicy]:
        return [site for site in cls._sites.values() if site.account_configured(values)]
