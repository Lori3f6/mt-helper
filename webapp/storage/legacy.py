"""Explicit import of task records from the retired brush scheduler."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from ..errors import WebAppError
from .database import Database, utc_now


def import_legacy_brush_state(database: Database, source: Path) -> int:
    raw = source.read_bytes()
    data = json.loads(raw)
    if not isinstance(data, list):
        raise WebAppError("旧刷流状态必须是 JSON 数组")
    key = "legacy_import:" + hashlib.sha256(raw).hexdigest()
    with database.lock, database.connection() as connection:
        if connection.execute("SELECT 1 FROM brush_meta WHERE key = ?", (key,)).fetchone():
            return 0
        count = 0
        for record in data:
            if (
                not isinstance(record, dict)
                or not record.get("id")
                or record.get("status") != "added_to_qb"
            ):
                continue
            now = utc_now()
            cursor = connection.execute(
                """INSERT OR IGNORE INTO brush_torrents
                (mteam_id, qbit_hash, name, category, size_bytes, discount, state,
                 progress, added_at, updated_at, last_seen_at)
                VALUES (?, '', ?, '', ?, ?, 'active', 0, ?, ?, ?)""",
                (
                    str(record["id"]),
                    str(record.get("renamed_name_in_qb") or record.get("name") or ""),
                    int(record.get("size_bytes") or 0),
                    str(record.get("discount") or ""),
                    str(record.get("added_time") or now),
                    now,
                    now,
                ),
            )
            count += max(0, cursor.rowcount)
        connection.execute("INSERT INTO brush_meta(key, value) VALUES (?, ?)", (key, utc_now()))
        return count
