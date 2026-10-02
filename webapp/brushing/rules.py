"""Tracker-independent eligibility rules over normalized, possibly unknown facts."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from ..drivers.base import TorrentCandidate
from ..formatting import format_bytes, format_discount
from ..sites.base import CandidateDecision
from .rss import parse_datetime


def evaluate_candidate(candidate: TorrentCandidate, values: dict[str, Any], now: datetime) -> CandidateDecision:
    from .policy import BrushPolicy

    reasons: list[str] = []
    cacheable: list[tuple[str, str]] = []
    def reject(message: str, condition: str | None = None):
        reasons.append(message)
        if condition:
            cacheable.append((condition, message))

    size = candidate.size_bytes
    minimum = int(float(values.get("brush_min_torrent_size_gb", 0) or 0) * 1024**3)
    maximum = int(float(values.get("brush_max_torrent_size_gb", 150) or 0) * 1024**3)
    if size is None:
        reject("缺少种子大小信息")
    else:
        reason = BrushPolicy._candidate_size_reason(size, minimum, maximum)
        if reason:
            reject(reason, "size" if size > 0 else None)

    publish_hours = float(values.get("brush_seed_publish_before_hours", 24) or 0)
    published = parse_datetime(candidate.published_at)
    if publish_hours > 0:
        if published is None:
            reject("发布时间未知，无法确认发布时间限制")
        elif (now - published).total_seconds() > publish_hours * 3600:
            age = (now - published).total_seconds() / 3600
            reject(f"发布时间超出限制（已发布 {age:.2f} 小时 > {publish_hours:g} 小时）", "publish_time")

    free_only = bool(values.get("brush_free_only", True))
    is_free = candidate.download_multiplier == 0
    if free_only:
        if candidate.download_multiplier is None:
            reject("缺少免费信息，无法确认种子免费")
        elif not is_free:
            reject("非免费", "free_status")
    end = parse_datetime(candidate.discount_end_at) if candidate.discount_end_status == "expires_at" else None
    free_hours = float(values.get("common_free_remaining_hours", values.get("brush_seed_free_time_hours", 8)) or 0)
    if is_free:
        if end and end <= now:
            reject("免费期已结束", "free_time")
        elif end and (end - now).total_seconds() < free_hours * 3600:
            remaining = max(0, (end - now).total_seconds() / 3600)
            reject(f"剩余免费时间不足（{remaining:.2f} 小时 < {free_hours:g} 小时）", "free_time")
        elif free_only and free_hours > 0 and end is None and candidate.discount_end_status != "unlimited":
            reject("免费结束时间未知，无法确认最低剩余免费时间")

    seeders, leechers = candidate.seeders, candidate.leechers
    swarm = f"{seeders if seeders is not None else '—'} 做种 / {leechers if leechers is not None else '—'} 下载"
    limit = float(values.get("brush_downloaders_to_seeders_ratio", 0) or 0)
    if limit > 0:
        if seeders is None or leechers is None:
            reject("缺少做种或下载人数，无法判断下载比例")
        else:
            # No downloaders means zero demand, including the empty swarm.
            ratio = leechers / seeders if seeders > 0 else float("inf") if leechers > 0 else 0.0
            if ratio < limit:
                reject(f"下载比例不足（{swarm}；下载/做种 {ratio:.3f} < {limit:g}）", "download_ratio")
            ratio_display = "∞" if ratio == float("inf") else f"{ratio:.3f}"
            swarm += f"，下载/做种 {ratio_display}（要求 ≥ {limit:g}）"

    summary = f"{format_discount(candidate.discount) if candidate.discount else '优惠未知'}，大小 {format_bytes(size) if size is not None else '—'}；{swarm}，已通过筛选条件"
    return CandidateDecision(tuple(reasons), tuple(cacheable), summary, end)
