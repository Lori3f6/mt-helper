"""Adopt verified qBittorrent duplicates without submitting another download."""
from __future__ import annotations

from typing import Any, Iterable

from ..drivers.base import TorrentCandidate
from ..errors import ApiError
from .rss import parse_datetime


def sync_existing_task(state, task: dict[str, Any], torrent_id: str, *,
                       candidate: TorrentCandidate | None = None,
                       owners: Iterable[dict[str, Any]] = ()) -> bool:
    torrent_hash = str(task.get('hash') or '').strip().lower()
    if not torrent_hash:
        raise ApiError('qBittorrent 重复任务缺少 hash，无法同步刷流记录')
    # A verified duplicate can already belong to another site or to magic farming.
    # Preserve that single ownership instead of silently moving it to this site.
    records = [*state.rows(), *owners]
    if any(str(row.get('qbit_hash') or '').lower() == torrent_hash for row in records):
        return False
    if state.has_id(torrent_id):
        return False
    deadline = parse_datetime(candidate.discount_end_at) if candidate else None
    state.record_added(
        mteam_id=torrent_id, qbit_hash=torrent_hash,
        name=str(task.get('name') or (candidate.name if candidate else '') or f'种子 {torrent_id}'),
        category=str(task.get('category') or ''),
        size_bytes=int(task.get('size') or task.get('total_size') or (candidate.size_bytes if candidate else 0) or 0),
        discount=candidate.discount if candidate else '',
        discount_end_unix=(deadline.timestamp() if deadline else
                           0.0 if candidate and candidate.discount_end_status == 'unlimited' else None),
        task=task,
    )
    return True
