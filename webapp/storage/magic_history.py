"""Magic history persistence."""

from __future__ import annotations

import json
import sqlite3
import time
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from .database import Repository, utc_now
from .values import _json, _optional_int


class MagicHistory(Repository):
    def purge_history(self, retention_days: int, now_unix: float | None = None) -> dict[str, int]:
        days = max(0, int(retention_days))
        if days <= 0:
            return {"snapshots": 0, "actions": 0, "metrics": 0}
        current = time.time() if now_unix is None else float(now_unix)
        cutoff = current - days * 24 * 60 * 60
        with self._lock, self._connection() as connection:
            result = {}
            for table in ("magic_snapshots", "magic_actions", "magic_metrics"):
                cursor = connection.execute(
                    f"DELETE FROM {table} WHERE "
                    f"{'fetched_unix' if table == 'magic_snapshots' else 'created_unix' if table == 'magic_actions' else 'observed_unix'} < ?",
                    (cutoff,),
                )
                result[table.removeprefix("magic_")] = int(cursor.rowcount)
            return result

    def record_metric(self, task: dict[str, Any], local_a: float | None) -> None:
        torrent_hash = str(task.get("hash", "")).strip()
        if not torrent_hash:
            return
        observed_unix = time.time()
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                INSERT INTO magic_metrics
                (qbit_hash, observed_at, observed_unix, progress, downloaded_bytes,
                 uploaded_bytes, download_speed, upload_speed, amount_left, state, local_a)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    torrent_hash,
                    utc_now(),
                    observed_unix,
                    float(task.get("progress", 0) or 0),
                    _optional_int(task.get("downloaded", task.get("completed"))),
                    _optional_int(task.get("uploaded")),
                    _optional_int(task.get("dlspeed")),
                    _optional_int(task.get("upspeed")),
                    _optional_int(task.get("amount_left")),
                    str(task.get("state", "")),
                    local_a,
                ),
            )

    def record_snapshot(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        with self._lock, self._connection() as connection:
            row = connection.execute(
                "SELECT COALESCE(MAX(snapshot_seq), 0) FROM magic_snapshots"
            ).fetchone()
            sequence = int(row[0] or 0) + 1
            fetched_unix = float(snapshot.get("fetched_unix", time.time()))
            cursor = connection.execute(
                """
                INSERT INTO magic_snapshots
                (fetched_at, fetched_unix, snapshot_seq, site_a, site_count, site_final_bs,
                 formula_b, count_b, target_final_b, formula_target_b_estimate,
                 target_a_estimate, a_gap_estimate, pending_a, local_a, local_final_bs,
                 a_delta, final_delta, local_valid_count, local_invalid_count, source_status,
                 formula_params_json, raw_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(snapshot.get("fetched_at") or utc_now()),
                    fetched_unix,
                    sequence,
                    snapshot.get("site_a"),
                    snapshot.get("site_count"),
                    snapshot.get("site_final_bs"),
                    snapshot.get("formula_b"),
                    snapshot.get("count_b"),
                    snapshot.get("target_final_b"),
                    snapshot.get("formula_target_b_estimate"),
                    snapshot.get("target_a_estimate"),
                    snapshot.get("a_gap_estimate"),
                    float(snapshot.get("pending_a", 0) or 0),
                    snapshot.get("local_a"),
                    snapshot.get("local_final_bs"),
                    snapshot.get("a_delta"),
                    snapshot.get("final_delta"),
                    int(snapshot.get("local_valid_count", 0) or 0),
                    int(snapshot.get("local_invalid_count", 0) or 0),
                    str(snapshot.get("source_status", "success")),
                    _json(snapshot.get("formula_params", {})),
                    _json(snapshot.get("raw", {})),
                ),
            )
            snapshot_id = int(cursor.lastrowid)
        return {**snapshot, "id": snapshot_id, "snapshot_seq": sequence}

    def latest_snapshot(self) -> dict[str, Any] | None:
        with self._lock, self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM magic_snapshots ORDER BY snapshot_seq DESC LIMIT 1"
            ).fetchone()
        return self._snapshot_view(row) if row else None

    def snapshots(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock, self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM magic_snapshots ORDER BY snapshot_seq DESC LIMIT ?",
                (max(1, min(200, int(limit))),),
            ).fetchall()
        return [self._snapshot_view(row) for row in rows]

    def record_action(
        self,
        *,
        action_type: str,
        snapshot_seq: int | None,
        qbit_hashes: list[str],
        estimated_delta_a: float,
        wait_until_unix: float | None,
        status: str,
        reason: str,
        message: str = "",
    ) -> str:
        action_id = uuid4().hex[:16]
        created_unix = time.time()
        wait_until = (
            datetime.fromtimestamp(wait_until_unix, tz=UTC).isoformat(timespec="seconds")
            if wait_until_unix
            else ""
        )
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                INSERT INTO magic_actions
                (action_id, created_at, created_unix, action_type, snapshot_seq, qbit_hashes,
                 estimated_delta_a, wait_until, wait_until_unix, status, reason, message)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    action_id,
                    utc_now(),
                    created_unix,
                    str(action_type),
                    snapshot_seq,
                    _json(qbit_hashes),
                    float(estimated_delta_a or 0),
                    wait_until,
                    wait_until_unix,
                    str(status),
                    str(reason),
                    str(message),
                ),
            )
        return action_id

    def recent_actions(self, limit: int = 10) -> list[dict[str, Any]]:
        with self._lock, self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM magic_actions ORDER BY created_unix DESC, action_id DESC LIMIT ?",
                (max(1, min(100, int(limit))),),
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            try:
                item["qbit_hashes"] = json.loads(item.get("qbit_hashes", "[]"))
            except json.JSONDecodeError:
                item["qbit_hashes"] = []
            result.append(item)
        return result

    def has_pending_action(self, action_type: str, reason_prefix: str = "") -> bool:
        query = "SELECT 1 FROM magic_actions WHERE action_type = ? AND status = 'pending_site'"
        parameters: list[Any] = [str(action_type)]
        if reason_prefix:
            query += " AND reason LIKE ?"
            parameters.append(f"{reason_prefix}%")
        query += " LIMIT 1"
        with self._lock, self._connection() as connection:
            return connection.execute(query, tuple(parameters)).fetchone() is not None

    def finish_pending_actions(
        self,
        action_type: str,
        reason_prefix: str = "",
        status: str = "observed",
    ) -> int:
        query = "UPDATE magic_actions SET status = ?, finished_at = ?, finished_unix = ? WHERE action_type = ? AND status = 'pending_site'"
        now = time.time()
        parameters: list[Any] = [str(status), utc_now(), now, str(action_type)]
        if reason_prefix:
            query += " AND reason LIKE ?"
            parameters.append(f"{reason_prefix}%")
        with self._lock, self._connection() as connection:
            cursor = connection.execute(query, tuple(parameters))
            return int(cursor.rowcount)

    def update_action(
        self,
        action_id: str,
        *,
        status: str,
        message: str | None = None,
        reason: str | None = None,
    ) -> None:
        """Update an action and finish it when a terminal status is supplied."""

        action_id = str(action_id).strip()
        if not action_id:
            return
        assignments = ["status = ?"]
        parameters: list[Any] = [str(status)]
        if message is not None:
            assignments.append("message = ?")
            parameters.append(str(message))
        if reason is not None:
            assignments.append("reason = ?")
            parameters.append(str(reason))
        if status in {"success", "error", "observed", "stopped"}:
            assignments.extend(["finished_at = ?", "finished_unix = ?"])
            parameters.extend([utc_now(), time.time()])
        parameters.append(action_id)
        with self._lock, self._connection() as connection:
            connection.execute(
                f"UPDATE magic_actions SET {', '.join(assignments)} WHERE action_id = ?",
                tuple(parameters),
            )

    def metrics_for_hash(self, torrent_hash: str, since_unix: float = 0) -> list[dict[str, Any]]:
        with self._lock, self._connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM magic_metrics
                WHERE lower(qbit_hash) = lower(?) AND observed_unix >= ?
                ORDER BY observed_unix DESC
                """,
                (torrent_hash, since_unix),
            ).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _snapshot_view(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        for key in ("formula_params_json", "raw_json"):
            output_key = key.removesuffix("_json")
            try:
                item[output_key] = json.loads(item.get(key, "{}"))
            except json.JSONDecodeError:
                item[output_key] = {}
        return item
