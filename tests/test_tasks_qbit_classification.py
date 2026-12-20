"""Tests for classifying tasks directly from qBittorrent tags and category."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from webapp.backend import SettingsStore
from webapp.storage.brush import BrushStateStore
from webapp.storage.database import Database
from webapp.storage.magic import MagicStateStore
from webapp.tasks import TaskService


class TaskQBitClassificationTests(unittest.TestCase):
    def test_distinguishes_multisite_brush_tasks_from_qbit_tags_and_category(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            db = Database(Path(directory) / "state.sqlite3")
            settings = SettingsStore(Path(directory) / "settings.json")
            settings.update({
                "qbit_url": "http://qbit.test",
                "brush_category": "刷流",
                "brush_tags": "brush",
            })
            kame_site = settings.create_site({
                "adapter_type": "kamept",
                "name": "KamePT",
                "settings": {"qbit_category": "刷流", "qbit_tag": "KamePT"},
            })
            kame_id = kame_site["site_id"]
            brush_state = BrushStateStore(database=db, site_id="mteam-default")
            magic_state = MagicStateStore(database=db)
            qbit = Mock()
            qbit.list_tasks.return_value = [
                {
                    "hash": "h-mteam",
                    "name": "MTeam Untracked",
                    "category": "刷流",
                    "tags": "brush",
                    "state": "uploading",
                    "progress": 1.0,
                    "size": 1000,
                    "added_on": 10,
                },
                {
                    "hash": "h-kame",
                    "name": "KamePT Untracked",
                    "category": "刷流",
                    "tags": "KamePT",
                    "state": "uploading",
                    "progress": 1.0,
                    "size": 1000,
                    "added_on": 20,
                },
                {
                    "hash": "h-cat-only",
                    "name": "Category Only",
                    "category": "刷流",
                    "tags": "",
                    "state": "uploading",
                    "progress": 1.0,
                    "size": 1000,
                    "added_on": 30,
                },
                {
                    "hash": "h-other",
                    "name": "Manual Movie",
                    "category": "电影",
                    "tags": "manual",
                    "state": "uploading",
                    "progress": 1.0,
                    "size": 1000,
                    "added_on": 40,
                },
            ]
            service = TaskService(
                settings=settings,
                bt_client=lambda _values=None: qbit,
                site_driver=lambda _values=None: Mock(),
                brush_state=brush_state,
                magic_state=magic_state,
                on_magic_removed=lambda _h: None,
                record_info=lambda **kwargs: None,
                on_qbit_connected=lambda _values: None,
            )

            res = service.list_tasks(page=1, page_size=50)
            self.assertEqual(res["brush_total"], 3)
            self.assertEqual(res["other_total"], 1)

            by_hash = {item["hash"]: item for item in res["items"]}
            self.assertEqual(by_hash["h-mteam"]["origin"], "brush")
            self.assertEqual(by_hash["h-mteam"]["site_id"], "mteam-default")
            self.assertEqual(by_hash["h-kame"]["origin"], "brush")
            self.assertEqual(by_hash["h-kame"]["site_id"], kame_id)
            self.assertEqual(by_hash["h-kame"]["site_name"], "KamePT")
            self.assertEqual(by_hash["h-cat-only"]["origin"], "brush")
            self.assertEqual(by_hash["h-cat-only"]["site_id"], "mteam-default")
            self.assertEqual(by_hash["h-other"]["origin"], "other")
            self.assertEqual(by_hash["h-other"]["site_id"], "")

    def test_distinguishes_two_mteam_sites_by_source_tag(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            db = Database(Path(directory) / "state.sqlite3")
            settings = SettingsStore(Path(directory) / "settings.json")
            settings.update({
                "qbit_url": "http://qbit.test",
                "brush_category": "刷流",
                "brush_tags": "brush",
            })
            second_mteam = settings.create_site({
                "adapter_type": "mteams",
                "name": "M-Team-2",
                "settings": {"brush_category": "刷流", "brush_tags": "mteam2"},
            })
            second_id = second_mteam["site_id"]
            brush_state = BrushStateStore(database=db, site_id="mteam-default")
            magic_state = MagicStateStore(database=db)
            qbit = Mock()
            qbit.list_tasks.return_value = [
                {
                    "hash": "h-mt1",
                    "name": "MT1",
                    "category": "刷流",
                    "tags": "brush,site:mteam-default",
                    "state": "uploading",
                    "progress": 1.0,
                    "size": 1000,
                    "added_on": 10,
                },
                {
                    "hash": "h-mt2",
                    "name": "MT2",
                    "category": "刷流",
                    "tags": f"brush,site:{second_id}",
                    "state": "uploading",
                    "progress": 1.0,
                    "size": 1000,
                    "added_on": 20,
                },
            ]
            service = TaskService(
                settings=settings,
                bt_client=lambda _values=None: qbit,
                site_driver=lambda _values=None: Mock(),
                brush_state=brush_state,
                magic_state=magic_state,
                on_magic_removed=lambda _h: None,
                record_info=lambda **kwargs: None,
                on_qbit_connected=lambda _values: None,
            )
            res = service.list_tasks(page=1, page_size=50)
            by_hash = {item["hash"]: item for item in res["items"]}
            self.assertEqual(by_hash["h-mt1"]["site_id"], "mteam-default")
            self.assertEqual(by_hash["h-mt2"]["site_id"], second_id)
            self.assertEqual(by_hash["h-mt2"]["site_name"], "M-Team-2")
