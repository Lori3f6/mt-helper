"""Short-lived, single-flight qBittorrent snapshots for browser readers."""

from __future__ import annotations

import copy
import threading
import time
from typing import Any

from .formatting import to_int


class TaskSnapshot:
    def __init__(self, client_factory, ttl: float = 2.0):
        self.client_factory = client_factory
        self.ttl = ttl
        self._lock = threading.Lock()
        self._key = None
        self._expires = 0.0
        self._value = None

    def invalidate(self):
        with self._lock:
            self._value = None

    def get(self, values):
        # Credentials remain in memory and never enter logs or response data.
        key = tuple(
            (name, str(value))
            for name, value in sorted(values.items())
            if name.startswith("qbit_") or name == "common_user_agent"
        )
        with self._lock:
            if self._value is None or self._key != key or time.monotonic() >= self._expires:
                self._value = self._fetch(values)
                self._key = key
                self._expires = time.monotonic() + self.ttl
            return copy.deepcopy(self._value)

    def _fetch(self, values):
        client = self.client_factory(values)
        connection = client.test_connection()
        tasks = sorted(client.list_tasks(), key=lambda item: item.get("added_on", 0), reverse=True)
        qbit_status: dict[str, Any] = {
            "configured": True,
            "connected": True,
            "version": str(getattr(connection, "version", "") or ""),
            "stats_available": False,
            "task_counts_available": True,
            "seeds": sum(max(0, to_int(task.get("num_seeds"))) for task in tasks),
            "peers": sum(max(0, to_int(task.get("num_leechs"))) for task in tasks),
        }
        transfer_info = getattr(client, "transfer_info", None)
        if callable(transfer_info):
            try:
                transfer = transfer_info()
                qbit_status.update(
                    {
                        "stats_available": True,
                        "connection_status": str(transfer.get("connection_status", "") or ""),
                        "upload_speed": to_int(transfer.get("up_info_speed")),
                        "download_speed": to_int(transfer.get("dl_info_speed")),
                        "uploaded": to_int(transfer.get("up_info_data")),
                        "downloaded": to_int(transfer.get("dl_info_data")),
                    }
                )
            except Exception:
                # Keep task management available if this qBittorrent version or
                # proxy does not expose global transfer statistics.
                pass
        return tasks, qbit_status
