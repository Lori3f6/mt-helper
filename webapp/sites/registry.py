"""Registered site policies; instance IDs stay stable across upgrades."""

from __future__ import annotations

from typing import Any

from ..errors import WebAppError
from .base import SitePolicy


class SiteRegistry:
    _sites: dict[str, SitePolicy] = {}

    @classmethod
    def create(cls, site: dict[str, Any]) -> SitePolicy:
        # Lazy imports keep adapter modules independent of the composition root.
        from .generic import GenericSite
        from .mteam import MTeamSite
        policies = {"mteams": MTeamSite, "generic": GenericSite}
        if site["adapter_type"] == "nexusphp":
            from .nexusphp import NexusPHPPolicy
            policies["nexusphp"] = NexusPHPPolicy
        if site["adapter_type"] == "kamept":
            from .kamept import KamePTPolicy
            policies["kamept"] = KamePTPolicy
        policy = policies.get(site["adapter_type"])
        if policy is None:
            raise WebAppError(f"不支持的站点类型：{site['adapter_type']}")
        return policy(site_id=site["site_id"], label=site["name"])

    @staticmethod
    def capabilities(policy: SitePolicy) -> dict[str, bool]:
        return {
            "account": policy.supports_account,
            "examinations": policy.supports_examinations,
            "magic": policy.supports_magic,
            "active_clients": policy.supports_active_clients,
            "retention": policy.supports_retention,
        }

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
