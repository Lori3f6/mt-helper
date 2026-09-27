"""Persistent reannounce attempts and pending peer observations."""

from __future__ import annotations

from typing import Any

from .database import Repository, utc_now


class ReannounceStateStore(Repository):
    def auto_reannounce_states(self) -> dict[str, dict[str, Any]]:
        with self._lock, self._connection() as connection:
            rows = connection.execute("SELECT * FROM brush_auto_reannounce").fetchall()
        return {str(row["torrent_hash"]).lower(): dict(row) for row in rows}

    def save_auto_reannounce_state(
        self,
        torrent_hash: str,
        *,
        added_on: float,
        baseline_peers: int | None,
        attempts: int,
        next_attempt_at: float,
        stopped: bool = False,
    ) -> None:
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                INSERT INTO brush_auto_reannounce
                (torrent_hash, added_on, baseline_peers, attempts, next_attempt_at, stopped, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(torrent_hash) DO UPDATE SET
                    added_on = excluded.added_on,
                    baseline_peers = excluded.baseline_peers,
                    attempts = excluded.attempts,
                    next_attempt_at = excluded.next_attempt_at,
                    stopped = excluded.stopped,
                    updated_at = excluded.updated_at
                """,
                (
                    str(torrent_hash).lower(),
                    float(added_on),
                    baseline_peers,
                    max(0, int(attempts)),
                    float(next_attempt_at),
                    int(bool(stopped)),
                    utc_now(),
                ),
            )

    def mark_auto_reannounce_pending(
        self,
        torrent_hash: str,
        *,
        peer_count: int | None,
        attempt: int,
        pending_since: float,
        task_name: str,
    ) -> None:
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                UPDATE brush_auto_reannounce
                SET pending_peer_count = ?, pending_attempt = ?, pending_since = ?,
                    task_name = ?, updated_at = ?
                WHERE torrent_hash = ?
                """,
                (
                    peer_count,
                    max(1, int(attempt)),
                    float(pending_since),
                    str(task_name),
                    utc_now(),
                    str(torrent_hash).lower(),
                ),
            )

    def clear_auto_reannounce_pending(self, torrent_hash: str) -> None:
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                UPDATE brush_auto_reannounce
                SET pending_peer_count = NULL, pending_attempt = NULL, pending_since = NULL,
                    updated_at = ?
                WHERE torrent_hash = ?
                """,
                (utc_now(), str(torrent_hash).lower()),
            )

    def prune_auto_reannounce_states(self, active_hashes: set[str], older_than: float) -> None:
        normalized_hashes = {str(torrent_hash).lower() for torrent_hash in active_hashes}
        with self._lock, self._connection() as connection:
            rows = connection.execute(
                "SELECT torrent_hash, added_on FROM brush_auto_reannounce"
            ).fetchall()
            stale_hashes = [
                str(row["torrent_hash"])
                for row in rows
                if str(row["torrent_hash"]).lower() not in normalized_hashes
                or float(row["added_on"] or 0) < float(older_than)
            ]
            connection.executemany(
                "DELETE FROM brush_auto_reannounce WHERE torrent_hash = ?",
                ((torrent_hash,) for torrent_hash in stale_hashes),
            )
