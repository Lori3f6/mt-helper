"""Magic candidates persistence."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from typing import Any

from .database import Repository, utc_now
from .values import _json


class MagicCandidates(Repository):
    def set_cooldown(
        self,
        mteam_id: str,
        cooldown_hours: int,
        reason: str,
        now_unix: float | None = None,
    ) -> None:
        torrent_id = str(mteam_id).strip()
        if not torrent_id:
            return
        current = time.time() if now_unix is None else float(now_unix)
        until = current + max(0, int(cooldown_hours)) * 60 * 60
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                INSERT INTO magic_cooldowns
                (mteam_id, cooldown_until, cooldown_until_unix, reason, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(mteam_id) DO UPDATE SET
                    cooldown_until = excluded.cooldown_until,
                    cooldown_until_unix = excluded.cooldown_until_unix,
                    reason = excluded.reason,
                    updated_at = excluded.updated_at
                """,
                (
                    torrent_id,
                    datetime.fromtimestamp(until, tz=UTC).isoformat(timespec="seconds"),
                    until,
                    str(reason),
                    utc_now(),
                ),
            )

    def is_in_cooldown(self, mteam_id: str, now_unix: float | None = None) -> bool:
        current = time.time() if now_unix is None else float(now_unix)
        with self._lock, self._connection() as connection:
            row = connection.execute(
                "SELECT cooldown_until_unix FROM magic_cooldowns WHERE mteam_id = ?",
                (str(mteam_id),),
            ).fetchone()
        return bool(row and float(row[0] or 0) > current)

    def cooldown_map(self, now_unix: float | None = None) -> dict[str, dict[str, Any]]:
        current = time.time() if now_unix is None else float(now_unix)
        with self._lock, self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM magic_cooldowns WHERE cooldown_until_unix > ?",
                (current,),
            ).fetchall()
        return {str(row["mteam_id"]): dict(row) for row in rows}

    def purge_expired_cooldowns(self, now_unix: float | None = None) -> int:
        current = time.time() if now_unix is None else float(now_unix)
        with self._lock, self._connection() as connection:
            cursor = connection.execute(
                "DELETE FROM magic_cooldowns WHERE cooldown_until_unix <= ?",
                (current,),
            )
            return int(cursor.rowcount)

    def upsert_candidate(self, candidate: dict[str, Any]) -> None:
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                INSERT INTO magic_candidates
                (mteam_id, name, created_at, size_bytes, discount, discount_end_at,
                 seeders, leechers, candidate_a_estimate, density, last_checked_at,
                 last_checked_unix, search_kind, cooldown_until, cooldown_until_unix,
                 failure_reason, source_page, predicted_seeders, raw_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(mteam_id) DO UPDATE SET
                    name = excluded.name,
                    created_at = excluded.created_at,
                    size_bytes = excluded.size_bytes,
                    discount = excluded.discount,
                    discount_end_at = excluded.discount_end_at,
                    seeders = excluded.seeders,
                    leechers = excluded.leechers,
                    candidate_a_estimate = excluded.candidate_a_estimate,
                    density = excluded.density,
                    last_checked_at = excluded.last_checked_at,
                    last_checked_unix = excluded.last_checked_unix,
                    search_kind = excluded.search_kind,
                    failure_reason = excluded.failure_reason,
                    source_page = excluded.source_page,
                    predicted_seeders = excluded.predicted_seeders,
                    raw_json = excluded.raw_json
                """,
                (
                    str(candidate.get("mteam_id", "")),
                    str(candidate.get("name", "")),
                    str(candidate.get("created_at", "")),
                    int(candidate.get("size_bytes", 0) or 0),
                    str(candidate.get("discount", "")).upper(),
                    str(candidate.get("discount_end_at", "")),
                    candidate.get("seeders"),
                    candidate.get("leechers"),
                    candidate.get("candidate_a_estimate"),
                    candidate.get("density"),
                    str(candidate.get("last_checked_at", utc_now())),
                    float(candidate.get("last_checked_unix", time.time())),
                    str(candidate.get("search_kind", "")),
                    str(candidate.get("cooldown_until", "")),
                    candidate.get("cooldown_until_unix"),
                    str(candidate.get("failure_reason", "")),
                    candidate.get("source_page"),
                    candidate.get("predicted_seeders"),
                    _json(candidate.get("raw", {})),
                ),
            )

    def update_candidate_failure(
        self, mteam_id: str, reason: str, cooldown_until_unix: float
    ) -> None:
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                UPDATE magic_candidates
                SET failure_reason = ?, cooldown_until = ?, cooldown_until_unix = ?,
                    last_checked_at = ?, last_checked_unix = ?
                WHERE mteam_id = ?
                """,
                (
                    str(reason),
                    datetime.fromtimestamp(cooldown_until_unix, tz=UTC).isoformat(
                        timespec="seconds"
                    ),
                    float(cooldown_until_unix),
                    utc_now(),
                    time.time(),
                    str(mteam_id),
                ),
            )

    def candidate_rows(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock, self._connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM magic_candidates
                ORDER BY candidate_a_estimate DESC, density DESC, size_bytes ASC, mteam_id ASC
                LIMIT ?
                """,
                (max(1, min(500, int(limit))),),
            ).fetchall()
        result = []
        now = time.time()
        cooldowns = self.cooldown_map(now)
        for row in rows:
            item = dict(row)
            cooldown = cooldowns.get(str(item.get("mteam_id", "")))
            item["cooldown_active"] = bool(
                (item.get("cooldown_until_unix") and float(item["cooldown_until_unix"]) > now)
                or cooldown
            )
            if cooldown:
                item["cooldown_until"] = cooldown["cooldown_until"]
                item["failure_reason"] = cooldown["reason"]
            try:
                item["raw"] = json.loads(item.get("raw_json", "{}"))
            except json.JSONDecodeError:
                item["raw"] = {}
            result.append(item)
        return result
