"""SQLite-backed M-Team brushing and its background scheduler."""

from __future__ import annotations

import json
import os
import random
import re
import sqlite3
import threading
import time
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

from .backend import (
    DEFAULT_BRUSH_DATABASE_PATH,
    ApiError,
    MTeamClient,
    QBitClient,
    SettingsStore,
    WebAppError,
    format_bytes,
    format_discount,
    make_torrent_name,
)
from .diagnostics import exception_diagnostics


SHANGHAI_TIMEZONE = timezone(timedelta(hours=8))
LEGACY_DATA_PATH = Path(__file__).resolve().parents[1] / "mteam" / "brush_data.json"
ID_IN_NAME = re.compile(r"\[(\d+)\]")


class BrushStopped(Exception):
    """Cooperative cancellation for the current brush cycle."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def parse_datetime(value: Any) -> datetime | None:
    if not value:
        return None
    text = str(value).strip()
    try:
        parsed = parsedate_to_datetime(text)
    except (TypeError, ValueError, OverflowError):
        parsed = None
    if parsed is None:
        for pattern in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S"):
            try:
                parsed = datetime.strptime(text, pattern)
                break
            except ValueError:
                continue
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=SHANGHAI_TIMEZONE)
    return parsed.astimezone(timezone.utc)


def parse_rss_items(xml_text: str) -> list[dict[str, Any]]:
    xml_text = "".join(
        char for char in xml_text if ord(char) in (9, 10, 13) or ord(char) >= 32
    )
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ApiError("M-Team RSS 返回内容不是有效 XML") from exc

    items: list[dict[str, Any]] = []
    for element in root.findall(".//item"):
        link = (element.findtext("link") or "").strip()
        match = re.search(r"(?:id=|detail/)(\d+)", link)
        pub_date = (element.findtext("pubDate") or "").strip()
        if not match or not pub_date:
            continue
        size = -1
        enclosure = element.find("enclosure")
        if enclosure is not None:
            try:
                size = int(enclosure.get("length", "-1"))
            except ValueError:
                size = -1
        items.append({
            "id": match.group(1),
            "title": (element.findtext("title") or "未知标题").strip(),
            "publish_time": parse_datetime(pub_date),
            "size": size,
        })
    return items


class BrushStateStore:
    """Store active brush projects and their qBittorrent task identities."""

    def __init__(self, path: Path | None = None) -> None:
        configured = os.environ.get("WEB_BRUSH_DATABASE_PATH")
        self.path = Path(configured).expanduser() if configured else (path or DEFAULT_BRUSH_DATABASE_PATH)
        self._lock = threading.RLock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 30000")
        return connection

    @contextmanager
    def _connection(self):
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self._connection() as connection:
                connection.execute("PRAGMA journal_mode = WAL")
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS brush_torrents (
                        mteam_id TEXT PRIMARY KEY,
                        qbit_hash TEXT NOT NULL DEFAULT '',
                        name TEXT NOT NULL DEFAULT '',
                        category TEXT NOT NULL DEFAULT '',
                        size_bytes INTEGER NOT NULL DEFAULT 0,
                        discount TEXT NOT NULL DEFAULT '',
                        state TEXT NOT NULL DEFAULT 'active',
                        progress REAL NOT NULL DEFAULT 0,
                        added_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        last_seen_at TEXT NOT NULL
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS brush_meta (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS brush_torrent_metrics (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        qbit_hash TEXT NOT NULL,
                        observed_at TEXT NOT NULL,
                        observed_unix REAL NOT NULL,
                        progress REAL NOT NULL DEFAULT 0,
                        downloaded_bytes INTEGER,
                        uploaded_bytes INTEGER,
                        download_speed INTEGER,
                        upload_speed INTEGER,
                        state TEXT NOT NULL DEFAULT ''
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_brush_metrics_hash_time
                    ON brush_torrent_metrics (qbit_hash, observed_unix)
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS brush_torrent_cooldowns (
                        mteam_id TEXT PRIMARY KEY,
                        reason TEXT NOT NULL DEFAULT 'stallDL',
                        deleted_at TEXT NOT NULL,
                        deleted_unix REAL NOT NULL,
                        cooldown_until TEXT NOT NULL,
                        cooldown_until_unix REAL NOT NULL
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_brush_cooldowns_until
                    ON brush_torrent_cooldowns (cooldown_until_unix)
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS brush_logs (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        run_id INTEGER,
                        event_type TEXT NOT NULL,
                        source TEXT NOT NULL DEFAULT '刷流',
                        status TEXT NOT NULL DEFAULT 'success',
                        occurred_at TEXT NOT NULL,
                        occurred_unix REAL NOT NULL,
                        finished_at TEXT NOT NULL DEFAULT '',
                        finished_unix REAL,
                        mteam_id TEXT NOT NULL DEFAULT '',
                        qbit_hash TEXT NOT NULL DEFAULT '',
                        name TEXT NOT NULL DEFAULT '',
                        category TEXT NOT NULL DEFAULT '',
                        size_bytes INTEGER NOT NULL DEFAULT 0,
                        discount TEXT NOT NULL DEFAULT '',
                        reason TEXT NOT NULL DEFAULT '',
                        message TEXT NOT NULL DEFAULT '',
                        added_count INTEGER NOT NULL DEFAULT 0,
                        deleted_count INTEGER NOT NULL DEFAULT 0
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_brush_logs_time
                    ON brush_logs (occurred_unix, id)
                    """
                )
            self.path.chmod(0o600)
        self._migrate_legacy_data()

    def _migrate_legacy_data(self) -> None:
        with self._lock:
            with self._connection() as connection:
                migrated = connection.execute(
                    "SELECT value FROM brush_meta WHERE key = 'legacy_json_migrated'"
                ).fetchone()
                if migrated:
                    return
                if LEGACY_DATA_PATH.exists():
                    try:
                        data = json.loads(LEGACY_DATA_PATH.read_text(encoding="utf-8"))
                    except (OSError, json.JSONDecodeError):
                        data = []
                    if isinstance(data, list):
                        for record in data:
                            if not isinstance(record, dict) or not record.get("id"):
                                continue
                            if record.get("status") != "added_to_qb":
                                continue
                            now = utc_now()
                            connection.execute(
                                """
                                INSERT OR IGNORE INTO brush_torrents
                                (mteam_id, qbit_hash, name, category, size_bytes, discount, state,
                                 progress, added_at, updated_at, last_seen_at)
                                VALUES (?, '', ?, '', ?, ?, 'active', 0, ?, ?, ?)
                                """,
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
                connection.execute(
                    "INSERT OR REPLACE INTO brush_meta (key, value) VALUES ('legacy_json_migrated', ?)",
                    (utc_now(),),
                )

    def has_id(self, mteam_id: str) -> bool:
        with self._lock, self._connection() as connection:
            return connection.execute(
                "SELECT 1 FROM brush_torrents WHERE mteam_id = ?", (str(mteam_id),)
            ).fetchone() is not None

    def is_in_cooldown(
        self,
        mteam_id: str,
        now_unix: float | None = None,
        cooldown_hours: int | float | None = None,
    ) -> bool:
        if now_unix is None:
            now_unix = time.time()
        with self._lock, self._connection() as connection:
            if cooldown_hours is None:
                return connection.execute(
                    """
                    SELECT 1 FROM brush_torrent_cooldowns
                    WHERE mteam_id = ? AND cooldown_until_unix > ?
                    """,
                    (str(mteam_id), float(now_unix)),
                ).fetchone() is not None
            try:
                hours = max(0.0, float(cooldown_hours))
            except (TypeError, ValueError):
                hours = 0.0
            return connection.execute(
                """
                SELECT 1 FROM brush_torrent_cooldowns
                WHERE mteam_id = ? AND deleted_unix + ? * 3600 > ?
                """,
                (str(mteam_id), hours, float(now_unix)),
            ).fetchone() is not None

    def record_stall_dl_deletion(
        self,
        mteam_id: str,
        cooldown_hours: int | float,
        now_unix: float | None = None,
    ) -> None:
        mteam_id = str(mteam_id).strip()
        if not mteam_id:
            return
        if now_unix is None:
            now_unix = time.time()
        try:
            hours = max(0.0, float(cooldown_hours))
        except (TypeError, ValueError):
            hours = 0.0
        deleted_unix = float(now_unix)
        cooldown_until_unix = deleted_unix + hours * 3600
        deleted_at = datetime.fromtimestamp(deleted_unix, timezone.utc).isoformat(timespec="seconds")
        cooldown_until = datetime.fromtimestamp(
            cooldown_until_unix, timezone.utc
        ).isoformat(timespec="seconds")
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                INSERT INTO brush_torrent_cooldowns
                (mteam_id, reason, deleted_at, deleted_unix, cooldown_until, cooldown_until_unix)
                VALUES (?, 'stallDL', ?, ?, ?, ?)
                ON CONFLICT(mteam_id) DO UPDATE SET
                    reason = excluded.reason,
                    deleted_at = excluded.deleted_at,
                    deleted_unix = excluded.deleted_unix,
                    cooldown_until = excluded.cooldown_until,
                    cooldown_until_unix = excluded.cooldown_until_unix
                """,
                (
                    mteam_id,
                    deleted_at,
                    deleted_unix,
                    cooldown_until,
                    cooldown_until_unix,
                ),
            )

    def purge_expired_cooldowns(
        self,
        now_unix: float | None = None,
        cooldown_hours: int | float | None = None,
    ) -> int:
        if now_unix is None:
            now_unix = time.time()
        with self._lock, self._connection() as connection:
            if cooldown_hours is None:
                cursor = connection.execute(
                    "DELETE FROM brush_torrent_cooldowns WHERE cooldown_until_unix <= ?",
                    (float(now_unix),),
                )
            else:
                try:
                    hours = max(0.0, float(cooldown_hours))
                except (TypeError, ValueError):
                    hours = 0.0
                cursor = connection.execute(
                    """
                    DELETE FROM brush_torrent_cooldowns
                    WHERE deleted_unix + ? * 3600 <= ?
                    """,
                    (hours, float(now_unix)),
                )
            return max(0, int(cursor.rowcount))

    def purge_logs(self, retention_days: int | float, now_unix: float | None = None) -> int:
        try:
            days = max(0.0, float(retention_days))
        except (TypeError, ValueError):
            days = 0.0
        if days <= 0:
            return 0
        if now_unix is None:
            now_unix = time.time()
        cutoff = float(now_unix) - days * 24 * 60 * 60
        with self._lock, self._connection() as connection:
            cursor = connection.execute(
                "DELETE FROM brush_logs WHERE occurred_unix < ?",
                (cutoff,),
            )
            return max(0, int(cursor.rowcount))

    def start_brush_run(self, now_unix: float | None = None) -> int:
        if now_unix is None:
            now_unix = time.time()
        occurred_unix = float(now_unix)
        occurred_at = datetime.fromtimestamp(
            occurred_unix, timezone.utc
        ).isoformat(timespec="seconds")
        with self._lock, self._connection() as connection:
            cursor = connection.execute(
                """
                INSERT INTO brush_logs
                (event_type, source, status, occurred_at, occurred_unix)
                VALUES ('cycle', '刷流', 'running', ?, ?)
                """,
                (occurred_at, occurred_unix),
            )
            run_id = int(cursor.lastrowid)
            connection.execute(
                "UPDATE brush_logs SET run_id = ? WHERE id = ?",
                (run_id, run_id),
            )
            return run_id

    def finish_brush_run(
        self,
        run_id: int,
        *,
        status: str,
        message: str,
        added_count: int = 0,
        deleted_count: int = 0,
        now_unix: float | None = None,
    ) -> None:
        if now_unix is None:
            now_unix = time.time()
        finished_unix = float(now_unix)
        finished_at = datetime.fromtimestamp(
            finished_unix, timezone.utc
        ).isoformat(timespec="seconds")
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                UPDATE brush_logs
                SET status = ?, finished_at = ?, finished_unix = ?, message = ?,
                    added_count = ?, deleted_count = ?
                WHERE id = ? AND event_type = 'cycle'
                """,
                (
                    str(status),
                    finished_at,
                    finished_unix,
                    str(message),
                    max(0, int(added_count)),
                    max(0, int(deleted_count)),
                    int(run_id),
                ),
            )

    def record_log_event(
        self,
        event_type: str,
        *,
        run_id: int | None = None,
        source: str = "刷流",
        mteam_id: str = "",
        qbit_hash: str = "",
        name: str = "",
        category: str = "",
        size_bytes: int = 0,
        discount: str = "",
        reason: str = "",
        message: str = "",
        occurred_unix: float | None = None,
    ) -> None:
        if occurred_unix is None:
            occurred_unix = time.time()
        occurred_unix = float(occurred_unix)
        occurred_at = datetime.fromtimestamp(
            occurred_unix, timezone.utc
        ).isoformat(timespec="seconds")
        try:
            size = max(0, int(size_bytes or 0))
        except (TypeError, ValueError):
            size = 0
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                INSERT INTO brush_logs
                (run_id, event_type, source, status, occurred_at, occurred_unix,
                 mteam_id, qbit_hash, name, category, size_bytes, discount, reason, message)
                VALUES (?, ?, ?, 'success', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(run_id) if run_id is not None else None,
                    str(event_type),
                    str(source),
                    occurred_at,
                    occurred_unix,
                    str(mteam_id),
                    str(qbit_hash),
                    str(name),
                    str(category),
                    size,
                    str(discount),
                    str(reason),
                    str(message),
                ),
            )

    def logs(self, since_unix: float, page: int = 1, page_size: int = 20) -> dict[str, Any]:
        page = max(1, int(page))
        page_size = min(100, max(1, int(page_size)))
        with self._lock, self._connection() as connection:
            total = int(connection.execute(
                "SELECT COUNT(*) FROM brush_logs WHERE occurred_unix >= ?",
                (float(since_unix),),
            ).fetchone()[0])
            offset = (page - 1) * page_size
            rows = connection.execute(
                """
                SELECT * FROM brush_logs
                WHERE occurred_unix >= ?
                ORDER BY occurred_unix DESC, id DESC
                LIMIT ? OFFSET ?
                """,
                (float(since_unix), page_size, offset),
            ).fetchall()
        return {
            "items": [dict(row) for row in rows],
            "page": page,
            "page_size": page_size,
            "total": total,
            "total_pages": (total + page_size - 1) // page_size if total else 0,
        }

    def rows(self) -> list[dict[str, Any]]:
        with self._lock, self._connection() as connection:
            return [dict(row) for row in connection.execute(
                "SELECT * FROM brush_torrents ORDER BY added_at DESC"
            ).fetchall()]

    def count(self) -> int:
        with self._lock, self._connection() as connection:
            return int(connection.execute("SELECT COUNT(*) FROM brush_torrents").fetchone()[0])

    def record_added(
        self,
        *,
        mteam_id: str,
        qbit_hash: str,
        name: str,
        category: str,
        size_bytes: int,
        discount: str,
    ) -> None:
        now = utc_now()
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                INSERT INTO brush_torrents
                (mteam_id, qbit_hash, name, category, size_bytes, discount, state,
                 progress, added_at, updated_at, last_seen_at)
                VALUES (?, ?, ?, ?, ?, ?, 'active', 0, ?, ?, ?)
                ON CONFLICT(mteam_id) DO UPDATE SET
                    qbit_hash = excluded.qbit_hash,
                    name = excluded.name,
                    category = excluded.category,
                    size_bytes = excluded.size_bytes,
                    discount = excluded.discount,
                    state = 'active',
                    updated_at = excluded.updated_at,
                    last_seen_at = excluded.last_seen_at
                """,
                (str(mteam_id), str(qbit_hash), name, category, int(size_bytes), discount, now, now, now),
            )

    def reconcile(self, tasks: list[dict[str, Any]]) -> set[str]:
        """Refresh tracked tasks and remove records whose qB task disappeared."""
        by_hash = {str(task.get("hash", "")).lower(): task for task in tasks if task.get("hash")}
        by_id: dict[str, dict[str, Any]] = {}
        for task in tasks:
            name = str(task.get("name", ""))
            for mteam_id in ID_IN_NAME.findall(name):
                by_id.setdefault(mteam_id, task)

        now = utc_now()
        active_hashes: set[str] = set()
        with self._lock, self._connection() as connection:
            records = connection.execute("SELECT * FROM brush_torrents").fetchall()
            for record in records:
                task = by_hash.get(str(record["qbit_hash"]).lower()) if record["qbit_hash"] else None
                if task is None and not record["qbit_hash"]:
                    candidate = by_id.get(str(record["mteam_id"]))
                    if candidate and str(candidate.get("name", "")) == str(record["name"]):
                        task = candidate
                if task is None:
                    connection.execute("DELETE FROM brush_torrents WHERE mteam_id = ?", (record["mteam_id"],))
                    if record["qbit_hash"]:
                        connection.execute(
                            "DELETE FROM brush_torrent_metrics WHERE lower(qbit_hash) = lower(?)",
                            (record["qbit_hash"],),
                        )
                    continue
                task_hash = str(task.get("hash", ""))
                active_hashes.add(task_hash.lower())
                if record["qbit_hash"] and record["qbit_hash"].lower() != task_hash.lower():
                    connection.execute(
                        "UPDATE brush_torrent_metrics SET qbit_hash = ? WHERE lower(qbit_hash) = lower(?)",
                        (task_hash, record["qbit_hash"]),
                    )
                connection.execute(
                    """
                    UPDATE brush_torrents
                    SET qbit_hash = ?, name = ?, category = ?, state = ?, progress = ?,
                        updated_at = ?, last_seen_at = ?
                    WHERE mteam_id = ?
                    """,
                    (
                        task_hash,
                        str(task.get("name", record["name"])),
                        str(task.get("category", record["category"])),
                        str(task.get("state", "")),
                        float(task.get("progress", 0) or 0),
                        now,
                        now,
                        record["mteam_id"],
                    ),
                )
        return active_hashes

    def update_category(self, torrent_hash: str, category: str) -> None:
        with self._lock, self._connection() as connection:
            connection.execute(
                "UPDATE brush_torrents SET category = ?, updated_at = ? WHERE lower(qbit_hash) = lower(?)",
                (category, utc_now(), torrent_hash),
            )

    def remove_hash(self, torrent_hash: str) -> None:
        with self._lock, self._connection() as connection:
            connection.execute(
                "DELETE FROM brush_torrents WHERE lower(qbit_hash) = lower(?)", (torrent_hash,)
            )
            connection.execute(
                "DELETE FROM brush_torrent_metrics WHERE lower(qbit_hash) = lower(?)", (torrent_hash,)
            )

    def record_metric(self, task: dict[str, Any]) -> None:
        torrent_hash = str(task.get("hash", "")).strip()
        if not torrent_hash:
            return
        downloaded = task.get("completed")
        if downloaded is None:
            downloaded = task.get("downloaded")
        observed_unix = time.time()
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                INSERT INTO brush_torrent_metrics
                (qbit_hash, observed_at, observed_unix, progress, downloaded_bytes,
                 uploaded_bytes, download_speed, upload_speed, state)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    torrent_hash,
                    utc_now(),
                    observed_unix,
                    float(task.get("progress", 0) or 0),
                    self._optional_int(downloaded),
                    self._optional_int(task.get("uploaded")),
                    self._optional_int(task.get("dlspeed")),
                    self._optional_int(task.get("upspeed")),
                    str(task.get("state", "")),
                ),
            )
            connection.execute(
                "DELETE FROM brush_torrent_metrics WHERE observed_unix < ?",
                (observed_unix - 8 * 24 * 60 * 60,),
            )

    def metrics(self, torrent_hash: str, since_unix: float = 0) -> list[dict[str, Any]]:
        with self._lock, self._connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM brush_torrent_metrics
                WHERE lower(qbit_hash) = lower(?) AND observed_unix >= ?
                ORDER BY observed_unix DESC
                """,
                (torrent_hash, since_unix),
            ).fetchall()
            return [dict(row) for row in rows]

    @staticmethod
    def _optional_int(value: Any) -> int | None:
        if value is None:
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None


