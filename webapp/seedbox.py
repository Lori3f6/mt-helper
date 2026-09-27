"""Seedbox detection transitions and automatic task protection."""

from __future__ import annotations

from typing import Any


class SeedboxGuard:
    def __init__(self, bt_client, record_message, notifier):
        self._bt_client = bt_client
        self.record_message = record_message
        self.seedbox_detected = notifier.seedbox_detected
        self._seedbox_detected = None

    def evaluate(
        self,
        account: dict[str, Any],
        values: dict[str, Any],
        *,
        force_pause: bool = False,
    ) -> None:
        clients = account.get("active_clients")
        if not isinstance(clients, list):
            return
        detected = any(
            bool(client.get("ip_seedbox") or client.get("ipv6_seedbox"))
            for client in clients
            if isinstance(client, dict)
        )
        previous = self._seedbox_detected
        self._seedbox_detected = detected
        if detected and previous is not True:
            self.seedbox_detected(values)
        if (
            detected
            and values.get("seedbox_auto_pause_tasks")
            and (previous is not True or force_pause)
        ):
            self._pause_all_tasks_for_seedbox(values)

    def _pause_all_tasks_for_seedbox(self, values: dict[str, Any]) -> None:
        try:
            qbit = self._bt_client(values)
            tasks = qbit.list_tasks()
            hashes = [str(task.get("hash") or "").strip() for task in tasks]
            hashes = [torrent_hash for torrent_hash in hashes if torrent_hash]
            if not hashes:
                return
            qbit.pause_torrents(hashes)
            self.record_message(
                source="Seedbox 检测",
                event_type="seedbox_auto_pause",
                severity="warning",
                title="检测到 Seedbox，已暂停全部任务",
                message="为避免下载流量被错误统计，已暂停 qBittorrent 中的全部任务。",
                payload={"paused_task_count": len(hashes)},
            )
        except Exception as exc:
            try:
                self.record_message(
                    source="Seedbox 检测",
                    event_type="seedbox_auto_pause_failed",
                    severity="error",
                    title="Seedbox 自动暂停任务失败",
                    message=str(exc) or type(exc).__name__,
                    error_type=type(exc).__name__,
                )
            except Exception:
                pass
