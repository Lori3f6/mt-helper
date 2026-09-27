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

from .cancellation import BrushStopped, CancellationToken
from .settings_schema import DEFAULT_BRUSH_DATABASE_PATH, is_qbit_configured
from .formatting import format_bytes, format_discount, make_torrent_name
from .settings import SettingsStore
from .drivers import MTeamClient, QBitClient, find_added_task
from .errors import ApiError, WebAppError
from .brush_score import (
    efficiency_reference,
    efficiency_score,
    rate as rate_torrent,
    swarm_counts,
    torrent_efficiency,
)
from .diagnostics import exception_diagnostics


SHANGHAI_TIMEZONE = timezone(timedelta(hours=8))
LEGACY_DATA_PATH = Path(__file__).resolve().parents[1] / "mteam" / "brush_data.json"
ID_IN_NAME = re.compile(r"\[(\d+)\]")
# 低分淘汰的删除原因前缀，同时用作冷却原因标识。
SCORE_REASON_PREFIX = "预计收益分 "
# 未完成且失去免费优惠的删除原因前缀。
NOT_FREE_REASON_PREFIX = "未完成且非免费："
# M-Team 上算作「免费」的优惠档位。
FREE_DISCOUNTS = frozenset({"FREE", "_2X_FREE", "FREE_2X"})
# 优惠状态的复查间隔与每批数量。查询要走 M-Team API 且与刷流共用同一个线程，
# 因此每批有上限；免费优惠很少提前结束，半小时一轮足够。
DISCOUNT_REFRESH_INTERVAL_SECONDS = 30 * 60
DISCOUNT_REFRESH_BATCH_SIZE = 15
# 保种检查的执行间隔。它跑在自己的线程里，不受刷流周期时长影响。
RETENTION_INTERVAL_SECONDS = 60
# Reannounce scheduling is kept separate from the brush cycle and runs only when enabled.
AUTO_REANNOUNCE_SCAN_INTERVAL_SECONDS = 15
# 实测上传速率的统计窗口，与「最近一小时上传增量」这个设置同名同义。
UPLOAD_RATE_WINDOW_SECONDS = 3600
# 效率参照值取有产出任务的中位数。样本太少时中位数没有代表性，少于这个数量就
# 不给存量任务打分，它们既不显示分数也不会被淘汰。
EFFICIENCY_MIN_SAMPLE_TASKS = 3
# 磁盘超限淘汰的删除原因前缀。
EVICT_REASON_PREFIX = "磁盘超限淘汰 "
# Retry the original request three more times before skipping an RSS item.
DETAIL_RETRY_COUNT = 3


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
                        discount_end_unix REAL,
                        discount_checked_at REAL,
                        score REAL,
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
                        state TEXT NOT NULL DEFAULT '',
                        seeders INTEGER,
                        leechers INTEGER,
                        score REAL
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_brush_metrics_hash_time
                    ON brush_torrent_metrics (qbit_hash, observed_unix)
                    """
                )
                self._ensure_columns(
                    connection,
                    "brush_torrent_metrics",
                    (("seeders", "INTEGER"), ("leechers", "INTEGER"), ("score", "REAL")),
                )
                self._ensure_columns(
                    connection,
                    "brush_torrents",
                    (
                        ("discount_end_unix", "REAL"),
                        ("discount_checked_at", "REAL"),
                        ("score", "REAL"),
                    ),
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
                    CREATE TABLE IF NOT EXISTS brush_rss_rejections (
                        mteam_id TEXT PRIMARY KEY,
                        reason TEXT NOT NULL,
                        updated_at_unix REAL NOT NULL,
                        expires_at_unix REAL NOT NULL
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS brush_auto_reannounce (
                        torrent_hash TEXT PRIMARY KEY,
                        added_on REAL NOT NULL,
                        baseline_peers INTEGER,
                        attempts INTEGER NOT NULL DEFAULT 0,
                        next_attempt_at REAL NOT NULL,
                        stopped INTEGER NOT NULL DEFAULT 0,
                        updated_at TEXT NOT NULL
                    )
                    """
                )
                self._ensure_columns(
                    connection,
                    "brush_auto_reannounce",
                    (
                        ("pending_peer_count", "INTEGER"),
                        ("pending_attempt", "INTEGER"),
                        ("pending_since", "REAL"),
                        ("task_name", "TEXT NOT NULL DEFAULT ''"),
                    ),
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
                        deleted_count INTEGER NOT NULL DEFAULT 0,
                        trace_id TEXT NOT NULL DEFAULT '',
                        error_type TEXT NOT NULL DEFAULT '',
                        traceback TEXT NOT NULL DEFAULT ''
                    )
                    """
                )
                self._ensure_columns(
                    connection,
                    "brush_logs",
                    (
                        ("trace_id", "TEXT NOT NULL DEFAULT ''"),
                        ("error_type", "TEXT NOT NULL DEFAULT ''"),
                        ("traceback", "TEXT NOT NULL DEFAULT ''"),
                    ),
                )
                connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_brush_logs_time
                    ON brush_logs (occurred_unix, id)
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS messages (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        source TEXT NOT NULL DEFAULT '',
                        event_type TEXT NOT NULL DEFAULT '',
                        severity TEXT NOT NULL DEFAULT 'info',
                        title TEXT NOT NULL DEFAULT '',
                        message TEXT NOT NULL DEFAULT '',
                        details TEXT NOT NULL DEFAULT '',
                        trace_id TEXT NOT NULL DEFAULT '',
                        error_type TEXT NOT NULL DEFAULT '',
                        traceback TEXT NOT NULL DEFAULT '',
                        occurred_at TEXT NOT NULL,
                        occurred_unix REAL NOT NULL,
                        payload_json TEXT NOT NULL DEFAULT '{}'
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_messages_time
                    ON messages (occurred_unix, id)
                    """
                )
                self._backfill_message_history(connection)
            self.path.chmod(0o600)
        self._migrate_legacy_data()

    @staticmethod
    def _ensure_columns(
        connection: sqlite3.Connection,
        table: str,
        columns: tuple[tuple[str, str], ...],
    ) -> None:
        """为早期版本创建的表补上后加的字段。新库由 CREATE TABLE 直接建好，这里是空操作。"""
        existing = {
            str(row["name"]) for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
        }
        for name, definition in columns:
            if name not in existing:
                connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")

    @staticmethod
    def _insert_message(
        connection: sqlite3.Connection,
        *,
        source: str,
        event_type: str,
        severity: str,
        title: str,
        message: str,
        occurred_unix: float | None = None,
        occurred_at: str = "",
        details: str = "",
        trace_id: str = "",
        error_type: str = "",
        traceback_text: str = "",
        payload: dict[str, Any] | None = None,
    ) -> int:
        if occurred_unix is None:
            occurred_unix = time.time()
        occurred_unix = float(occurred_unix)
        occurred_at = occurred_at or datetime.fromtimestamp(
            occurred_unix, timezone.utc
        ).isoformat(timespec="seconds")
        cursor = connection.execute(
            """
            INSERT INTO messages
            (source, event_type, severity, title, message, details, trace_id,
             error_type, traceback, occurred_at, occurred_unix, payload_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(source), str(event_type), str(severity), str(title), str(message),
                str(details), str(trace_id), str(error_type), str(traceback_text),
                str(occurred_at), occurred_unix,
                json.dumps(payload or {}, ensure_ascii=False, default=str),
            ),
        )
        return int(cursor.lastrowid)

    @classmethod
    def _mirror_brush_log(cls, connection: sqlite3.Connection, row: dict[str, Any]) -> int:
        event_type = str(row.get("event_type", ""))
        source = str(row.get("source", "刷流"))
        status = str(row.get("status", "success"))
        message = str(row.get("message", ""))
        name = str(row.get("name", ""))
        occurred_unix = float(row.get("occurred_unix", time.time()) or time.time())
        occurred_at = str(row.get("occurred_at", ""))
        if event_type == "cycle":
            title = "刷流周期"
            if status == "running":
                message = "刷流周期开始"
            elif status == "error":
                message = message or "刷流周期失败"
            else:
                message = message or (
                    f"刷流周期完成：新增 {int(row.get('added_count', 0) or 0)} 个，"
                    f"删除 {int(row.get('deleted_count', 0) or 0)} 个"
                )
            if status != "running" and row.get("finished_unix"):
                occurred_unix = float(row["finished_unix"])
                occurred_at = str(row.get("finished_at", "") or occurred_at)
        elif event_type == "added":
            title = "新增种子"
            message = message or f"已添加种子：{name or row.get('mteam_id', '未知任务')}"
        elif event_type == "deleted":
            title = f"{source}：删除任务"
            message = str(row.get("reason", "") or message or "已删除任务")
        else:
            title = f"{source}：{event_type or '消息'}"
            message = message or title
        return cls._insert_message(
            connection,
            source=source,
            event_type=event_type,
            severity="error" if status == "error" else "info",
            title=title,
            message=message,
            occurred_unix=occurred_unix,
            occurred_at=occurred_at,
            details=str(row.get("reason", "") or ""),
            trace_id=str(row.get("trace_id", "") or ""),
            error_type=str(row.get("error_type", "") or ""),
            traceback_text=str(row.get("traceback", "") or ""),
            payload=row,
        )

    @classmethod
    def _backfill_message_history(cls, connection: sqlite3.Connection) -> None:
        migrated = connection.execute(
            "SELECT 1 FROM brush_meta WHERE key = 'message_center_backfilled'"
        ).fetchone()
        if migrated:
            return
        rows = connection.execute("SELECT * FROM brush_logs ORDER BY id").fetchall()
        for row in rows:
            cls._mirror_brush_log(connection, dict(row))
        connection.execute(
            "INSERT OR REPLACE INTO brush_meta (key, value) VALUES ('message_center_backfilled', ?)",
            (utc_now(),),
        )

    @staticmethod
    def _decode_message(row: sqlite3.Row | dict[str, Any], *, include_traceback: bool) -> dict[str, Any]:
        result = dict(row)
        try:
            payload = json.loads(str(result.pop("payload_json", "{}")))
        except json.JSONDecodeError:
            payload = {}
        if not include_traceback and isinstance(payload, dict):
            payload.pop("traceback", None)
        result["payload"] = payload
        if not include_traceback:
            result.pop("traceback", None)
        return result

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

    def cached_rejection(self, mteam_id: str, now_unix: float | None = None) -> str | None:
        if now_unix is None:
            now_unix = time.time()
        key = str(mteam_id).strip()
        if not key:
            return None
        with self._lock, self._connection() as connection:
            row = connection.execute(
                "SELECT reason, expires_at_unix FROM brush_rss_rejections WHERE mteam_id = ?",
                (key,),
            ).fetchone()
            if row is None:
                return None
            if float(row["expires_at_unix"] or 0) <= float(now_unix):
                connection.execute("DELETE FROM brush_rss_rejections WHERE mteam_id = ?", (key,))
                return None
            return str(row["reason"] or "")

    def cache_rejection(
        self,
        mteam_id: str,
        reason: str,
        ttl_minutes: int | float,
        now_unix: float | None = None,
    ) -> None:
        key = str(mteam_id).strip()
        if not key:
            return
        if now_unix is None:
            now_unix = time.time()
        try:
            ttl = max(0.0, float(ttl_minutes))
        except (TypeError, ValueError):
            ttl = 0.0
        with self._lock, self._connection() as connection:
            if ttl <= 0:
                connection.execute("DELETE FROM brush_rss_rejections WHERE mteam_id = ?", (key,))
                return
            connection.execute(
                """
                INSERT INTO brush_rss_rejections (mteam_id, reason, updated_at_unix, expires_at_unix)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(mteam_id) DO UPDATE SET
                    reason = excluded.reason,
                    updated_at_unix = excluded.updated_at_unix,
                    expires_at_unix = excluded.expires_at_unix
                """,
                (key, str(reason), float(now_unix), float(now_unix) + ttl * 60),
            )

    def purge_expired_rejections(self, now_unix: float | None = None) -> int:
        if now_unix is None:
            now_unix = time.time()
        with self._lock, self._connection() as connection:
            cursor = connection.execute(
                "DELETE FROM brush_rss_rejections WHERE expires_at_unix <= ?",
                (float(now_unix),),
            )
            return max(0, int(cursor.rowcount))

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

    def record_deletion_cooldown(
        self,
        mteam_id: str,
        cooldown_hours: int | float,
        reason: str = "stallDL",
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
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(mteam_id) DO UPDATE SET
                    reason = excluded.reason,
                    deleted_at = excluded.deleted_at,
                    deleted_unix = excluded.deleted_unix,
                    cooldown_until = excluded.cooldown_until,
                    cooldown_until_unix = excluded.cooldown_until_unix
                """,
                (
                    mteam_id,
                    str(reason),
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
            connection.execute(
                "DELETE FROM messages WHERE occurred_unix < ?",
                (cutoff,),
            )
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
            row = connection.execute("SELECT * FROM brush_logs WHERE id = ?", (run_id,)).fetchone()
            if row:
                self._mirror_brush_log(connection, dict(row))
            return run_id

    def finish_brush_run(
        self,
        run_id: int,
        *,
        status: str,
        message: str,
        added_count: int = 0,
        deleted_count: int = 0,
        trace_id: str = "",
        error_type: str = "",
        traceback_text: str = "",
        now_unix: float | None = None,
    ) -> int | None:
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
                    added_count = ?, deleted_count = ?, trace_id = ?, error_type = ?, traceback = ?
                WHERE id = ? AND event_type = 'cycle'
                """,
                (
                    str(status),
                    finished_at,
                    finished_unix,
                    str(message),
                    max(0, int(added_count)),
                    max(0, int(deleted_count)),
                    str(trace_id),
                    str(error_type),
                    str(traceback_text),
                    int(run_id),
                ),
            )
            row = connection.execute("SELECT * FROM brush_logs WHERE id = ?", (int(run_id),)).fetchone()
            if row:
                return self._mirror_brush_log(connection, dict(row))
            return None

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
            cursor = connection.execute(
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
            row = connection.execute("SELECT * FROM brush_logs WHERE id = ?", (int(cursor.lastrowid),)).fetchone()
            if row:
                self._mirror_brush_log(connection, dict(row))

    def record_message(
        self,
        *,
        source: str,
        event_type: str,
        severity: str,
        title: str,
        message: str,
        details: str = "",
        trace_id: str = "",
        error_type: str = "",
        traceback_text: str = "",
        payload: dict[str, Any] | None = None,
        occurred_unix: float | None = None,
    ) -> int:
        """Persist a message or error in the shared message center."""
        level = str(severity).lower()
        if level not in {"info", "warning", "error"}:
            level = "info"
        with self._lock, self._connection() as connection:
            return self._insert_message(
                connection,
                source=source,
                event_type=event_type,
                severity=level,
                title=title,
                message=message,
                details=details,
                trace_id=trace_id,
                error_type=error_type,
                traceback_text=traceback_text,
                payload=payload,
                occurred_unix=occurred_unix,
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

    def messages(self, page: int = 1, page_size: int = 20, severity: str = "all") -> dict[str, Any]:
        page = max(1, int(page))
        page_size = min(100, max(1, int(page_size)))
        level = str(severity or "all").lower()
        if level not in {"all", "info", "warning", "error"}:
            level = "all"
        where = "" if level == "all" else "WHERE severity = ?"
        params: tuple[Any, ...] = () if level == "all" else (level,)
        with self._lock, self._connection() as connection:
            total = int(connection.execute(
                f"SELECT COUNT(*) FROM messages {where}", params
            ).fetchone()[0])
            max_id = int(connection.execute("SELECT COALESCE(MAX(id), 0) FROM messages").fetchone()[0])
            rows = connection.execute(
                f"SELECT * FROM messages {where} ORDER BY occurred_unix DESC, id DESC LIMIT ? OFFSET ?",
                (*params, page_size, (page - 1) * page_size),
            ).fetchall()
        return {
            "items": [self._decode_message(row, include_traceback=False) for row in rows],
            "page": page,
            "page_size": page_size,
            "severity": level,
            "total": total,
            "total_pages": (total + page_size - 1) // page_size if total else 0,
            "latest_id": max_id,
        }

    def message(self, message_id: int) -> dict[str, Any] | None:
        with self._lock, self._connection() as connection:
            row = connection.execute("SELECT * FROM messages WHERE id = ?", (int(message_id),)).fetchone()
        return self._decode_message(row, include_traceback=True) if row else None

    def messages_after(self, message_id: int, limit: int = 100) -> list[dict[str, Any]]:
        limit = min(500, max(1, int(limit)))
        with self._lock, self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM messages WHERE id > ? ORDER BY id LIMIT ?",
                (max(0, int(message_id)), limit),
            ).fetchall()
        return [self._decode_message(row, include_traceback=False) for row in rows]

    def latest_message_id(self) -> int:
        with self._lock, self._connection() as connection:
            return int(connection.execute("SELECT COALESCE(MAX(id), 0) FROM messages").fetchone()[0])

    def rows(self) -> list[dict[str, Any]]:
        with self._lock, self._connection() as connection:
            return [dict(row) for row in connection.execute(
                "SELECT * FROM brush_torrents ORDER BY added_at DESC"
            ).fetchall()]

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
                    str(torrent_hash).lower(), float(added_on), baseline_peers,
                    max(0, int(attempts)), float(next_attempt_at), int(bool(stopped)), utc_now(),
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
                    peer_count, max(1, int(attempt)), float(pending_since),
                    str(task_name), utc_now(), str(torrent_hash).lower(),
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
        discount_end_unix: float | None = None,
    ) -> None:
        now = utc_now()
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                INSERT INTO brush_torrents
                (mteam_id, qbit_hash, name, category, size_bytes, discount, discount_end_unix, state,
                 progress, added_at, updated_at, last_seen_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'active', 0, ?, ?, ?)
                ON CONFLICT(mteam_id) DO UPDATE SET
                    qbit_hash = excluded.qbit_hash,
                    name = excluded.name,
                    category = excluded.category,
                    size_bytes = excluded.size_bytes,
                    discount = excluded.discount,
                    discount_end_unix = excluded.discount_end_unix,
                    state = 'active',
                    updated_at = excluded.updated_at,
                    last_seen_at = excluded.last_seen_at
                """,
                (
                    str(mteam_id), str(qbit_hash), name, category, int(size_bytes),
                    discount, discount_end_unix, now, now, now,
                ),
            )

    def update_discount(
        self,
        mteam_id: str,
        discount: str,
        discount_end_unix: float | None,
        checked_at: float | None = None,
    ) -> None:
        """写入单个任务最新的优惠信息，并记录这次查询时间。"""
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                UPDATE brush_torrents
                SET discount = ?, discount_end_unix = ?, discount_checked_at = ?, updated_at = ?
                WHERE mteam_id = ?
                """,
                (
                    str(discount),
                    discount_end_unix,
                    time.time() if checked_at is None else float(checked_at),
                    utc_now(),
                    str(mteam_id),
                ),
            )

    def mark_discount_checked(self, mteam_id: str, checked_at: float | None = None) -> None:
        """只更新查询时间，不动优惠本身。查询失败时用它把该任务排到队尾。"""
        with self._lock, self._connection() as connection:
            connection.execute(
                "UPDATE brush_torrents SET discount_checked_at = ? WHERE mteam_id = ?",
                (time.time() if checked_at is None else float(checked_at), str(mteam_id)),
            )

    def discount_refresh_batch(self, limit: int) -> list[dict[str, Any]]:
        """挑出下一批要查询优惠的任务。

        未完成的排在前面（只有它们会被「失去免费优惠」这条规则删除），同组里优先
        最久没查过的；`discount_checked_at` 为 NULL 的历史任务排在最前。每批有上限，
        因为查询要走 M-Team API，而刷流和保种检查跑在同一个线程里。
        """
        if limit <= 0:
            return []
        with self._lock, self._connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM brush_torrents
                ORDER BY (progress < 1) DESC, discount_checked_at ASC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
            return [dict(row) for row in rows]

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

    def record_metric(
        self,
        task: dict[str, Any],
        record: dict[str, Any] | None = None,
        score: float | None = None,
    ) -> None:
        torrent_hash = str(task.get("hash", "")).strip()
        if not torrent_hash:
            return
        downloaded = task.get("completed")
        if downloaded is None:
            downloaded = task.get("downloaded")
        counts = swarm_counts(task)
        seeders, leechers = counts if counts is not None else (None, None)
        # 分数由调用方算好传进来（见 `_task_score`）：它是实测效率分，和候选用的
        # swarm 预测分不同刻度，不能在这里自己算，否则会混进两个量纲。
        observed_unix = time.time()
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                INSERT INTO brush_torrent_metrics
                (qbit_hash, observed_at, observed_unix, progress, downloaded_bytes,
                 uploaded_bytes, download_speed, upload_speed, state, seeders, leechers, score)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    seeders,
                    leechers,
                    score,
                ),
            )
            connection.execute(
                "DELETE FROM brush_torrent_metrics WHERE observed_unix < ?",
                (observed_unix - 8 * 24 * 60 * 60,),
            )
            # 顺手把最新分数写到追踪表上：任务列表每 3 秒取一次，不能每次都去
            # 扫指标历史，所以这里落一份快照供展示直接读。
            mteam_id = str((record or {}).get("mteam_id", "")).strip()
            if mteam_id:
                connection.execute(
                    "UPDATE brush_torrents SET score = ? WHERE mteam_id = ?", (score, mteam_id)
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
        self._retention_lock = threading.Lock()
        # reconcile 会对比「当前 qBittorrent 任务列表」和数据库记录，删掉对不上的那
        # 些。两个线程各拿一份快照去调它，就会用旧快照删掉对方刚写入的记录，所以统一
        # 串行化。
        self._reconcile_lock = threading.Lock()
        self._wake = threading.Event()
        self._retention_wake = threading.Event()
        self._reannounce_wake = threading.Event()
        self._stop = threading.Event()
        self._cycle_stop = threading.Event()
        self._http_cancellation_lock = threading.Lock()
        self._active_http_cancellations: set[CancellationToken] = set()
        self._http_cancellation_local = threading.local()
        self._thread: threading.Thread | None = None
        self._retention_thread: threading.Thread | None = None
        self._reannounce_thread: threading.Thread | None = None
        self._reannounce_error_signature = ""
        self._reannounce_error_at = 0.0
        self._status_lock = threading.Lock()
        self._status: dict[str, Any] = {
            "running": False,
            "last_started": "",
            "last_finished": "",
            "last_added": 0,
            "last_message": "",
            "progress_percent": 0,
            "progress_label": "尚未运行",
            "progress_activity": "idle",
            "cycle_eta_seconds": None,
            "current_candidate": None,
            "previous_candidate": None,
            "last_error": "",
            "last_error_at": "",
            "last_trace_id": "",
            "last_error_type": "",
            "last_traceback": "",
            "qbit_connection_error": "",
            "qbit_connection_error_at": "",
        }
        self._cycle_active = False
        self._retention_active = False
        self._activity_progress: dict[str, dict[str, Any]] = {
            "cycle": {
                "progress_percent": 0,
                "progress_label": "尚未运行",
                "cycle_eta_seconds": None,
                "current_candidate": None,
                "previous_candidate": None,
            },
            "retention": {"progress_percent": 0, "progress_label": "等待保种检查"},
        }
        self._next_brush_at: float | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._cycle_stop.clear()
        self._thread = threading.Thread(target=self._run_loop, name="web-brush", daemon=True)
        self._retention_thread = threading.Thread(
            target=self._retention_loop, name="web-brush-retention", daemon=True
        )
        self._reannounce_thread = threading.Thread(
            target=self._auto_reannounce_loop, name="web-brush-reannounce", daemon=True
        )
        self._thread.start()
        self._retention_thread.start()
        self._reannounce_thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._cycle_stop.set()
        self._cancel_active_http()
        self._wake.set()
        self._retention_wake.set()
        self._reannounce_wake.set()
        for thread in (self._thread, self._retention_thread, self._reannounce_thread):
            if thread and thread.is_alive():
                thread.join(timeout=5)

    def wake(self) -> None:
        self._wake.set()
        self._reannounce_wake.set()

    def set_enabled(self, enabled: bool) -> dict[str, Any]:
        was_enabled = bool(self.settings.load().get("brush_enabled", False))
        self.settings.update({"brush_enabled": bool(enabled)})
        if was_enabled != bool(enabled):
            try:
                self.state.record_message(
                    source="刷流",
                    event_type="service_state",
                    severity="info",
                    title="刷流服务状态",
                    message="刷流已启用" if enabled else "刷流已停止",
                )
            except Exception:
                pass  # A notification write must not prevent service control.
        if enabled:
            self._cycle_stop.clear()
            self._wake.set()
            return {"message": "刷流已开始", "enabled": True}
        self._cycle_stop.set()
        self._cancel_active_http()
        self._wake.set()
        return {"message": "已停止刷流，正在中断当前请求并停止继续处理", "enabled": False}

    @contextmanager
    def _http_cancellation_scope(self):
        current = getattr(self._http_cancellation_local, "token", None)
        if current is not None:
            yield current
            return
        token = CancellationToken()
        with self._http_cancellation_lock:
            self._active_http_cancellations.add(token)
        self._http_cancellation_local.token = token
        try:
            yield token
        finally:
            self._http_cancellation_local.token = None
            with self._http_cancellation_lock:
                self._active_http_cancellations.discard(token)

    def _current_http_cancellation(self) -> CancellationToken | None:
        return getattr(self._http_cancellation_local, "token", None)

    def _cancel_active_http(self) -> None:
        with self._http_cancellation_lock:
            cancellations = list(self._active_http_cancellations)
        for cancellation in cancellations:
            cancellation.cancel()

    def _qbit_client(self, values: dict[str, Any]) -> QBitClient:
        return QBitClient(values, cancellation=self._current_http_cancellation())

    def _mteam_client(self, values: dict[str, Any]) -> MTeamClient:
        return MTeamClient(values, cancellation=self._current_http_cancellation())

    @staticmethod
    def missing_required_configuration(values: dict[str, Any]) -> list[str]:
        required = [
            ("mt_host", "M-Team API 地址"),
            ("mt_api_key", "M-Team API key"),
            ("mt_rss_url_brush", "刷流 RSS 地址"),
        ]
        missing = [label for key, label in required if not str(values.get(key, "")).strip()]
        if not is_qbit_configured(values):
            missing.insert(0, "qBittorrent WebUI 地址")
        return missing

    def start_brush(self) -> dict[str, Any]:
        values = self.settings.load()
        missing = self.missing_required_configuration(values)
        if missing:
            self.set_enabled(False)
            error = WebAppError("开始刷流前请补全以下必填设置：" + "、".join(missing))
            error.missing_fields = missing
            raise error
        try:
            qbit = self._qbit_client(values)
            qbit.test_connection()
        except Exception as exc:
            error = self._qbit_connection_failure(exc, "点击开始刷流时的连接检查")
            self.set_enabled(False)
            raise error from exc
        self._clear_qbit_connection_error()
        return self.set_enabled(True)

    def _qbit_connection_failure(self, exc: Exception, context: str) -> WebAppError:
        diagnostic = exception_diagnostics(exc)
        message = (
            f"{context}失败：无法连接或认证 qBittorrent：{diagnostic['message']}。"
            "请检查 WebUI 地址、API key 或匿名访问设置。"
        )
        self._set_status(
            qbit_connection_error=message,
            qbit_connection_error_at=diagnostic["error_at"],
        )
        return WebAppError(message, 502)

    def _clear_qbit_connection_error(self) -> None:
        with self._status_lock:
            previous = self._status.get("qbit_connection_error", "")
            updates: dict[str, Any] = {
                "qbit_connection_error": "",
                "qbit_connection_error_at": "",
            }
            if previous and self._status.get("last_error") == previous:
                updates.update({
                    "last_error": "",
                    "last_error_at": "",
                    "last_trace_id": "",
                    "last_error_type": "",
                    "last_traceback": "",
                })
            self._status.update(updates)

    def status(self) -> dict[str, Any]:
        with self._status_lock:
            result = dict(self._status)
            next_brush_at = self._next_brush_at
            cycle_running = self._cycle_active
            retention_running = self._retention_active
            active_activity = "cycle" if cycle_running else "retention" if retention_running else ""
            if active_activity:
                result.update(self._activity_progress[active_activity])
                result["progress_activity"] = active_activity
            result["running"] = cycle_running or retention_running
        values = self.settings.load()
        enabled = bool(values.get("brush_enabled", False))
        scheduler_ready = enabled and self._configuration_complete(values)
        result.update({
            "enabled": enabled,
            "interval_seconds": int(values.get("brush_interval_seconds", 120)),
            "tracked_count": self.state.count(),
            "scheduler_ready": scheduler_ready,
            "missing_required_configuration": self.missing_required_configuration(values),
            "qbit_connection_error": result.get("qbit_connection_error", ""),
            "qbit_connection_error_at": result.get("qbit_connection_error_at", ""),
            "next_run_in_seconds": (
                max(0, int(next_brush_at - time.monotonic()))
                if next_brush_at is not None and scheduler_ready and not cycle_running
                else None
            ),
        })
        return result

    def _set_progress(self, percent: float, label: str, activity: str = "cycle") -> None:
        self._set_status(
            progress_percent=max(0, min(100, round(percent))),
            progress_label=label,
            progress_activity=activity,
        )

    @staticmethod
    def _configuration_complete(values: dict[str, Any]) -> bool:
        return not BrushService.missing_required_configuration(values)

    def _set_next_brush_at(self, deadline: float | None) -> None:
        with self._status_lock:
            self._next_brush_at = deadline

    def _set_activity_active(self, activity: str, active: bool) -> None:
        with self._status_lock:
            if activity == "cycle":
                self._cycle_active = active
            elif activity == "retention":
                self._retention_active = active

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
            error = WebAppError("刷流任务正在运行", 409)
            try:
                message_id = self.state.record_message(
                    source="刷流",
                    event_type="cycle_rejected",
                    severity="error",
                    title="无法启动刷流",
                    message=error.message,
                    details="收到手动刷流请求时，已有一个刷流周期正在运行。",
                    error_type="WebAppError",
                )
                setattr(error, "message_id", message_id)
            except Exception:
                pass
            raise error
        self._set_activity_active("cycle", True)
        try:
            self._cycle_stop.clear()
            self._set_status(
                running=True,
                last_started=utc_now(),
                progress_percent=0,
                progress_label="准备刷流",
                progress_activity="cycle",
                cycle_eta_seconds=None,
                current_candidate=None,
                previous_candidate=None,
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
                progress_percent=100,
                progress_label="本轮刷流完成",
                progress_activity="cycle",
                cycle_eta_seconds=None,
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
                    progress_label="刷流已停止",
                    progress_activity="cycle",
                    cycle_eta_seconds=None,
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
                progress_label="本轮刷流失败",
                progress_activity="cycle",
                cycle_eta_seconds=None,
                last_error=diagnostic["message"],
                last_error_at=diagnostic["error_at"],
                last_trace_id=diagnostic["trace_id"],
                last_error_type=diagnostic["error_type"],
                last_traceback=diagnostic["traceback"],
            )
            raise
        finally:
            self._set_activity_active("cycle", False)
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

    def record_map(self) -> dict[str, dict[str, Any]]:
        """已追踪的刷流任务记录，按 qBittorrent hash（小写）索引。"""
        return {
            str(row.get("qbit_hash", "")).lower(): row
            for row in self.state.rows()
            if row.get("qbit_hash")
        }

    def update_category(self, torrent_hash: str, category: str) -> None:
        self.state.update_category(torrent_hash, category)

    def remove_hash(self, torrent_hash: str) -> None:
        self.state.remove_hash(torrent_hash)

    def _run_loop(self) -> None:
        """刷流周期与优惠复查。这两件事都要走 M-Team API，放在同一个线程里。"""
        next_brush_at = 0.0
        last_discount_refresh_at = time.monotonic()
        while not self._stop.is_set():
            values = self.settings.load()
            config_complete = self._configuration_complete(values)

            if not bool(values.get("brush_enabled", False)) or not config_complete:
                self._cycle_stop.set()
                next_brush_at = 0.0
                self._set_next_brush_at(None)
                last_discount_refresh_at = time.monotonic()
                wait_seconds = 30
            else:
                now = time.monotonic()
                interval = max(30, int(values.get("brush_interval_seconds", 120)))
                if next_brush_at <= 0:
                    next_brush_at = now
                self._set_next_brush_at(next_brush_at)
                if now >= next_brush_at:
                    self._run_background_cycle()
                    next_brush_at = time.monotonic() + interval
                    self._set_next_brush_at(next_brush_at)

                now = time.monotonic()
                if now - last_discount_refresh_at >= DISCOUNT_REFRESH_INTERVAL_SECONDS:
                    # 必须兜住：这个循环没有外层保护，异常逃出去会让整个刷流线程静默退出。
                    try:
                        self._run_discount_refresh()
                    except BrushStopped:
                        pass
                    except Exception as exc:  # noqa: BLE001
                        self._record_background_error(exc, activity="discount")
                    last_discount_refresh_at = time.monotonic()

                wait_seconds = max(0.5, min(60, next_brush_at - time.monotonic()))
            self._wake.wait(wait_seconds)
            self._wake.clear()

    def _retention_loop(self) -> None:
        """保种检查独立成一个线程。

        刷流周期要按通用 API 间隔逐个拉 M-Team 详情，间隔设到
        十几秒时一轮能跑十几分钟。两者原来跑在同一个线程里，这期间保种检查完全不执行，
        指标出现空洞，stallDL 和「持续低分」这类依赖连续采样的判定也跟着失效。
        """
        last_check_at = 0.0
        while not self._stop.is_set():
            values = self.settings.load()
            qbit_ok = is_qbit_configured(values)
            mt_ok = bool(str(values.get("mt_api_key", "")).strip())
            config_complete = qbit_ok and mt_ok

            if not config_complete:
                last_check_at = 0.0
                self._retention_wake.wait(30)
                self._retention_wake.clear()
                continue

            if not bool(values.get("brush_enabled", False)):
                last_check_at = 0.0
                self._sync_only()
                self._retention_wake.wait(30)
                self._retention_wake.clear()
                continue
            if time.monotonic() - last_check_at >= RETENTION_INTERVAL_SECONDS:
                self._run_background_retention(values)
                last_check_at = time.monotonic()
            remaining = RETENTION_INTERVAL_SECONDS - (time.monotonic() - last_check_at)
            self._retention_wake.wait(max(1.0, remaining))
            self._retention_wake.clear()

    def _run_discount_refresh(self) -> None:
        with self._http_cancellation_scope():
            self._run_discount_refresh_inner()

    def _run_discount_refresh_inner(self) -> None:
        """分批刷新刷流任务的优惠状态。

        加种时就记录了免费到期时间，但升级前加入的任务没有这份数据，
        需要补查；免费优惠偶尔也会提前结束，所以定期复查一遍。运行在刷流和保种检查
        所在的同一个线程里，因此每批都有数量上限，避免长时间占住线程。
        """
        rows = self.state.discount_refresh_batch(DISCOUNT_REFRESH_BATCH_SIZE)
        if not rows:
            return
        values = self.settings.load()
        mt = self._mteam_client(values)
        delay_min = float(values.get("common_api_delay_min_seconds", values.get("brush_api_request_delay_min", 3)) or 0)
        delay_max = float(values.get("common_api_delay_max_seconds", values.get("brush_api_request_delay_max", 5)) or delay_min)
        for row in rows:
            mteam_id = str(row.get("mteam_id", "")).strip()
            if not mteam_id:
                continue
            try:
                self._delay(delay_min, delay_max)
                details = mt.detail(mteam_id)
                self._check_stopped()
                status = details.get("status") if isinstance(details.get("status"), dict) else {}
                discount = str(status.get("discount") or details.get("discount") or "").upper()
                free_end = parse_datetime(status.get("discountEndTime"))
                # 没有到期时间时写 0 而不是 NULL：0 表示「免费且不会到期」，与「还没查过」
                # 区分开，否则永久免费的种子每次都会被重新查询。
                self.state.update_discount(
                    mteam_id, discount, free_end.timestamp() if free_end else 0.0
                )
            except BrushStopped:
                raise
            except Exception as exc:  # noqa: BLE001 - 单个任务查不到不该拖住整批
                # 仍然标记成已查询：这批是按「最久没查过」排序的，失败的任务如果一直
                # 排在队首，后面的任务就永远轮不到。
                self.state.mark_discount_checked(mteam_id)
                if isinstance(exc, ApiError) and self._is_torrent_not_found_error(exc):
                    self._record_discount_warning(mteam_id, exc)
                else:
                    self._record_background_error(exc, activity="discount")

    @staticmethod
    def _is_torrent_not_found_error(exc: ApiError) -> bool:
        message = str(getattr(exc, "message", exc)).replace("種", "种")
        return "种子未找到" in message

    def _record_discount_warning(self, mteam_id: str, exc: ApiError) -> None:
        try:
            self.state.record_message(
                source="刷流",
                event_type="background_warning",
                severity="warning",
                title="优惠状态复查警告",
                message=f"M-Team 中找不到种子 {mteam_id}，已跳过本次优惠状态复查。",
                details="刷流后台任务：discount",
                payload={"mteam_id": mteam_id, "upstream_message": str(exc)},
            )
        except Exception:
            pass  # Warnings must not interrupt the background refresh loop.

    def _auto_reannounce_loop(self) -> None:
        while not self._stop.is_set():
            values = self.settings.load()
            enabled = bool(values.get("common_auto_reannounce_enabled", False))
            if enabled and is_qbit_configured(values):
                try:
                    self._run_auto_reannounce_scan(values)
                    self._reannounce_error_signature = ""
                    wait_seconds = AUTO_REANNOUNCE_SCAN_INTERVAL_SECONDS
                except Exception as exc:  # noqa: BLE001 - this worker must keep running
                    self._record_auto_reannounce_error(exc)
                    wait_seconds = 60
            else:
                wait_seconds = 30
            self._reannounce_wake.wait(wait_seconds)
            self._reannounce_wake.clear()

    def _run_auto_reannounce_scan(
        self,
        values: dict[str, Any],
        *,
        now_unix: float | None = None,
    ) -> None:
        if now_unix is None:
            now_unix = time.time()
        max_age_seconds = max(1, int(values.get("common_auto_reannounce_age_minutes", 60) or 60)) * 60
        max_attempts = max(1, int(values.get("common_auto_reannounce_max_attempts", 10) or 10))
        growth_percent = max(0, int(values.get("common_auto_reannounce_peer_growth_percent", 50) or 0))
        min_interval = max(15, int(values.get("common_auto_reannounce_interval_min_seconds", 90) or 90))
        max_interval = max(min_interval, int(values.get("common_auto_reannounce_interval_max_seconds", 150) or 150))

        qbit = QBitClient(values)
        qbit.login()
        tasks = qbit.tasks()
        active_hashes = {
            str(task.get("hash", "")).strip().lower()
            for task in tasks
            if str(task.get("hash", "")).strip()
        }
        states = self.state.auto_reannounce_states()
        task_by_hash = {
            str(task.get("hash", "")).strip().lower(): task
            for task in tasks
            if str(task.get("hash", "")).strip()
        }
        self._resolve_auto_reannounce_notifications(task_by_hash, states, now_unix)
        self.state.prune_auto_reannounce_states(active_hashes, now_unix - max_age_seconds)
        states = self.state.auto_reannounce_states()

        for task in tasks:
            torrent_hash = str(task.get("hash", "")).strip().lower()
            if not torrent_hash:
                continue
            state_name = str(task.get("state", "")).strip().lower()
            current = states.get(torrent_hash)
            if self._auto_reannounce_is_downloading(task, state_name):
                if current and not current.get("stopped"):
                    self.state.save_auto_reannounce_state(
                        torrent_hash,
                        added_on=float(current["added_on"]),
                        baseline_peers=current.get("baseline_peers"),
                        attempts=int(current.get("attempts", 0)),
                        next_attempt_at=float(current.get("next_attempt_at", 0) or 0),
                        stopped=True,
                    )
                continue
            if state_name != "stalleddl":
                continue

            try:
                added_on = float(task.get("added_on", 0) or 0)
            except (TypeError, ValueError):
                continue
            age_seconds = now_unix - added_on
            if added_on <= 0 or age_seconds < 0 or age_seconds >= max_age_seconds:
                continue
            peer_count = self._auto_reannounce_peer_count(task)

            if current is None or abs(float(current.get("added_on", 0) or 0) - added_on) > 1:
                next_attempt_at = now_unix + random.uniform(min_interval, max_interval)
                self.state.save_auto_reannounce_state(
                    torrent_hash,
                    added_on=added_on,
                    baseline_peers=peer_count,
                    attempts=0,
                    next_attempt_at=next_attempt_at,
                )
                states[torrent_hash] = {
                    "torrent_hash": torrent_hash,
                    "added_on": added_on,
                    "baseline_peers": peer_count,
                    "attempts": 0,
                    "next_attempt_at": next_attempt_at,
                    "stopped": 0,
                }
                continue

            if current.get("stopped"):
                continue
            attempts = int(current.get("attempts", 0) or 0)
            baseline_peers = current.get("baseline_peers")
            baseline_known = baseline_peers is not None
            if baseline_peers is None and peer_count is not None:
                baseline_peers = peer_count
            if attempts >= max_attempts:
                self.state.save_auto_reannounce_state(
                    torrent_hash,
                    added_on=added_on,
                    baseline_peers=baseline_peers,
                    attempts=attempts,
                    next_attempt_at=float(current.get("next_attempt_at", 0) or 0),
                    stopped=True,
                )
                continue
            if now_unix < float(current.get("next_attempt_at", 0) or 0):
                if baseline_peers != current.get("baseline_peers"):
                    self.state.save_auto_reannounce_state(
                        torrent_hash,
                        added_on=added_on,
                        baseline_peers=baseline_peers,
                        attempts=attempts,
                        next_attempt_at=float(current.get("next_attempt_at", 0) or 0),
                    )
                continue
            if (
                attempts > 0
                and baseline_known
                and peer_count is not None
                and self._auto_reannounce_peer_growth_insufficient(
                    int(baseline_peers), peer_count, growth_percent
                )
            ):
                self.state.save_auto_reannounce_state(
                    torrent_hash,
                    added_on=added_on,
                    baseline_peers=int(baseline_peers),
                    attempts=attempts,
                    next_attempt_at=float(current.get("next_attempt_at", 0) or 0),
                    stopped=True,
                )
                continue

            attempts += 1
            next_attempt_at = now_unix + random.uniform(min_interval, max_interval)
            self.state.save_auto_reannounce_state(
                torrent_hash,
                added_on=added_on,
                baseline_peers=baseline_peers,
                attempts=attempts,
                next_attempt_at=next_attempt_at,
                stopped=attempts >= max_attempts,
            )
            states[torrent_hash] = {
                **current,
                "baseline_peers": baseline_peers,
                "attempts": attempts,
                "next_attempt_at": next_attempt_at,
                "stopped": int(attempts >= max_attempts),
            }
            try:
                qbit.reannounce_torrent(torrent_hash)
                self.state.mark_auto_reannounce_pending(
                    torrent_hash,
                    peer_count=peer_count,
                    attempt=attempts,
                    pending_since=now_unix,
                    task_name=str(task.get("name", "") or torrent_hash[:12]),
                )
            except Exception as exc:  # noqa: BLE001 - one bad tracker must not block other torrents
                self._record_auto_reannounce_task_warning(torrent_hash, attempts, exc)

    def _resolve_auto_reannounce_notifications(
        self,
        task_by_hash: dict[str, dict[str, Any]],
        states: dict[str, dict[str, Any]],
        now_unix: float,
    ) -> None:
        # Give qBittorrent a few scans to refresh tracker peer totals after the accepted request.
        refresh_timeout_seconds = 60
        for torrent_hash, state in states.items():
            attempt = state.get("pending_attempt")
            if attempt is None:
                continue
            task = task_by_hash.get(torrent_hash)
            before = state.get("pending_peer_count")
            after = self._auto_reannounce_peer_count(task) if task else None
            pending_since = float(state.get("pending_since") or now_unix)
            if task is not None and after is None and now_unix - pending_since < refresh_timeout_seconds:
                continue

            if task is None:
                change_text = "任务已不在活动列表中，无法读取更新后的 peer 数"
            elif after is None:
                change_text = "暂时无法读取更新后的 peer 数"
            elif before is None:
                change_text = f"更新后的 peer 数为 {after}，请求前的 peer 数不可用"
            else:
                delta = after - int(before)
                if delta > 0:
                    change_text = f"peer 数增加了 {delta} 个（{before} → {after}）"
                elif delta < 0:
                    change_text = f"peer 数减少了 {abs(delta)} 个（{before} → {after}）"
                else:
                    change_text = f"peer 数没有变化（{before} → {after}）"

            added_on = float(state.get("added_on", 0) or 0)
            age_seconds = max(0, now_unix - added_on) if added_on > 0 else 0
            task_name = str(state.get("task_name", "") or torrent_hash[:12])
            self.state.record_message(
                source="自动 reannounce",
                event_type="auto_reannounce_result",
                severity="info",
                title="新任务已完成 reannounce",
                message=(
                    f"任务“{task_name}”第 {int(attempt)} 次 reannounce 完成；"
                    f"{change_text}；任务已加入 {self._format_auto_reannounce_age(age_seconds)}。"
                ),
                payload={
                    "torrent_hash": torrent_hash,
                    "task_name": task_name,
                    "attempt": int(attempt),
                    "peer_count_before": before,
                    "peer_count_after": after,
                    "task_age_seconds": int(age_seconds),
                },
                occurred_unix=now_unix,
            )
            self.state.clear_auto_reannounce_pending(torrent_hash)

    @staticmethod
    def _format_auto_reannounce_age(age_seconds: float) -> str:
        total_minutes = max(0, int(age_seconds // 60))
        if total_minutes < 1:
            return "不足 1 分钟"
        if total_minutes < 60:
            return f"{total_minutes} 分钟"
        total_hours, minutes = divmod(total_minutes, 60)
        if total_hours < 24:
            return f"{total_hours} 小时 {minutes} 分钟" if minutes else f"{total_hours} 小时"
        days, hours = divmod(total_hours, 24)
        return f"{days} 天 {hours} 小时" if hours else f"{days} 天"

    @staticmethod
    def _auto_reannounce_peer_count(task: dict[str, Any]) -> int | None:
        try:
            count = int(task.get("num_incomplete"))
        except (TypeError, ValueError):
            return None
        return count if count >= 0 else None

    @staticmethod
    def _auto_reannounce_is_downloading(task: dict[str, Any], state_name: str) -> bool:
        try:
            download_speed = int(task.get("dlspeed", 0) or 0)
        except (TypeError, ValueError):
            download_speed = 0
        return state_name in {"downloading", "forceddl"} or download_speed > 0

    @staticmethod
    def _auto_reannounce_peer_growth_insufficient(
        baseline_peers: int,
        current_peers: int,
        growth_percent: int,
    ) -> bool:
        if baseline_peers == 0:
            return current_peers == 0
        target = baseline_peers * (1 + growth_percent / 100)
        return current_peers < target

    def _record_auto_reannounce_task_warning(
        self,
        torrent_hash: str,
        attempt: int,
        exc: Exception,
    ) -> None:
        try:
            self.state.record_message(
                source="自动 reannounce",
                event_type="auto_reannounce_warning",
                severity="warning",
                title="reannounce 请求失败",
                message=f"任务 {torrent_hash[:12]} 第 {attempt} 次 reannounce 请求失败：{exc}",
                payload={"torrent_hash": torrent_hash, "attempt": attempt},
            )
        except Exception:
            pass

    def _record_auto_reannounce_error(self, exc: Exception) -> None:
        now = time.monotonic()
        signature = f"{type(exc).__name__}:{exc}"
        if signature == self._reannounce_error_signature and now - self._reannounce_error_at < 300:
            return
        self._reannounce_error_signature = signature
        self._reannounce_error_at = now
        try:
            self.state.record_message(
                source="自动 reannounce",
                event_type="auto_reannounce_error",
                severity="error",
                title="新任务自动 reannounce 检查失败",
                message=str(exc) or type(exc).__name__,
                error_type=type(exc).__name__,
            )
        except Exception:
            pass

    def _run_background_cycle(self) -> None:
        if not self._run_lock.acquire(blocking=False):
            return
        activity_started = False
        try:
            if not bool(self.settings.load().get("brush_enabled", False)):
                return
            self._set_activity_active("cycle", True)
            activity_started = True
            self._set_status(
                running=True,
                last_started=utc_now(),
                progress_percent=0,
                progress_label="准备刷流",
                progress_activity="cycle",
                cycle_eta_seconds=None,
                current_candidate=None,
                previous_candidate=None,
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
                progress_percent=100,
                progress_label="本轮刷流完成",
                progress_activity="cycle",
                cycle_eta_seconds=None,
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
                progress_label="刷流已停止",
                progress_activity="cycle",
                cycle_eta_seconds=None,
                last_error="",
                last_error_at="",
                last_trace_id="",
                last_error_type="",
                last_traceback="",
            )
        except Exception as exc:
            # _execute_cycle already persisted the failed cycle and its diagnostic.
            self._record_background_error(exc, activity="cycle", record_message=False)
        finally:
            if activity_started:
                self._set_activity_active("cycle", False)
            self._run_lock.release()

    def _run_background_retention(self, values: dict[str, Any]) -> None:
        if not self._retention_configured(values):
            return
        if not self._retention_lock.acquire(blocking=False):
            return
        activity_started = False
        try:
            if not bool(self.settings.load().get("brush_enabled", False)):
                return
            self._set_activity_active("retention", True)
            activity_started = True
            self._set_status(
                running=True,
                last_started=utc_now(),
                progress_percent=0,
                progress_label="准备保种检查",
                progress_activity="retention",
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
                progress_percent=100,
                progress_label="保种检查完成",
                progress_activity="retention",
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
                progress_label="保种检查已停止",
                progress_activity="retention",
                last_error="",
                last_error_at="",
                last_trace_id="",
                last_error_type="",
                last_traceback="",
            )
        except Exception as exc:
            self._record_background_error(exc, activity="retention")
        finally:
            if activity_started:
                self._set_activity_active("retention", False)
            self._retention_lock.release()

    def _record_background_error(
        self,
        exc: Exception,
        activity: str | None = None,
        *,
        record_message: bool = True,
    ) -> None:
        diagnostic = exception_diagnostics(exc)
        with self._status_lock:
            activity = activity or self._status.get("progress_activity")
        progress_label = {
            "retention": "保种检查失败",
            "discount": "优惠状态复查失败",
        }.get(activity, "本轮刷流失败")
        self._set_status(
            running=False,
            last_finished=utc_now(),
            last_added=0,
            progress_label=progress_label,
            progress_activity=activity or "cycle",
            last_error=diagnostic["message"],
            last_error_at=diagnostic["error_at"],
            last_trace_id=diagnostic["trace_id"],
            last_error_type=diagnostic["error_type"],
            last_traceback=diagnostic["traceback"],
        )
        if record_message:
            try:
                self.state.record_message(
                    source="刷流",
                    event_type="background_error",
                    severity="error",
                    title=progress_label,
                    message=diagnostic["message"],
                    details=f"刷流后台任务：{activity or 'cycle'}",
                    trace_id=diagnostic["trace_id"],
                    error_type=diagnostic["error_type"],
                    traceback_text=diagnostic["traceback"],
                )
            except Exception:
                pass  # Keep the scheduler alive even if notification storage is unavailable.

    def _check_retention(self, values: dict[str, Any]) -> dict[str, Any]:
        with self._http_cancellation_scope():
            return self._check_retention_inner(values)

    def _check_retention_inner(self, values: dict[str, Any]) -> dict[str, Any]:
        self._check_stopped()
        if not is_qbit_configured(values):
            raise WebAppError("请先设置 qBittorrent WebUI 地址")

        qbit = self._qbit_client(values)
        qbit.login()
        tasks = qbit.tasks()
        self._check_stopped()
        # 这里不调 reconcile。它只由刷流周期（和停用时的 _sync_only）调用：保种线程手上
        # 是一份可能更旧的任务列表，用它去对账会把刷流周期刚加进来的任务当成「已消失」
        # 删掉。追踪记录直接读数据库，对不上的记录留给下一轮刷流周期清理。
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
        tracked_hashes = set(tracked_rows)
        history_window = max(
            3600 + 180,
            int(values.get(
                "common_stall_dl_timeout_minutes",
                values.get("brush_retention_stall_dl_minutes", 0),
            ) or 0) * 60 + 180,
            int(values.get("brush_score_min_minutes", 30) or 0) * 60 + 180,
        )
        now = time.time()
        self.state.purge_logs(self._log_retention_days(values), now)
        self.state.purge_expired_cooldowns(
            now,
            self._stall_dl_cooldown_hours(values),
        )
        self._set_progress(10, f"读取已追踪任务（{len(tracked_hashes)} 个）", "retention")
        # 先量一遍每个任务的实测上传效率，参照值是这些效率的中位数，得先收集齐。
        histories: dict[str, list[dict[str, Any]]] = {}
        upload_rates: dict[str, float | None] = {}
        efficiencies: list[float | None] = []
        tracked_total = len(tracked_hashes)
        for index, torrent_hash in enumerate(tracked_hashes):
            self._check_stopped()
            self._set_progress(
                10 + 32 * index / max(1, tracked_total),
                f"统计上传效率（{index + 1}/{tracked_total}）",
                "retention",
            )
            task = by_hash.get(torrent_hash)
            if not task:
                continue
            history = self.state.metrics(torrent_hash, now - history_window)
            histories[torrent_hash] = history
            upload_rate = self._upload_rate_bytes_per_hour(history, now)
            upload_rates[torrent_hash] = upload_rate
            record = tracked_rows.get(torrent_hash) or {}
            efficiencies.append(
                torrent_efficiency(upload_rate, record.get("size_bytes") or task.get("size"))
            )

        reference = efficiency_reference(efficiencies, EFFICIENCY_MIN_SAMPLE_TASKS)

        for index, torrent_hash in enumerate(tracked_hashes):
            self._check_stopped()
            self._set_progress(
                42 + 16 * index / max(1, tracked_total),
                f"记录任务指标（{index + 1}/{tracked_total}）",
                "retention",
            )
            task = by_hash.get(torrent_hash)
            if not task:
                continue
            record = tracked_rows.get(torrent_hash)
            score = self._task_score(task, record, upload_rates.get(torrent_hash), reference)
            self.state.record_metric(task, record, score)

        # 低分淘汰单独限流：swarm 数据来自 tracker announce，通常 30-60 分钟才刷新一次，
        # 每个 tick 只删少量可以避免拿一份滞后的数据在一轮里清空一批任务。
        score_delete_limit = max(0, int(values.get("brush_max_score_deletes_per_cycle", 0) or 0))
        score_deleted = 0
        deleted = 0
        retention_total = len(tracked_rows)
        self._set_progress(60, f"检查保种条件（{retention_total} 个任务）", "retention")
        check_tracker_status = bool(values.get("brush_check_tracker_status", False))
        for index, (torrent_hash, record) in enumerate(tracked_rows.items()):
            self._check_stopped()
            self._set_progress(
                60 + 39 * index / max(1, retention_total),
                f"检查保种条件（{index + 1}/{retention_total}）",
                "retention",
            )
            task = by_hash.get(torrent_hash)
            if not task:
                continue
            history = histories.get(torrent_hash) or self.state.metrics(torrent_hash, now - history_window)
            reason = ""
            if check_tracker_status:
                trackers = qbit.torrent_trackers(str(task.get("hash", torrent_hash)))
                if any("not registered" in str(tracker.get("msg", "")).casefold() for tracker in trackers):
                    reason = "Tracker 报告 Not registered"
            if not reason:
                reason = self._retention_reason(task, record, history, values, now)
            if not reason:
                continue
            is_score_delete = reason.startswith(SCORE_REASON_PREFIX)
            if is_score_delete:
                if score_delete_limit > 0 and score_deleted >= score_delete_limit:
                    continue
                score_deleted += 1
            self._check_stopped()
            qbit.delete(
                str(task.get("hash", "")),
                delete_files=reason != "Tracker 报告 Not registered",
            )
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
                message=(
                    "Tracker 报告 Not registered，已删除任务并保留文件"
                    if reason == "Tracker 报告 Not registered"
                    else "删除刷流任务"
                ),
                occurred_unix=now,
            )
            # 两种自动删除都要写冷却，否则同一个种子下一轮会被 RSS 重新收录进来，
            # 形成「加进来-分太低-删掉-再加进来」的空转。
            if reason.startswith("stallDL "):
                self.state.record_deletion_cooldown(
                    str(record.get("mteam_id", "")),
                    self._stall_dl_cooldown_hours(values),
                    "stallDL",
                    now,
                )
            elif is_score_delete:
                self.state.record_deletion_cooldown(
                    str(record.get("mteam_id", "")),
                    self._stall_dl_cooldown_hours(values),
                    "score",
                    now,
                )
            elif reason == "Tracker 报告 Not registered":
                self.state.cache_rejection(
                    str(record.get("mteam_id", "")),
                    reason,
                    int(values.get("brush_candidate_reject_cache_minutes", 480) or 0),
                    now,
                )
            self.state.remove_hash(str(task.get("hash", "")))
            deleted += 1

        return {"deleted": deleted, "message": f"保种检查完成，删除 {deleted} 个刷流任务"}

    @classmethod
    def _retention_configured(cls, values: dict[str, Any]) -> bool:
        timeout_hours = cls._incomplete_timeout_hours(values)
        return any((
            bool(values.get("brush_check_tracker_status", False)),
            timeout_hours > 0,
            float(values.get("brush_retention_downloaders_to_seeders_ratio", 0) or 0) > 0,
            float(values.get("brush_retention_upload_mb_per_hour", 0) or 0) > 0,
            int(values.get(
                "common_stall_dl_timeout_minutes",
                values.get("brush_retention_stall_dl_minutes", 0),
            ) or 0) > 0,
            float(values.get("brush_score_min", 0) or 0) > 0,
        ))

    @staticmethod
    def _task_score(
        task: dict[str, Any],
        record: dict[str, Any] | None,
        actual_bytes_per_hour: float | None,
        reference_efficiency: float | None,
    ) -> float | None:
        """存量任务的动态收益分，由实测上传效率决定。

        分数 = 100 × （本任务每小时每字节磁盘的上传量）÷（所有有产出任务的中位效率）。
        100 分表示中位水平，200 分表示两倍。拿不到实测数据或参照值不足时返回 None，
        调用方按「无从判断」处理，既不淘汰也不显示数字。
        """
        stored = record or {}
        size_bytes = stored.get("size_bytes") or task.get("size")
        return efficiency_score(actual_bytes_per_hour, size_bytes, reference_efficiency)

    @staticmethod
    def _not_free_reason(record: dict[str, Any], now: float) -> str:
        """未完成的刷流任务是否已经失去免费优惠。

        `discount_end_unix` 的三种取值：NULL 表示还没回填、不知道；0 表示免费且没有
        到期时间（永久免费）；正数表示免费到该时刻。只有明确知道免费已经结束、或者
        回填时发现优惠已经不是免费档位时才返回原因。
        """
        discount = str(record.get("discount", "") or "").upper()
        end_unix = record.get("discount_end_unix")
        if end_unix is not None and float(end_unix) > 0 and now > float(end_unix):
            return f"{NOT_FREE_REASON_PREFIX}免费期已结束"
        if discount and discount not in FREE_DISCOUNTS:
            return f"{NOT_FREE_REASON_PREFIX}当前优惠为 {format_discount(discount)}"
        return ""

    @staticmethod
    def _incomplete_timeout_hours(values: dict[str, Any]) -> int:
        same_as_free = bool(values.get(
            "common_incomplete_timeout_same_as_free_time",
            values.get("brush_incomplete_timeout_same_as_free_time", True),
        ))
        if same_as_free:
            return max(0, int(values.get(
                "common_free_remaining_hours",
                values.get("brush_seed_free_time_hours", 0),
            ) or 0))
        return max(0, int(values.get(
            "common_incomplete_timeout_hours",
            values.get("brush_incomplete_timeout_hours", 0),
        ) or 0))

    @staticmethod
    def _stall_dl_cooldown_hours(values: dict[str, Any]) -> int:
        return max(0, int(values.get(
            "common_stall_dl_cooldown_hours",
            values.get("brush_retention_stall_dl_cooldown_hours", 0),
        ) or 0))

    @staticmethod
    def _log_retention_days(values: dict[str, Any]) -> int:
        return max(0, int(values.get(
            "common_log_retention_days",
            values.get("brush_log_retention_days", 30),
        ) or 0))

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
        if progress < 1 and bool(values.get(
            "common_delete_unfinished_not_free",
            values.get("brush_delete_unfinished_not_free", True),
        )):
            reason = cls._not_free_reason(record, now)
            if reason:
                return reason
        timeout_hours = cls._incomplete_timeout_hours(values)
        if progress < 1 and timeout_hours > 0:
            age_seconds = cls._task_age_seconds(task, record, now)
            if age_seconds >= timeout_hours * 3600:
                return f"未完成时间 {age_seconds / 3600:.1f} 小时达到上限 {timeout_hours} 小时"

        stall_minutes = int(values.get(
            "common_stall_dl_timeout_minutes",
            values.get("brush_retention_stall_dl_minutes", 0),
        ) or 0)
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
            # 用 tracker 报的 swarm 总数，不用 num_seeds/num_leechs：后者是本地客户端
            # 当前连上的对端数，做种时经常是 0，会把「掉线」误判成「没人要」而误删。
            counts = swarm_counts(task)
            if counts is not None:
                seeders, leechers = counts
                ratio = leechers / max(seeders, 1)
                if ratio < ratio_limit:
                    return f"下载人数/做种人数为 {ratio:.2f}，低于 {ratio_limit:.2f}"

        # 设置项的单位是 MB，这里统一换算成字节再比较，避免再引入一层浮点单位。
        upload_limit = float(values.get("brush_retention_upload_mb_per_hour", 0) or 0) * 1024 ** 2
        if upload_limit > 0:
            upload_rate = cls._upload_rate_bytes_per_hour(history, now)
            if upload_rate is not None and upload_rate < upload_limit:
                return (
                    f"最近一小时上传增量为 {format_bytes(upload_rate)}"
                    f"，低于 {format_bytes(upload_limit)}"
                )

        threshold = float(values.get("brush_score_min", 0) or 0)
        if threshold > 0:
            required_seconds = int(values.get("brush_score_min_minutes", 30) or 0) * 60
            low_seconds = cls._low_score_seconds(history, threshold)
            if low_seconds >= required_seconds:
                return f"{SCORE_REASON_PREFIX}持续 {low_seconds / 60:.1f} 分钟低于 {threshold:.1f}"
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
    def _low_score_seconds(history: list[dict[str, Any]], threshold: float) -> float:
        """最近一次采样往前，持续低于阈值的时长（秒）。

        和 `_stalled_seconds` 一样按 180 秒的采样间隔判断连续性。score 为 NULL 的快照
        （swarm 数据缺失）既不算低分，也会中断连续段。宁可要求一段没有缺口的低分记录，
        也不拿缺失的数据当淘汰依据。
        """
        if not history:
            return 0

        def is_low(snapshot: dict[str, Any]) -> bool:
            score = snapshot.get("score")
            if score is None:
                return False
            try:
                return float(score) < threshold
            except (TypeError, ValueError):
                return False

        latest = history[0]
        if not is_low(latest):
            return 0
        start = float(latest["observed_unix"])
        for snapshot in history[1:]:
            current_time = float(snapshot["observed_unix"])
            if start - current_time > 180 or not is_low(snapshot):
                break
            start = current_time
        return max(0, float(history[0]["observed_unix"]) - start)

    @staticmethod
    def _upload_rate_bytes_per_hour(history: list[dict[str, Any]], now: float) -> float | None:
        if not history:
            return None
        latest = history[0]
        current_uploaded = latest.get("uploaded_bytes")
        if current_uploaded is None:
            return None
        baseline = next(
            (
                snapshot
                for snapshot in history
                if float(snapshot["observed_unix"]) <= now - UPLOAD_RATE_WINDOW_SECONDS
            ),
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
        return delta / (elapsed / 3600)

    def _sync_only(self) -> None:
        with self._http_cancellation_scope():
            self._sync_only_inner()

    def _sync_only_inner(self) -> None:
        values = self.settings.load()
        if not self.state.count() or not is_qbit_configured(values):
            return
        try:
            qbit = self._qbit_client(values)
            qbit.login()
            cancellation = self._current_http_cancellation()
            if cancellation:
                cancellation.raise_if_cancelled()
            with self._reconcile_lock:
                self.state.reconcile(qbit.tasks())
        except Exception:
            # The next task refresh or brush cycle will retry.  A transient
            # qBittorrent failure must not stop the web service.
            return

    def _set_status(self, **updates: Any) -> None:
        with self._status_lock:
            self._status.update(updates)
            activity = updates.get("progress_activity")
            if activity in self._activity_progress and any(
                key in updates for key in (
                    "progress_percent", "progress_label", "cycle_eta_seconds", "current_candidate",
                    "previous_candidate",
                )
            ):
                self._activity_progress[activity].update({
                    key: updates[key]
                    for key in (
                        "progress_percent", "progress_label", "cycle_eta_seconds", "current_candidate",
                        "previous_candidate",
                    )
                    if key in updates
                })

    def _execute_cycle(self) -> dict[str, Any]:
        with self._http_cancellation_scope():
            return self._execute_cycle_inner()

    def _execute_cycle_inner(self) -> dict[str, Any]:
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
            message_id = self.state.finish_brush_run(
                run_id,
                status="error",
                message=diagnostic["message"],
                trace_id=diagnostic["trace_id"],
                error_type=diagnostic["error_type"],
                traceback_text=diagnostic["traceback"],
            )
            if message_id:
                setattr(exc, "message_id", message_id)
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
        self._set_progress(3, "校验刷流配置")
        values = self.settings.load()
        required = {
            "mt_api_key": "M-Team API key",
            "mt_rss_url_brush": "刷流 RSS 地址",
        }
        missing = [label for key, label in required.items() if not str(values.get(key, "")).strip()]
        if not is_qbit_configured(values):
            missing.insert(0, "qBittorrent WebUI 地址")
        if missing:
            raise WebAppError("请先设置：" + "、".join(missing))
        min_size = float(values.get("brush_min_torrent_size_gb", 0.1))
        max_size = float(values.get("brush_max_torrent_size_gb", 150))
        if min_size > max_size:
            raise WebAppError("刷流最小种子大小不能大于最大种子大小")
        delay_min = float(values.get("common_api_delay_min_seconds", values.get("brush_api_request_delay_min", 3)) or 0)
        delay_max = float(values.get("common_api_delay_max_seconds", values.get("brush_api_request_delay_max", 5)) or delay_min)
        if delay_min > delay_max:
            raise WebAppError("API 最小请求间隔不能大于最大请求间隔")

        self._set_progress(8, "连接 qBittorrent 并读取任务")
        qbit = self._qbit_client(values)
        try:
            qbit.test_connection()
            tasks = qbit.tasks()
        except Exception as exc:
            raise self._qbit_connection_failure(exc, "刷流周期启动时的 qBittorrent 连接检查") from exc
        self._clear_qbit_connection_error()
        self._check_stopped()
        with self._reconcile_lock:
            brush_hashes = self.state.reconcile(tasks)
        self._set_progress(16, "同步刷流任务记录")
        tracked_rows = {
            str(row.get("qbit_hash", "")).lower(): row
            for row in self.state.rows()
            if row.get("qbit_hash")
        }
        queued_torrent_ids = {
            torrent_id
            for task in tasks
            for torrent_id in ID_IN_NAME.findall(str(task.get("name", "")))
        }
        cooldown_hours = self._stall_dl_cooldown_hours(values)
        self.state.purge_expired_cooldowns(cooldown_hours=cooldown_hours)
        self.state.purge_expired_rejections()
        unfinished = sum(
            1
            for task in tasks
            if str(task.get("hash", "")).lower() in brush_hashes
            and float(task.get("progress", 0) or 0) < 1
        )
        unfinished_limit = int(values.get("brush_max_unfinished_downloads", 500))
        if unfinished > unfinished_limit:
            return {"added": 0, "message": f"未完成任务数 {unfinished} 超过限制 {unfinished_limit}"}
        total_limit = max(1, int(values.get("common_max_total_tasks", 500) or 500))
        if len(tasks) >= total_limit:
            return {"added": 0, "message": f"qBittorrent 任务数已达到 {total_limit}"}

        self._set_progress(21, "核算刷流空间")
        current_free = qbit.free_space()
        self._check_stopped()
        # qBittorrent 的剩余空间是整块磁盘的值。把非刷流任务已经占用的逻辑字节加回去，
        # 这样用户自己的 qBittorrent 任务不会消耗刷流的空间预算；刷流任务还没下载的
        # amount_left 则要扣除，得到的是刷流任务完成后的可用空间。
        brush_hashes_lower = {value.lower() for value in brush_hashes}
        non_brush_used = sum(
            self._task_used_bytes(task)
            for task in tasks
            if str(task.get("hash", "")).lower() not in brush_hashes_lower
        )
        pending_bytes = sum(
            int(task.get("amount_left") or 0)
            for task in tasks
            if str(task.get("hash", "")).lower() in brush_hashes_lower
        )
        available = current_free + non_brush_used - pending_bytes
        brush_size = sum(
            self._task_size_bytes(task)
            for task in tasks
            if str(task.get("hash", "")).lower() in brush_hashes_lower
        )
        evicted, freed = 0, 0
        if self._over_space_budget(brush_size, available, values):
            # 超支了就先按收益分淘汰一批低产出的任务腾空间，再决定这一轮能不能加。
            evicted, freed = self._evict_for_space(
                qbit, tasks, brush_hashes, tracked_rows, brush_size, available, values
            )
            brush_size -= freed
            available += freed
        if self._over_space_budget(brush_size, available, values):
            suffix = f"；已按收益分淘汰 {evicted} 个任务" if evicted else ""
            return {
                "added": 0,
                "message": (
                    f"刷流任务占用 {format_bytes(brush_size)}，扣掉未完成部分的"
                    f" {format_bytes(pending_bytes)} 后剩余空间为 {format_bytes(available)}，"
                    f"已达到设定的空间上限{suffix}"
                ),
            }

        self._set_progress(28, "读取 M-Team RSS")
        mt = self._mteam_client(values)
        rss_url = str(values["mt_rss_url_brush"]).strip()
        rss_response = mt.get_rss(rss_url)
        # Existing tests and third-party integrations may provide a minimal
        # mock with only session.request. Keep that compatibility while real
        # execution always goes through the site driver.
        if isinstance(rss_response, tuple) and len(rss_response) == 2:
            _status, rss_body = rss_response
        else:
            _status, rss_body = mt.session.request(
                "GET", rss_url, headers={"x-api-key": mt.api_key}, timeout=45
            )
        items = parse_rss_items(rss_body)
        self._check_stopped()
        if not items:
            return {"added": 0, "message": "RSS 中没有可处理的种子"}

        self._set_progress(33, f"筛选 RSS 候选（0/{len(items)}）")
        now = datetime.now(timezone.utc)
        min_size_bytes = int(min_size * 1024 ** 3)
        max_size_bytes = int(max_size * 1024 ** 3)
        publish_before = int(values.get("brush_seed_publish_before_hours", 24)) * 3600
        free_time_hours = int(values.get("common_free_remaining_hours", values.get("brush_seed_free_time_hours", 8)) or 0)
        ratio_limit = float(values.get("brush_downloaders_to_seeders_ratio", 1.0))
        rejection_cache_minutes = int(values.get("brush_candidate_reject_cache_minutes", 480) or 0)
        category = str(values.get("brush_category", "刷流")).strip() or "刷流"
        tags = str(values.get("brush_tags", "刷流")).strip()
        save_path = str(values.get("common_save_path", values.get("brush_save_path", "/downloads"))).strip()
        torrent_dir = Path(str(values.get("common_torrent_dir", values.get("brush_torrent_dir", "")))).expanduser()
        torrent_dir.mkdir(parents=True, exist_ok=True)
        candidates: list[dict[str, Any]] = []
        failed_seeds: list[dict[str, str]] = []
        average_wait_seconds = max(0.0, (delay_min + delay_max) / 2)

        def set_candidate_progress(
            item_index: int,
            name: str,
            judgment: str,
            *,
            retry_count: int = 0,
            result: str | None = None,
            reason: str | None = None,
        ) -> None:
            if result is None:
                result = (
                    "qualified" if judgment.startswith("符合")
                    else "not_qualified" if judgment.startswith("不符合")
                    else "checking"
                )
            if reason is None:
                reason = judgment.split("：", 1)[1] if "：" in judgment else judgment
            remaining = len(items) - item_index - (0 if result == "checking" else 1)
            candidate = {
                "torrent_id": str(items[item_index].get("id", "")),
                "name": name,
                "position": item_index + 1,
                "total": len(items),
                "result": result,
                "reason": reason,
                "retry_count": max(0, int(retry_count)),
                "retry_total": DETAIL_RETRY_COUNT,
            }
            updates: dict[str, Any] = {
                "progress_percent": max(0, min(100, round(33 + 36 * item_index / max(1, len(items))))),
                "progress_label": (
                    f"筛选 RSS 候选（{item_index + 1}/{len(items)}）：{name} · {judgment}"
                ),
                "progress_activity": "cycle",
                "cycle_eta_seconds": round(average_wait_seconds * max(0, remaining), 1),
                "current_candidate": candidate,
            }
            if result != "checking":
                updates["previous_candidate"] = candidate
            self._set_status(**updates)

        for item_index, item in enumerate(items):
            self._check_stopped()
            torrent_id = str(item["id"])
            rss_name = str(item.get("title") or f"种子 {torrent_id}").strip()
            set_candidate_progress(item_index, rss_name, "判断中")
            if torrent_id in queued_torrent_ids:
                set_candidate_progress(item_index, rss_name, "不符合：已经在 qBittorrent 任务列表")
                continue
            if self.state.is_in_cooldown(torrent_id, cooldown_hours=cooldown_hours):
                set_candidate_progress(item_index, rss_name, "不符合：仍在冷却期")
                continue
            if self.state.has_id(torrent_id):
                set_candidate_progress(item_index, rss_name, "不符合：已经加入刷流")
                continue
            cached_reason = self.state.cached_rejection(torrent_id)
            if cached_reason:
                set_candidate_progress(item_index, rss_name, f"不符合：缓存判定（{cached_reason}）")
                continue
            published = item.get("publish_time")
            if published and (now - published).total_seconds() > publish_before:
                reason = "发布时间超出限制"
                self.state.cache_rejection(torrent_id, reason, rejection_cache_minutes)
                set_candidate_progress(item_index, rss_name, f"不符合：{reason}")
                continue
            rss_size = int(item.get("size", -1) or -1)
            if rss_size > 0 and not min_size_bytes <= rss_size <= max_size_bytes:
                reason = "种子大小超出限制"
                self.state.cache_rejection(torrent_id, reason, rejection_cache_minutes)
                set_candidate_progress(item_index, rss_name, f"不符合：{reason}")
                continue
            if self._over_space_budget(brush_size, available, values, max(rss_size, 0)):
                set_candidate_progress(item_index, rss_name, "不符合：刷流空间不足")
                continue

            details = None
            last_detail_error: Exception | None = None
            attempts = DETAIL_RETRY_COUNT + 1
            for attempt in range(attempts):
                self._check_stopped()
                retry_count = attempt
                request_label = "获取详情" if attempt == 0 else f"重试 {attempt}/{DETAIL_RETRY_COUNT}"
                set_candidate_progress(item_index, rss_name, request_label, retry_count=retry_count)
                self._delay(delay_min, delay_max)
                try:
                    details = mt.detail(torrent_id)
                    break
                except BrushStopped:
                    raise
                except Exception as exc:
                    last_detail_error = exc
            if details is None:
                diagnostic = exception_diagnostics(
                    last_detail_error or RuntimeError("获取种子详情失败")
                )
                failed_seeds.append({
                    "id": torrent_id,
                    "name": rss_name,
                    "error": diagnostic["message"],
                    "error_type": diagnostic["error_type"],
                    "trace_id": diagnostic["trace_id"],
                    "traceback": diagnostic["traceback"],
                })
                set_candidate_progress(
                    item_index,
                    rss_name,
                    "获取失败：已跳过",
                    retry_count=DETAIL_RETRY_COUNT,
                    result="failed",
                    reason=diagnostic["message"],
                )
                continue

            self._check_stopped()
            status = details.get("status") if isinstance(details.get("status"), dict) else {}
            name = str(details.get("name") or details.get("smallDescr") or "未知名称")
            size = int(details.get("size") or 0)
            discount = str(status.get("discount") or details.get("discount") or "").upper()
            seeders = int(status.get("seeders", details.get("seeders", 0)) or 0)
            leechers = int(status.get("leechers", details.get("leechers", 0)) or 0)
            reasons: list[str] = []
            if size <= 0 or not min_size_bytes <= size <= max_size_bytes:
                reasons.append("种子大小超出限制")
            if discount not in FREE_DISCOUNTS:
                reasons.append("当前不是免费或 2X 免费")
            free_end = parse_datetime(status.get("discountEndTime"))
            if free_end and (free_end - now).total_seconds() < free_time_hours * 3600:
                reasons.append("剩余免费时间不足")
            if leechers and leechers / max(seeders, 1) < ratio_limit:
                reasons.append("下载人数与做种人数比例不足")
            if self._over_space_budget(brush_size, available, values, size):
                reasons.append("刷流空间不足")

            if reasons:
                reason_text = "、".join(reasons)
                self.state.cache_rejection(torrent_id, reason_text, rejection_cache_minutes)
                set_candidate_progress(
                    item_index, name, "不符合：" + reason_text, result="not_qualified", reason=reason_text
                )
                continue

            self.state.cache_rejection(torrent_id, "", 0)

            set_candidate_progress(
                item_index,
                name,
                "符合：已通过筛选条件",
                result="qualified",
                reason="已通过筛选条件",
            )

            candidates.append({
                "item_index": item_index,
                "torrent_id": torrent_id,
                "details": details,
                "name": name,
                "size": size,
                "discount": discount,
                "discount_end_unix": free_end.timestamp() if free_end else None,
                "seeders": seeders,
                "leechers": leechers,
                "score": rate_torrent(seeders, leechers, discount, size),
            })

        # 先按优惠档位（2X 优先），同档内按预估收益分从高到低，分数相同再退回 RSS 原序。
        candidates.sort(key=lambda candidate: (
            self._discount_priority(candidate["discount"]),
            -candidate["score"],
            candidate["item_index"],
        ))
        self._set_progress(72, f"候选筛选完成（{len(candidates)} 个），准备添加")
        self._set_status(progress_activity="cycle", cycle_eta_seconds=None)
        added = 0
        for candidate_index, candidate in enumerate(candidates):
            self._check_stopped()
            self._set_progress(
                72 + 27 * candidate_index / max(1, len(candidates)),
                f"添加候选（{candidate_index + 1}/{len(candidates)}）",
            )
            torrent_id = candidate["torrent_id"]
            details = candidate["details"]
            name = candidate["name"]
            size = candidate["size"]
            discount = candidate["discount"]
            if self._over_space_budget(brush_size, available, values, size):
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
            matching = find_added_task(qbit, torrent_name, prefix=f"[{torrent_id}]")
            qbit_hash = str(matching.get("hash", "")) if matching else ""
            self.state.record_added(
                mteam_id=torrent_id,
                qbit_hash=qbit_hash,
                name=torrent_name,
                category=category,
                size_bytes=size,
                discount=discount,
                discount_end_unix=candidate.get("discount_end_unix"),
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
            self._check_stopped()
            added += 1
            available -= size
            brush_size += size
            if self._over_space_budget(brush_size, available, values):
                break

        self._set_progress(99, "整理本轮结果")
        result_message = f"本轮添加 {added} 个刷流任务"
        if failed_seeds:
            failure_lines = [
                f"- {seed['name']}（ID {seed['id']}）：{seed['error']}"
                for seed in failed_seeds
            ]
            traceback_text = "\n\n".join(
                f"{seed['name']}（ID {seed['id']}）\n{seed['traceback']}"
                for seed in failed_seeds if seed.get("traceback")
            )
            try:
                self.state.record_message(
                    source="刷流",
                    event_type="candidate_fetch_failures",
                    severity="error",
                    title=f"刷流完成：{len(failed_seeds)} 个候选获取失败",
                    message=(
                        f"{result_message}；{len(failed_seeds)} 个种子详情获取失败并已跳过，其余候选继续执行。\n"
                        "错误种子项：\n" + "\n".join(failure_lines)
                    ),
                    details=(
                        f"本次刷流结果：{result_message}；{len(failed_seeds)} 个种子详情获取失败并已跳过。\n\n错误种子项：\n"
                        + "\n".join(failure_lines)
                    ),
                    error_type="RSS 候选详情获取失败",
                    traceback_text=traceback_text,
                    payload={
                        "result": result_message,
                        "added": added,
                        "failed_seeds": failed_seeds,
                    },
                )
            except Exception:
                # A notification write must not invalidate a completed brush cycle.
                pass
        return {"added": added, "message": result_message, "failed_count": len(failed_seeds)}

    @staticmethod
    def _over_space_budget(
        brush_size: int,
        available: int,
        values: dict[str, Any],
        extra: int = 0,
    ) -> bool:
        """刷流是否已经越过了空间上限，两个条件只要有一个不满足就算越线。

        - `brush_max_space_gb`（刷流任务空间最大占用）：所有刷流任务的种子总大小之和
          不能超过它。按总大小而不是已落盘的字节算，是为了不让「先批量加进来、慢慢下载」
          绕过上限。
        - `brush_disk_space_limit_gb`（刷流可用空间下限）：`available`（qBittorrent 剩余
          空间，加回非刷流任务已经占用的逻辑字节，再扣掉未完成刷流任务还需占用的字节）
          不能低于它。用户自己添加的 qBittorrent 任务不计入刷流预算。

        `extra` 是准备新增任务的体积，用来判断加进去之后是否越线。任一为 0 表示不启用
        该条，两条都为 0 时不做任何限制。
        """
        max_space = int(float(values.get("brush_max_space_gb", 0) or 0) * 1024 ** 3)
        min_free = int(float(values.get("common_min_free_space_gb", values.get("brush_disk_space_limit_gb", 0)) or 0) * 1024 ** 3)
        if max_space > 0 and brush_size + extra > max_space:
            return True
        if min_free > 0 and available - extra < min_free:
            return True
        return False

    @staticmethod
    def _task_size_bytes(task: dict[str, Any]) -> int:
        try:
            return max(0, int(task.get("size") or 0))
        except (TypeError, ValueError):
            return 0

    @classmethod
    def _task_used_bytes(cls, task: dict[str, Any]) -> int:
        size = cls._task_size_bytes(task)
        try:
            amount_left = max(0, int(task.get("amount_left") or 0))
        except (TypeError, ValueError):
            amount_left = 0
        return max(0, size - amount_left)

    def _evict_for_space(
        self,
        qbit: QBitClient,
        tasks: list[dict[str, Any]],
        brush_hashes: set[str],
        tracked_rows: dict[str, dict[str, Any]],
        brush_size: int,
        available: int,
        values: dict[str, Any],
    ) -> tuple[int, int]:
        """空间超出上限时，按收益分从低到高淘汰已完成的任务，直到回到线上。

        只挑已完成、且已经过了最小保种时间的任务：未完成的还在下载，删掉等于白费
        已经下载的部分，那种情况交给超时和 stallDL 那几条规则处理。每轮有数量上限
        （沿用 `brush_max_score_deletes_per_cycle`），避免一次删掉一大批。

        返回（删除数量，腾出的字节数）。调用方据此同时更新刷流占用和可用空间：这两项
        一个减一个增，都是删掉的那些任务的大小。
        """
        min_seeding_hours = int(values.get("brush_retention_min_seeding_hours", 0) or 0)
        per_cycle_limit = max(0, int(values.get("brush_max_score_deletes_per_cycle", 0) or 0))
        now = time.time()
        candidates: list[tuple[float, dict[str, Any]]] = []
        for task in tasks:
            torrent_hash = str(task.get("hash", "")).lower()
            if torrent_hash not in brush_hashes:
                continue
            if float(task.get("progress", 0) or 0) < 1:
                continue
            if min_seeding_hours > 0 and self._seeding_seconds(task, now) < min_seeding_hours * 3600:
                continue
            score = tracked_rows.get(torrent_hash, {}).get("score")
            if score is None:
                # 没有分数说明还判断不了（实测历史不足、或样本太少），不按分数淘汰它
                continue
            candidates.append((float(score), task))
        candidates.sort(key=lambda item: item[0])

        deleted = 0
        freed = 0
        for score, task in candidates:
            self._check_stopped()
            if not self._over_space_budget(brush_size - freed, available + freed, values):
                break
            if per_cycle_limit > 0 and deleted >= per_cycle_limit:
                break
            torrent_hash = str(task.get("hash", ""))
            record = tracked_rows.get(torrent_hash.lower(), {})
            size = int(task.get("size") or 0)
            reason = f"{EVICT_REASON_PREFIX}(收益分 {score:.1f})"
            qbit.delete(torrent_hash, delete_files=True)
            self.state.record_log_event(
                "deleted",
                source="磁盘超限",
                mteam_id=str(record.get("mteam_id", "")),
                qbit_hash=torrent_hash,
                name=str(task.get("name", record.get("name", ""))),
                category=str(task.get("category", record.get("category", ""))),
                size_bytes=size,
                discount=str(record.get("discount", "")),
                reason=reason,
                message="磁盘占用超过保留空间，按收益分淘汰",
            )
            # 和另外两种自动删除一样写冷却，否则下一轮 RSS 又会把它加回来。
            self.state.record_deletion_cooldown(
                str(record.get("mteam_id", "")),
                self._stall_dl_cooldown_hours(values),
                "evict",
                now,
            )
            self.state.remove_hash(torrent_hash)
            freed += size
            deleted += 1
        return deleted, freed

    @staticmethod
    def _discount_priority(discount: Any) -> int:
        normalized = str(discount or "").upper()
        if normalized in {"FREE_2X", "_2X_FREE"}:
            return 0
        if normalized == "FREE":
            return 1
        return 2

    def _check_stopped(self) -> None:
        cancellation = self._current_http_cancellation()
        if self._stop.is_set() or self._cycle_stop.is_set() or (
            cancellation is not None and cancellation.cancelled
        ):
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
        download = getattr(mt, "download_torrent", None)
        downloaded = download(url, timeout=60) if callable(download) else None
        if isinstance(downloaded, bytes):
            content = downloaded
        else:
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
