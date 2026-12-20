"""Tests for expired-free incomplete cleanup and 5-minute tracker cleanup."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from webapp.brush import BrushService
from webapp.settings import SettingsStore
from webapp.storage.brush import BrushStateStore


class FakeQBit:
    def __init__(self, tasks: list[dict], trackers: dict[str, list[dict]] | None = None) -> None:
        self._tasks = [dict(t) for t in tasks]
        self._trackers = trackers or {}
        self.deleted: list[tuple[str, bool]] = []
        self.tracker_queries: list[str] = []

    def login(self) -> None:
        pass

    def tasks(self) -> list[dict]:
        deleted_hashes = {h.lower() for h, _ in self.deleted}
        return [dict(t) for t in self._tasks if str(t.get("hash", "")).lower() not in deleted_hashes]

    def free_space(self) -> int:
        return 500 * 1024**3

    def delete(self, torrent_hash: str, delete_files: bool) -> None:
        self.deleted.append((torrent_hash, delete_files))

    def torrent_trackers(self, torrent_hash: str) -> list[dict]:
        self.tracker_queries.append(torrent_hash)
        return list(self._trackers.get(torrent_hash.lower(), []))


class RetentionCleanupRulesTests(unittest.TestCase):
    def _make_service(self, directory: str) -> BrushService:
        root = Path(directory)
        settings = SettingsStore(root / "settings.json")
        settings.update({
            "qbit_url": "http://qbit.test",
            "common_min_free_space_gb": 10,
            "brush_category": "刷流",
        })
        return BrushService(settings, state=BrushStateStore(root / "state.sqlite3"))

    def test_deletes_only_unprotected_incomplete_tasks_past_free_deadline(self) -> None:
        now = time.time()
        with tempfile.TemporaryDirectory() as directory:
            service = self._make_service(directory)
            # Expired + incomplete -> should delete
            service.state.record_added(
                mteam_id="101", qbit_hash="h-exp-inc", name="exp-inc", category="刷流",
                size_bytes=1000, discount="FREE", discount_end_unix=now - 60,
            )
            # Expired + complete -> keep
            service.state.record_added(
                mteam_id="102", qbit_hash="h-exp-done", name="exp-done", category="刷流",
                size_bytes=1000, discount="FREE", discount_end_unix=now - 60,
            )
            # Expired + incomplete + protected -> keep
            service.state.record_added(
                mteam_id="103", qbit_hash="h-exp-prot", name="exp-prot", category="刷流",
                size_bytes=1000, discount="FREE", discount_end_unix=now - 60,
            )
            service.state.set_protected("h-exp-prot", True, "刷流")
            # Permanent free (0.0) + incomplete -> keep
            service.state.record_added(
                mteam_id="104", qbit_hash="h-perm", name="perm", category="刷流",
                size_bytes=1000, discount="FREE", discount_end_unix=0.0,
            )

            qbit = FakeQBit([
                {"hash": "h-exp-inc", "name": "exp-inc", "category": "刷流", "progress": 0.4, "size": 1000},
                {"hash": "h-exp-done", "name": "exp-done", "category": "刷流", "progress": 1.0, "size": 1000},
                {"hash": "h-exp-prot", "name": "exp-prot", "category": "刷流", "progress": 0.3, "size": 1000},
                {"hash": "h-perm", "name": "perm", "category": "刷流", "progress": 0.2, "size": 1000},
            ])

            with patch("webapp.brush.QBitClient", return_value=qbit):
                res = service._check_retention(service.settings.load())

            self.assertEqual(res["deleted"], 1)
            self.assertEqual(qbit.deleted, [("h-exp-inc", True)])
            logs = service.logs(page=1, page_size=10, since_unix=0)["items"]
            self.assertTrue(any(log["source"] == "免费到期" and log["qbit_hash"] == "h-exp-inc" for log in logs))

    def test_deletes_unregistered_tracker_tasks_and_throttles_5_minutes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            service = self._make_service(directory)
            service.state.record_added(
                mteam_id="201", qbit_hash="h-bad", name="bad-tracker", category="刷流",
                size_bytes=1000, discount="FREE",
            )
            service.state.record_added(
                mteam_id="202", qbit_hash="h-prot", name="prot-tracker", category="刷流",
                size_bytes=1000, discount="FREE",
            )
            service.state.set_protected("h-prot", True, "刷流")

            qbit = FakeQBit(
                tasks=[
                    {"hash": "h-bad", "name": "bad-tracker", "category": "刷流", "progress": 1.0, "size": 1000},
                    {"hash": "h-ok", "name": "ok-tracker", "category": "刷流", "progress": 1.0, "size": 1000},
                    {"hash": "h-prot", "name": "prot-tracker", "category": "刷流", "progress": 1.0, "size": 1000},
                ],
                trackers={
                    "h-bad": [
                        {"url": "** [DHT] **", "msg": "Torrent not registered with this tracker"},
                        {"url": "https://tracker.test/announce", "msg": "Torrent not registered with this tracker"},
                    ],
                    "h-ok": [
                        {"url": "https://tracker.test/announce", "msg": ""},
                    ],
                    "h-prot": [
                        {"url": "https://tracker.test/announce", "msg": "Torrent not registered with this tracker"},
                    ],
                },
            )

            with patch("webapp.brush.QBitClient", return_value=qbit):
                first = service._check_retention(service.settings.load())
                queries_after_first = len(qbit.tracker_queries)
                second = service._check_retention(service.settings.load())

            self.assertEqual(first["deleted"], 1)
            self.assertEqual(qbit.deleted, [("h-bad", True)])
            self.assertEqual(second["deleted"], 0)
            self.assertEqual(len(qbit.tracker_queries), queries_after_first)
            logs = service.logs(page=1, page_size=10, since_unix=0)["items"]
            self.assertTrue(any(log["source"] == "Tracker失效" and log["qbit_hash"] == "h-bad" for log in logs))
