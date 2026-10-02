"""The small contract shared by tracker-specific policies."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from ..drivers.base import TorrentCandidate


@dataclass(frozen=True)
class CandidateDecision:
    """A site policy's verdict and the individual reasons eligible for caching."""

    reasons: tuple[str, ...]
    cacheable_reasons: tuple[tuple[str, str], ...]
    summary: str
    discount_end: datetime | None = None


class SitePolicy(Protocol):
    site_id: str
    adapter_type: str
    label: str
    supports_examinations: bool
    supports_magic: bool
    supports_active_clients: bool
    supports_retention: bool

    def missing_brush_configuration(self, values: dict[str, Any]) -> list[str]: ...

    def brush_rss_url(self, values: dict[str, Any]) -> str: ...

    def parse_brush_rss(self, xml_text: str) -> list[dict[str, Any]]: ...

    def account_configured(self, values: dict[str, Any]) -> bool: ...

    def account_cache_key(self, values: dict[str, Any]) -> tuple[str, ...]: ...

    def normalize_candidate(self, torrent_id: str, details: dict[str, Any]) -> TorrentCandidate: ...

    def discount_is_free(self, discount: str) -> bool: ...

    def create_discount_refresh(self, runtime: Any) -> Any | None: ...

    def matches_task(self, task: dict[str, Any], values: dict[str, Any]) -> bool: ...

    def evaluate_candidate(
        self, candidate: TorrentCandidate, values: dict[str, Any], now: datetime
    ) -> CandidateDecision: ...
