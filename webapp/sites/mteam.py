"""M-Team's identity, account configuration and brush eligibility rules."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ..drivers.base import TorrentCandidate
from ..drivers.mteams import DISCOUNT_MULTIPLIERS, MTeamsDriver
from .base import CandidateDecision

MTEAM_SITE_ID = "mteam-default"
MTEAM_FREE_DISCOUNTS = frozenset({"FREE", "_2X_FREE", "FREE_2X"})


@dataclass(frozen=True)
class MTeamSite:
    site_id: str = MTEAM_SITE_ID
    adapter_type: str = "mteams"
    label: str = "M-Team"
    supports_account: bool = True
    supports_examinations: bool = True
    supports_magic: bool = True
    supports_active_clients: bool = True
    supports_retention: bool = True

    def matches_task(self, task: dict[str, Any], values: dict[str, Any]) -> bool:
        if self.site_id == MTEAM_SITE_ID:
            task_tags = {item.strip() for item in str(task.get("tags") or "").split(",")}
            for site_id, site in values.get("site_configs", {}).items():
                if site_id == MTEAM_SITE_ID:
                    continue
                settings = site.get("settings", {})
                other_tag = str(settings.get("qbit_tag") or settings.get("brush_tags") or "").strip()
                if other_tag and other_tag in task_tags:
                    return False
            return True
        tag = str(values.get("brush_tags") or "").strip()
        return tag in {item.strip() for item in str(task.get("tags") or "").split(",")}

    def missing_brush_configuration(self, values: dict[str, Any]) -> list[str]:
        required = (
            ("mt_host", "M-Team API 地址"),
            ("mt_api_key", "M-Team API key"),
            ("mt_rss_url_brush", "刷流 RSS 地址"),
        )
        return [label for key, label in required if not str(values.get(key, "")).strip()]

    def brush_rss_url(self, values: dict[str, Any]) -> str:
        return str(values.get("mt_rss_url_brush") or "").strip()

    def parse_brush_rss(self, xml_text: str) -> list[dict[str, Any]]:
        from .mteam_rss import parse_rss_items

        return parse_rss_items(xml_text)

    def account_configured(self, values: dict[str, Any]) -> bool:
        return bool(str(values.get("mt_api_key") or "").strip())

    def account_cache_key(self, values: dict[str, Any]) -> tuple[str, ...]:
        return (self.site_id, str(values.get("mt_host") or ""), str(values.get("mt_api_key") or ""))

    def normalize_candidate(self, torrent_id: str, details: dict[str, Any]) -> TorrentCandidate:
        return MTeamsDriver.normalize_torrent(torrent_id, details)

    def discount_is_free(self, discount: str) -> bool | None:
        multipliers = DISCOUNT_MULTIPLIERS.get(str(discount or "").upper())
        return multipliers[0] == 0 if multipliers is not None else None

    def create_discount_refresh(self, runtime: Any) -> Any:
        from ..brushing.discounts import DiscountRefresh

        return DiscountRefresh(runtime)

    def evaluate_candidate(
        self, candidate: TorrentCandidate, values: dict[str, Any], now: datetime
    ) -> CandidateDecision:
        from ..brushing.rules import evaluate_candidate

        return evaluate_candidate(candidate, values, now)


MTEAM_SITE = MTeamSite()
