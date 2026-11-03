"""Atomic, persistent rolling budgets shared by M-Team clients using one API key."""
from __future__ import annotations

import hashlib
import logging
import sqlite3
import time
from pathlib import Path

from ..errors import WebAppError

LOGGER = logging.getLogger(__name__)
LIMITS = {
    'detail': ((3600, 80),),
    'search': ((86400, 800),),
    'download': ((3600, 60), (86400, 800)),
}


class MTeamQuota:
    def __init__(self, path: Path, api_key: str):
        self.path = Path(path)
        # API host aliases must share a budget. Never persist the actual key.
        self.account = hashlib.sha256(api_key.encode()).hexdigest()

    def reserve(self, kind: str, *, now: float | None = None) -> float:
        """Reserve one attempt atomically, or return seconds until a slot opens."""
        if kind not in LIMITS:
            return 0.0
        now = time.time() if now is None else now
        connection = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(self.path, timeout=30, isolation_level=None)
            self.path.chmod(0o600)
            connection.execute('CREATE TABLE IF NOT EXISTS quota_events (account TEXT NOT NULL, kind TEXT NOT NULL, at REAL NOT NULL)')
            connection.execute('CREATE INDEX IF NOT EXISTS quota_event_window ON quota_events(account, kind, at)')
            connection.execute('BEGIN IMMEDIATE')
            connection.execute('DELETE FROM quota_events WHERE at <= ?', (now - 86400,))
            events = [row[0] for row in connection.execute(
                'SELECT at FROM quota_events WHERE account=? AND kind=? ORDER BY at', (self.account, kind))]
            wait = 0.0
            for window, limit in LIMITS[kind]:
                active = [at for at in events if at > now - window]
                if len(active) >= limit:
                    wait = max(wait, active[-limit] + window - now)
            if wait <= 0:
                connection.execute('INSERT INTO quota_events VALUES (?, ?, ?)', (self.account, kind, now))
            connection.execute('COMMIT')
            return wait
        except (OSError, sqlite3.Error) as exc:
            raise WebAppError('M-Team 请求额度状态不可用，已暂停请求以避免超限', 503) from exc
        finally:
            if connection is not None:
                connection.close()

    def acquire(self, kind: str, cancellation=None) -> None:
        while True:
            if cancellation:
                cancellation.raise_if_cancelled()
            wait = self.reserve(kind)
            if wait <= 0:
                return
            LOGGER.info('mteam_quota waiting account=%s kind=%s retry_after=%.1fs', self.account[:12], kind, wait)
            # Do not hold a database transaction while waiting. Recheck in case
            # another thread/process claimed the slot; cancellation stays prompt.
            if cancellation:
                cancellation.wait(min(wait, 60))
            else:
                time.sleep(min(wait, 60))
