"""Physical disk space accounts for every downloader task."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from webapp.backend import SettingsStore
from webapp.brush import BrushService


class BrushScopeTests(unittest.TestCase):
    def test_start_status_reflects_current_config_without_waiting_for_scheduler_wake(self) -> None:
        previous_database_path = os.environ.get("WEB_BRUSH_DATABASE_PATH")
        with tempfile.TemporaryDirectory() as directory:
            os.environ["WEB_BRUSH_DATABASE_PATH"] = str(Path(directory) / "state.sqlite3")
            try:
                settings = SettingsStore(Path(directory) / "settings.json")
                settings.update({
                    "qbit_url": "http://qbit.test",
                    "mt_api_key": "api-key",
                    "mt_rss_url_brush": "https://mteam.test/rss",
                })
                service = BrushService(settings)

                service.set_enabled(True)
                ready = service.status()
                self.assertTrue(ready["enabled"])
                self.assertTrue(ready["scheduler_ready"])

                settings.update({"mt_rss_url_brush": ""})
                missing = service.status()
                self.assertTrue(missing["enabled"])
                self.assertFalse(missing["scheduler_ready"])
                self.assertIsNone(missing["next_run_in_seconds"])
            finally:
                if previous_database_path is None:
                    os.environ.pop("WEB_BRUSH_DATABASE_PATH", None)
                else:
                    os.environ["WEB_BRUSH_DATABASE_PATH"] = previous_database_path

    def test_user_tasks_consume_physical_disk_budget_without_becoming_brush_tasks(self) -> None:
        gib = 1024 ** 3
        previous_database_path = os.environ.get("WEB_BRUSH_DATABASE_PATH")
        with tempfile.TemporaryDirectory() as directory:
            os.environ["WEB_BRUSH_DATABASE_PATH"] = str(Path(directory) / "state.sqlite3")
            try:
                settings = SettingsStore(Path(directory) / "settings.json")
                settings.update({
                    "mt_api_key": "api-key",
                    "mt_rss_url_brush": "https://mteam.test/rss",
                    "brush_max_unfinished_downloads": 0,
                    "brush_disk_space_limit_gb": 20,
                    "brush_api_request_delay_min": 0,
                    "brush_api_request_delay_max": 0,
                })
                service = BrushService(settings)
                qbit = Mock()
                qbit.free_space.return_value = 10 * gib
                qbit.tasks.return_value = [{
                    "hash": "USER-TASK",
                    "name": "用户手动任务",
                    "progress": 0.2,
                    "size": 30 * gib,
                    "amount_left": 20 * gib,
                }]
                mt = Mock()
                mt.session.request.return_value = (200, "<rss><channel /></rss>")

                with patch("webapp.brush.QBitClient", return_value=qbit), \
                    patch("webapp.brush.MTeamClient", return_value=mt):
                    result = service._execute_cycle()

                self.assertIn("已达到设定的空间上限", result["message"])
                self.assertIn("-10.00 GB", result["message"])
                self.assertEqual(service.state.count(), 0)
                mt.list_candidates.assert_not_called()
            finally:
                if previous_database_path is None:
                    os.environ.pop("WEB_BRUSH_DATABASE_PATH", None)
                else:
                    os.environ["WEB_BRUSH_DATABASE_PATH"] = previous_database_path