class BrushService:
    """Run the brush cycle and keep it alive while the web service runs."""

    def __init__(self, settings: SettingsStore) -> None:
        self.settings = settings
        self.state = BrushStateStore()
        self._run_lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._cycle_stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._status_lock = threading.Lock()
        self._status: dict[str, Any] = {
            "running": False,
            "last_started": "",
            "last_finished": "",
            "last_added": 0,
            "last_message": "",
            "last_error": "",
            "last_error_at": "",
            "last_trace_id": "",
            "last_error_type": "",
            "last_traceback": "",
        }

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._cycle_stop.clear()
        self._thread = threading.Thread(target=self._run_loop, name="web-brush", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._cycle_stop.set()
        self._wake.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5)

    def wake(self) -> None:
        self._wake.set()

    def set_enabled(self, enabled: bool) -> dict[str, Any]:
        self.settings.update({"brush_enabled": bool(enabled)})
        if enabled:
            self._cycle_stop.clear()
            self._wake.set()
            return {"message": "刷流已开始", "enabled": True}
        self._cycle_stop.set()
        self._wake.set()
        return {"message": "已停止刷流，当前请求完成后停止继续处理", "enabled": False}

    def status(self) -> dict[str, Any]:
        with self._status_lock:
            result = dict(self._status)
        values = self.settings.load()
        result.update({
            "enabled": bool(values.get("brush_enabled", False)),
            "interval_seconds": int(values.get("brush_interval_seconds", 120)),
            "tracked_count": self.state.count(),
        })
        return result

    def logs(
        self,
        since_unix: float,
        page: int = 1,
        page_size: int = 20,
        retention_days: int | float = 0,
    ) -> dict[str, Any]:
        self.state.purge_logs(retention_days)
        return self.state.logs(since_unix, page, page_size)

    def trigger(self) -> dict[str, Any]:
        if not self._run_lock.acquire(blocking=False):
            raise WebAppError("刷流任务正在运行", 409)
        try:
            self._cycle_stop.clear()
            self._set_status(
                running=True,
                last_started=utc_now(),
                last_error="",
                last_error_at="",
                last_trace_id="",
                last_error_type="",
                last_traceback="",
            )
            result = self._execute_cycle()
            self._set_status(
                running=False,
                last_finished=utc_now(),
                last_added=result["added"],
                last_message=result["message"],
                last_error="",
                last_error_at="",
                last_trace_id="",
                last_error_type="",
                last_traceback="",
            )
            return result
        except Exception as exc:
            if isinstance(exc, BrushStopped):
                result = {"added": 0, "message": "刷流已停止"}
                self._set_status(
                    running=False,
                    last_finished=utc_now(),
                    last_added=0,
                    last_message=result["message"],
                    last_error="",
                    last_error_at="",
                    last_trace_id="",
                    last_error_type="",
                    last_traceback="",
                )
                return result
            diagnostic = exception_diagnostics(exc)
            self._set_status(
                running=False,
                last_finished=utc_now(),
                last_added=0,
                last_error=diagnostic["message"],
                last_error_at=diagnostic["error_at"],
                last_trace_id=diagnostic["trace_id"],
                last_error_type=diagnostic["error_type"],
                last_traceback=diagnostic["traceback"],
            )
            raise
        finally:
            self._run_lock.release()

    def migrate_category(self, category: str) -> dict[str, Any]:
        category = category.strip()
        if not category:
            raise WebAppError("刷流分类不能为空")
        if not self._run_lock.acquire(blocking=False):
            raise WebAppError("刷流任务正在运行，请稍后迁移分类", 409)
        values = self.settings.load()
        try:
            qbit = QBitClient(values)
            qbit.login()
            tasks = qbit.tasks()
            self.state.reconcile(tasks)
            tracked = {str(row["qbit_hash"]): row for row in self.state.rows() if row.get("qbit_hash")}
            migrated = 0
            for torrent_hash in tracked:
                qbit.set_category(torrent_hash, category)
                self.state.update_category(torrent_hash, category)
                migrated += 1
            return {"message": f"已迁移 {migrated} 个刷流任务", "category": category, "count": migrated}
        finally:
            self._run_lock.release()

    def tracked_hashes(self, tasks: list[dict[str, Any]]) -> set[str]:
        return self.state.reconcile(tasks)

    def update_category(self, torrent_hash: str, category: str) -> None:
        self.state.update_category(torrent_hash, category)

    def remove_hash(self, torrent_hash: str) -> None:
        self.state.remove_hash(torrent_hash)

    def _run_loop(self) -> None:
        next_brush_at = 0.0
        last_retention_check_at = 0.0
        while not self._stop.is_set():
            values = self.settings.load()
            if not bool(values.get("brush_enabled", False)):
                self._cycle_stop.set()
                next_brush_at = 0.0
                last_retention_check_at = 0.0
                self._sync_only()
                wait_seconds = 30
            else:
                now = time.monotonic()
                interval = max(30, int(values.get("brush_interval_seconds", 120)))
                if next_brush_at <= 0:
                    next_brush_at = now
                if now >= next_brush_at:
                    self._run_background_cycle()
                    next_brush_at = time.monotonic() + interval

                now = time.monotonic()
                if now - last_retention_check_at >= 60:
                    self._run_background_retention(values)
                    last_retention_check_at = time.monotonic()

                wait_seconds = max(0.5, min(60, next_brush_at - time.monotonic()))
            self._wake.wait(wait_seconds)
            self._wake.clear()

    def _run_background_cycle(self) -> None:
        if not self._run_lock.acquire(blocking=False):
            return
        try:
            if not bool(self.settings.load().get("brush_enabled", False)):
                return
            self._set_status(
                running=True,
                last_started=utc_now(),
                last_error="",
                last_error_at="",
                last_trace_id="",
                last_error_type="",
                last_traceback="",
            )
            result = self._execute_cycle()
            self._set_status(
                running=False,
                last_finished=utc_now(),
                last_added=result["added"],
                last_message=result["message"],
                last_error="",
                last_error_at="",
                last_trace_id="",
                last_error_type="",
                last_traceback="",
            )
        except BrushStopped:
            self._set_status(
                running=False,
                last_finished=utc_now(),
                last_added=0,
                last_message="刷流已停止",
                last_error="",
                last_error_at="",
                last_trace_id="",
                last_error_type="",
                last_traceback="",
            )
        except Exception as exc:
            self._record_background_error(exc)
        finally:
            self._run_lock.release()

    def _run_background_retention(self, values: dict[str, Any]) -> None:
        if not self._retention_configured(values):
            return
        if not self._run_lock.acquire(blocking=False):
            return
        try:
            if not bool(self.settings.load().get("brush_enabled", False)):
                return
            self._set_status(
                running=True,
                last_started=utc_now(),
                last_error="",
                last_error_at="",
                last_trace_id="",
                last_error_type="",
                last_traceback="",
            )
            result = self._check_retention(values)
            self._set_status(
                running=False,
                last_finished=utc_now(),
                last_message=result["message"],
                last_error="",
                last_error_at="",
                last_trace_id="",
                last_error_type="",
                last_traceback="",
            )
        except BrushStopped:
            self._set_status(
                running=False,
                last_finished=utc_now(),
                last_message="刷流已停止",
                last_error="",
                last_error_at="",
                last_trace_id="",
                last_error_type="",
                last_traceback="",
            )
        except Exception as exc:
            self._record_background_error(exc)
        finally:
            self._run_lock.release()

    def _record_background_error(self, exc: Exception) -> None:
        diagnostic = exception_diagnostics(exc)
        self._set_status(
            running=False,
            last_finished=utc_now(),
            last_added=0,
            last_error=diagnostic["message"],
            last_error_at=diagnostic["error_at"],
            last_trace_id=diagnostic["trace_id"],
            last_error_type=diagnostic["error_type"],
            last_traceback=diagnostic["traceback"],
        )

    def _check_retention(self, values: dict[str, Any]) -> dict[str, Any]:
        self._check_stopped()
        required = {
            "qbit_username": "qBittorrent 用户名",
            "qbit_password": "qBittorrent 密码",
        }
        missing = [label for key, label in required.items() if not str(values.get(key, "")).strip()]
        if missing:
            raise WebAppError("请先设置：" + "、".join(missing))

        qbit = QBitClient(values)
        qbit.login()
        tasks = qbit.tasks()
        tracked_hashes = self.state.reconcile(tasks)
        by_hash = {
            str(task.get("hash", "")).lower(): task
            for task in tasks
            if task.get("hash")
        }
        tracked_rows = {
            str(row.get("qbit_hash", "")).lower(): row
            for row in self.state.rows()
            if row.get("qbit_hash")
        }
        history_window = max(
            3600 + 180,
            int(values.get("brush_retention_stall_dl_minutes", 0) or 0) * 60 + 180,
        )
        now = time.time()
        self.state.purge_logs(self._log_retention_days(values), now)
        self.state.purge_expired_cooldowns(
            now,
            self._stall_dl_cooldown_hours(values),
        )
        for torrent_hash in tracked_hashes:
            task = by_hash.get(torrent_hash)
            if task:
                self.state.record_metric(task)

        deleted = 0
        for torrent_hash, record in tracked_rows.items():
            task = by_hash.get(torrent_hash)
            if not task:
                continue
            history = self.state.metrics(torrent_hash, now - history_window)
            reason = self._retention_reason(task, record, history, values, now)
            if not reason:
                continue
            qbit.delete(str(task.get("hash", "")), delete_files=True)
            self.state.record_log_event(
                "deleted",
                source="保种检查",
                mteam_id=str(record.get("mteam_id", "")),
                qbit_hash=str(task.get("hash", "")),
                name=str(task.get("name", record.get("name", ""))),
                category=str(task.get("category", record.get("category", ""))),
                size_bytes=task.get("size", record.get("size_bytes", 0)),
                discount=str(record.get("discount", "")),
                reason=reason,
                message="删除刷流任务",
                occurred_unix=now,
            )
            if reason.startswith("stallDL "):
                self.state.record_stall_dl_deletion(
                    str(record.get("mteam_id", "")),
                    self._stall_dl_cooldown_hours(values),
                    now,
                )
            self.state.remove_hash(str(task.get("hash", "")))
            deleted += 1

        return {"deleted": deleted, "message": f"保种检查完成，删除 {deleted} 个刷流任务"}

    @classmethod
    def _retention_configured(cls, values: dict[str, Any]) -> bool:
        timeout_hours = cls._incomplete_timeout_hours(values)
        return any((
            timeout_hours > 0,
            float(values.get("brush_retention_downloaders_to_seeders_ratio", 0) or 0) > 0,
            float(values.get("brush_retention_upload_gb_per_hour", 0) or 0) > 0,
            int(values.get("brush_retention_stall_dl_minutes", 0) or 0) > 0,
        ))

    @staticmethod
    def _incomplete_timeout_hours(values: dict[str, Any]) -> int:
        if bool(values.get("brush_incomplete_timeout_same_as_free_time", True)):
            return max(0, int(values.get("brush_seed_free_time_hours", 0) or 0))
        return max(0, int(values.get("brush_incomplete_timeout_hours", 0) or 0))

    @staticmethod
    def _stall_dl_cooldown_hours(values: dict[str, Any]) -> int:
        return max(0, int(values.get("brush_retention_stall_dl_cooldown_hours", 0) or 0))

    @staticmethod
    def _log_retention_days(values: dict[str, Any]) -> int:
        return max(0, int(values.get("brush_log_retention_days", 30) or 0))

    @classmethod
    def _retention_reason(
        cls,
        task: dict[str, Any],
        record: dict[str, Any],
        history: list[dict[str, Any]],
        values: dict[str, Any],
        now: float,
    ) -> str:
        progress = float(task.get("progress", 0) or 0)
        timeout_hours = cls._incomplete_timeout_hours(values)
        if progress < 1 and timeout_hours > 0:
            age_seconds = cls._task_age_seconds(task, record, now)
            if age_seconds >= timeout_hours * 3600:
                return f"未完成时间 {age_seconds / 3600:.1f} 小时达到上限 {timeout_hours} 小时"

        stall_minutes = int(values.get("brush_retention_stall_dl_minutes", 0) or 0)
        stalled_seconds = cls._stalled_seconds(history)
        if stall_minutes > 0 and stalled_seconds >= stall_minutes * 60:
            return f"stallDL 已持续 {stalled_seconds / 60:.1f} 分钟，达到上限 {stall_minutes} 分钟"

        if progress < 1:
            return ""
        seeding_seconds = cls._seeding_seconds(task, now)
        min_seeding_hours = int(values.get("brush_retention_min_seeding_hours", 0) or 0)
        if seeding_seconds < min_seeding_hours * 3600:
            return ""

        ratio_limit = float(values.get("brush_retention_downloaders_to_seeders_ratio", 0) or 0)
        if ratio_limit > 0:
            seeders = max(0, int(task.get("num_seeds", 0) or 0))
            leechers = max(0, int(task.get("num_leechs", 0) or 0))
            ratio = leechers / max(seeders, 1)
            if ratio < ratio_limit:
                return f"下载人数/做种人数为 {ratio:.2f}，低于 {ratio_limit:.2f}"

        upload_limit = float(values.get("brush_retention_upload_gb_per_hour", 0) or 0)
        if upload_limit > 0:
            upload_rate = cls._upload_rate_gb_per_hour(history, now)
            if upload_rate is not None and upload_rate < upload_limit:
                return f"最近一小时上传增量为 {upload_rate:.2f} GB，低于 {upload_limit:.2f} GB"
        return ""

    @staticmethod
    def _task_age_seconds(task: dict[str, Any], record: dict[str, Any], now: float) -> float:
        try:
            added_on = float(task.get("added_on", 0) or 0)
        except (TypeError, ValueError):
            added_on = 0
        if added_on <= 0:
            added_at = parse_datetime(record.get("added_at"))
            added_on = added_at.timestamp() if added_at else now
        return max(0, now - added_on)

    @staticmethod
    def _seeding_seconds(task: dict[str, Any], now: float) -> float:
        try:
            seeding_time = float(task.get("seeding_time", 0) or 0)
        except (TypeError, ValueError):
            seeding_time = 0
        if seeding_time > 0:
            return seeding_time
        try:
            completion_on = float(task.get("completion_on", 0) or 0)
        except (TypeError, ValueError):
            completion_on = 0
        return max(0, now - completion_on) if completion_on > 0 else 0

    @staticmethod
    def _stalled_seconds(history: list[dict[str, Any]]) -> float:
        if not history:
            return 0

        def is_stalled(snapshot: dict[str, Any]) -> bool:
            try:
                progress = float(snapshot.get("progress", 0) or 0)
                speed = int(snapshot.get("download_speed", 0) or 0)
            except (TypeError, ValueError):
                return False
            return progress < 1 and speed <= 0 and str(snapshot.get("state", "")).lower() == "stalleddl"

        latest = history[0]
        if not is_stalled(latest):
            return 0
        start = float(latest["observed_unix"])
        previous = latest
        for snapshot in history[1:]:
            current_time = float(snapshot["observed_unix"])
            if start - current_time > 180 or not is_stalled(snapshot):
                break
            latest_downloaded = latest.get("downloaded_bytes")
            previous_downloaded = snapshot.get("downloaded_bytes")
            if (
                latest_downloaded is not None
                and previous_downloaded is not None
                and int(latest_downloaded) != int(previous_downloaded)
            ):
                break
            start = current_time
            previous = snapshot
            latest = previous
        return max(0, float(history[0]["observed_unix"]) - start)

    @staticmethod
    def _upload_rate_gb_per_hour(history: list[dict[str, Any]], now: float) -> float | None:
        if not history:
            return None
        latest = history[0]
        current_uploaded = latest.get("uploaded_bytes")
        if current_uploaded is None:
            return None
        baseline = next(
            (snapshot for snapshot in history if float(snapshot["observed_unix"]) <= now - 3600),
            None,
        )
        if baseline is None or baseline.get("uploaded_bytes") is None:
            return None
        elapsed = float(latest["observed_unix"]) - float(baseline["observed_unix"])
        if elapsed <= 0:
            return None
        delta = int(current_uploaded) - int(baseline["uploaded_bytes"])
        if delta < 0:
            return None
        return delta / 1024 ** 3 / (elapsed / 3600)

    def _sync_only(self) -> None:
        values = self.settings.load()
        if not self.state.count() or not all(str(values.get(key, "")).strip() for key in ("qbit_username", "qbit_password")):
            return
        try:
            qbit = QBitClient(values)
            qbit.login()
            self.state.reconcile(qbit.tasks())
        except Exception:
            # The next task refresh or brush cycle will retry.  A transient
            # qBittorrent failure must not stop the web service.
            return

    def _set_status(self, **updates: Any) -> None:
        with self._status_lock:
            self._status.update(updates)

    def _execute_cycle(self) -> dict[str, Any]:
        values = self.settings.load()
        self.state.purge_logs(self._log_retention_days(values))
        run_id = self.state.start_brush_run()
        try:
            result = self._execute_cycle_body(run_id)
        except BrushStopped:
            self.state.finish_brush_run(
                run_id,
                status="stopped",
                message="刷流已停止",
            )
            raise
        except Exception as exc:
            diagnostic = exception_diagnostics(exc)
            self.state.finish_brush_run(
                run_id,
                status="error",
                message=diagnostic["message"],
            )
            raise
        self.state.finish_brush_run(
            run_id,
            status="success",
            message=str(result.get("message", "")),
            added_count=int(result.get("added", 0) or 0),
            deleted_count=int(result.get("deleted", 0) or 0),
        )
        return result

    def _execute_cycle_body(self, run_id: int) -> dict[str, Any]:
        self._check_stopped()
        values = self.settings.load()
        required = {
            "qbit_username": "qBittorrent 用户名",
            "qbit_password": "qBittorrent 密码",
            "mt_api_key": "M-Team API key",
            "mt_rss_url_brush": "刷流 RSS 地址",
        }
        missing = [label for key, label in required.items() if not str(values.get(key, "")).strip()]
        if missing:
            raise WebAppError("请先设置：" + "、".join(missing))
        min_size = float(values.get("brush_min_torrent_size_gb", 0.1))
        max_size = float(values.get("brush_max_torrent_size_gb", 150))
        if min_size > max_size:
            raise WebAppError("刷流最小种子大小不能大于最大种子大小")
        delay_min = float(values.get("brush_api_request_delay_min", 3))
        delay_max = float(values.get("brush_api_request_delay_max", 5))
        if delay_min > delay_max:
            raise WebAppError("API 最小请求间隔不能大于最大请求间隔")

        qbit = QBitClient(values)
        qbit.login()
        tasks = qbit.tasks()
        self._check_stopped()
        self.state.reconcile(tasks)
        cooldown_hours = self._stall_dl_cooldown_hours(values)
        self.state.purge_expired_cooldowns(cooldown_hours=cooldown_hours)
        unfinished = sum(1 for task in tasks if float(task.get("progress", 0) or 0) < 1)
        unfinished_limit = int(values.get("brush_max_unfinished_downloads", 500))
        if unfinished > unfinished_limit:
            return {"added": 0, "message": f"未完成任务数 {unfinished} 超过限制 {unfinished_limit}"}

        current_free = qbit.free_space()
        space_limit = int(float(values.get("brush_disk_space_limit_gb", 80)) * 1024 ** 3)
        if current_free <= space_limit:
            return {"added": 0, "message": f"剩余空间 {format_bytes(current_free)} 已达到限制"}

        mt = MTeamClient(values)
        rss_url = str(values["mt_rss_url_brush"]).strip()
        _status, rss_body = mt.session.request(
            "GET", rss_url, headers={"x-api-key": mt.api_key}, timeout=45
        )
        items = parse_rss_items(rss_body)
        self._check_stopped()
        if not items:
            return {"added": 0, "message": "RSS 中没有可处理的种子"}

        now = datetime.now(timezone.utc)
        min_size_bytes = int(min_size * 1024 ** 3)
        max_size_bytes = int(max_size * 1024 ** 3)
        publish_before = int(values.get("brush_seed_publish_before_hours", 24)) * 3600
        free_time_hours = int(values.get("brush_seed_free_time_hours", 8))
        ratio_limit = float(values.get("brush_downloaders_to_seeders_ratio", 1.0))
        category = str(values.get("brush_category", "刷流")).strip() or "刷流"
        tags = str(values.get("brush_tags", "刷流")).strip()
        save_path = str(values.get("brush_save_path", "/downloads")).strip()
        torrent_dir = Path(str(values.get("brush_torrent_dir", ""))).expanduser()
        torrent_dir.mkdir(parents=True, exist_ok=True)
        candidates: list[dict[str, Any]] = []
        for item_index, item in enumerate(items):
            self._check_stopped()
            torrent_id = str(item["id"])
            if self.state.is_in_cooldown(torrent_id, cooldown_hours=cooldown_hours):
                continue
            if self.state.has_id(torrent_id):
                continue
            published = item.get("publish_time")
            if published and (now - published).total_seconds() > publish_before:
                continue
            rss_size = int(item.get("size", -1) or -1)
            if rss_size > 0 and not min_size_bytes <= rss_size <= max_size_bytes:
                continue
            if current_free - max(rss_size, 0) <= space_limit:
                continue

            self._delay(delay_min, delay_max)
            details = mt.detail(torrent_id)
            self._check_stopped()
            status = details.get("status") if isinstance(details.get("status"), dict) else {}
            name = str(details.get("name") or details.get("smallDescr") or "未知名称")
            size = int(details.get("size") or 0)
            discount = str(status.get("discount") or details.get("discount") or "").upper()
            seeders = int(status.get("seeders", details.get("seeders", 0)) or 0)
            leechers = int(status.get("leechers", details.get("leechers", 0)) or 0)
            if size <= 0 or not min_size_bytes <= size <= max_size_bytes:
                continue
            if discount not in {"FREE", "_2X_FREE", "FREE_2X"}:
                continue
            free_end = parse_datetime(status.get("discountEndTime"))
            if free_end and (free_end - now).total_seconds() < free_time_hours * 3600:
                continue
            if leechers and leechers / max(seeders, 1) < ratio_limit:
                continue
            if current_free - size <= space_limit:
                continue

            candidates.append({
                "item_index": item_index,
                "torrent_id": torrent_id,
                "details": details,
                "name": name,
                "size": size,
                "discount": discount,
            })

        candidates.sort(key=lambda candidate: (
            self._discount_priority(candidate["discount"]),
            candidate["item_index"],
        ))
        added = 0
        for candidate in candidates:
            self._check_stopped()
            torrent_id = candidate["torrent_id"]
            details = candidate["details"]
            name = candidate["name"]
            size = candidate["size"]
            discount = candidate["discount"]
            if current_free - size <= space_limit:
                continue

            torrent_name = make_torrent_name(torrent_id, details, category)
            self._delay(delay_min, delay_max)
            download_url = mt.download_url(torrent_id)
            self._check_stopped()
            torrent_file = self._download_torrent(mt, download_url, torrent_dir, torrent_name)
            self._check_stopped()
            response = qbit.add_torrent_file(torrent_file, category, tags, torrent_name, save_path)
            if not self._add_response_ok(response):
                continue
            latest_tasks = qbit.tasks()
            matching = next(
                (task for task in latest_tasks if str(task.get("name", "")) == torrent_name),
                None,
            )
            qbit_hash = str(matching.get("hash", "")) if matching else ""
            self.state.record_added(
                mteam_id=torrent_id,
                qbit_hash=qbit_hash,
                name=torrent_name,
                category=category,
                size_bytes=size,
                discount=discount,
            )
            self.state.record_log_event(
                "added",
                run_id=run_id,
                source="刷流",
                mteam_id=torrent_id,
                qbit_hash=qbit_hash,
                name=torrent_name,
                category=category,
                size_bytes=size,
                discount=discount,
                message=f"新增 {format_discount(discount)} 任务",
            )
            added += 1
            current_free -= size
            if current_free <= space_limit:
                break

        return {"added": added, "message": f"本轮添加 {added} 个刷流任务"}

    @staticmethod
    def _discount_priority(discount: Any) -> int:
        normalized = str(discount or "").upper()
        if normalized in {"FREE_2X", "_2X_FREE"}:
            return 0
        if normalized == "FREE":
            return 1
        return 2

    def _check_stopped(self) -> None:
        if self._stop.is_set() or self._cycle_stop.is_set():
            raise BrushStopped()

    def _delay(self, minimum: float, maximum: float) -> None:
        delay = random.uniform(minimum, maximum)
        if delay > 0:
            if self._cycle_stop.wait(delay):
                raise BrushStopped()

    @staticmethod
    def _download_torrent(
        mt: MTeamClient,
        url: str,
        target_dir: Path,
        name: str,
    ) -> Path:
        safe_name = re.sub(r'[\\/:*?"<>|]', "_", name).strip(". ")[:180] or "torrent"
        target = target_dir / f"{safe_name}.torrent"
        temporary = target.with_suffix(".torrent.part")
        _status, content = mt.session.request_bytes(
            "GET",
            url,
            headers={
                "Accept": "application/x-bittorrent,application/octet-stream;q=0.9,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                "Referer": "https://kp.m-team.cc/",
            },
            timeout=60,
        )
        if not content:
            raise ApiError("M-Team 返回了空的种子文件")
        try:
            temporary.write_bytes(content)
            os.replace(temporary, target)
        finally:
            if temporary.exists():
                temporary.unlink()
        return target

    @staticmethod
    def _add_response_ok(response: str) -> bool:
        text = str(response or "").strip().lower()
        if text in {"ok", "ok."}:
            return True
        try:
            data = json.loads(response)
        except (TypeError, json.JSONDecodeError):
            return False
        if not isinstance(data, dict):
            return False
        try:
            return int(data.get("success_count", 0) or 0) > 0 and int(data.get("failure_count", 0) or 0) == 0
        except (TypeError, ValueError):
            return False
