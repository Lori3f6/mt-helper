"""Short-lived, single-flight qBittorrent snapshots for browser readers."""

from __future__ import annotations

import copy
import threading
import time
from typing import Any

from .formatting import to_int

# These count running download/seeding modes, including stalled transfers and
# metadata retrieval. Queued, checking and errored tasks only count in the total.
DOWNLOADING_STATES = frozenset({
    "downloading", "stalleddl", "forceddl", "metadl", "forcedmetadl", "allocating",
})
SEEDING_STATES = frozenset({"uploading", "stalledup", "forcedup"})
# qBittorrent 5 renamed the paused states to stopped.
PAUSED_STATES = frozenset({"pausedup", "pauseddl", "stoppedup", "stoppeddl"})


def _nonnegative_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if number >= 0 else None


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
        states = [str(task.get("state") or "").strip().lower() for task in tasks]
        states_available = all(states)
        qbit_status: dict[str, Any] = {
            "configured": True,
            "connected": True,
            "version": str(getattr(connection, "version", "") or ""),
            "stats_available": False,
            "task_counts_available": True,
            "task_count": len(tasks),
            "downloading_count": sum(state in DOWNLOADING_STATES for state in states) if states_available else None,
            "seeding_count": sum(state in SEEDING_STATES for state in states) if states_available else None,
            "paused_count": sum(state in PAUSED_STATES for state in states) if states_available else None,
            "seeds": sum(max(0, to_int(task.get("num_seeds"))) for task in tasks),
            "peers": sum(max(0, to_int(task.get("num_leechs"))) for task in tasks),
            "free_space_available": False,
            "free_space_bytes": None,
        }
        transfer_info = getattr(client, "transfer_info", None)
        if callable(transfer_info):
            try:
                transfer = transfer_info()
                qbit_status.update(
                    {
                        "stats_available": True,
                        "connection_status": str(transfer.get("connection_status", "") or ""),
                        "upload_speed": _nonnegative_int(transfer.get("up_info_speed")),
                        "download_speed": _nonnegative_int(transfer.get("dl_info_speed")),
                        "uploaded": _nonnegative_int(transfer.get("up_info_data")),
                        "downloaded": _nonnegative_int(transfer.get("dl_info_data")),
                    }
                )
            except Exception:
                # Keep task management available if this qBittorrent version or
                # proxy does not expose global transfer statistics.
                pass
        free_space = getattr(client, "free_space", None)
        if callable(free_space):
            try:
                remaining = _nonnegative_int(free_space())
                if remaining is not None:
                    qbit_status.update(free_space_available=True, free_space_bytes=remaining)
            except Exception:
                # Disk statistics are optional and share this cached snapshot;
                # their failure must not hide the task list or transfer data.
                pass
        return tasks, qbit_status
