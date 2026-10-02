"""M-Team's identity, account configuration and brush eligibility rules."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from ..drivers.base import TorrentCandidate
from ..drivers.mteams import MTeamsDriver
from ..formatting import format_bytes, format_discount
from .base import CandidateDecision

MTEAM_SITE_ID = "mteam-default"
MTEAM_FREE_DISCOUNTS = frozenset({"FREE", "_2X_FREE", "FREE_2X"})
MTEAM_TIMEZONE = timezone(timedelta(hours=8))


def _parse_discount_end(value: str) -> datetime | None:
    from ..brushing.rss import parse_datetime

    return parse_datetime(value)


@dataclass(frozen=True)
class MTeamSite:
    site_id: str = MTEAM_SITE_ID
    adapter_type: str = "mteams"
    label: str = "M-Team"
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
        status = details.get("status") if isinstance(details.get("status"), dict) else {}
        discount = str(status.get("discount") or details.get("discount") or "").upper()
        download_multiplier, upload_multiplier = MTeamsDriver.discount_multipliers(discount)
        return TorrentCandidate(
            torrent_id=str(torrent_id),
            name=str(details.get("name") or details.get("smallDescr") or "未知名称"),
            size_bytes=int(details.get("size") or 0),
            discount=discount,
            download_multiplier=download_multiplier,
            upload_multiplier=upload_multiplier,
            seeders=int(status.get("seeders", details.get("seeders", 0)) or 0),
            leechers=int(status.get("leechers", details.get("leechers", 0)) or 0),
            discount_end_at=str(status.get("discountEndTime") or ""),
            raw=details,
        )

    def discount_is_free(self, discount: str) -> bool:
        return str(discount or "").upper() in MTEAM_FREE_DISCOUNTS

    def create_discount_refresh(self, runtime: Any) -> Any:
        from .mteam_discounts import DiscountRefresh

        return DiscountRefresh(runtime)

    def evaluate_candidate(
        self, candidate: TorrentCandidate, values: dict[str, Any], now: datetime
    ) -> CandidateDecision:
        from ..brushing.policy import BrushPolicy

        reasons: list[str] = []
        cacheable: list[tuple[str, str]] = []
        minimum = int(float(values.get("brush_min_torrent_size_gb", 0) or 0) * 1024**3)
        maximum = int(float(values.get("brush_max_torrent_size_gb", 0) or 0) * 1024**3)
        size_reason = BrushPolicy._candidate_size_reason(candidate.size_bytes, minimum, maximum)
        if size_reason:
            reasons.append(size_reason)
            if candidate.size_bytes > 0:
                cacheable.append(("size", size_reason))
        if not self.discount_is_free(candidate.discount):
            reasons.append("非免费")
            cacheable.append(("free_status", "非免费"))
        free_end = _parse_discount_end(candidate.discount_end_at)
        free_hours = int(values.get("common_free_remaining_hours", values.get("brush_seed_free_time_hours", 8)) or 0)
        if free_end and free_end <= now:
            reason = f"免费期已结束（{free_end.astimezone(MTEAM_TIMEZONE):%m-%d %H:%M} GMT+8）"
            reasons.append(reason)
            cacheable.append(("free_time", reason))
        elif free_end and (free_end - now).total_seconds() < free_hours * 3600:
            remaining = max(0, (free_end - now).total_seconds() / 3600)
            reason = f"剩余免费时间不足（{remaining:.2f} 小时 < {free_hours:g} 小时）"
            reasons.append(reason)
            cacheable.append(("free_time", reason))
        seeders, leechers = candidate.seeders, candidate.leechers
        swarm = f"{seeders} 做种 / {leechers} 下载"
        if seeders > 0:
            ratio = float("inf") if leechers == 0 else leechers / seeders
            limit = float(values.get("brush_downloaders_to_seeders_ratio", 1.0))
            if ratio < limit:
                reason = f"下载比例不足（{swarm}；下载/做种 {ratio:.3f} < {limit:g}）"
                reasons.append(reason)
                cacheable.append(("download_ratio", reason))
            ratio_display = "∞" if leechers == 0 else f"{ratio:.3f}"
            swarm += f"，下载/做种 {ratio_display}（要求 ≥ {limit:g}）"
        else:
            swarm += "，零做种免检下载比例"
        summary = f"{format_discount(candidate.discount)}，大小 {format_bytes(candidate.size_bytes)}；{swarm}，已通过筛选条件"
        return CandidateDecision(tuple(reasons), tuple(cacheable), summary, free_end)


MTEAM_SITE = MTeamSite()
